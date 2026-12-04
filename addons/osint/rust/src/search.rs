//! One username across the top sites, answered within the time it is given.
//!
//! Every site is asked at once, and the answer goes out when the time is up, whatever is still on its
//! way. A site that has not finished by then is not called missing: it is handed to a background run
//! (`osint username-rest`) with time to finish, and the answers of both runs are kept per username for a
//! while (`CACHE_FILE` in the data folder). Asking for the same username again returns the kept answers at
//! once and asks only the sites without one.

use crate::check::{self, Outcome, Verdict};
use crate::http::Client;
use crate::sites::{self, Site};
use crate::{Context, update};
use serde_json::{Map, Value, json};
use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::mpsc;
use std::time::{Duration, Instant};

/// A stack per site check: the pages and the TLS state live on the heap.
const CHECK_STACK: usize = 512 * 1024;
/// How long past its deadline a run waits for checks that should have stopped, before it answers anyway.
const GRACE: Duration = Duration::from_millis(60);
/// The background run's time for the sites the answer could not wait for.
pub const REST_BUDGET: Duration = Duration::from_secs(20);
/// A kept answer: "found" or "not found" for an hour, a refusal or block for ten minutes.
const KEEP_SETTLED_S: f64 = 3600.0;
const KEEP_UNKNOWN_S: f64 = 600.0;
const FOLDER: &str = "usernames";

fn fnv(text: &str) -> String {
    let hash = text.bytes().fold(0xcbf2_9ce4_8422_2325_u64, |h, b| (h ^ u64::from(b)).wrapping_mul(0x0100_0000_01b3));
    format!("{hash:016x}")
}

fn cache_file(dir: &Path, name: &str) -> PathBuf {
    dir.join(FOLDER).join(format!("{}.json", fnv(name)))
}

fn rest_file(dir: &Path, name: &str) -> PathBuf {
    dir.join(FOLDER).join(format!("{}.rest.json", fnv(name)))
}

pub fn outcome_json(outcome: &Outcome) -> Value {
    let mut item = json!({"site": outcome.site, "url": outcome.url, "tags": outcome.tags, "ms": outcome.millis});
    if outcome.cut {
        item["cut"] = json!(true);
    }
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

fn verdict_name(verdict: &Verdict) -> &'static str {
    match verdict {
        Verdict::Claimed => "claimed",
        Verdict::Available => "available",
        Verdict::Unknown { .. } => "unknown",
        Verdict::Skipped { .. } => "skipped",
    }
}

fn kept_json(outcome: &Outcome, at: f64) -> Value {
    let mut item = outcome_json(outcome);
    item["verdict"] = json!(verdict_name(&outcome.verdict));
    item["at"] = json!(at);
    item
}

fn outcome_from(item: &Value) -> Option<Outcome> {
    let text = |key: &str| item[key].as_str().unwrap_or("").to_string();
    let verdict = match item["verdict"].as_str()? {
        "claimed" => Verdict::Claimed,
        "available" => Verdict::Available,
        "unknown" => Verdict::Unknown { kind: text("error"), detail: text("detail") },
        "skipped" => Verdict::Skipped { reason: text("reason") },
        _ => return None,
    };
    Some(Outcome {
        site: text("site"),
        url: text("url"),
        tags: item["tags"].as_array().map(|t| t.iter().filter_map(|x| x.as_str().map(str::to_string)).collect())?,
        rank: item["rank"].as_u64().unwrap_or(u64::MAX),
        http_status: item["http_status"].as_u64().and_then(|s| u16::try_from(s).ok()),
        verdict,
        millis: item["ms"].as_u64().and_then(|m| u32::try_from(m).ok()).unwrap_or(0),
        cut: item["cut"].as_bool().unwrap_or(false),
    })
}

/// The outcome did not come in time: not known yet, worth finishing in the background.
fn unfinished(outcome: &Outcome) -> bool {
    matches!(&outcome.verdict, Verdict::Unknown { kind, .. } if kind == "Timeout")
}

fn read_map(path: &Path) -> Map<String, Value> {
    match fs::read_to_string(path).ok().and_then(|t| serde_json::from_str::<Value>(&t).ok()) {
        Some(Value::Object(map)) => map,
        _ => Map::new(),
    }
}

fn write_atomic(path: &Path, value: &Value) {
    if let Some(dir) = path.parent() {
        let _ = fs::create_dir_all(dir);
    }
    let fresh = path.with_extension(format!("{}.new", std::process::id()));
    if fs::write(&fresh, value.to_string()).is_ok() && fs::rename(&fresh, path).is_err() {
        let _ = fs::remove_file(&fresh);
    }
}

