//! Maigret's site database follows upstream like the GitHub skills do (skills/sources.py): the newest commit
//! of soxoj/maigret is checked on a schedule, its `data.json` is checked and stored in the add-on's data
//! folder, the pin moves, and every move is kept in a history for audit. On hold
//! (`SKILL_SOURCES_AUTO_APPROVE=0`) a new commit waits for `addon approve osint`. The copy in the repository
//! (addons/osint/data) stays as the fallback.
//!
//! The data folder holds `maigret_sites.json.gz` (the database in use), `maigret_sites.pending.json.gz`
//! (one waiting for approval) and `state.json`.

use crate::http::{Fetch, Request};
use crate::sites;
use serde_json::{Map, Value, json};
use std::collections::BTreeSet;
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};

/// The upstream commit of addons/osint/data/maigret_sites.json.gz.
pub const BUNDLED_COMMIT: &str = "8bc467279abd8af25a4a74e51f803609fa9ba1d8";
pub const DB_FILE: &str = "maigret_sites.json.gz";
const PENDING_FILE: &str = "maigret_sites.pending.json.gz";
const STATE_FILE: &str = "state.json";
const LOCK_FILE: &str = "update.lock";
const HISTORY_MAX: usize = 200;
/// Names of added or removed sites kept per move; the counts are always whole.
const NAMES_KEPT: usize = 50;
/// The upstream file is about 6 MB; far more is not a site list.
const MAX_DATABASE_BYTES: u64 = 64 * 1024 * 1024;
/// A lock older than this was left by a run that died.
const STALE_LOCK_S: u64 = 600;

pub struct Upstream {
    pub git: String,
    pub raw: String,
    pub repo: String,
    pub git_ref: String,
    pub path: String,
}

impl Default for Upstream {
    fn default() -> Upstream {
        Upstream {
            git: "https://github.com".into(),
            raw: "https://raw.githubusercontent.com".into(),
            repo: "soxoj/maigret".into(),
            git_ref: "main".into(),
            path: "maigret/resources/data.json".into(),
        }
    }
}

pub struct Rules {
    /// Hours between checks; 0 or less turns the schedule off (a forced run still checks).
    pub every_hours: f64,
    /// Hold a new commit for approval instead of using it.
    pub hold: bool,
    /// Check now, whatever the schedule says.
    pub force: bool,
    /// Fewer sites than this is a broken upload, not a database.
    pub min_sites: usize,
}

fn read_state(dir: &Path) -> Map<String, Value> {
    fs::read_to_string(dir.join(STATE_FILE))
        .ok()
        .and_then(|text| serde_json::from_str::<Value>(&text).ok())
        .and_then(|value| value.as_object().cloned())
        .unwrap_or_default()
}

/// Write next to the target, then rename: a reader never sees half a file.
fn write_atomic(path: &Path, bytes: &[u8]) -> Result<(), String> {
    let fresh = path.with_extension("new");
    let result = fs::File::create(&fresh)
        .and_then(|mut file| file.write_all(bytes).and_then(|()| file.sync_all()))
        .and_then(|()| fs::rename(&fresh, path));
    result.map_err(|err| {
        let _ = fs::remove_file(&fresh);
        format!("tidak bisa menulis {}: {err}", path.display())
    })
}

fn write_state(dir: &Path, state: &Map<String, Value>) -> Result<(), String> {
    let text = serde_json::to_string_pretty(state).map_err(|err| err.to_string())?;
    write_atomic(&dir.join(STATE_FILE), text.as_bytes())
}

/// One update at a time across processes (the web server and a terminal chat both schedule one).
struct Lock(PathBuf);

impl Lock {
    fn take(dir: &Path, now: f64) -> Option<Lock> {
        let path = dir.join(LOCK_FILE);
        for _ in 0..2 {
            match fs::OpenOptions::new().write(true).create_new(true).open(&path) {
                Ok(_) => return Some(Lock(path)),
                Err(_) => {
                    let age = fs::metadata(&path)
                        .and_then(|m| m.modified())
                        .ok()
                        .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
                        .map_or(f64::MAX, |t| now - t.as_secs_f64());
                    if age < STALE_LOCK_S as f64 {
                        return None;
                    }
                    let _ = fs::remove_file(&path);
                }
            }
        }
        None
    }
}

