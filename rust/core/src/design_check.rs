//! brain/harness/design_check.py: did the page the agent just wrote follow the design direction it picked,
//! or fall back to the default look?
//!
//! `style_pick` notes its direction in the chat's folder (`.agent_memory/style.json`). After a turn that
//! changed a page, a stylesheet or a component, this checks the work against it: the direction's fonts and
//! colours must appear in the project's UI files. It also looks for the tells of the template every model
//! reaches for (Tailwind's stock gradients and section shell, Inter, frosted glass).
//!
//! Files are read as Python's `read_text(errors="ignore")` reads them (bad UTF-8 dropped, newlines made
//! `\n`), the project is walked in `os.walk` order, and the patterns run on `pyre`, so the findings are the
//! same, word for word.

use crate::pyre::Regex;
use crate::pytext;
use serde_json::Value;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;

pub const UI_SUFFIXES: [&str; 11] =
    [".html", ".htm", ".css", ".scss", ".sass", ".less", ".vue", ".svelte", ".jsx", ".tsx", ".astro"];
const SKIP_DIRS: [&str; 12] = [
    "node_modules",
    "vendor",
    ".git",
    ".agent_memory",
    "storage",
    "dist",
    "build",
    ".next",
    ".nuxt",
    "__pycache__",
    ".venv",
    "graphify-out",
];
const MAX_FILE: u64 = 300_000;
const MAX_FILES: usize = 400;
/// A direction older than this belongs to earlier work in the same folder.
pub const DIRECTION_AGE: f64 = 12.0 * 3600.0;

