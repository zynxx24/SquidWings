//! `osint`: the engine of the OSINT add-on. Every answer is one JSON object on stdout.
//!
//! The harness runs it as addon.json says (addons/manager.py): the two tools, the commands and the
//! scheduled tick. The add-on has no Python of its own.
//!
//! ```text
//! osint tool username_search|darkweb_search    arguments as a JSON object on stdin; answers like a tool
//! osint command update|approve|history         {"ok", "lines"} for `python main.py addon <command> osint`
//! osint tick                                   the scheduled upstream check (addon.json "background")
//! osint username [--top N] [--tags a,b] [--budget-ms MS] [--dns public|system] [--] <name>
//! osint ahmia [--limit N] [--budget-ms MS] [--base URL] [--] <query>
//! osint update [--every-hours H] [--hold 1] [--force 1] [--git URL] [--raw URL]
//! osint approve | status | version
//! ```
//!
//! A search answers within `BUDGET_MS` of the start (the owner's rule: two seconds at most, with the
//! app's own share). Sites still busy then are reported as not checked, never as missing.
//!
//! Settings come from the environment the harness passes: `SQUIDWINGS_ADDON_DATA` (this add-on's folder
//! in the user data folder), `SKILL_SOURCES_UPDATE_HOURS` or `UPDATE_EVERY_HOURS` and
//! `SKILL_SOURCES_AUTO_APPROVE` (the switches of the GitHub skills), `SQUIDWINGS_UTC_OFFSET` (seconds east of
//! UTC, for the times in `history`). `--data-dir` and `--db` (or `SQUIDWINGS_OSINT_DB`) override the folder
//! and the bundled site database; an update in the folder is used before the bundled one (update.rs).

mod ahmia;
mod check;
mod common_errors;
mod dns;
mod http;
mod search;
mod sites;
mod tool;
mod update;

use serde_json::{Map, Value, json};
use std::io::Read;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

pub const MAX_TOP: usize = 3000;
pub const MAX_QUERY_CHARS: usize = 200;
/// From the start of the run to the answer. The tools must answer within 2 s; the rest is the app's
/// (starting the engine, reading its answer).
pub const BUDGET_MS: u64 = 1750;
/// A search in the background (`ahmia-fill`) may take this long.
const FILL_SECONDS: u64 = 60;

pub struct Options {
    words: Vec<String>,
    flags: Vec<(String, String)>,
}

impl Options {
    fn parse(args: &[String]) -> Result<Options, String> {
        let mut words = Vec::new();
        let mut flags = Vec::new();
        let mut iter = args.iter();
        while let Some(arg) = iter.next() {
            if arg == "--" {
                // Everything after `--` is a word: a username may start with dashes.
                words.extend(iter.by_ref().cloned());
            } else if let Some(name) = arg.strip_prefix("--") {
                let value = iter.next().ok_or_else(|| format!("--{name} butuh nilai"))?;
                flags.push((name.to_string(), value.clone()));
            } else {
                words.push(arg.clone());
            }
        }
        Ok(Options { words, flags })
    }

    pub fn get(&self, name: &str) -> Option<&str> {
        self.flags.iter().rev().find(|(n, _)| n == name).map(|(_, v)| v.as_str())
    }

    fn number(&self, name: &str, default: usize, low: usize, high: usize) -> Result<usize, String> {
        match self.get(name) {
            None => Ok(default),
            Some(raw) => match raw.parse::<usize>() {
                Ok(n) if (low..=high).contains(&n) => Ok(n),
                _ => Err(format!("--{name} harus angka {low} sampai {high}")),
            },
        }
    }
}

/// A username or query typed by a person: no control characters, a sane length.
pub fn checked_text(text: &str, what: &str, max: usize) -> Result<String, String> {
    let text = text.trim();
    if text.is_empty() {
        return Err(format!("{what} kosong"));
    }
    if text.chars().count() > max {
        return Err(format!("{what} terlalu panjang (maksimal {max} karakter)"));
    }
    if text.chars().any(char::is_control) {
        return Err(format!("{what} berisi karakter kontrol"));
    }
    Ok(text.to_string())
}