impl Drop for Lock {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.0);
    }
}

fn gzip(text: &str) -> Result<Vec<u8>, String> {
    let mut encoder = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::best());
    encoder.write_all(text.as_bytes()).map_err(|err| err.to_string())?;
    encoder.finish().map_err(|err| err.to_string())
}

fn names(list: &[sites::Site]) -> BTreeSet<String> {
    list.iter().map(|s| s.name.clone()).collect()
}

/// The database in use: the updated copy when it loads, else the one in the repository.
pub fn database(dir: Option<&Path>, bundled: &Path) -> (Vec<sites::Site>, String, &'static str) {
    if let Some(dir) = dir
        && let Ok(list) = sites::load(&dir.join(DB_FILE))
        && !list.is_empty()
    {
        let commit = read_state(dir).get("commit").and_then(Value::as_str).unwrap_or("").to_string();
        return (list, commit, "update");
    }
    (sites::load(bundled).unwrap_or_default(), BUNDLED_COMMIT.into(), "bundled")
}

/// The commit `ref` names in a git smart-HTTP ref advertisement, the answer `git ls-remote` reads: a branch,
/// else a tag (its peeled commit first). Lines are pkt-lines: four hex digits of length, then the line.
fn advertised(body: &str, git_ref: &str) -> Option<String> {
    let mut refs: Vec<(&str, &str)> = Vec::new();
    let mut rest = body;
    while rest.len() >= 4 {
        let len = usize::from_str_radix(rest.get(..4)?, 16).ok()?;
        if len == 0 {
            rest = &rest[4..];
            continue;
        }
        let line = rest.get(4..len)?;
        rest = &rest[len..];
        // The first ref carries the server's capabilities after a NUL.
        let line = line.split('\0').next().unwrap_or("").trim_end_matches('\n');
        if let Some((sha, name)) = line.split_once(' ') {
            refs.push((sha, name));
        }
    }
    [format!("refs/heads/{git_ref}"), format!("refs/tags/{git_ref}^{{}}"), format!("refs/tags/{git_ref}")]
        .iter()
        .find_map(|wanted| refs.iter().find(|(_, name)| name == wanted))
        .map(|(sha, _)| sha.to_string())
}

/// The newest commit of the branch, from git's own endpoint: the REST API allows an address 60 calls an
/// hour, and a shared connection runs out of them.
fn latest_commit(fetch: &dyn Fetch, upstream: &Upstream) -> Result<String, String> {
    let url = format!("{}/{}.git/info/refs?service=git-upload-pack", upstream.git, upstream.repo);
    let answer = fetch
        .fetch(&Request::get(url, 16 * 1024 * 1024))
        .map_err(|f| format!("GitHub tidak terjangkau ({}: {})", f.kind, f.detail))?;
    if answer.status != 200 || answer.truncated {
        return Err(format!("GitHub menjawab kode {} untuk {}", answer.status, upstream.repo));
    }
    let sha = advertised(&answer.body, &upstream.git_ref)
        .ok_or_else(|| format!("{} tidak punya cabang atau tag {}", upstream.repo, upstream.git_ref))?;
    if sha.len() != 40 || !sha.chars().all(|c| c.is_ascii_hexdigit()) {
        return Err("jawaban GitHub tanpa commit yang sah".into());
    }
    Ok(sha.to_ascii_lowercase())
}

/// Download and check the database at `commit`: the minified JSON and its sites.
fn download(
    fetch: &dyn Fetch,
    upstream: &Upstream,
    commit: &str,
    min_sites: usize,
) -> Result<(String, Vec<sites::Site>), String> {
    let url = format!("{}/{}/{}/{}", upstream.raw, upstream.repo, commit, upstream.path);
    let answer = fetch
        .fetch(&Request::get(url, MAX_DATABASE_BYTES))
        .map_err(|f| format!("unduhan gagal ({}: {})", f.kind, f.detail))?;
    if answer.status != 200 {
        return Err(format!("unduhan database menjawab kode {}", answer.status));
    }
    if answer.truncated {
        return Err(format!("database lebih dari {} MB, ditolak", MAX_DATABASE_BYTES / 1024 / 1024));
    }
    let value: Value = serde_json::from_str(&answer.body).map_err(|err| format!("database baru bukan JSON: {err}"))?;
    let minified = value.to_string();
    let list = sites::parse(&minified)?;
    if list.len() < min_sites {
        return Err(format!("database baru hanya berisi {} situs (minimal {min_sites}), ditolak", list.len()));
    }
    Ok((minified, list))
}