const TELL_SPECS: [(&str, &str); 6] = [
    (
        r"bg-gradient-to-\w+\s+from-(indigo|purple|violet|fuchsia|blue|emerald|sky)-\d00",
        "gradasi Tailwind bawaan (indigo, ungu, biru, emerald)",
    ),
    (r#"(font-family:\s*['"]?Inter\b|family=Inter\b|font-\[?['"]?Inter)"#, "font Inter"),
    (r"backdrop-blur|backdrop-filter:\s*blur", "kaca buram (glassmorphism)"),
    (r"max-w-7xl mx-auto px-4 sm:px-6 lg:px-8", "kerangka section Tailwind bawaan yang diulang"),
    (
        r"(from|via|to)-(purple|violet|indigo)-[456]00[^\n]{0,80}(from|via|to)-(blue|pink|fuchsia)-[456]00",
        "gradasi ungu ke biru",
    ),
    (
        r"rounded-2xl shadow-(lg|xl)[^\n]{0,120}\n[^\n]{0,200}rounded-2xl shadow-(lg|xl)[^\n]{0,120}\n[^\n]{0,200}rounded-2xl shadow-(lg|xl)",
        "deretan kartu identik",
    ),
];

fn tells() -> &'static [(Regex, &'static str)] {
    static TELLS: OnceLock<Vec<(Regex, &'static str)>> = OnceLock::new();
    TELLS
        .get_or_init(|| TELL_SPECS.iter().map(|(p, label)| (Regex::new(p, 0).expect("tell pattern"), *label)).collect())
}

/// `re.search(r"/\*!\s*tailwindcss|/\*! normalize|sourceMappingURL", head)`, as plain searches: after `/*!`
/// the greedy `\s*` gives nothing back, since `tailwindcss` does not start with a space.
fn compiled(head: &str) -> bool {
    head.contains("sourceMappingURL")
        || head.match_indices("/*!").any(|(i, _)| {
            let rest = &head[i + 3..];
            rest.starts_with(" normalize") || rest.trim_start_matches(pytext::is_space).starts_with("tailwindcss")
        })
}

/// An error Python raised, by type name and message.
#[derive(Debug, PartialEq, Eq)]
pub struct PyError {
    pub kind: &'static str,
    pub message: String,
}

fn type_error(message: String) -> PyError {
    PyError { kind: "TypeError", message }
}

/// `PurePath(path).name`: the last part, trailing slashes and `.` parts left out.
fn name_of(path: &str) -> &str {
    path.split('/').rev().find(|part| !part.is_empty() && *part != ".").unwrap_or("")
}

/// `PurePath.suffix` (Python 3.14): from the last dot, unless the name starts with it.
fn suffix_of(name: &str) -> &str {
    match name.rfind('.') {
        Some(i) if i > 0 => &name[i..],
        _ => "",
    }
}

pub fn is_ui(path: &str) -> bool {
    let name = name_of(path);
    let suffix = pytext::lower(suffix_of(name));
    UI_SUFFIXES.contains(&suffix.as_str()) || pytext::lower(name).ends_with(".blade.php")
}

/// `bytes.decode("utf-8", errors="ignore")`: every invalid stretch dropped.
pub fn decode_ignore(mut bytes: &[u8]) -> String {
    let mut out = String::with_capacity(bytes.len());
    loop {
        match std::str::from_utf8(bytes) {
            Ok(text) => {
                out.push_str(text);
                return out;
            }
            Err(e) => {
                let good = e.valid_up_to();
                out.push_str(std::str::from_utf8(&bytes[..good]).expect("valid prefix"));
                match e.error_len() {
                    Some(bad) => bytes = &bytes[good + bad..],
                    None => return out,
                }
            }
        }
    }
}

/// Universal newlines, as text mode reads them: `\r\n` and `\r` become `\n`.
pub fn universal_newlines(text: String) -> String {
    if !text.contains('\r') {
        return text;
    }
    text.replace("\r\n", "\n").replace('\r', "\n")
}

/// A UI file's text, or "" when it is too big, unreadable, or built output (a compiled stylesheet).
fn read(path: &Path) -> String {
    match std::fs::metadata(path) {
        Ok(meta) if meta.len() > MAX_FILE => return String::new(),
        Ok(_) => {}
        Err(_) => return String::new(),
    }
    let Ok(bytes) = std::fs::read(path) else { return String::new() };
    let text = universal_newlines(decode_ignore(&bytes));
    let head = text.char_indices().nth(4000).map_or(text.as_str(), |(i, _)| &text[..i]);
    if compiled(head) {
        return String::new();
    }
    text
}

/// The project's own UI files (at most 400), in `os.walk` order: a folder's files, then its folders one
/// by one; build, dependency and dot folders skipped, linked folders listed but not entered.
fn project_ui_text(root: &Path) -> String {
    let mut parts: Vec<String> = Vec::new();
    let mut stack: Vec<PathBuf> = vec![root.to_path_buf()];
    while let Some(top) = stack.pop() {
        let Ok(entries) = std::fs::read_dir(&top) else { continue };
        let mut dirs: Vec<String> = Vec::new();
        let mut files: Vec<String> = Vec::new();
        for entry in entries {
            let Ok(entry) = entry else { break };
            let name = entry.file_name().to_string_lossy().into_owned();
            let is_dir = match entry.file_type() {
                Ok(kind) if kind.is_symlink() => std::fs::metadata(entry.path()).is_ok_and(|m| m.is_dir()),
                Ok(kind) => kind.is_dir(),
                Err(_) => false,
            };
            if is_dir {
                dirs.push(name);
            } else {
                files.push(name);
            }
        }
        for name in files {
            if is_ui(&name) {
                parts.push(read(&top.join(&name)));
                if parts.len() >= MAX_FILES {
                    return parts.join("\n");
                }
            }
        }
        dirs.retain(|d| !SKIP_DIRS.contains(&d.as_str()) && !d.starts_with('.'));
        for name in dirs.iter().rev() {
            let path = top.join(name);
            if !std::fs::symlink_metadata(&path).is_ok_and(|m| m.file_type().is_symlink()) {
                stack.push(path);
            }
        }
    }
    parts.join("\n")
}

/// `float(value)` for a JSON value, as `float(data.get("at") or 0)` reads it.
fn float_of(value: &Value) -> Result<f64, PyError> {
    match value {
        Value::Null => Ok(0.0),
        Value::Bool(b) => Ok(if *b { 1.0 } else { 0.0 }),
        Value::Number(n) => Ok(n.as_f64().unwrap_or(0.0)),
        Value::String(s) if s.is_empty() => Ok(0.0),
        Value::String(s) => pytext::parse_float(s).map_err(|message| PyError { kind: "ValueError", message }),
        Value::Array(a) if a.is_empty() => Ok(0.0),
        Value::Object(o) if o.is_empty() => Ok(0.0),
        Value::Array(_) => Err(type_error("float() argument must be a string or a real number, not 'list'".into())),
        Value::Object(_) => Err(type_error("float() argument must be a string or a real number, not 'dict'".into())),
    }
}

/// The direction noted in `workspace` within the last 12 hours, or None. `now` is the Unix time.
pub fn direction(workspace: &Path, now: f64) -> Result<Option<Value>, PyError> {
    let Ok(bytes) = std::fs::read(workspace.join(".agent_memory").join("style.json")) else { return Ok(None) };
    let Ok(text) = String::from_utf8(bytes) else { return Ok(None) };
    let Ok(data) = serde_json::from_str::<Value>(&universal_newlines(text)) else { return Ok(None) };
    if !data.is_object() || now - float_of(data.get("at").unwrap_or(&Value::Null))? > DIRECTION_AGE {
        return Ok(None);
    }
    Ok(Some(data))
}

/// `str(value)` of a JSON value as Python prints it.
pub fn py_str(value: &Value) -> String {
    match value {
        Value::String(s) => s.clone(),
        other => py_repr(other),
    }
}

fn py_repr(value: &Value) -> String {
    match value {
        Value::Null => "None".into(),
        Value::Bool(b) => if *b { "True" } else { "False" }.into(),
        Value::Number(n) => match (n.as_i64(), n.as_u64()) {
            (Some(i), _) => i.to_string(),
            (_, Some(u)) => u.to_string(),
            _ => pytext::float_repr(n.as_f64().unwrap_or(0.0)),
        },
        Value::String(s) => pytext::repr(s),
        Value::Array(items) => format!("[{}]", items.iter().map(py_repr).collect::<Vec<_>>().join(", ")),
        Value::Object(map) => format!(
            "{{{}}}",
            map.iter().map(|(k, v)| format!("{}: {}", pytext::repr(k), py_repr(v))).collect::<Vec<_>>().join(", ")
        ),
    }
}

fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().is_some_and(|f| f != 0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

/// `[str(x) for x in (value or [])]`: a list's items, a text's characters, a dict's keys.
fn texts(value: Option<&Value>) -> Result<Vec<String>, PyError> {
    let Some(value) = value.filter(|v| truthy(v)) else { return Ok(Vec::new()) };
    match value {
        Value::Array(items) => Ok(items.iter().map(py_str).collect()),
        Value::String(s) => Ok(s.chars().map(String::from).collect()),
        Value::Object(map) => Ok(map.keys().cloned().collect()),
        Value::Bool(_) => Err(type_error("'bool' object is not iterable".into())),
        Value::Number(n) if n.is_f64() => Err(type_error("'float' object is not iterable".into())),
        _ => Err(type_error("'int' object is not iterable".into())),
    }
}

/// What to fix in the look of the pages this turn changed. Empty when there is nothing to say.
pub fn findings(workspace: &str, changed: &[String], now: f64) -> Result<Vec<String>, PyError> {
    let ui: Vec<&String> = changed.iter().filter(|p| is_ui(p)).collect();
    if ui.is_empty() || workspace.is_empty() {
        return Ok(Vec::new());
    }
    let changed_text = ui.iter().map(|p| read(Path::new(p.as_str()))).collect::<Vec<_>>().join("\n");
    if pytext::strip(&changed_text).is_empty() {
        return Ok(Vec::new());
    }
    let mut out = Vec::new();
    let picked = direction(Path::new(workspace), now)?;
    if let Some(picked) = &picked {
        let medium = match picked.get("medium") {
            Some(Value::Array(_)) => return Err(type_error("unhashable type: 'list'".into())),
            Some(Value::Object(_)) => return Err(type_error("unhashable type: 'dict'".into())),
            Some(Value::String(s)) => s == "web" || s == "app",
            _ => false,
        };
        if medium {
            let style = py_str(picked.get("style").unwrap_or(&Value::Null));
            let mut corpus = pytext::lower(&project_ui_text(Path::new(workspace)));
            if corpus.is_empty() {
                corpus = pytext::lower(&changed_text);
            }
            let fonts = texts(picked.get("fonts"))?;
            if !fonts.is_empty() && !fonts.iter().any(|f| corpus.contains(&pytext::lower(f))) {
                out.push(format!(
                    "Arah desain {style} memakai font {}, tapi halamannya tidak memuat font itu. Pasang fonts_css \
                     dari style_pick dan pakai untuk judul dan isi.",
                    fonts.join(" / ")
                ));
            }
            let colours: Vec<String> = texts(picked.get("colors"))?.iter().map(|c| pytext::lower(c)).collect();
            if !colours.is_empty() && !colours.iter().any(|c| corpus.contains(c.as_str())) {
                out.push(format!(
                    "Warna arah desain {style} tidak dipakai. Tempel css_tokens dari style_pick ke :root dan pakai \
                     variabelnya, bukan warna bawaan framework."
                ));
            }
        }
    }
    let chars: Vec<char> = changed_text.chars().collect();
    let tells: Vec<&str> =
        tells().iter().filter(|(p, _)| p.search_at(&chars, 0).is_some()).map(|(_, label)| *label).collect();
    if tells.len() >= 2 || (!tells.is_empty() && picked.is_none()) {
        let hint = if picked.is_none() {
            "Panggil style_pick dulu (medium 'app' untuk dashboard atau sistem, 'web' untuk halaman) lalu bangun \
             persis arahnya."
        } else {
            "Ganti dengan struktur, warna, dan font dari arah yang dipilih."
        };
        out.push(format!(
            "Tampilannya masih template bawaan yang membuat semua desain mirip: {}. {hint}",
            tells.join(", ")
        ));
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn suffixes_follow_pathlib() {
        assert!(is_ui("a/b/x.CSS"));
        assert!(is_ui("views/home.BLADE.php"));
        assert!(!is_ui(".css"), "a dot file has no suffix");
        assert!(is_ui(".hidden.css"));
        assert!(!is_ui("main.py"));
        assert!(is_ui("dir/x.css/"));
    }

    #[test]
    fn compiled_marker_is_the_pattern() {
        let re = Regex::new(r"/\*!\s*tailwindcss|/\*! normalize|sourceMappingURL", 0).unwrap();
        let pieces = [
            "/*!",
            " ",
            "\u{2003}",
            "\n",
            "tailwindcss",
            "tailwind",
            " normalize",
            "normalize",
            "x",
            "*",
            "/",
            "sourceMappingURL",
            "sourceMapping",
            "!",
            "\u{1c}",
        ];
        let mut seed = 7u64;
        for _ in 0..20_000 {
            let mut text = String::new();
            for _ in 0..(seed % 7) {
                seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
                text.push_str(pieces[(seed >> 33) as usize % pieces.len()]);
            }
            seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1);
            assert_eq!(compiled(&text), re.is_match(&text), "{text:?}");
        }
    }

    #[test]
    fn ignore_drops_bad_bytes() {
        assert_eq!(decode_ignore(b"a\xffb\xe2\x82c\xf0\x9f\x98"), "abc");
        assert_eq!(universal_newlines("a\r\nb\rc\n".into()), "a\nb\nc\n");
    }

    #[test]
    fn python_str_of_json() {
        let v: Value = serde_json::from_str(r#"[1, true, null, 2.5, "x", 1e16, 0.00001]"#).unwrap();
        let Value::Array(items) = v else { panic!() };
        let out: Vec<String> = items.iter().map(py_str).collect();
        assert_eq!(out, ["1", "True", "None", "2.5", "x", "1e+16", "1e-05"]);
    }
}