pub fn now() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0.0, |t| t.as_secs_f64())
}

fn env(name: &str) -> Option<String> {
    std::env::var(name).ok().map(|v| v.trim().to_string()).filter(|v| !v.is_empty())
}

/// What every command needs: when the run started, where the data is, and the local clock's offset.
pub struct Context {
    pub started: Instant,
    pub now: f64,
    pub data_dir: Option<PathBuf>,
    pub db: PathBuf,
    pub utc_offset: i64,
}

impl Context {
    fn new(options: &Options, started: Instant) -> Context {
        let data_dir = options.get("data-dir").map(str::to_string).or_else(|| env("SQUIDWINGS_ADDON_DATA"));
        let db = options.get("db").map(str::to_string).or_else(|| env("SQUIDWINGS_OSINT_DB"));
        Context {
            started,
            now: now(),
            data_dir: data_dir.filter(|d| !d.is_empty()).map(PathBuf::from),
            db: db.map(PathBuf::from).unwrap_or_else(default_db),
            utc_offset: env("SQUIDWINGS_UTC_OFFSET").and_then(|v| v.parse::<i64>().ok()).unwrap_or(0),
        }
    }

    fn need_data_dir(&self) -> Result<&Path, String> {
        self.data_dir.as_deref().ok_or_else(|| "folder data belum diisi (--data-dir atau SQUIDWINGS_ADDON_DATA)".into())
    }

    pub fn deadline(&self, budget: Duration) -> Instant {
        self.started + budget
    }
}

fn default_db() -> PathBuf {
    let exe = std::env::current_exe().unwrap_or_default();
    exe.parent().map(|bin| bin.join("..").join("data").join("maigret_sites.json.gz")).unwrap_or_default()
}

/// Open files this run may hold: one socket per site at once. The soft limit is raised to the hard one
/// where it is lower (macOS starts at 256).
#[cfg(unix)]
fn open_files_allowed() -> usize {
    let mut limit = libc::rlimit { rlim_cur: 0, rlim_max: 0 };
    // SAFETY: getrlimit and setrlimit only read and write the struct given to them.
    unsafe {
        if libc::getrlimit(libc::RLIMIT_NOFILE, &mut limit) != 0 {
            return 256;
        }
        let want = limit.rlim_max.min(10_240);
        if limit.rlim_cur < want {
            let raised = libc::rlimit { rlim_cur: want, rlim_max: limit.rlim_max };
            if libc::setrlimit(libc::RLIMIT_NOFILE, &raised) == 0 {
                limit.rlim_cur = want;
            }
        }
    }
    usize::try_from(limit.rlim_cur).unwrap_or(usize::MAX)
}

#[cfg(not(unix))]
fn open_files_allowed() -> usize {
    8192
}

fn tags_of(text: &str) -> Vec<String> {
    text.split(',').map(|t| t.trim().to_string()).filter(|t| !t.is_empty()).collect()
}

fn budget(options: &Options) -> Result<Duration, String> {
    options.number("budget-ms", BUDGET_MS as usize, 200, 600_000).map(|ms| Duration::from_millis(ms as u64))
}

/// How many sites are asked at once. Measured on a home line (Wi-Fi, ~85 Mbit/s): up to about 500 at
/// once each site answers as fast as alone; 1000 or 3000 at once slow every site, the most popular too,
/// so fewer finish in time. The rest wait their turn in order of popularity.
const IN_FLIGHT: usize = 500;

pub fn workers() -> usize {
    let allowed = open_files_allowed().saturating_sub(64).max(16);
    std::env::var("OSINT_IN_FLIGHT").ok().and_then(|v| v.parse::<usize>().ok()).unwrap_or(IN_FLIGHT).min(allowed)
}

