//! Port of skills/adapters.py and skills/runtime.py: our notes on top of GitHub skills, and handing a
//! skill to the model (the tool-map note, installing its files into the chat's project folder).

use super::skill::{Skill, read_text, splitlines};
use crate::pytext;
use std::path::{Path, PathBuf};

pub const UPSTREAM_GUIDE: &str = "SKILL.md";

#[derive(Clone, Debug, PartialEq)]
pub struct Adapter {
    pub skill: String,
    pub body: String,
    /// "inline": the adapter, then the upstream guide; "guide": the adapter alone, upstream on request.
    pub upstream: String,
    /// The adapter alone stands in while the clone is missing.
    pub fallback: bool,
    pub path: PathBuf,
}

/// `^---\n(.*?)\n---\n?(.*)$` with DOTALL.
fn split_front(text: &str) -> Option<(&str, &str)> {
    let rest = text.strip_prefix("---\n")?;
    let at = rest.find("\n---")?;
    let after = &rest[at + 4..];
    Some((&rest[..at], after.strip_prefix('\n').unwrap_or(after)))
}

impl Adapter {
    pub fn from_file(path: &Path) -> std::io::Result<Adapter> {
        let text = read_text(path)?;
        let mut fields = std::collections::HashMap::new();
        let mut body = text.as_str();
        if let Some((header, rest)) = split_front(&text) {
            for line in splitlines(header) {
                let (key, value) = line.split_once(':').unwrap_or((line, ""));
                fields.insert(pytext::strip(key).to_string(), pytext::strip(value).to_string());
            }
            body = rest;
        }
        let get = |k: &str| fields.get(k).map_or("", String::as_str);
        let mode = if fields.contains_key("upstream") { get("upstream").to_lowercase() } else { "inline".into() };
        // Path.stem: the name without its last suffix (".md" alone keeps its name).
        let name = path.file_name().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default();
        let stem = match name.rfind('.') {
            Some(at) if at > 0 => name[..at].to_string(),
            _ => name,
        };
        Ok(Adapter {
            skill: if get("skill").is_empty() { stem } else { get("skill").to_string() },
            body: pytext::strip(body).to_string(),
            upstream: if mode == "guide" { mode } else { "inline".into() },
            fallback: matches!(get("fallback").to_lowercase().as_str(), "1" | "true" | "yes"),
            path: path.to_path_buf(),
        })
    }
}

/// Every adapter in `folder` (*.md, sorted by path); a later file with the same skill name wins.
pub fn load_folder(folder: &Path) -> std::io::Result<Vec<Adapter>> {
    let mut paths: Vec<PathBuf> = match std::fs::read_dir(folder) {
        Ok(entries) => entries
            .flatten()
            .map(|e| e.path())
            .filter(|p| p.is_file() && p.file_name().is_some_and(|n| n.to_string_lossy().ends_with(".md")))
            .collect(),
        Err(_) => return Ok(Vec::new()),
    };
    paths.sort();
    let mut found: Vec<Adapter> = Vec::new();
    for path in paths {
        let adapter = Adapter::from_file(&path)?;
        match found.iter_mut().find(|a| a.skill == adapter.skill) {
            Some(slot) => *slot = adapter,
            None => found.push(adapter),
        }
    }
    Ok(found)
}

/// The text a skill carries: the adapter, then (inline) the upstream guide or (guide) a pointer to it.
pub fn combine(adapter: Option<&Adapter>, upstream_body: &str, origin: &str) -> String {
    match adapter {
        Some(a) if !a.body.is_empty() => {
            if a.upstream == "guide" {
                format!(
                    "{}\n\n[The full official guide from {origin} is not shown here: load_skill(name=\"{}\", file=\"{UPSTREAM_GUIDE}\") opens it unchanged.]",
                    a.body, a.skill
                )
            } else {
                format!("{}\n\n[Upstream guide from {origin}, unchanged:]\n\n{upstream_body}", a.body)
            }
        }
        _ => upstream_body.to_string(),
    }
}

const CODE: [&str; 6] = ["py", "js", "mjs", "cjs", "ts", "sh"];

