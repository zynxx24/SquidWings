//! The file_search tool (tools/local_ops/local_ops_tool.py `_file_search_sync`), moved here from the Go
//! worker (go/internal/fsearch): find lines matching a text or a regex in the files of a workspace.
//!
//! Same rules as Python: files over 2 MB and files with a NUL byte in their first 8 KB are skipped and
//! counted, a line is read as UTF-8 with bad bytes replaced, a hit shows at most 400 characters, and
//! the search stops at max_files scanned files or max_hits hits. Files are visited in name order and
//! read in parallel, while hits are counted in that order, so the same limits cut the same way.
//!
//! The workspace path arrives already checked by Python (path_guard.resolve_workspace).

use std::path::{Path, PathBuf};

use memchr::memmem;
use rayon::prelude::*;
use regex::Regex;
use serde::{Deserialize, Serialize};
use walkdir::WalkDir;

const MAX_FILE_BYTES: u64 = 2 * 1024 * 1024;
const PROBE_BYTES: usize = 8192;
const MAX_LINE_CHARS: usize = 400;
const BATCH_SIZE: usize = 256;
const FIRST_BATCH: usize = 16; // grows to BATCH_SIZE: early stops waste little, long searches stay parallel

#[derive(Deserialize)]
pub struct Request {
    pub workspace: String,
    pub pattern: String,
    #[serde(default)]
    pub glob: String,
    #[serde(default)]
    pub regex: bool,
    #[serde(default)]
    pub case_sensitive: bool,
    pub max_hits: usize,
    pub max_files: usize,
}

#[derive(Serialize, Debug, PartialEq)]
pub struct Hit {
    pub file: String,
    pub line: usize,
    pub text: String,
}

#[derive(Serialize, Debug)]
pub struct Result {
    pub ok: bool,
    pub pattern: String,
    pub regex: bool,
    pub case_sensitive: bool,
    pub scanned_files: usize,
    pub skipped_binary: usize,
    pub skipped_large: usize,
    pub hit_count: usize,
    pub truncated: bool,
    pub hits: Vec<Hit>,
}

/// The Python pattern as a Rust regex, or None when only Python's engine reads it the same way.
pub fn compile(pattern: &str, regex: bool, case_sensitive: bool) -> Option<Regex> {
    let mut source = if regex { translate(pattern)? } else { regex::escape(pattern) };
    if !case_sensitive {
        source.insert_str(0, "(?i)");
    }
    Regex::new(&source).ok() // Python decides whether an odd pattern is valid at all, in its own words
}

