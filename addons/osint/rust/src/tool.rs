//! What the harness sees: the two tools' answers, shaped for the model, the commands' lines for
//! `python main.py addon <command> osint`, and the scheduled tick. addon.json names each of them.

use crate::{BUDGET_MS, Context, MAX_TOP, Options};
use serde_json::{Map, Value, json};
use std::collections::BTreeMap;
use std::time::Duration;

/// The most items of one kind the model sees; the counts are always complete.
const LIST_CAP: usize = 150;
const KIND_CAP: usize = 40;

fn failure(message: impl Into<String>) -> Value {
    json!({"ok": false, "error": message.into()})
}

/// A text argument as Python's `str(value or "")` gives it.
fn text(arguments: &Map<String, Value>, name: &str) -> String {
    match arguments.get(name) {
        None | Some(Value::Null) => String::new(),
        Some(Value::String(s)) => s.clone(),
        Some(Value::Bool(b)) => if *b { "True" } else { "" }.to_string(),
        Some(other) => other.to_string(),
    }
}

/// A whole-number argument, as Python's `int(value)` reads it, held to `low..=high`.
fn whole(arguments: &Map<String, Value>, name: &str, default: i64, low: i64, high: i64) -> Result<i64, String> {
    let value = match arguments.get(name) {
        None | Some(Value::Null) => default,
        Some(Value::Number(n)) => match (n.as_i64(), n.as_f64()) {
            (Some(i), _) => i,
            (None, Some(f)) if f.is_finite() => f.trunc().clamp(i64::MIN as f64, i64::MAX as f64) as i64,
            _ => return Err(format!("{name} harus angka bulat")),
        },
        Some(Value::Bool(b)) => i64::from(*b),
        Some(Value::String(s)) => {
            s.trim().parse::<i64>().map_err(|_| format!("{name} harus angka bulat, bukan '{s}'"))?
        }
        Some(_) => return Err(format!("{name} harus angka bulat")),
    };
    Ok(value.clamp(low, high))
}

/// `username_search`: found accounts, how many were missing, and what could not be checked, by why.
pub fn username_search(arguments: &Map<String, Value>, ctx: &Context) -> Value {
    let name = text(arguments, "username").trim().trim_start_matches('@').to_string();
    let top = match whole(arguments, "top", 500, 1, MAX_TOP as i64) {
        Ok(top) => top as usize,
        Err(message) => return failure(message),
    };
    let tags = crate::tags_of(&text(arguments, "tags"));
    let ask = crate::search::Ask {
        top,
        tags: &tags,
        budget: Duration::from_millis(BUDGET_MS),
        public_dns: true,
        every: false,
        workers: crate::workers(),
    };
    let report = match crate::search::username(ctx, &name, &ask) {
        Ok(report) => report,
        Err(message) => return failure(message),
    };
    let list = |key: &str| report[key].as_array().cloned().unwrap_or_default();
    let found: Vec<Value> =
        list("found").iter().take(LIST_CAP).map(|f| json!({"site": f["site"], "url": f["url"]})).collect();
    let unknown = list("unknown");
    let mut by_kind: BTreeMap<String, Vec<Value>> = BTreeMap::new();
    for item in &unknown {
        let kind = item["error"].as_str().unwrap_or("").to_string();
        let sites = by_kind.entry(kind).or_default();
        if sites.len() < KIND_CAP {
            sites.push(item["site"].clone());
        }
    }
    let mut answer = json!({
        "ok": true,
        "username": report["username"],
        "sites_checked": report["sites_checked"],
        "found_count": list("found").len(),
        "found": found,
        "not_found_count": report["not_found"],
        "could_not_check": by_kind,
        "could_not_check_count": unknown.len(),
        "skipped_count": list("skipped").len(),
        "seconds": report["seconds"],
        "database": report["database"],
        "note": "Situs di could_not_check menolak, tidak menjawab, atau belum selesai dalam batas 2 detik; \
                 akunnya belum tentu tidak ada.",
    });
    let pending = report["pending"].as_u64().unwrap_or(0);
    if pending > 0 {
        answer["pending_count"] = json!(pending);
        answer["pending_note"] = json!(format!(
            "{pending} situs (di could_not_check sebagai Timeout) masih dicek di latar. Panggil username_search \
             lagi dengan username yang sama sekitar 20 detik lagi: jawaban yang sudah ada keluar seketika, \
             ditambah hasil situs tadi."
        ));
    }
    if report["from_cache"].as_u64().unwrap_or(0) > 0 {
        answer["from_cache_count"] = report["from_cache"].clone();
    }
    answer
}

