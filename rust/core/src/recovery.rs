//! Port of the catalog and matcher of brain/harness/recovery/engine.py, and of the classification and message
//! of brain/harness/model_errors.py.
//!
//! An error is matched against the catalog of known cases (`cases/*.yaml`, over 600 patterns, all IGNORECASE):
//! the case whose pattern matches the longest stretch wins, the one listed first on a tie, and an empty match
//! counts as none. The patterns run on pyre.rs (Python's own engine, ported), so the answer is the old Python
//! one. What needs a Python exception object (its type, status attribute, message) is read by the caller and
//! passed in as text and numbers.

use crate::pyre::{IGNORECASE, Regex};
use crate::pytext;
use std::path::Path;
use std::sync::OnceLock;
use yaml_rust2::{Yaml, YamlLoader};

pub const ACTIONS: [&str; 7] = ["retry", "wait", "mkdir", "worker", "hint", "ask", "stop"];
pub const MAX_WAIT_S: f64 = 30.0;
const HEAD_CHARS: usize = 3_000;
const TAIL_CHARS: usize = 6_000;

/// One known error: what it looks like and what fixes it.
pub struct Case {
    pub id: String,
    pub domain: String,
    pub pattern: String,
    regex: Regex,
    pub example: String,
    pub action: String,
    pub fix: String,
    pub safe: bool,
}

/// `str(value)` for the scalars a case file holds.
fn scalar(value: &Yaml) -> Option<String> {
    match value {
        Yaml::String(s) => Some(s.clone()),
        Yaml::Integer(i) => Some(i.to_string()),
        Yaml::Boolean(b) => Some(if *b { "True" } else { "False" }.to_string()),
        Yaml::Real(r) => Some(r.clone()),
        _ => None,
    }
}

/// Load every `*.yaml` in `dir` (sorted by name, the file stem is the domain), as `_load` does: an id seen
/// twice or an unknown action is an error, and every pattern is compiled with IGNORECASE.
pub fn load(dir: &Path) -> Result<Vec<Case>, String> {
    let mut paths: Vec<_> = std::fs::read_dir(dir)
        .map_err(|e| format!("{}: {e}", dir.display()))?
        .filter_map(|e| e.ok().map(|e| e.path()))
        .filter(|p| p.extension().is_some_and(|x| x == "yaml"))
        .collect();
    paths.sort();
    let mut cases: Vec<Case> = Vec::new();
    for path in paths {
        let domain = path.file_stem().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default();
        let text = std::fs::read_to_string(&path).map_err(|e| format!("{}: {e}", path.display()))?;
        let docs = YamlLoader::load_from_str(&text).map_err(|e| format!("{}: {e}", path.display()))?;
        let Some(Yaml::Array(items)) = docs.into_iter().next() else { continue };
        for raw in items {
            let get = |key: &str| -> Result<String, String> {
                scalar(&raw[key]).ok_or_else(|| format!("{}: a case is missing '{key}'", path.display()))
            };
            let id = format!("{domain}.{}", get("id")?);
            if cases.iter().any(|c| c.id == id) {
                return Err(format!("duplicate recovery case {id}"));
            }
            let action = get("act")?;
            if !ACTIONS.contains(&action.as_str()) {
                return Err(format!("{id}: unknown action {action}"));
            }
            let pattern = get("re")?;
            let regex = Regex::new(&pattern, IGNORECASE).map_err(|e| format!("{id}: {e}"))?;
            let safe = matches!(raw["safe"], Yaml::Boolean(true));
            cases.push(Case {
                id,
                domain: domain.clone(),
                pattern,
                regex,
                example: get("ex")?,
                action,
                fix: get("fix")?,
                safe,
            });
        }
    }
    Ok(cases)
}

/// What `diagnose` found: the case's position in the catalog, the stretch it matched, the wait asked for.
#[derive(Clone, Debug, PartialEq)]
pub struct Found {
    pub index: usize,
    pub matched: String,
    pub retry_after: f64,
}