/// A Python pattern in Rust's syntax with the same meaning on one line that still ends in its "\n"
/// (Python searched "text\n"): \w \d \s become Unicode classes, "$" matches at the end or before that
/// final newline. Anything Rust would read differently is refused: \b \B \A \Z \n \r, back-references,
/// negated classes inside [...], nested classes and the set operators && -- ~~ (literal in Python),
/// and letter escapes Python does not share. Look-around fails to compile in Rust and is refused so.
fn translate(pattern: &str) -> Option<String> {
    let chars: Vec<char> = pattern.chars().collect();
    let mut out = String::with_capacity(pattern.len() * 2);
    let mut in_class = false;
    let mut i = 0;
    while i < chars.len() {
        let c = chars[i];
        if c == '\\' && i + 1 < chars.len() {
            i += 1;
            let e = chars[i];
            match e {
                'w' if in_class => out.push_str(r"\p{L}\p{N}_"),
                'w' => out.push_str(r"[\p{L}\p{N}_]"),
                'W' if !in_class => out.push_str(r"[^\p{L}\p{N}_]"),
                'd' => out.push_str(r"\p{Nd}"),
                'D' if !in_class => out.push_str(r"\P{Nd}"),
                's' if in_class => out.push_str(r"\s\p{Z}\x{85}\x{1c}-\x{1f}"),
                's' => out.push_str(r"[\s\p{Z}\x{85}\x{1c}-\x{1f}]"),
                'S' if !in_class => out.push_str(r"[^\s\p{Z}\x{85}\x{1c}-\x{1f}]"),
                't' | 'f' | 'v' | 'a' => {
                    out.push('\\');
                    out.push(e);
                }
                'x' | 'u' | 'U' if chars.get(i + 1) != Some(&'{') => {
                    out.push('\\');
                    out.push(e);
                }
                _ if e.is_alphanumeric() => return None,
                '<' | '>' => out.push(e), // word boundaries in Rust, plain characters in Python
                _ if e.is_ascii_punctuation() => {
                    out.push('\\');
                    out.push(e);
                }
                _ => out.push_str(&regex::escape(&e.to_string())),
            }
        } else if c == '[' && !in_class {
            in_class = true;
            out.push('[');
            // "[]" and "[^]" start a class whose first member is "]"
            if chars.get(i + 1) == Some(&'^') {
                out.push('^');
                i += 1;
            }
            if chars.get(i + 1) == Some(&']') {
                out.push_str(r"\]");
                i += 1;
            }
        } else if in_class {
            match c {
                ']' => {
                    in_class = false;
                    out.push(']');
                }
                '[' => return None,
                '&' | '-' | '~' if chars.get(i + 1) == Some(&c) => return None,
                _ => out.push(c),
            }
        } else if c == '$' {
            out.push_str(r"(?:\n?\z)");
        } else {
            out.push(c);
        }
        i += 1;
    }
    Some(out)
}

enum Outcome {
    Text(Vec<(usize, String)>),
    Large,
    Binary,
    Gone,
}

/// A plain-text search that needs no regex: case-sensitive, or ASCII without case.
struct Literal {
    needle: Vec<u8>,
    fold: bool,
}

fn literal_of(req: &Request) -> Option<Literal> {
    if req.regex || req.pattern.is_empty() {
        return None;
    }
    if req.case_sensitive {
        return Some(Literal { needle: req.pattern.as_bytes().to_vec(), fold: false });
    }
    // Unicode case folding: the (?i) regex does it the way Python's re does.
    req.pattern.is_ascii().then(|| Literal { needle: req.pattern.to_ascii_lowercase().into_bytes(), fold: true })
}

/// Runs one file_search. Files are listed while they are scanned, and listing stops as soon as the
/// limits are reached, as Python's lazy rglob did.
pub fn search(req: &Request, re: &Regex) -> Result {
    let mut res = Result {
        ok: true,
        pattern: req.pattern.clone(),
        regex: req.regex,
        case_sensitive: req.case_sensitive,
        scanned_files: 0,
        skipped_binary: 0,
        skipped_large: 0,
        hit_count: 0,
        truncated: false,
        hits: Vec::new(),
    };
    let root = PathBuf::from(&req.workspace);
    let glob = Glob::new(&req.glob);
    let literal = literal_of(req);
    let finder = literal.as_ref().map(|lit| memmem::Finder::new(&lit.needle).into_owned());
    let mut files = files(&root, &glob);
    let mut size = FIRST_BATCH;
    loop {
        let batch: Vec<PathBuf> = files.by_ref().take(size).collect();
        if batch.is_empty() {
            break;
        }
        size = (size * 2).min(BATCH_SIZE);
        let outcomes: Vec<Outcome> =
            batch.par_iter().map(|path| scan(path, re, literal.as_ref(), finder.as_ref(), req.max_hits)).collect();
        for (path, outcome) in batch.iter().zip(outcomes) {
            if res.scanned_files >= req.max_files || res.hits.len() >= req.max_hits {
                return finish(res, req);
            }
            match outcome {
                Outcome::Gone => continue,
                Outcome::Large => res.skipped_large += 1,
                Outcome::Binary => res.skipped_binary += 1,
                Outcome::Text(hits) => {
                    res.scanned_files += 1;
                    let file = relative(&root, path);
                    for (line, text) in hits {
                        res.hits.push(Hit { file: file.clone(), line, text });
                        if res.hits.len() >= req.max_hits {
                            break;
                        }
                    }
                }
            }
        }
    }
    finish(res, req)
}