fn move_entry(from: &str, to: &str, now: f64, old: &[sites::Site], new: &[sites::Site]) -> Value {
    let (before, after) = (names(old), names(new));
    let added: Vec<&String> = after.difference(&before).collect();
    let removed: Vec<&String> = before.difference(&after).collect();
    let was: std::collections::HashMap<&str, &sites::Site> = old.iter().map(|s| (s.name.as_str(), s)).collect();
    let changed: Vec<&str> = new
        .iter()
        .filter(|s| was.get(s.name.as_str()).is_some_and(|before| *before != *s))
        .map(|s| s.name.as_str())
        .collect();
    json!({
        "from": from, "to": to, "at": now, "sites": new.len(),
        "added_count": added.len(), "removed_count": removed.len(), "changed_count": changed.len(),
        "added": added.iter().take(NAMES_KEPT).collect::<Vec<_>>(),
        "removed": removed.iter().take(NAMES_KEPT).collect::<Vec<_>>(),
        "changed": changed.iter().take(NAMES_KEPT).collect::<Vec<_>>(),
    })
}

fn remember(state: &mut Map<String, Value>, entry: Value) {
    let history = state.entry("history").or_insert_with(|| json!([]));
    if let Value::Array(items) = history {
        items.push(entry);
        let extra = items.len().saturating_sub(HISTORY_MAX);
        items.drain(..extra);
    }
}

/// Check upstream and move to its newest commit (or hold it). The answer says what happened.
pub fn update(
    fetch: &dyn Fetch,
    upstream: &Upstream,
    dir: &Path,
    bundled: &Path,
    now: f64,
    rules: &Rules,
) -> Result<Value, String> {
    fs::create_dir_all(dir).map_err(|err| format!("folder data {} tidak bisa dibuat: {err}", dir.display()))?;
    let Some(_lock) = Lock::take(dir, now) else {
        return Ok(json!({"action": "busy"}));
    };
    let mut state = read_state(dir);
    let (current_sites, current, _) = database(Some(dir), bundled);
    let current = if current.is_empty() { BUNDLED_COMMIT.to_string() } else { current };
    if !rules.force {
        if rules.every_hours <= 0.0 {
            return Ok(json!({"action": "off", "commit": current}));
        }
        // Never checked: due at once.
        if let Some(checked) = state.get("checked_at").and_then(Value::as_f64)
            && now - checked < rules.every_hours * 3600.0
        {
            return Ok(json!({"action": "not_due", "commit": current, "checked_at": checked}));
        }
    }
    let latest = latest_commit(fetch, upstream)?;
    // From here the check counts as done, even when the new data is refused: a broken upstream is tried
    // again on the next schedule, not every few minutes.
    state.insert("checked_at".into(), json!(now));
    state.remove("last_error");
    let pending_commit = state.get("pending").and_then(|p| p.get("to")).and_then(Value::as_str).map(str::to_string);
    let answer = if latest == current {
        json!({"action": "current", "commit": current})
    } else if rules.hold && pending_commit.as_deref() == Some(latest.as_str()) {
        json!({"action": "pending", "commit": current, "pending": latest})
    } else {
        match download(fetch, upstream, &latest, rules.min_sites) {
            Err(reason) => {
                state.insert("last_error".into(), json!({"at": now, "commit": latest, "reason": reason}));
                write_state(dir, &state)?;
                return Err(reason);
            }
            Ok((_, list)) if !current_sites.is_empty() && list.len() * 2 < current_sites.len() => {
                let reason = format!(
                    "database baru menyusut dari {} ke {} situs, ditolak; cek upstream lalu jalankan update lagi",
                    current_sites.len(),
                    list.len()
                );
                state.insert("last_error".into(), json!({"at": now, "commit": latest, "reason": reason}));
                write_state(dir, &state)?;
                return Err(reason);
            }
            Ok((minified, list)) => {
                let entry = move_entry(&current, &latest, now, &current_sites, &list);
                if rules.hold {
                    write_atomic(&dir.join(PENDING_FILE), &gzip(&minified)?)?;
                    state.insert("pending".into(), entry.clone());
                    json!({"action": "pending", "commit": current, "pending": latest, "change": entry})
                } else {
                    write_atomic(&dir.join(DB_FILE), &gzip(&minified)?)?;
                    let _ = fs::remove_file(dir.join(PENDING_FILE));
                    state.remove("pending");
                    state.insert("commit".into(), json!(latest));
                    state.insert("updated_at".into(), json!(now));
                    remember(&mut state, entry.clone());
                    json!({"action": "updated", "commit": latest, "change": entry})
                }
            }
        }
    };
    write_state(dir, &state)?;
    Ok(answer)
}