/// Kept answers for `name` that are still fresh, by site.
fn kept(dir: &Path, name: &str, now: f64) -> HashMap<String, Outcome> {
    let file = read_map(&cache_file(dir, name));
    if file.get("username").and_then(Value::as_str) != Some(name) {
        return HashMap::new();
    }
    let sites = file.get("sites").and_then(Value::as_object).cloned().unwrap_or_default();
    sites
        .into_iter()
        .filter_map(|(site, item)| {
            let age = now - item["at"].as_f64()?;
            let keep = if item["verdict"] == "unknown" { KEEP_UNKNOWN_S } else { KEEP_SETTLED_S };
            ((0.0..keep).contains(&age)).then_some(())?;
            Some((site, outcome_from(&item)?))
        })
        .collect()
}

/// Add `outcomes` to the kept answers for `name`, dropping the stale ones.
fn keep(dir: &Path, name: &str, outcomes: &[Outcome], now: f64) {
    let path = cache_file(dir, name);
    let mut file = read_map(&path);
    if file.get("username").and_then(Value::as_str) != Some(name) {
        file = Map::new();
    }
    let mut sites = file.get("sites").and_then(Value::as_object).cloned().unwrap_or_default();
    sites.retain(|_, item| item["at"].as_f64().is_some_and(|at| now - at < KEEP_SETTLED_S));
    for outcome in outcomes {
        sites.insert(outcome.site.clone(), kept_json(outcome, now));
    }
    write_atomic(&path, &json!({"username": name, "at": now, "sites": sites}));
}

/// Check `chosen` all at once until `deadline`. A check still running then comes back as not reached.
fn check_all(client: Client, chosen: Vec<Site>, name: &str, deadline: Instant, workers: usize) -> Vec<Outcome> {
    let total = chosen.len();
    let chosen = Arc::new(chosen);
    let client = Arc::new(client);
    let name: Arc<str> = Arc::from(name);
    let next = Arc::new(AtomicUsize::new(0));
    let (sender, answers) = mpsc::channel::<(usize, Outcome)>();
    let mut started = 0;
    for _ in 0..workers.min(total) {
        let (chosen, client, name, next, sender) =
            (Arc::clone(&chosen), Arc::clone(&client), Arc::clone(&name), Arc::clone(&next), sender.clone());
        let work = move || {
            loop {
                let index = next.fetch_add(1, Ordering::Relaxed);
                let Some(site) = chosen.get(index) else { break };
                let outcome = if Instant::now() >= deadline {
                    check::not_reached(site, &name)
                } else {
                    check::check(client.as_ref(), site, &name)
                };
                if sender.send((index, outcome)).is_err() {
                    break;
                }
            }
        };
        if std::thread::Builder::new().stack_size(CHECK_STACK).spawn(work).is_err() {
            break;
        }
        started += 1;
    }
    drop(sender);
    let mut outcomes: Vec<Option<Outcome>> = vec![None; total];
    if started == 0 {
        for (index, site) in chosen.iter().enumerate() {
            outcomes[index] = Some(check::check(client.as_ref(), site, &name));
        }
    }
    let mut received = 0;
    while received < total && started > 0 {
        let left = (deadline + GRACE).saturating_duration_since(Instant::now());
        match answers.recv_timeout(left) {
            Ok((index, outcome)) => {
                outcomes[index] = Some(outcome);
                received += 1;
            }
            // Out of time, or every worker is gone: what is missing was not reached.
            Err(_) => break,
        }
    }
    outcomes
        .into_iter()
        .zip(chosen.iter())
        .map(|(outcome, site)| outcome.unwrap_or_else(|| check::not_reached(site, &name)))
        .collect()
}

/// The sites a background run for `name` is checking now (none when it finished or died long ago).
fn resting(dir: &Path, name: &str) -> std::collections::HashSet<String> {
    let path = rest_file(dir, name);
    let alive = fs::metadata(&path)
        .ok()
        .and_then(|m| m.modified().ok())
        .and_then(|at| at.elapsed().ok())
        .is_some_and(|age| age < REST_BUDGET * 2);
    let file = read_map(&path);
    if !alive || file.get("username").and_then(Value::as_str) != Some(name) {
        return Default::default();
    }
    file["sites"]
        .as_array()
        .map(|s| s.iter().filter_map(|x| x.as_str().map(str::to_string)).collect())
        .unwrap_or_default()
}