fn finish(mut res: Result, req: &Request) -> Result {
    res.hit_count = res.hits.len();
    res.truncated = res.hits.len() >= req.max_hits;
    res
}

fn relative(root: &Path, path: &Path) -> String {
    let rel = path.strip_prefix(root).unwrap_or(path).to_string_lossy();
    if cfg!(windows) { rel.replace('\\', "/") } else { rel.into_owned() }
}

/// Path.rglob(glob or "*") keeping files, in name order: every folder, hidden ones too, without
/// following links to folders; a link to a file counts as a file, as is_file() does.
fn files<'a>(root: &'a Path, glob: &'a Glob) -> impl Iterator<Item = PathBuf> + 'a {
    WalkDir::new(root)
        .min_depth(1)
        .follow_links(false)
        .sort_by_file_name()
        .into_iter()
        .filter_map(|entry| entry.ok())
        .filter(|entry| {
            let kind = entry.file_type();
            if kind.is_symlink() {
                std::fs::metadata(entry.path()).is_ok_and(|meta| meta.is_file())
            } else {
                kind.is_file()
            }
        })
        .filter(|entry| glob.matches(&relative(root, entry.path())))
        .map(walkdir::DirEntry::into_path)
}

fn scan(
    path: &Path,
    re: &Regex,
    literal: Option<&Literal>,
    finder: Option<&memmem::Finder>,
    max_hits: usize,
) -> Outcome {
    let Ok(meta) = std::fs::metadata(path) else { return Outcome::Gone };
    if meta.len() > MAX_FILE_BYTES {
        return Outcome::Large;
    }
    // is_binary_file treats an unreadable file as binary.
    let Ok(data) = std::fs::read(path) else { return Outcome::Binary };
    if memchr::memchr(0, &data[..data.len().min(PROBE_BYTES)]).is_some() {
        return Outcome::Binary;
    }
    let folded;
    let haystack: &[u8] = match literal {
        Some(lit) if lit.fold => {
            folded = data.to_ascii_lowercase();
            &folded
        }
        _ => &data,
    };
    if let Some(finder) = finder
        && finder.find(haystack).is_none()
    {
        return Outcome::Text(Vec::new()); // most files: one pass, no line work at all
    }
    let mut hits = Vec::new();
    let mut line_no = 0;
    let mut pos = 0;
    while pos < data.len() && hits.len() < max_hits {
        line_no += 1;
        let (end, next, terminated) = line_end(&data, pos);
        let matched = match finder {
            Some(finder) => finder.find(&haystack[pos..end]).is_some(),
            None => {
                let mut subject = String::from_utf8_lossy(&data[pos..end]).into_owned();
                if terminated {
                    subject.push('\n'); // Python matched the line with its newline still on it
                }
                re.is_match(&subject)
            }
        };
        if matched {
            let text: String = String::from_utf8_lossy(&data[pos..end]).chars().take(MAX_LINE_CHARS).collect();
            hits.push((line_no, text));
        }
        pos = next;
    }
    Outcome::Text(hits)
}

/// Where the line at `pos` ends, as Python's universal newlines read it ("\r\n", "\r" or "\n"): the end
/// of its text, where the next line starts, and whether it had an ending at all.
fn line_end(data: &[u8], pos: usize) -> (usize, usize, bool) {
    match memchr::memchr2(b'\r', b'\n', &data[pos..]) {
        None => (data.len(), data.len(), false),
        Some(i) => {
            let end = pos + i;
            if data[end] == b'\r' && data.get(end + 1) == Some(&b'\n') {
                (end, end + 2, true)
            } else {
                (end, end + 1, true)
            }
        }
    }
}