fn username(options: &Options, ctx: &Context) -> Result<Value, String> {
    let name = options.words.get(1).ok_or("username belum diisi")?;
    let tags = tags_of(options.get("tags").unwrap_or(""));
    let ask = search::Ask {
        top: options.number("top", 500, 1, MAX_TOP)?,
        tags: &tags,
        budget: budget(options)?,
        public_dns: public_dns(options)?,
        every: flag_on(options.get("every")),
        workers: workers(),
    };
    search::username(ctx, name, &ask)
}

/// `--dns public` (default): site hosts are looked up together at public resolvers (dns.rs);
/// `--dns system`: every lookup goes through the system resolver.
fn public_dns(options: &Options) -> Result<bool, String> {
    match options.get("dns").unwrap_or("public") {
        "public" => Ok(true),
        "system" => Ok(false),
        _ => Err("--dns harus public atau system".into()),
    }
}

fn flag_on(value: Option<&str>) -> bool {
    matches!(value.map(str::to_ascii_lowercase).as_deref(), Some("1" | "true" | "yes"))
}

/// Hours between upstream checks: the skills' own setting, else the app's, else 12. 0 turns it off.
fn every_hours(options: &Options) -> Result<f64, String> {
    if let Some(raw) = options.get("every-hours") {
        return raw
            .parse::<f64>()
            .ok()
            .filter(|h| h.is_finite())
            .map(|h| h.max(0.0))
            .ok_or("--every-hours harus angka".into());
    }
    for name in ["SKILL_SOURCES_UPDATE_HOURS", "UPDATE_EVERY_HOURS"] {
        if let Some(hours) = env(name).and_then(|v| v.parse::<f64>().ok()).filter(|h| !h.is_nan()) {
            return Ok(hours.max(0.0));
        }
    }
    Ok(12.0)
}

/// Hold updates for `approve` when the skills are held too (`SKILL_SOURCES_AUTO_APPROVE=0`).
fn hold(options: &Options) -> bool {
    match options.get("hold") {
        Some(value) => flag_on(Some(value)),
        None => env("SKILL_SOURCES_AUTO_APPROVE")
            .is_some_and(|v| matches!(v.to_ascii_lowercase().as_str(), "0" | "false" | "no" | "off")),
    }
}

/// One upstream check of the site database; `force` skips the schedule.
pub fn refresh(options: &Options, ctx: &Context, force: bool) -> Result<Value, String> {
    let dir = ctx.need_data_dir()?;
    let rules = update::Rules {
        every_hours: every_hours(options)?,
        hold: hold(options),
        force: force || flag_on(options.get("force")),
        min_sites: 1000,
    };
    let mut upstream = update::Upstream::default();
    for (flag, slot) in [("git", &mut upstream.git), ("raw", &mut upstream.raw)] {
        if let Some(base) = options.get(flag) {
            if !(base.starts_with("https://") || base.starts_with("http://")) {
                return Err(format!("--{flag} harus alamat http atau https"));
            }
            *slot = base.trim_end_matches('/').to_string();
        }
    }
    let client = http::Client::new(Duration::from_secs(60));
    update::update(&client, &upstream, dir, &ctx.db, ctx.now, &rules)
}

fn base_of(options: &Options) -> Result<String, String> {
    let base = options.get("base").unwrap_or(ahmia::DEFAULT_BASE);
    if !(base.starts_with("https://") || base.starts_with("http://")) {
        return Err("--base harus alamat http atau https".into());
    }
    Ok(if base.ends_with('/') { base.to_string() } else { format!("{base}/") })
}