/// Hand the sites the answer could not wait for to a background run, once per username at a time.
fn start_rest(dir: &Path, name: &str, sites: &[String], now: f64) -> bool {
    let path = rest_file(dir, name);
    if !resting(dir, name).is_empty() {
        return false;
    }
    write_atomic(&path, &json!({"username": name, "sites": sites, "at": now}));
    let Ok(exe) = std::env::current_exe() else { return false };
    let mut command = std::process::Command::new(exe);
    command
        .args(["username-rest", "--data-dir"])
        .arg(dir)
        .args(["--", name])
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
        let _ = fs::remove_file(&path);
    }
    started
}

/// What a search needs besides the username.
pub struct Ask<'a> {
    pub top: usize,
    pub tags: &'a [String],
    pub budget: Duration,
    pub public_dns: bool,
    /// List the sites where the name is free too (for measuring).
    pub every: bool,
    pub workers: usize,
}

/// One username across the top sites, within `ask.budget` of the start.
pub fn username(ctx: &Context, name: &str, ask: &Ask) -> Result<Value, String> {
    let name = crate::checked_text(name, "username", 100)?;
    let deadline = ctx.deadline(ask.budget);
    let (all, commit, source) = update::database(ctx.data_dir.as_deref(), &ctx.db);
    if all.is_empty() {
        sites::load(&ctx.db)?;
        return Err(format!("database situs kosong: {}", ctx.db.display()));
    }
    let chosen = sites::ranked(&all, ask.top, ask.tags);
    if chosen.is_empty() {
        return Err(format!("tidak ada situs dengan tag {}", ask.tags.join(", ")));
    }
    let loaded_ms = ctx.started.elapsed().as_millis();
    let dir = ctx.data_dir.as_deref();
    let mut from_cache = dir.map(|dir| kept(dir, &name, ctx.now)).unwrap_or_default();
    // Sites a background run is still checking are not asked twice: they are reported as waiting.
    let busy = dir.map(|dir| resting(dir, &name)).unwrap_or_default();
    let (cached, unasked): (Vec<Site>, Vec<Site>) =
        chosen.into_iter().partition(|site| from_cache.contains_key(&site.name));
    let (still, live): (Vec<Site>, Vec<Site>) = unasked.into_iter().partition(|site| busy.contains(&site.name));
    let hosts = check::hosts(&live, &name);
    let planned_ms = ctx.started.elapsed().as_millis();
    let fresh = if live.is_empty() {
        Vec::new()
    } else {
        check_all(Client::with_hosts(deadline, &hosts, ask.public_dns), live, &name, deadline, ask.workers)
    };
    let waiting: Vec<String> = fresh.iter().filter(|o| unfinished(o)).map(|o| o.site.clone()).collect();
    let mut rest_started = false;
    if let Some(dir) = dir {
        let settled: Vec<Outcome> = fresh.iter().filter(|o| !unfinished(o)).cloned().collect();
        if !settled.is_empty() {
            keep(dir, &name, &settled, ctx.now);
        }
        if !waiting.is_empty() {
            rest_started = start_rest(dir, &name, &waiting, ctx.now);
        }
    }
    let mut outcomes: Vec<Outcome> = cached.iter().filter_map(|site| from_cache.remove(&site.name)).collect();
    let cached_count = outcomes.len();
    outcomes.extend(fresh);
    outcomes.extend(still.iter().map(|site| {
        let mut outcome = check::not_reached(site, &name);
        outcome.verdict = Verdict::Unknown { kind: "Timeout".into(), detail: "masih dicek di latar".into() };
        outcome
    }));
    outcomes.sort_by(|a, b| a.rank.cmp(&b.rank).then_with(|| a.site.cmp(&b.site)));
    let pick = |want: fn(&Verdict) -> bool| -> Vec<Value> {
        outcomes.iter().filter(|o| want(&o.verdict)).map(outcome_json).collect()
    };
    let not_found = outcomes.iter().filter(|o| o.verdict == Verdict::Available).count();
    let mut report = json!({
        "username": name,
        "sites_checked": outcomes.len(),
        "found": pick(|v| matches!(v, Verdict::Claimed)),
        "not_found": not_found,
        "unknown": pick(|v| matches!(v, Verdict::Unknown { .. })),
        "skipped": pick(|v| matches!(v, Verdict::Skipped { .. })),
        "from_cache": cached_count,
        // Sites still being checked in the background; their answers come with the next ask.
        "pending": if dir.is_some() { waiting.len() + still.len() } else { 0 },
        "pending_started": rest_started,
        "seconds": (ctx.started.elapsed().as_secs_f64() * 10.0).round() / 10.0,
        "budget_ms": ask.budget.as_millis(),
        // Milliseconds from the start: database read and ranked, requests planned, answer ready.
        "timeline_ms": {"loaded": loaded_ms, "planned": planned_ms, "answered": ctx.started.elapsed().as_millis()},
        "database_sites": all.len(),
        "database": {"commit": commit, "source": source},
        "tags": ask.tags,
    });
    if ask.every {
        report["available"] = json!(pick(|v| *v == Verdict::Available));
    }
    Ok(report)
}