/// pathlib's rglob pattern: matched against the path's last segments, "**" spanning folders.
struct Glob {
    segments: Option<Vec<Option<Regex>>>, // None: everything; a None segment: "**"
}

impl Glob {
    fn new(pattern: &str) -> Self {
        let pattern = pattern.replace('\\', "/");
        let pattern = pattern.trim_matches('/');
        if matches!(pattern, "" | "*" | "**" | "**/*") {
            return Self { segments: None };
        }
        let segments = format!("**/{pattern}")
            .split('/')
            .map(|part| (part != "**").then(|| Regex::new(&format!("^{}$", fnmatch(part))).unwrap_or_else(|_| never())))
            .collect();
        Self { segments: Some(segments) }
    }

    fn matches(&self, rel: &str) -> bool {
        match &self.segments {
            None => true,
            Some(segments) => match_segments(segments, &rel.split('/').collect::<Vec<_>>()),
        }
    }
}

fn never() -> Regex {
    Regex::new(r"[^\s\S]").expect("a regex that matches nothing")
}

fn match_segments(pattern: &[Option<Regex>], parts: &[&str]) -> bool {
    match pattern.split_first() {
        None => parts.is_empty(),
        Some((None, rest)) => (0..=parts.len()).any(|skip| match_segments(rest, &parts[skip..])),
        Some((Some(re), rest)) => !parts.is_empty() && re.is_match(parts[0]) && match_segments(rest, &parts[1..]),
    }
}