/// The folder ships code (a script outside node_modules).
pub fn has_code(root: &Path) -> bool {
    let mut stack = vec![root.to_path_buf()];
    while let Some(dir) = stack.pop() {
        let Ok(entries) = std::fs::read_dir(&dir) else { continue };
        for entry in entries.flatten() {
            let path = entry.path();
            let Ok(kind) = entry.file_type() else { continue };
            if kind.is_dir() {
                stack.push(path);
            } else if std::fs::metadata(&path).is_ok_and(|m| m.is_file())
                && path.extension().is_some_and(|e| CODE.iter().any(|c| e == *c))
                && !path.components().any(|c| c.as_os_str() == "node_modules")
            {
                return true;
            }
        }
    }
    false
}

/// The chat's own folder name: anything but letters, digits, `._-` becomes `_`, dots and
/// underscores trimmed, at most 64 characters, "default" when nothing is left.
pub fn session_folder(session_id: &str) -> String {
    let replaced: String = session_id
        .chars()
        .map(|c| if c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '-') { c } else { '_' })
        .collect();
    let trimmed: String = replaced.trim_matches(|c| c == '.' || c == '_').chars().take(64).collect();
    if trimmed.is_empty() { "default".into() } else { trimmed }
}

fn copy_tree(from: &Path, to: &Path) -> std::io::Result<()> {
    std::fs::create_dir(to)?;
    for entry in std::fs::read_dir(from)? {
        let entry = entry?;
        let name = entry.file_name();
        let text = name.to_string_lossy();
        if text == "__pycache__" || text.starts_with('.') {
            continue;
        }
        let (src, dst) = (entry.path(), to.join(&name));
        let kind = entry.file_type()?;
        if kind.is_symlink() {
            // shutil.copytree(symlinks=False) copies what a link points to.
            if std::fs::metadata(&src)?.is_dir() {
                copy_tree(&src, &dst)?;
            } else {
                std::fs::copy(&src, &dst)?;
            }
        } else if kind.is_dir() {
            copy_tree(&src, &dst)?;
        } else {
            std::fs::copy(&src, &dst)?;
        }
    }
    Ok(())
}

/// Copy a folder skill into `<workspace>/.skills/<session>/<name>` once; a copy already there is kept.
pub fn install(skill: &Skill, workspace: &Path, session_id: &str) -> std::io::Result<PathBuf> {
    let Some(root) = &skill.root else {
        return Err(std::io::Error::new(
            std::io::ErrorKind::InvalidInput,
            format!("{} has no files to install", skill.name),
        ));
    };
    let target = workspace.join(".skills").join(session_folder(session_id)).join(&skill.name);
    if !target.exists() {
        if let Some(parent) = target.parent() {
            std::fs::create_dir_all(parent)?;
        }
        copy_tree(root, &target)?;
    }
    Ok(target)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn adapters_and_install() {
        let dir = tempfile::tempdir().unwrap();
        let a = dir.path().join("maps.md");
        std::fs::write(&a, "---\nupstream: GUIDE\nfallback: Yes\n---isi\n").unwrap();
        let adapter = Adapter::from_file(&a).unwrap();
        assert_eq!((adapter.skill.as_str(), adapter.upstream.as_str(), adapter.fallback), ("maps", "guide", true));
        assert_eq!(adapter.body, "isi");
        assert!(combine(Some(&adapter), "up", "o/r").contains("file=\"SKILL.md\""));
        assert_eq!(combine(None, "up", "o/r"), "up");

        let root = dir.path().join("kit");
        std::fs::create_dir_all(root.join("node_modules/x")).unwrap();
        std::fs::write(root.join("node_modules/x/a.js"), "").unwrap();
        assert!(!has_code(&root));
        std::fs::create_dir_all(root.join("__pycache__")).unwrap();
        std::fs::write(root.join("run.py"), "print(1)").unwrap();
        std::fs::write(root.join(".env"), "x").unwrap();
        assert!(has_code(&root));
        let skill = Skill { name: "kit".into(), root: Some(root), ..Skill::default() };
        let ws = dir.path().join("ws");
        let target = install(&skill, &ws, "../sesi 1").unwrap();
        assert!(target.ends_with(".skills/sesi_1/kit") && target.join("run.py").exists());
        assert!(!target.join(".env").exists() && !target.join("__pycache__").exists());
        assert_eq!(session_folder("..."), "default");
    }
}