/// .onion search through Ahmia within `budget`. A recent identical search answers from the cache; a
/// search Ahmia is too slow for goes on in the background (`ahmia-fill`) and the answer says it waits.
pub fn darkweb_report(ctx: &Context, query: &str, limit: usize, base: &str, budget: Duration) -> Result<Value, String> {
    let query = checked_text(query, "kata kunci", MAX_QUERY_CHARS)?;
    let dir = ctx.data_dir.as_deref();
    if let Some(entry) = dir.and_then(|d| ahmia::cached(d, base, &query, ctx.now)) {
        let results: Vec<Value> =
            entry["results"].as_array().cloned().unwrap_or_default().into_iter().take(limit).collect();
        return Ok(json!({"query": query, "total": entry["total"], "results": results, "source": base,
                         "cached_at": entry["at"], "withheld": entry["withheld"].as_bool().unwrap_or(false)}));
    }
    // Ahmia is already being asked in the background: its answer lands in the cache, ask nothing now.
    if dir.is_some_and(|d| filling(d, base, &query)) {
        return Ok(json!({"query": query, "pending": true, "fill_started": false, "total": 0, "results": [],
                         "source": base}));
    }
    let token = dir.and_then(|d| ahmia::kept_token(d, base, ctx.now));
    let client = http::Client::with_hosts(ctx.deadline(budget), &[], true);
    let mut keep = |token: &(String, String)| {
        if let Some(dir) = dir {
            ahmia::keep_token(dir, base, token, ctx.now);
        }
    };
    match ahmia::search(&client, base, &query, ahmia::KEPT_HITS, token, &mut keep) {
        Ok(found) => {
            if let Some(dir) = dir {
                ahmia::remember(dir, base, &query, &found, ctx.now);
            }
            let results: Vec<Value> = found.hits.iter().take(limit).map(ahmia::hit_json).collect();
            Ok(json!({"query": query, "total": found.total, "results": results, "source": base,
                      "withheld": found.withheld}))
        }
        Err(failed) if failed.slow && dir.is_some() => {
            let started = dir.is_some_and(|d| start_fill(d, base, &query, ctx.now));
            Ok(json!({"query": query, "pending": true, "fill_started": started, "total": 0, "results": [],
                      "source": base}))
        }
        Err(failed) => Err(failed.message),
    }
}

fn fill_lock(dir: &Path, base: &str, query: &str) -> PathBuf {
    // FNV-1a: a short, stable name for the search.
    let hash = format!("{base} {}", query.to_lowercase())
        .bytes()
        .fold(0xcbf2_9ce4_8422_2325_u64, |h, b| (h ^ u64::from(b)).wrapping_mul(0x0100_0000_01b3));
    dir.join(format!("ahmia_fill_{hash:016x}.lock"))
}

/// A background search for this query is running (its lock is fresh).
fn filling(dir: &Path, base: &str, query: &str) -> bool {
    std::fs::metadata(fill_lock(dir, base, query))
        .ok()
        .and_then(|m| m.modified().ok())
        .and_then(|at| at.elapsed().ok())
        .is_some_and(|age| age.as_secs() < FILL_SECONDS * 2)
}

/// Finish a slow Ahmia search in a process of its own, once per search at a time. True when started.
fn start_fill(dir: &Path, base: &str, query: &str, now: f64) -> bool {
    let lock = fill_lock(dir, base, query);
    if filling(dir, base, query)
        || std::fs::create_dir_all(dir).is_err()
        || std::fs::write(&lock, format!("{now}")).is_err()
    {
        return false;
    }
    let Ok(exe) = std::env::current_exe() else { return false };
    let mut command = std::process::Command::new(exe);
    command
        .args(["ahmia-fill", "--data-dir"])
        .arg(dir)
        .args(["--base", base, "--", query])
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    let started = command.spawn().is_ok();
    if !started {
        let _ = std::fs::remove_file(&lock);
    }
    started
}