/// One segment of a shell pattern, translated the way Python's fnmatch does.
fn fnmatch(segment: &str) -> String {
    let chars: Vec<char> = segment.chars().collect();
    let mut out = String::new();
    let mut i = 0;
    while i < chars.len() {
        match chars[i] {
            '*' => out.push_str(".*"),
            '?' => out.push('.'),
            '[' => {
                let mut j = i + 1;
                if chars.get(j) == Some(&'!') {
                    j += 1;
                }
                if chars.get(j) == Some(&']') {
                    j += 1;
                }
                while j < chars.len() && chars[j] != ']' {
                    j += 1;
                }
                if j >= chars.len() {
                    out.push_str(r"\[");
                } else {
                    let inner: String = chars[i + 1..j].iter().collect();
                    let mut class =
                        inner.replace('\\', r"\\").replace('[', r"\[").replace('&', r"\&").replace('~', r"\~");
                    if let Some(rest) = class.strip_prefix('!') {
                        class = format!("^{rest}");
                    } else if class.starts_with('^') {
                        class.insert(0, '\\');
                    }
                    out.push('[');
                    out.push_str(&class);
                    out.push(']');
                    i = j;
                }
            }
            c => out.push_str(&regex::escape(&c.to_string())),
        }
        i += 1;
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashMap;

    fn tree(files: &[(&str, &[u8])]) -> tempfile::TempDir {
        let root = tempfile::tempdir().unwrap();
        for (name, body) in files {
            let path = root.path().join(name);
            std::fs::create_dir_all(path.parent().unwrap()).unwrap();
            std::fs::write(path, body).unwrap();
        }
        root
    }

    fn run(root: &Path, pattern: &str, glob: &str, regex: bool, cs: bool, max_hits: usize, max_files: usize) -> Result {
        let re = compile(pattern, regex, cs).unwrap_or_else(|| panic!("compile {pattern:?}"));
        let req = Request {
            workspace: root.to_string_lossy().into_owned(),
            pattern: pattern.into(),
            glob: glob.into(),
            regex,
            case_sensitive: cs,
            max_hits,
            max_files,
        };
        search(&req, &re)
    }

    #[test]
    fn counts_skips_and_lines() {
        let long = format!("TODO {}\n", "x".repeat(500));
        let root = tree(&[
            ("a.py", b"import os\nTODO: satu\r\nx = 1\rtodo dua"),
            ("b/c.md", b"tidak ada\n"),
            ("bin.dat", b"TODO\x00binary"),
            (".hidden/h", b"TODO tersembunyi\n"),
            ("utf8.txt", b"caf\xe9 TODO\n"),
            ("deep/x/y.z", long.as_bytes()),
        ]);
        std::fs::write(root.path().join("huge.txt"), vec![b'a'; MAX_FILE_BYTES as usize + 1]).unwrap();
        let res = run(root.path(), "todo", "", false, false, 100, 100);
        assert_eq!((res.skipped_binary, res.skipped_large), (1, 1));
        let mut got: HashMap<&str, Vec<usize>> = HashMap::new();
        for hit in &res.hits {
            got.entry(hit.file.as_str()).or_default().push(hit.line);
        }
        assert_eq!(got["a.py"], vec![2, 4], "\\r\\n, \\r and \\n all end a line");
        assert_eq!(got[".hidden/h"].len(), 1, "hidden folders are searched, as rglob does");
        for hit in &res.hits {
            if hit.file == "utf8.txt" {
                assert_eq!(hit.text, "caf\u{fffd} TODO");
            }
            if hit.file == "deep/x/y.z" {
                assert_eq!(hit.text.chars().count(), MAX_LINE_CHARS);
            }
        }
    }

    #[test]
    fn limits_and_glob() {
        let mut files: Vec<(String, &[u8])> = Vec::new();
        for n in ["a", "b", "c", "d"] {
            files.push((format!("src/{n}.py"), b"hit\nhit\n"));
            files.push((format!("docs/{n}.md"), b"hit\n"));
        }
        let refs: Vec<(&str, &[u8])> = files.iter().map(|(n, b)| (n.as_str(), *b)).collect();
        let root = tree(&refs);
        let res = run(root.path(), "hit", "*.py", false, true, 100, 100);
        assert_eq!((res.hit_count, res.scanned_files), (8, 4));
        assert_eq!(run(root.path(), "hit", "src/*.py", false, true, 100, 100).hit_count, 8);
        let res = run(root.path(), "hit", "", false, true, 3, 100);
        assert!(res.hit_count == 3 && res.truncated && res.hits[0].file == "docs/a.md");
        let res = run(root.path(), "hit", "", false, true, 100, 2);
        assert!(res.scanned_files == 2 && !res.truncated);
    }

    // Python searched each line with its "\n" still on it, so "$", "\s" and "[^x]" see that newline.
    #[test]
    fn regex_means_what_pythons_means() {
        let root = tree(&[("f.txt", "abc\nkata akhir \nnaïve word\n123-45\nlast".as_bytes())]);
        let cases: [(&str, &[usize]); 6] = [
            (r"c$", &[1]),
            (r"\s$", &[1, 2, 3, 4]),
            (r"t$", &[5]),
            (r"^\w+ve", &[3]),
            (r"\d{3}-\d{2}", &[4]),
            (r"[^a-z]$", &[1, 2, 3, 4]),
        ];
        for (pattern, lines) in cases {
            let got: Vec<usize> =
                run(root.path(), pattern, "", true, true, 100, 100).hits.iter().map(|h| h.line).collect();
            assert_eq!(got, lines, "{pattern}");
        }
    }

    #[test]
    fn patterns_only_python_reads_the_same_way_are_refused() {
        for p in
            [r"\bword\b", r"(?=x)y", r"(a)\1", r"\Aabc", r"[\W]", r"(unclosed", r"[[:alpha:]]", r"[a&&b]", r"\p{L}"]
        {
            assert!(compile(p, true, false).is_none(), "{p} should go to Python");
        }
        assert!(compile(r"a.b(c)*", true, false).is_some());
        assert!(compile(r"\<tag\>", true, false).unwrap().is_match("<tag>"), "\\< is a plain < in Python");
        assert!(compile(r"[(\b", false, false).is_some(), "a literal search never needs Python");
    }
}
