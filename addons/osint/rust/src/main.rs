//! `osint`: the engine of the OSINT add-on. Answers are JSON on stdout, one object per run.
//!
//! ```text
//! osint username [--top N] [--tags a,b] [--timeout S] [--workers N] [--db PATH] [--data-dir DIR] [--] <name>
//! osint ahmia [--limit N] [--timeout S] [--base URL] [--] <query>
//! osint update --data-dir DIR [--every-hours H] [--hold 1] [--force 1] [--db PATH] [--git URL] [--raw URL]
//! osint approve --data-dir DIR
//! osint status --data-dir DIR [--db PATH]
//! ```
//!
//! `--db` is the database in the repository; an update in `--data-dir` is used before it (update.rs).

mod ahmia;
mod check;
mod common_errors;
mod http;
mod sites;
mod update;

use check::{Outcome, Verdict};
use serde_json::{Value, json};
use std::path::PathBuf;
use std::sync::Mutex;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

const MAX_TOP: usize = 3000;
const MAX_WORKERS: usize = 128;
const MAX_QUERY_CHARS: usize = 200;

struct Options {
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

    fn get(&self, name: &str) -> Option<&str> {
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
fn checked_text(text: &str, what: &str, max: usize) -> Result<String, String> {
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

fn now() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0.0, |t| t.as_secs_f64())
}

fn data_dir(options: &Options) -> Option<PathBuf> {
    options.get("data-dir").filter(|d| !d.is_empty()).map(PathBuf::from)
}

fn bundled_db(options: &Options) -> PathBuf {
    options.get("db").map(PathBuf::from).unwrap_or_else(default_db)
}

fn default_db() -> PathBuf {
    let exe = std::env::current_exe().unwrap_or_default();
    exe.parent().map(|bin| bin.join("..").join("data").join("maigret_sites.json.gz")).unwrap_or_default()
}

fn outcome_json(outcome: &Outcome) -> Value {
    let mut item = json!({"site": outcome.site, "url": outcome.url, "tags": outcome.tags});
    if outcome.rank != u64::MAX {
        item["rank"] = json!(outcome.rank);
    }
    if let Some(status) = outcome.http_status {
        item["http_status"] = json!(status);
    }
    match &outcome.verdict {
        Verdict::Unknown { kind, detail } => {
            item["error"] = json!(kind);
            item["detail"] = json!(detail);
        }
        Verdict::Skipped { reason } => item["reason"] = json!(reason),
        Verdict::Claimed | Verdict::Available => {}
    }
    item
}

fn username(options: &Options) -> Result<Value, String> {
    let name = checked_text(options.words.get(1).ok_or("username belum diisi")?, "username", 100)?;
    let top = options.number("top", 500, 1, MAX_TOP)?;
    let workers = options.number("workers", 48, 1, MAX_WORKERS)?;
    let timeout = options.number("timeout", 10, 2, 60)?;
    let tags: Vec<String> =
        options.get("tags").unwrap_or("").split(',').map(|t| t.trim().to_string()).filter(|t| !t.is_empty()).collect();
    let bundled = bundled_db(options);
    let (all, commit, source) = update::database(data_dir(options).as_deref(), &bundled);
    if all.is_empty() {
        sites::load(&bundled)?;
        return Err(format!("database situs kosong: {}", bundled.display()));
    }
    let chosen = sites::ranked(&all, top, &tags);
    if chosen.is_empty() {
        return Err(format!("tidak ada situs dengan tag {}", tags.join(", ")));
    }
    let client = http::Client::new(Duration::from_secs(timeout as u64));
    let started = Instant::now();
    let next = AtomicUsize::new(0);
    let outcomes: Mutex<Vec<Outcome>> = Mutex::new(Vec::with_capacity(chosen.len()));
    std::thread::scope(|scope| {
        for _ in 0..workers.min(chosen.len()) {
            scope.spawn(|| {
                loop {
                    let index = next.fetch_add(1, Ordering::Relaxed);
                    let Some(site) = chosen.get(index) else { break };
                    let outcome = check::check(&client, site, &name);
                    outcomes.lock().unwrap_or_else(|poisoned| poisoned.into_inner()).push(outcome);
                }
            });
        }
    });
    let mut outcomes = outcomes.into_inner().unwrap_or_else(|poisoned| poisoned.into_inner());
    outcomes.sort_by(|a, b| a.rank.cmp(&b.rank).then_with(|| a.site.cmp(&b.site)));
    let pick = |want: fn(&Verdict) -> bool| -> Vec<Value> {
        outcomes.iter().filter(|o| want(&o.verdict)).map(outcome_json).collect()
    };
    let found = pick(|v| matches!(v, Verdict::Claimed));
    let unknown = pick(|v| matches!(v, Verdict::Unknown { .. }));
    let skipped = pick(|v| matches!(v, Verdict::Skipped { .. }));
    let not_found = outcomes.iter().filter(|o| o.verdict == Verdict::Available).count();
    Ok(json!({
        "username": name,
        "sites_checked": outcomes.len(),
        "found": found,
        "not_found": not_found,
        "unknown": unknown,
        "skipped": skipped,
        "seconds": (started.elapsed().as_secs_f64() * 10.0).round() / 10.0,
        "database_sites": all.len(),
        "database": {"commit": commit, "source": source},
        "tags": tags,
    }))
}

fn flag_on(options: &Options, name: &str) -> bool {
    matches!(options.get(name), Some("1" | "true" | "yes"))
}

fn refresh(options: &Options) -> Result<Value, String> {
    let dir = data_dir(options).ok_or("--data-dir belum diisi")?;
    let every_hours = match options.get("every-hours") {
        None => 24.0,
        Some(raw) => raw.parse::<f64>().ok().filter(|h| h.is_finite()).ok_or("--every-hours harus angka")?,
    };
    let rules = update::Rules {
        every_hours,
        hold: flag_on(options, "hold"),
        force: flag_on(options, "force"),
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
    update::update(&client, &upstream, &dir, &bundled_db(options), now(), &rules)
}

fn darkweb(options: &Options) -> Result<Value, String> {
    let query = checked_text(options.words.get(1).ok_or("kata kunci belum diisi")?, "kata kunci", MAX_QUERY_CHARS)?;
    let limit = options.number("limit", 20, 1, 200)?;
    let timeout = options.number("timeout", 30, 2, 120)?;
    let base = options.get("base").unwrap_or(ahmia::DEFAULT_BASE);
    if !(base.starts_with("https://") || base.starts_with("http://")) {
        return Err("--base harus alamat http atau https".into());
    }
    let client = http::Client::new(Duration::from_secs(timeout as u64));
    let found = ahmia::search(&client, base, &query, limit)?;
    let hits: Vec<Value> = found
        .hits
        .iter()
        .map(|h| {
            json!({"title": h.title, "url": h.url, "snippet": h.snippet, "site": h.site,
                   "last_seen": h.last_seen, "last_seen_ago": h.last_seen_ago})
        })
        .collect();
    Ok(json!({"query": query, "total": found.total, "results": hits, "source": base}))
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let answer = Options::parse(&args).and_then(|options| match options.words.first().map(String::as_str) {
        Some("username") => username(&options),
        Some("ahmia") => darkweb(&options),
        Some("update") => refresh(&options),
        Some("approve") => data_dir(&options).ok_or_else(|| "--data-dir belum diisi".to_string()).and_then(|d| update::approve(&d, now())),
        Some("status") => data_dir(&options)
            .ok_or_else(|| "--data-dir belum diisi".to_string())
            .map(|d| update::status(&d, &bundled_db(&options))),
        Some("version") => Ok(json!({"version": env!("CARGO_PKG_VERSION")})),
        _ => Err("pakai: osint username [--] <nama> | osint ahmia [--] <kata kunci> | osint update|approve|status --data-dir <folder>".into()),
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