/// `darkweb_search`: .onion sites from Ahmia's index.
pub fn darkweb_search(arguments: &Map<String, Value>, ctx: &Context) -> Value {
    let limit = match whole(arguments, "limit", 20, 1, 100) {
        Ok(limit) => limit as usize,
        Err(message) => return failure(message),
    };
    let query = text(arguments, "query");
    let report =
        match crate::darkweb_report(ctx, &query, limit, crate::ahmia::DEFAULT_BASE, Duration::from_millis(BUDGET_MS)) {
            Ok(report) => report,
            Err(message) => return failure(message),
        };
    if report.get("pending").is_some() {
        return json!({
            "ok": true,
            "query": report["query"],
            "pending": true,
            "total": 0,
            "results": [],
            "note": "Ahmia belum menjawab dalam 2 detik untuk kata kunci ini; pencarian diteruskan di latar. \
                     Panggil darkweb_search lagi dengan kata kunci yang sama sebentar lagi (10 sampai 30 detik).",
        });
    }
    let mut answer = json!({
        "ok": true,
        "query": report["query"],
        "total": report["total"],
        "results": report["results"],
        "note": "Alamat .onion hanya bisa dibuka lewat Tor Browser (https://www.torproject.org).",
    });
    if let Some(at) = report.get("cached_at") {
        answer["cached_at"] = at.clone();
    }
    if report["withheld"] == true {
        answer["note"] = json!(
            "Ahmia tidak menampilkan hasil untuk kata kunci ini: filternya menahan kata kunci yang terkait \
             konten terlarang dan menampilkan halaman bantuan. Coba kata kunci lain yang lebih spesifik."
        );
    }
    answer
}

pub fn call(name: &str, arguments: &Map<String, Value>, ctx: &Context) -> Value {
    match name {
        "username_search" => username_search(arguments, ctx),
        "darkweb_search" => darkweb_search(arguments, ctx),
        _ => failure(format!("tool osint tidak dikenal: {name}")),
    }
}

/// Days since 1970-01-01 to (year, month, day), proleptic Gregorian (Hinnant's `civil_from_days`).
fn civil(days: i64) -> (i64, i64, i64) {
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z.rem_euclid(146_097);
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = doy - (153 * mp + 2) / 5 + 1;
    let month = if mp < 10 { mp + 3 } else { mp - 9 };
    (yoe + era * 400 + i64::from(month <= 2), month, day)
}

/// `time.strftime("%Y-%m-%d %H:%M", time.localtime(at))`, with the local offset the harness passed.
fn when(at: &Value, utc_offset: i64) -> String {
    let Some(at) = at.as_f64().filter(|a| a.is_finite()) else { return "-".into() };
    let local = at.floor() as i64 + utc_offset;
    let (year, month, day) = civil(local.div_euclid(86_400));
    let minute = local.rem_euclid(86_400) / 60;
    format!("{year:04}-{month:02}-{day:02} {:02}:{:02}", minute / 60, minute % 60)
}

/// Python's `str(value)` for what a state file holds.
fn shown(value: &Value) -> String {
    match value {
        Value::Null => "None".into(),
        Value::String(s) => s.clone(),
        other => other.to_string(),
    }
}

fn short(value: &Value) -> String {
    match value {
        Value::Null => String::new(),
        other => shown(other).chars().take(12).collect(),
    }
}

fn change_line(change: &Value) -> String {
    let count = |key: &str| change.get(key).map_or_else(|| "0".into(), shown);
    format!(
        "{} -> {}: {} situs, +{} -{} ~{}",
        short(change.get("from").unwrap_or(&Value::Null)),
        short(change.get("to").unwrap_or(&Value::Null)),
        shown(change.get("sites").unwrap_or(&Value::Null)),
        count("added_count"),
        count("removed_count"),
        count("changed_count"),
    )
}

/// What an update or approval did, in the user's words.
pub fn result_lines(answer: &Value) -> Vec<String> {
    let action = answer["action"].as_str().unwrap_or("");
    let change = &answer["change"];
    match action {
        "updated" | "approved" => vec![format!("database situs diperbarui: {}", change_line(change))],
        "pending" => {
            let what = if change.is_object() { change_line(change) } else { short(&answer["pending"]) };
            vec![
                format!("update menunggu persetujuan: {what}"),
                "setujui dengan: python main.py addon approve osint".into(),
            ]
        }
        other => {
            let label = match other {
                "current" => "sudah terbaru",
                "not_due" => "belum waktunya dicek",
                "off" => "update otomatis dimatikan",
                "busy" => "update lain sedang berjalan",
                "nothing" => "tidak ada update yang menunggu",
                unknown => unknown,
            };
            vec![format!("{label} (commit {})", short(&answer["commit"]))]
        }
    }
}