fn retry_after_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"retry[ _-]?after\D{0,12}(\d+(?:\.\d+)?)|try again in (\d+(?:\.\d+)?)\s*s", IGNORECASE)
            .expect("retry-after pattern")
    })
}

/// `diagnose` on the signature text: the case whose pattern matches the longest stretch (on a tie the one
/// listed first), only among `domains` when given. Long text keeps its head and tail, where errors sit.
pub fn diagnose(cases: &[Case], text: &str, domains: &[String]) -> Option<Found> {
    let mut chars: Vec<char> = text.chars().collect();
    if chars.len() > HEAD_CHARS + TAIL_CHARS {
        let mut cut: Vec<char> = chars[..HEAD_CHARS].to_vec();
        cut.extend("\n...\n".chars());
        cut.extend_from_slice(&chars[chars.len() - TAIL_CHARS..]);
        chars = cut;
    }
    let mut best: Option<(usize, usize, usize, usize)> = None; // (length, index, start, end)
    for (index, case) in cases.iter().enumerate() {
        if !domains.is_empty() && !domains.contains(&case.domain) {
            continue;
        }
        let mut longest: Option<(usize, usize)> = None;
        for m in case.regex.matches(&chars, 0) {
            if longest.is_none_or(|(a, b)| m.end() - m.start() > b - a) {
                longest = Some((m.start(), m.end()));
            }
        }
        let Some((start, end)) = longest else { continue };
        if start == end {
            continue; // the empty string is no match
        }
        if best.is_none_or(|b| end - start > b.0) {
            best = Some((end - start, index, start, end));
        }
    }
    let (_, index, start, end) = best?;
    let mut wait = 0.0;
    if let Some(m) = retry_after_re().search_at(&chars, 0) {
        let digits = m.group(&chars, 1).or_else(|| m.group(&chars, 2)).unwrap_or_default();
        wait = pytext::ascii_digits(&digits).parse::<f64>().unwrap_or(0.0);
    }
    Some(Found { index, matched: chars[start..end].iter().collect(), retry_after: wait.min(MAX_WAIT_S) })
}

// ── model_errors.py ────────────────────────────────────────────────────────────

const HINT: &str =
    "Model ini kamu pilih sendiri, jadi tidak diganti otomatis. Coba lagi, pilih model lain, atau pakai Auto.";

fn status_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\b(40[0-9]|42[0-9]|5[0-9]{2})\b", 0).expect("status pattern"))
}

/// `_status`: the HTTP status an error carries, from an attribute (given when it was an int in 100..600) or
/// from its text; 0 when none.
pub fn status_of(attribute: Option<i64>, text: &str) -> i64 {
    if let Some(s) = attribute {
        return s;
    }
    let chars: Vec<char> = text.chars().collect();
    status_re()
        .search_at(&chars, 0)
        .and_then(|m| m.group(&chars, 1))
        .and_then(|g| pytext::ascii_digits(&g).parse().ok())
        .unwrap_or(0)
}

/// `classify`: one word for the kind of failure.
pub fn classify_error(text: &str, status: i64, type_name: &str) -> &'static str {
    let text = pytext::lower(text);
    let name = pytext::lower(type_name);
    let has = |words: &[&str]| words.iter().any(|w| text.contains(w));
    if name.contains("empty") || text.contains("returned empty content") {
        return "empty";
    }
    if text.contains("tidak termasuk paket") {
        return "not_found";
    }
    if status == 401 || status == 403 || has(&["invalid api key", "unauthorized", "authentication"]) {
        return "auth";
    }
    if status == 402 || has(&["billing", "budget exhausted", "insufficient", "top up", "quota"]) {
        return "billing";
    }
    if status == 429 || name.contains("ratelimit") || has(&["rate limit", "too many requests"]) {
        return "rate_limit";
    }
    if status == 404
        || has(&[
            "model not found",
            "not allowed to use model",
            "model is not available",
            "does not exist",
            "unknown model",
        ])
    {
        return "not_found";
    }
    if has(&[
        "context length",
        "context_length",
        "maximum context",
        "too many tokens",
        "prompt is too long",
        "reduce the length",
    ]) {
        return "context";
    }
    if name.contains("timeout") || has(&["timed out", "timeout", "idle"]) {
        return "timeout";
    }
    if name.contains("connect") || has(&["connection", "name or service not known"]) {
        return "connection";
    }
    if (500..600).contains(&status) || has(&["server error", "bad gateway", "overloaded"]) {
        return "server";
    }
    "other"
}