/// `ahmia-fill`: the background half of a slow search. Its answer goes to the cache.
fn ahmia_fill(options: &Options, ctx: &Context) -> Result<Value, String> {
    let dir = ctx.need_data_dir()?;
    let query = checked_text(options.words.get(1).ok_or("kata kunci belum diisi")?, "kata kunci", MAX_QUERY_CHARS)?;
    let base = base_of(options)?;
    let lock = fill_lock(dir, &base, &query);
    let token = ahmia::kept_token(dir, &base, ctx.now);
    let client = http::Client::new(Duration::from_secs(FILL_SECONDS));
    let answer = ahmia::search(&client, &base, &query, ahmia::KEPT_HITS, token, &mut |token| {
        ahmia::keep_token(dir, &base, token, now());
    });
    let _ = std::fs::remove_file(&lock);
    let found = answer.map_err(|failed| failed.message)?;
    ahmia::remember(dir, &base, &query, &found, now());
    Ok(json!({"query": query, "total": found.total}))
}

fn darkweb(options: &Options, ctx: &Context) -> Result<Value, String> {
    let query = options.words.get(1).ok_or("kata kunci belum diisi")?;
    let limit = options.number("limit", 20, 1, 200)?;
    darkweb_report(ctx, query, limit, &base_of(options)?, budget(options)?)
}

fn read_arguments() -> Result<Map<String, Value>, String> {
    let mut text = String::new();
    std::io::stdin().read_to_string(&mut text).map_err(|err| format!("argumen tool tidak terbaca: {err}"))?;
    if text.trim().is_empty() {
        return Ok(Map::new());
    }
    match serde_json::from_str::<Value>(&text) {
        Ok(Value::Object(map)) => Ok(map),
        _ => Err("argumen tool harus satu objek JSON".into()),
    }
}

fn main() {
    let started = Instant::now();
    let args: Vec<String> = std::env::args().skip(1).collect();
    let answer = Options::parse(&args).and_then(|options| {
        let ctx = Context::new(&options, started);
        let word = |i: usize| options.words.get(i).map(String::as_str).unwrap_or("");
        match word(0) {
            "tool" => read_arguments().map(|arguments| tool::call(word(1), &arguments, &ctx)),
            "command" => Ok(tool::command(word(1), &options, &ctx)),
            "tick" => Ok(tool::tick(&options, &ctx)),
            "username" => username(&options, &ctx),
            "ahmia" => darkweb(&options, &ctx),
            "ahmia-fill" => ahmia_fill(&options, &ctx),
            "username-rest" => search::rest(&ctx, word(1), workers()),
            "update" => refresh(&options, &ctx, false),
            "approve" => ctx.need_data_dir().map(Path::to_path_buf).and_then(|d| update::approve(&d, ctx.now)),
            "status" => ctx.need_data_dir().map(|d| update::status(d, &ctx.db)),
            "version" => Ok(json!({"version": env!("CARGO_PKG_VERSION")})),
            _ => Err(
                "pakai: osint tool <nama> | command <nama> | tick | username [--] <nama> | ahmia [--] <kata kunci> \
                      | update | approve | status | version"
                    .into(),
            ),
        }
    });
    match answer {
        Ok(value) => println!("{value}"),
        Err(message) => {
            println!("{}", json!({"error": message}));
            std::process::exit(2);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn words_after_a_double_dash_are_never_flags() {
        let args: Vec<String> = ["username", "--top", "5", "--", "--budi", "x"].iter().map(|s| s.to_string()).collect();
        let options = Options::parse(&args).expect("parsed");
        assert_eq!(options.words, ["username", "--budi", "x"]);
        assert_eq!(options.number("top", 500, 1, 10), Ok(5));
        assert!(options.number("top", 500, 6, 10).is_err());
        assert!(Options::parse(&["--top".to_string()]).is_err());
    }

    #[test]
    fn typed_text_is_trimmed_and_checked() {
        assert_eq!(checked_text("  budi ", "username", 10), Ok("budi".into()));
        assert!(checked_text(" ", "username", 10).is_err());
        assert!(checked_text("a\u{7}b", "username", 10).is_err());
        assert!(checked_text("abcdefghijk", "username", 10).is_err());
    }
}
