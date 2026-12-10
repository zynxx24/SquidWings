//! Port of skills/loader.py's reading of one skill: the `Skill` record, the header of a SKILL.md or
//! *.md guide, and the companion guides of a folder skill.
//!
//! Files are read as Python's `Path.read_text(encoding="utf-8")` reads them (universal newlines), and
//! the header is split with Python's `splitlines`, `partition` and `strip`, so every field is what the
//! Python loader produced.

use crate::pytext;
use std::collections::HashMap;
use std::path::{Path, PathBuf};

pub const SCOPES: [&str; 3] = ["core", "contextual", "always"];

/// A text file as Python's text mode reads it: "\r\n" and "\r" become "\n".
pub fn read_text(path: &Path) -> std::io::Result<String> {
    let bytes = std::fs::read(path)?;
    let text = String::from_utf8(bytes).map_err(|e| std::io::Error::new(std::io::ErrorKind::InvalidData, e))?;
    Ok(if text.contains('\r') { text.replace("\r\n", "\n").replace('\r', "\n") } else { text })
}

/// `str.splitlines()`.
pub fn splitlines(text: &str) -> Vec<&str> {
    let mut lines = Vec::new();
    let mut start = 0;
    let mut chars = text.char_indices().peekable();
    while let Some((i, c)) = chars.next() {
        let breaks =
            matches!(c, '\n' | '\r' | '\x0b' | '\x0c' | '\x1c' | '\x1d' | '\x1e' | '\u{85}' | '\u{2028}' | '\u{2029}');
        if breaks {
            lines.push(&text[start..i]);
            let mut next = i + c.len_utf8();
            if c == '\r' && chars.peek().is_some_and(|&(_, d)| d == '\n') {
                chars.next();
                next += 1;
            }
            start = next;
        }
    }
    if start < text.len() {
        lines.push(&text[start..]);
    }
    lines
}

/// `^---\n(.*?)\n---\n(.*)$` with DOTALL: the header block and the body.
pub fn split_header(text: &str) -> Option<(&str, &str)> {
    let rest = text.strip_prefix("---\n")?;
    let at = rest.find("\n---\n")?;
    Some((&rest[..at], &rest[at + 5..]))
}

/// The header's `key: value` lines; a later key wins, as in `dict(...)`.
pub fn header_fields(header: &str) -> HashMap<String, String> {
    splitlines(header)
        .into_iter()
        .map(|line| match line.split_once(':') {
            Some((k, v)) => (pytext::strip(k).to_string(), pytext::strip(v).to_string()),
            None => (pytext::strip(line).to_string(), String::new()),
        })
        .collect()
}

/// A comma list, each part stripped (and lowercased when asked), empty parts dropped.
pub fn comma_list(value: &str, lower: bool) -> Vec<String> {
    value
        .split(',')
        .map(pytext::strip)
        .filter(|p| !p.is_empty())
        .map(|p| if lower { p.to_lowercase() } else { p.to_string() })
        .collect()
}

/// Companion guides of a folder skill: every *.md below `root` but SKILL.md, none under a dot folder,
/// as sorted posix paths (Path.rglob without following linked folders).
pub fn guides(root: &Path) -> Vec<String> {
    let mut found: Vec<String> = walk(root)
        .into_iter()
        .filter_map(|path| {
            let rel = path.strip_prefix(root).ok()?;
            let parts: Vec<String> = rel.components().map(|c| c.as_os_str().to_string_lossy().into_owned()).collect();
            let name = parts.last()?;
            (name.ends_with(".md") && name != "SKILL.md" && !parts.iter().any(|p| p.starts_with('.')))
                .then(|| parts.join("/"))
        })
        .collect();
    found.sort();
    found
}

fn walk(root: &Path) -> Vec<PathBuf> {
    let mut out = Vec::new();
    let mut stack = vec![root.to_path_buf()];
    while let Some(dir) = stack.pop() {
        let Ok(entries) = std::fs::read_dir(&dir) else { continue };
        for entry in entries.flatten() {
            let path = entry.path();
            if entry.file_type().is_ok_and(|t| t.is_dir()) {
                stack.push(path.clone());
            }
            out.push(path);
        }
    }
    out
}

/// `shutil.which(program)`: the program is on PATH (or is a path to an executable file).
pub fn which(program: &str) -> bool {
    let runnable = |p: &Path| {
        let Ok(meta) = std::fs::metadata(p) else { return false };
        if !meta.is_file() {
            return false;
        }
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            meta.permissions().mode() & 0o111 != 0
        }
        #[cfg(not(unix))]
        true
    };
    if program.contains('/') || program.contains(std::path::MAIN_SEPARATOR) {
        return runnable(Path::new(program));
    }
    let Some(path) = std::env::var_os("PATH") else { return false };
    let extensions: Vec<String> = if cfg!(windows) {
        let ext = std::env::var("PATHEXT").unwrap_or_else(|_| ".COM;.EXE;.BAT;.CMD".into());
        std::iter::once(String::new()).chain(ext.split(';').map(str::to_string)).collect()
    } else {
        vec![String::new()]
    };
    std::env::split_paths(&path).any(|dir| extensions.iter().any(|ext| runnable(&dir.join(format!("{program}{ext}")))))
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Skill {
    pub name: String,
    pub description: String,
    pub triggers: Vec<String>,
    pub body: String,
    pub requires: Vec<String>,
    pub scope: String,
    pub context: Vec<String>,
    /// Task types this guide is for; empty means all.
    pub tasks: Vec<String>,
    pub tools: Vec<String>,
    /// Skills this one always comes with.
    pub companion: Vec<String>,
    /// Rotation pool it belongs to, and pools whose partner it wants.
    pub pool: String,
    pub wants: Vec<String>,
    /// Guides this one conducts: when it is picked with them it leads the work, and they support it.
    pub leads: Vec<String>,
    /// A guide for when nothing else is asked (a friend to talk to): it steps aside when a guide for a
    /// task is picked too.
    pub solo: bool,
    /// Folder skills: where the companion files are, and which guides there are.
    pub root: Option<PathBuf>,
    pub guides: Vec<String>,
    /// "owner/repo" for a skill cloned from GitHub.
    pub origin: String,
    /// A GitHub skill with an adapter keeps its upstream SKILL.md here.
    pub upstream_file: Option<PathBuf>,
    pub adapted: bool,
}