/// Python's `f"{n:,}"` for an int.
fn thousands(n: i64) -> String {
    let digits = n.unsigned_abs().to_string();
    let mut out = String::new();
    for (i, c) in digits.chars().enumerate() {
        if i > 0 && (digits.len() - i).is_multiple_of(3) {
            out.push(',');
        }
        out.push(c);
    }
    if n < 0 { format!("-{out}") } else { out }
}

/// `explain`: a short Indonesian message, what failed, why, and what to do. `retry` is `int(retry_after)` when
/// the error carried a truthy one, `window` the model's context window (0 when unknown), `known_fix` the
/// recovery catalog's fix when it knows this error.
pub fn explain(
    text: &str,
    type_name: &str,
    status: i64,
    model_id: &str,
    retry: Option<i64>,
    window: i64,
    known_fix: Option<&str>,
) -> String {
    let stripped = pytext::strip(text);
    let detail: String = if stripped.is_empty() {
        type_name.to_string()
    } else {
        pytext::splitlines(stripped).first().copied().unwrap_or("").chars().take(240).collect()
    };
    let reason = match classify_error(text, status, type_name) {
        "auth" => "API key-nya ditolak provider (401/403). Periksa key di halaman Router.".to_string(),
        "billing" => "Saldo atau kuota provider habis (402). Isi ulang di halaman billing provider.".to_string(),
        "rate_limit" => match retry {
            Some(r) => format!("Kena batas rate provider (429). Coba lagi sekitar {r} detik lagi."),
            None => "Kena batas rate provider (429). Tunggu sebentar lalu coba lagi.".to_string(),
        },
        "not_found" => "Model ini tidak ada di provider atau tidak diizinkan untuk API key ini.".to_string(),
        "context" => format!(
            "Percakapan ini terlalu panjang untuk konteks model ini{} Mulai chat baru, atau pilih model dengan konteks lebih besar.",
            if window != 0 { format!(" ({} token).", thousands(window)) } else { ".".to_string() }
        ),
        "timeout" => "Model tidak menjawab dalam batas waktu. Provider mungkin sedang lambat.".to_string(),
        "connection" => {
            "Tidak bisa terhubung ke provider. Periksa URL di halaman Router dan koneksi internet.".to_string()
        }
        "server" => "Server provider sedang error (5xx). Biasanya sementara.".to_string(),
        "empty" => "Model mengembalikan jawaban kosong.".to_string(),
        _ => "Model gagal menjawab.".to_string(),
    };
    let known = known_fix.map_or(String::new(), |fix| format!("\n\nLangkah: {fix}"));
    format!("⚠️ **{model_id}** gagal: {reason}{known}\n\nDetail: `{detail}`\n\n{HINT}")
}

/// `unknown_model`.
pub fn unknown_model(model_id: &str) -> String {
    format!(
        "⚠️ Model **{model_id}** tidak ada di daftar model provider saat ini. Muat ulang daftar model di halaman Router, atau pilih model lain. {HINT}"
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn classifies_and_explains_like_python() {
        assert_eq!(classify_error("Error code: 429 - Too many requests", 0, "RateLimitError"), "rate_limit");
        assert_eq!(classify_error("x", 401, "APIError"), "auth");
        assert_eq!(status_of(None, "HTTP 503 Service Unavailable"), 503);
        assert_eq!(thousands(1_048_576), "1,048,576");
        let m = explain("prompt is too long", "BadRequest", 400, "m1", None, 200000, None);
        assert!(m.contains("(200,000 token)."), "{m}");
    }
}