fn history_lines(state: &Value, utc_offset: i64) -> Vec<String> {
    let mut lines = vec![format!(
        "dipakai: commit {} ({}), {} situs, dicek {}",
        short(&state["commit"]),
        shown(&state["source"]),
        shown(&state["sites"]),
        when(&state["checked_at"], utc_offset)
    )];
    if let Some(error) = state.get("last_error").filter(|e| e.is_object()) {
        lines.push(format!("gagal terakhir: {} {}", when(&error["at"], utc_offset), shown(&error["reason"])));
    }
    if let Some(pending) = state.get("pending").filter(|p| p.is_object()) {
        lines.push(format!("menunggu persetujuan: {}", change_line(pending)));
    }
    let history = state["history"].as_array().cloned().unwrap_or_default();
    let start = history.len().saturating_sub(20);
    lines.extend(history[start..].iter().map(|m| format!("{}  {}", when(&m["at"], utc_offset), change_line(m))));
    lines
}

/// `python main.py addon <command> osint`: `{"ok", "lines"}`.
pub fn command(name: &str, options: &Options, ctx: &Context) -> Value {
    let answer = match name {
        "update" => crate::refresh(options, ctx, true).map(|a| result_lines(&a)),
        "approve" => ctx.need_data_dir().and_then(|dir| crate::update::approve(dir, ctx.now)).map(|a| result_lines(&a)),
        "history" => ctx.need_data_dir().map(|dir| history_lines(&crate::update::status(dir, &ctx.db), ctx.utc_offset)),
        _ => Err(format!("perintah osint tidak dikenal: {name}")),
    };
    match answer {
        Ok(lines) => json!({"ok": true, "lines": lines}),
        Err(message) => json!({"ok": false, "lines": [message]}),
    }
}

/// The scheduled check (addon.json "background"): due or not is the engine's call. Lines only when
/// something moved, for the app's log.
pub fn tick(options: &Options, ctx: &Context) -> Value {
    match crate::refresh(options, ctx, false) {
        Ok(answer) => {
            let moved = matches!(answer["action"].as_str(), Some("updated" | "pending"));
            let lines = if moved { result_lines(&answer) } else { Vec::new() };
            json!({"ok": true, "action": answer["action"], "lines": lines})
        }
        Err(message) => json!({"ok": false, "lines": [format!("update database situs gagal: {message}")]}),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn arguments(value: Value) -> Map<String, Value> {
        match value {
            Value::Object(map) => map,
            _ => Map::new(),
        }
    }

    #[test]
    fn arguments_are_read_the_way_python_reads_them() {
        let given = arguments(json!({"top": "25", "n": 7.9, "flag": true, "bad": "abc", "list": [1], "name": 12}));
        assert_eq!(whole(&given, "top", 500, 1, 3000), Ok(25));
        assert_eq!(whole(&given, "n", 0, 1, 3000), Ok(7));
        assert_eq!(whole(&given, "flag", 0, 0, 3000), Ok(1));
        assert_eq!(whole(&given, "missing", 500, 1, 3000), Ok(500));
        assert_eq!(whole(&arguments(json!({"top": 99999})), "top", 500, 1, 3000), Ok(3000));
        assert!(whole(&given, "bad", 0, 0, 1).is_err());
        assert!(whole(&given, "list", 0, 0, 1).is_err());
        assert_eq!(text(&given, "name"), "12");
        assert_eq!(text(&given, "missing"), "");
    }

    #[test]
    fn times_are_local_minutes() {
        assert_eq!(when(&json!(0), 0), "1970-01-01 00:00");
        assert_eq!(when(&json!(1_796_420_000.9), 8 * 3600), "2026-12-05 05:33");
        assert_eq!(when(&json!(951_825_599), 0), "2000-02-29 11:59");
        assert_eq!(when(&json!(-1), 0), "1969-12-31 23:59");
        assert_eq!(when(&Value::Null, 0), "-");
    }

    #[test]
    fn update_answers_read_as_plain_lines() {
        let change = json!({"from": "8bc467279abd8af25a4a74e51f803609fa9ba1d8", "to": "2".repeat(40), "sites": 1106,
                            "added_count": 1100, "removed_count": 0, "changed_count": 3});
        assert_eq!(
            result_lines(&json!({"action": "approved", "change": change})),
            ["database situs diperbarui: 8bc467279abd -> 222222222222: 1106 situs, +1100 -0 ~3"]
        );
        assert_eq!(
            result_lines(&json!({"action": "pending", "pending": "3".repeat(40)}))[0],
            "update menunggu persetujuan: 333333333333"
        );
        assert_eq!(result_lines(&json!({"action": "not_due", "commit": "abc"})), ["belum waktunya dicek (commit abc)"]);
        let state = json!({"commit": "1".repeat(40), "source": "update", "sites": 5, "checked_at": 0,
                           "last_error": {"at": 60, "reason": "bukan JSON"}, "history": [change]});
        let lines = history_lines(&state, 0);
        assert_eq!(lines[0], "dipakai: commit 111111111111 (update), 5 situs, dicek 1970-01-01 00:00");
        assert_eq!(lines[1], "gagal terakhir: 1970-01-01 00:01 bukan JSON");
        assert_eq!(lines[2], "-  8bc467279abd -> 222222222222: 1106 situs, +1100 -0 ~3");
    }
}