/// Use the commit held for approval.
pub fn approve(dir: &Path, now: f64) -> Result<Value, String> {
    let Some(_lock) = Lock::take(dir, now) else {
        return Err("update lain sedang berjalan; coba lagi sebentar lagi".into());
    };
    let mut state = read_state(dir);
    let Some(mut entry) = state.get("pending").cloned() else {
        return Ok(json!({"action": "nothing"}));
    };
    let commit = entry.get("to").and_then(Value::as_str).unwrap_or("").to_string();
    let waiting = dir.join(PENDING_FILE);
    if commit.is_empty() || sites::load(&waiting).map_or(true, |list| list.is_empty()) {
        state.remove("pending");
        write_state(dir, &state)?;
        return Err("file update yang menunggu hilang atau rusak; jalankan update lagi".into());
    }
    fs::rename(&waiting, dir.join(DB_FILE)).map_err(|err| format!("tidak bisa memasang update: {err}"))?;
    entry["at"] = json!(now);
    state.remove("pending");
    state.insert("commit".into(), json!(commit));
    state.insert("updated_at".into(), json!(now));
    remember(&mut state, entry.clone());
    write_state(dir, &state)?;
    Ok(json!({"action": "approved", "commit": commit, "change": entry}))
}

/// What is in use, what waits, and the moves so far.
pub fn status(dir: &Path, bundled: &Path) -> Value {
    let state = read_state(dir);
    let (list, commit, source) = database(Some(dir), bundled);
    json!({
        "commit": commit, "source": source, "sites": list.len(),
        "checked_at": state.get("checked_at"), "updated_at": state.get("updated_at"),
        "pending": state.get("pending"), "last_error": state.get("last_error"),
        "history": state.get("history").cloned().unwrap_or_else(|| json!([])),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::http::{Failure, Response};
    use std::sync::Mutex;

    const OLD: &str = "1111111111111111111111111111111111111111";
    const NEW: &str = "2222222222222222222222222222222222222222";

    fn db(names: &[&str]) -> String {
        let sites: Map<String, Value> = names
            .iter()
            .map(|n| {
                (
                    (*n).to_string(),
                    json!({"url": format!("https://{n}.example/{{username}}"), "checkType": "status_code"}),
                )
            })
            .collect();
        json!({"engines": {}, "sites": sites}).to_string()
    }

    /// GitHub on a plate: the commit API and the raw file, with a count of what was asked.
    struct Hub {
        sha: Mutex<String>,
        data: Mutex<String>,
        asked: Mutex<Vec<String>>,
    }

    impl Hub {
        fn new(sha: &str, data: String) -> Hub {
            Hub { sha: Mutex::new(sha.into()), data: Mutex::new(data), asked: Mutex::new(Vec::new()) }
        }
    }

    impl Fetch for Hub {
        fn fetch(&self, request: &Request) -> Result<Response, Failure> {
            self.asked.lock().expect("lock").push(request.url.clone());
            let body = if request.url.ends_with("/info/refs?service=git-upload-pack") {
                let sha = self.sha.lock().expect("lock").clone();
                let head = format!("{sha} HEAD\0multi_ack symref=HEAD:refs/heads/main\n");
                let main = format!("{sha} refs/heads/main\n");
                format!(
                    "001e# service=git-upload-pack\n0000{:04x}{head}{:04x}{main}0000",
                    head.len() + 4,
                    main.len() + 4
                )
            } else {
                self.data.lock().expect("lock").clone()
            };
            let truncated = body.len() as u64 > request.max_bytes;
            Ok(Response { status: 200, body, truncated, cut: false })
        }
    }

    fn setup() -> (tempdir::Dir, PathBuf) {
        let dir = tempdir::Dir::new();
        let bundled = dir.0.join("bundled.json.gz");
        fs::write(&bundled, gzip(&db(&["A", "B", "C", "D"])).expect("gzip")).expect("bundled");
        (dir, bundled)
    }

    mod tempdir {
        pub struct Dir(pub std::path::PathBuf);
        impl Dir {
            pub fn new() -> Dir {
                use std::sync::atomic::{AtomicUsize, Ordering};
                static N: AtomicUsize = AtomicUsize::new(0);
                let path = std::env::temp_dir().join(format!(
                    "osint-update-{}-{}",
                    std::process::id(),
                    N.fetch_add(1, Ordering::Relaxed)
                ));
                let _ = std::fs::remove_dir_all(&path);
                std::fs::create_dir_all(&path).expect("temp dir");
                Dir(path)
            }
        }
        impl Drop for Dir {
            fn drop(&mut self) {
                let _ = std::fs::remove_dir_all(&self.0);
            }
        }
    }

    fn rules(hold: bool, force: bool) -> Rules {
        Rules { every_hours: 24.0, hold, force, min_sites: 2 }
    }

    #[test]
    fn a_new_commit_is_checked_stored_pinned_and_remembered() {
        let (tmp, bundled) = setup();
        let data = tmp.0.join("data");
        let hub = Hub::new(NEW, db(&["A", "B", "C", "E"]));
        let up = Upstream { git: "http://gh".into(), raw: "http://raw".into(), ..Upstream::default() };
        let answer = update(&hub, &up, &data, &bundled, 1000.0, &rules(false, false)).expect("update");
        assert_eq!(answer["action"], "updated");
        assert_eq!(answer["change"]["from"], BUNDLED_COMMIT);
        assert_eq!(answer["change"]["added"], json!(["E"]));
        assert_eq!(answer["change"]["removed"], json!(["D"]));
        assert_eq!(answer["change"]["changed_count"], 0);
        assert_eq!(
            *hub.asked.lock().expect("lock"),
            [
                "http://gh/soxoj/maigret.git/info/refs?service=git-upload-pack".to_string(),
                format!("http://raw/soxoj/maigret/{NEW}/maigret/resources/data.json")
            ]
        );
        let (list, commit, source) = database(Some(&data), &bundled);
        assert_eq!((list.len(), commit.as_str(), source), (4, NEW, "update"));
        assert_eq!(status(&data, &bundled)["history"].as_array().map(Vec::len), Some(1));

        // Within the day: nothing is asked. Forced, the same commit: nothing changes.
        hub.asked.lock().expect("lock").clear();
        assert_eq!(
            update(&hub, &up, &data, &bundled, 2000.0, &rules(false, false)).expect("not due")["action"],
            "not_due"
        );
        assert!(hub.asked.lock().expect("lock").is_empty());
        assert_eq!(
            update(&hub, &up, &data, &bundled, 2000.0, &rules(false, true)).expect("current")["action"],
            "current"
        );
        // A site whose definition moved is counted as changed.
        *hub.sha.lock().expect("lock") = OLD.into();
        *hub.data.lock().expect("lock") = db(&["A", "B", "C", "E"]).replace("https://A.example", "https://a2.example");
        let moved = update(&hub, &up, &data, &bundled, 3000.0, &rules(false, true)).expect("moved");
        assert_eq!((moved["change"]["changed_count"].as_u64(), &moved["change"]["changed"]), (Some(1), &json!(["A"])));
        assert_eq!(status(&data, &bundled)["history"].as_array().map(Vec::len), Some(2));
        assert!(!data.join(LOCK_FILE).exists());
    }

    #[test]
    fn on_hold_a_commit_waits_for_approval() {
        let (tmp, bundled) = setup();
        let data = tmp.0.join("data");
        let hub = Hub::new(NEW, db(&["A", "B", "C", "D", "E"]));
        let up = Upstream::default();
        let answer = update(&hub, &up, &data, &bundled, 1000.0, &rules(true, false)).expect("held");
        assert_eq!((answer["action"].as_str(), answer["pending"].as_str()), (Some("pending"), Some(NEW)));
        assert_eq!(database(Some(&data), &bundled).2, "bundled", "a held commit is not used");
        // Seen again while held: not downloaded again.
        hub.asked.lock().expect("lock").clear();
        assert_eq!(update(&hub, &up, &data, &bundled, 1000.0, &rules(true, true)).expect("held")["action"], "pending");
        assert_eq!(hub.asked.lock().expect("lock").len(), 1);
        let approved = approve(&data, 3000.0).expect("approved");
        assert_eq!(approved["action"], "approved");
        assert_eq!(database(Some(&data), &bundled).1, NEW);
        assert_eq!(approve(&data, 3000.0).expect("nothing")["action"], "nothing");
    }

    #[test]
    fn broken_or_shrunken_data_is_refused_and_the_old_database_stays() {
        let (tmp, bundled) = setup();
        let data = tmp.0.join("data");
        let up = Upstream::default();
        let broken = Hub::new(NEW, "<html>rate limited</html>".into());
        let err = update(&broken, &up, &data, &bundled, 1000.0, &rules(false, false)).expect_err("refused");
        assert!(err.contains("bukan JSON"), "{err}");
        assert_eq!(status(&data, &bundled)["last_error"]["commit"], NEW);
        assert_eq!(
            update(&broken, &up, &data, &bundled, 1001.0, &rules(false, false)).expect("waits")["action"],
            "not_due"
        );

        let shrunk = Hub::new(NEW, db(&["A"]));
        let err = update(&shrunk, &up, &data, &bundled, 1000.0, &rules(false, true)).expect_err("refused");
        assert!(err.contains("minimal 2"), "{err}");
        let mut loose = rules(false, true);
        loose.min_sites = 1;
        let tiny = Hub::new(OLD, db(&["A"]));
        let err = update(&tiny, &up, &data, &bundled, 1000.0, &loose).expect_err("refused");
        assert!(err.contains("menyusut dari 4 ke 1"), "{err}");
        assert_eq!(database(Some(&data), &bundled).2, "bundled");
        let half = Hub::new(NEW, db(&["A", "B"]));
        assert!(update(&half, &up, &data, &bundled, 1000.0, &loose).is_ok(), "half is still allowed");
        assert_eq!(database(Some(&data), &bundled).1, NEW);
    }

    #[test]
    fn the_ref_advertisement_names_the_branch_or_tag() {
        let line = |text: &str| format!("{:04x}{text}", text.len() + 4);
        let body = format!(
            "{}0000{}{}{}{}0000",
            line("# service=git-upload-pack\n"),
            line(&format!("{OLD} HEAD\0caps symref=HEAD:refs/heads/main\n")),
            line(&format!("{OLD} refs/heads/main\n")),
            line(&format!("{NEW} refs/tags/v1\n")),
            line(&format!("{} refs/tags/v1^{{}}\n", "3".repeat(40))),
        );
        assert_eq!(advertised(&body, "main").as_deref(), Some(OLD));
        assert_eq!(advertised(&body, "v1"), Some("3".repeat(40)), "the peeled commit of a tag");
        assert_eq!(advertised(&body, "dev"), None);
        assert_eq!(advertised("00zz", "main"), None);
        assert_eq!(advertised("0040short", "main"), None);
    }

    #[test]
    fn a_corrupt_update_falls_back_to_the_bundled_database_and_a_held_lock_waits() {
        let (tmp, bundled) = setup();
        let data = tmp.0.join("data");
        fs::create_dir_all(&data).expect("dir");
        fs::write(data.join(DB_FILE), b"not gzip").expect("write");
        let (list, commit, source) = database(Some(&data), &bundled);
        assert_eq!((list.len(), commit.as_str(), source), (4, BUNDLED_COMMIT, "bundled"));
        let lock = Lock::take(&data, 0.0).expect("lock");
        let hub = Hub::new(NEW, db(&["A", "B", "C"]));
        let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).expect("time").as_secs_f64();
        assert_eq!(
            update(&hub, &Upstream::default(), &data, &bundled, now, &rules(false, true)).expect("busy")["action"],
            "busy"
        );
        drop(lock);
        assert!(Lock::take(&data, now).is_some());
    }
}