impl Skill {
    /// The skill in a SKILL.md or *.md file; None without a header or a name, or for an "enterprise"
    /// skill while the trading add-on is off.
    pub fn from_file(path: &Path, trading_enabled: bool) -> std::io::Result<Option<Skill>> {
        let text = read_text(path)?;
        let Some((header, body)) = split_header(&text) else { return Ok(None) };
        let fields = header_fields(header);
        let get = |key: &str| fields.get(key).map_or("", String::as_str);
        if get("name").is_empty() {
            return Ok(None);
        }
        if get("edition").to_lowercase() == "enterprise" && !trading_enabled {
            return Ok(None);
        }
        let folder = path.file_name().is_some_and(|n| n == "SKILL.md");
        let scope = get("scope").to_lowercase();
        let root = if folder { path.parent().map(Path::to_path_buf) } else { None };
        Ok(Some(Skill {
            name: get("name").to_string(),
            description: get("description").to_string(),
            triggers: comma_list(get("triggers"), true),
            body: pytext::strip(body).to_string(),
            requires: comma_list(get("requires"), false),
            scope: if SCOPES.contains(&scope.as_str()) { scope } else { "core".into() },
            context: comma_list(get("context"), true),
            tasks: comma_list(get("tasks"), true),
            tools: comma_list(get("tools"), false),
            companion: comma_list(get("companion"), false),
            pool: pytext::strip(get("pool")).to_lowercase(),
            wants: comma_list(get("wants"), true),
            leads: comma_list(get("leads"), false),
            solo: matches!(get("solo").to_lowercase().as_str(), "true" | "yes" | "ya" | "1"),
            guides: root.as_deref().map(guides).unwrap_or_default(),
            root,
            ..Skill::default()
        }))
    }

    /// Programs the skill needs that are not on PATH.
    pub fn missing(&self) -> Vec<String> {
        self.requires.iter().filter(|p| !which(p)).cloned().collect()
    }

    /// A companion guide by its listed name; only listed names, so no path leaves the folder.
    pub fn guide(&self, name: &str) -> std::io::Result<Option<String>> {
        if name == "SKILL.md"
            && let Some(upstream) = &self.upstream_file
        {
            return read_text(upstream).map(Some);
        }
        match &self.root {
            Some(root) if self.guides.iter().any(|g| g == name) => read_text(&root.join(name)).map(Some),
            _ => Ok(None),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_a_folder_skill() {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path().join("web");
        std::fs::create_dir_all(root.join("refs/.hidden")).unwrap();
        std::fs::write(
            root.join("SKILL.md"),
            "---\r\nname: web\r\ntriggers: Landing Page, , GSAP\r\nscope: ALWAYS\r\nrequires: sh, not-a-program-x\r\n---\r\n\r\n# Isi\r\n",
        )
        .unwrap();
        std::fs::write(root.join("refs/a.md"), "a").unwrap();
        std::fs::write(root.join("refs/.hidden/b.md"), "b").unwrap();
        std::fs::write(root.join("notes.txt"), "x").unwrap();
        let skill = Skill::from_file(&root.join("SKILL.md"), false).unwrap().unwrap();
        assert_eq!(skill.triggers, ["landing page", "gsap"]);
        assert_eq!((skill.scope.as_str(), skill.body.as_str()), ("always", "# Isi"));
        assert_eq!(skill.guides, ["refs/a.md"]);
        assert_eq!(skill.missing(), ["not-a-program-x"]);
        assert_eq!(skill.guide("refs/a.md").unwrap().as_deref(), Some("a"));
        assert_eq!(skill.guide("../x.md").unwrap(), None);
        assert!(skill.leads.is_empty() && !skill.solo);
    }

    #[test]
    fn reads_leads_and_solo() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("lead.md");
        std::fs::write(&path, "---\nname: lead\nleads: studio, Warna\nsolo: Ya\n---\nx\n").unwrap();
        let skill = Skill::from_file(&path, false).unwrap().unwrap();
        assert_eq!(skill.leads, ["studio", "Warna"]);
        assert!(skill.solo);
    }

    #[test]
    fn header_rules() {
        assert_eq!(split_header("---\n\n---\nbody"), Some(("", "body")));
        assert_eq!(split_header("---\n---\nx"), None);
        assert_eq!(splitlines("a\r\nb\x1cc\n"), ["a", "b", "c"]);
        assert_eq!(header_fields("a: 1: 2\nb\n a :x\n")["a"], "x");
    }
}
