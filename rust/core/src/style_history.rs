//! brain/utils/style_history.py: which looks were used lately, across every chat, so a new chat does not get
//! the same design again.
//!
//! Unlike most state (per-session isolation), this is shared on purpose: two chats asking for "a landing page"
//! come out different. Only names are kept, per medium (web, slides, think-lens-design, genome-font, ...), the
//! last `KEEP` of each, in one JSON file written the way `json.dumps(data, indent=1)` writes it.

use serde_json::Value;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

pub const KEEP: usize = 10;
static LOCK: Mutex<()> = Mutex::new(());

/// Medium -> names, in file order. Names are text, except what `think wider` notes from an odd catalog.
type History = Vec<(String, Vec<Value>)>;

/// The file as `_load` reads it: every list kept with its text items, in file order; anything unreadable
/// is an empty history.
fn load(path: &Path) -> History {
    let Ok(bytes) = std::fs::read(path) else { return Vec::new() };
    let Ok(text) = String::from_utf8(bytes) else { return Vec::new() };
    let text = if text.contains('\r') { text.replace("\r\n", "\n").replace('\r', "\n") } else { text };
    let Ok(Value::Object(map)) = serde_json::from_str::<Value>(&text) else { return Vec::new() };
    map.into_iter()
        .filter_map(|(k, v)| match v {
            Value::Array(items) => Some((k, items.into_iter().filter(Value::is_string).collect())),
            _ => None,
        })
        .collect()
}

/// The names used lately for `medium`, oldest first.
pub fn recent(path: &Path, medium: &str) -> Vec<String> {
    let _guard = LOCK.lock().unwrap_or_else(|e| e.into_inner());
    load(path)
        .into_iter()
        .find(|(k, _)| k == medium)
        .map(|(_, v)| v.into_iter().filter_map(|n| n.as_str().map(str::to_string)).collect())
        .unwrap_or_default()
}

/// `json.dumps(text)` with `ensure_ascii`: quotes, backslashes and control characters escaped, everything
/// past ASCII as `\uXXXX` (two of them past the BMP).
pub fn json_string(text: &str) -> String {
    let mut out = String::with_capacity(text.len() + 2);
    out.push('"');
    for c in text.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{8}' => out.push_str("\\b"),
            '\u{c}' => out.push_str("\\f"),
            c if (c as u32) < 0x20 || (c as u32) > 0x7e => {
                let mut units = [0u16; 2];
                for unit in c.encode_utf16(&mut units) {
                    out.push_str(&format!("\\u{unit:04x}"));
                }
            }
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

/// `json.dumps(value, indent=1)` from `level` (nested lists and objects one more space in).
pub fn dumps(value: &Value, level: usize) -> String {
    let pad = |n: usize| " ".repeat(n);
    match value {
        Value::Null => "null".into(),
        Value::Bool(b) => if *b { "true" } else { "false" }.into(),
        Value::Number(n) => match (n.as_i64(), n.as_u64()) {
            (Some(i), _) => i.to_string(),
            (_, Some(u)) => u.to_string(),
            _ => crate::pytext::float_repr(n.as_f64().unwrap_or(0.0)),
        },
        Value::String(s) => json_string(s),
        Value::Array(items) if items.is_empty() => "[]".into(),
        Value::Array(items) => {
            let inner: Vec<String> =
                items.iter().map(|v| format!("{}{}", pad(level + 1), dumps(v, level + 1))).collect();
            format!("[\n{}\n{}]", inner.join(",\n"), pad(level))
        }
        Value::Object(map) if map.is_empty() => "{}".into(),
        Value::Object(map) => {
            let inner: Vec<String> = map
                .iter()
                .map(|(k, v)| format!("{}{}: {}", pad(level + 1), json_string(k), dumps(v, level + 1)))
                .collect();
            format!("{{\n{}\n{}}}", inner.join(",\n"), pad(level))
        }
    }
}

fn dump(history: &History) -> String {
    let map: serde_json::Map<String, Value> =
        history.iter().map(|(k, v)| (k.clone(), Value::Array(v.clone()))).collect();
    dumps(&Value::Object(map), 0)
}

/// `Path.with_suffix(".tmp")`.
fn tmp_path(path: &Path) -> PathBuf {
    let name = path.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default();
    let stem = match name.rfind('.') {
        Some(i) if i > 0 => &name[..i],
        _ => name.as_str(),
    };
    path.with_file_name(format!("{stem}.tmp"))
}

/// Note `name` as the newest look for `medium` (kept once, the last `KEEP`). A disk that cannot be written
/// only costs the variety, never the request.
pub fn remember(path: &Path, medium: &str, name: &str) {
    remember_value(path, medium, Value::String(name.to_string()));
}

/// `remember` for any JSON value, written as it is (Python compared a text with it, never equal).
pub fn remember_value(path: &Path, medium: &str, name: Value) {
    let _guard = LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let mut history = load(path);
    let kept: Vec<Value> = history
        .iter()
        .find(|(k, _)| k == medium)
        .map(|(_, v)| v.iter().filter(|n| **n != name).cloned().collect())
        .unwrap_or_default();
    let mut names: Vec<Value> = kept[kept.len().saturating_sub(KEEP - 1)..].to_vec();
    names.push(name);
    match history.iter_mut().find(|(k, _)| k == medium) {
        Some(slot) => slot.1 = names,
        None => history.push((medium.to_string(), names)),
    }
    if let Some(parent) = path.parent()
        && std::fs::create_dir_all(parent).is_err()
    {
        return;
    }
    let tmp = tmp_path(path);
    if std::fs::write(&tmp, dump(&history)).is_ok() {
        let _ = std::fs::rename(&tmp, path);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn json_like_python() {
        assert_eq!(json_string("a\"b\\c\né\u{1f600}\u{7f}"), "\"a\\\"b\\\\c\\n\\u00e9\\ud83d\\ude00\\u007f\"");
        let history = vec![("web".to_string(), vec![Value::from("a"), Value::from("b")]), ("x".to_string(), vec![])];
        assert_eq!(dump(&history), "{\n \"web\": [\n  \"a\",\n  \"b\"\n ],\n \"x\": []\n}");
        assert_eq!(tmp_path(Path::new("/a/style_history.json")), Path::new("/a/style_history.tmp"));
        assert_eq!(tmp_path(Path::new("/a/.hidden")), Path::new("/a/.hidden.tmp"));
    }
}