/// `username-rest`: the background half of a search, for the sites its answer could not wait for.
pub fn rest(ctx: &Context, name: &str, workers: usize) -> Result<Value, String> {
    let dir = ctx.need_data_dir()?;
    let path = rest_file(dir, name);
    let asked = read_map(&path);
    let result = (|| {
        if asked.get("username").and_then(Value::as_str) != Some(name) {
            return Err("tidak ada sisa pencarian untuk username ini".to_string());
        }
        let wanted: Vec<&str> =
            asked["sites"].as_array().map(|s| s.iter().filter_map(Value::as_str).collect()).unwrap_or_default();
        let (all, _, _) = update::database(Some(dir), &ctx.db);
        let chosen: Vec<Site> = all.into_iter().filter(|site| wanted.contains(&site.name.as_str())).collect();
        let deadline = Instant::now() + REST_BUDGET;
        let client = Client::with_hosts(deadline, &check::hosts(&chosen, name), true);
        let outcomes = check_all(client, chosen, name, deadline, workers);
        keep(dir, name, &outcomes, crate::now());
        Ok(json!({"username": name, "checked": outcomes.len(),
                  "settled": outcomes.iter().filter(|o| !unfinished(o)).count()}))
    })();
    let _ = fs::remove_file(&path);
    result
}

#[cfg(test)]
mod tests {
    use super::*;

    fn outcome(site: &str, verdict: Verdict) -> Outcome {
        Outcome {
            site: site.into(),
            url: format!("https://{site}.example/budi"),
            tags: vec!["id".into()],
            rank: 7,
            http_status: Some(200),
            verdict,
            millis: 120,
            cut: true,
        }
    }

    #[test]
    fn kept_answers_come_back_the_same_and_go_stale() {
        let dir = std::env::temp_dir().join(format!("osint-search-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        let blocked = Verdict::Unknown { kind: "Captcha".into(), detail: "captcha".into() };
        let skipped = Verdict::Skipped { reason: "format".into() };
        let all = [
            outcome("Satu", Verdict::Claimed),
            outcome("Dua", Verdict::Available),
            outcome("Tiga", blocked),
            outcome("Empat", skipped),
        ];
        keep(&dir, "budi", &all, 1000.0);
        let back = kept(&dir, "budi", 1100.0);
        assert_eq!(back.len(), 4);
        for item in &all {
            assert_eq!(back[&item.site], *item);
        }
        assert!(kept(&dir, "Budi", 1100.0).is_empty(), "another username, other answers");
        let later = kept(&dir, "budi", 1000.0 + KEEP_UNKNOWN_S + 1.0);
        assert!(!later.contains_key("Tiga") && later.contains_key("Satu"), "a block is kept shorter than a verdict");
        assert!(kept(&dir, "budi", 1000.0 + KEEP_SETTLED_S + 1.0).is_empty());
        keep(&dir, "budi", &[outcome("Lima", Verdict::Claimed)], 1000.0 + KEEP_SETTLED_S + 1.0);
        let renewed = kept(&dir, "budi", 1000.0 + KEEP_SETTLED_S + 2.0);
        assert_eq!(renewed.keys().collect::<Vec<_>>(), ["Lima"], "stale answers are dropped on the next write");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_timeout_is_unfinished_and_other_refusals_are_not() {
        assert!(unfinished(&outcome("a", Verdict::Unknown { kind: "Timeout".into(), detail: String::new() })));
        assert!(!unfinished(&outcome("a", Verdict::Unknown { kind: "Captcha".into(), detail: String::new() })));
        assert!(!unfinished(&outcome("a", Verdict::Available)));
    }
}
