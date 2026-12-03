//! Port of skills/sections.py: a long guide arrives as its introduction and a table of its `##`
//! sections, each with the `load_skill(..., section=...)` call that opens it.
//!
//! Headings are found exactly as `re.compile(r"^(#{2,3})\s+(.+?)\s*$", re.MULTILINE).finditer` found
//! them, backtracking included (so `\s+` may cross a line break, as it did), with Python's `\s`.

use crate::pytext;

const INTRO_MAX: usize = 5_000;

/// A heading match: where it starts and ends (characters), its level, its title.
#[derive(Clone, Debug, PartialEq)]
pub struct Heading {
    pub start: usize,
    pub end: usize,
    pub level: usize,
    pub title: String,
}

/// `\s*$` from `e`: where the match ends (greedy), or None.
fn rest_of_line(chars: &[char], e: usize) -> Option<usize> {
    let mut run_end = e;
    while run_end < chars.len() && pytext::is_space(chars[run_end]) {
        run_end += 1;
    }
    if run_end == chars.len() {
        return Some(run_end);
    }
    (e..run_end).rev().find(|&j| chars[j] == '\n')
}

/// The heading that starts at line start `p`, if any.
fn heading_at(chars: &[char], p: usize) -> Option<Heading> {
    let hashes = chars[p..].iter().take_while(|&&c| c == '#').count();
    for level in (2..=hashes.min(3)).rev() {
        let q = p + level;
        let mut r_max = q;
        while r_max < chars.len() && pytext::is_space(chars[r_max]) {
            r_max += 1;
        }
        if r_max == q {
            continue; // \s+ needs one
        }
        for r in (q + 1..=r_max).rev() {
            let mut e = r;
            while e < chars.len() && chars[e] != '\n' {
                e += 1;
                if let Some(end) = rest_of_line(chars, e) {
                    return Some(Heading { start: p, end, level, title: chars[r..e].iter().collect() });
                }
            }
        }
    }
    None
}

/// Every heading of level 2 or 3, in order, as `finditer` returned them.
pub fn all_headings(body: &str) -> Vec<Heading> {
    let chars: Vec<char> = body.chars().collect();
    let mut found = Vec::new();
    let mut i = 0;
    while i < chars.len() {
        if (i == 0 || chars[i - 1] == '\n')
            && chars[i] == '#'
            && let Some(h) = heading_at(&chars, i)
        {
            i = h.end.max(i + 1);
            found.push(h);
            continue;
        }
        i += 1;
    }
    found
}

/// Titles of the `##` sections.
pub fn headings(body: &str) -> Vec<String> {
    all_headings(body).into_iter().filter(|h| h.level == 2).map(|h| h.title).collect()
}

/// `int(os.getenv("SKILL_SECTION_CHARS") or 12000)`, at least 2,000.
pub fn threshold() -> usize {
    let raw = std::env::var("SKILL_SECTION_CHARS").unwrap_or_default();
    if raw.is_empty() {
        return 12_000;
    }
    match python_int(&raw) {
        Some(n) => n.max(2_000) as usize,
        None => 12_000,
    }
}

/// Python's `int(text)` for a decimal: spaces around, a sign, single underscores between digits.
fn python_int(text: &str) -> Option<i64> {
    let t = pytext::strip(text);
    let (negative, digits) = match t.strip_prefix('-') {
        Some(rest) => (true, rest),
        None => (false, t.strip_prefix('+').unwrap_or(t)),
    };
    if digits.is_empty() || digits.starts_with('_') || digits.ends_with('_') || digits.contains("__") {
        return None;
    }
    let mut n: i64 = 0;
    for c in digits.chars().filter(|&c| c != '_') {
        n = n.checked_mul(10)?.checked_add(c.to_digit(10)? as i64)?;
    }
    Some(if negative { -n } else { n })
}

fn take(chars: &[char], n: usize) -> String {
    chars[..n.min(chars.len())].iter().collect()
}

/// `{n:,}`: thousands separated by commas.
fn grouped(n: usize) -> String {
    let digits = n.to_string();
    let mut out = String::new();
    for (i, c) in digits.chars().enumerate() {
        if i > 0 && (digits.len() - i).is_multiple_of(3) {
            out.push(',');
        }
        out.push(c);
    }
    out
}

/// The guide itself when it is small; else its introduction and the sections to open.
pub fn outline(name: &str, body: &str) -> String {
    let chars: Vec<char> = body.chars().collect();
    let limit = threshold();
    if chars.len() <= limit {
        return body.to_string();
    }
    let all = all_headings(body);
    let titles: Vec<&str> = all.iter().filter(|h| h.level == 2).map(|h| h.title.as_str()).collect();
    if titles.is_empty() {
        return format!("{}\n\n[... guide continues: load_skill(name=\"{name}\") for all of it]", take(&chars, limit));
    }
    let mut intro = match all.first() {
        Some(first) => pytext::strip(&take(&chars, first.start)).to_string(),
        None => String::new(),
    };
    let intro_chars: Vec<char> = intro.chars().collect();
    if intro_chars.len() > INTRO_MAX {
        let head = take(&intro_chars, INTRO_MAX);
        let kept = head.rsplit_once('\n').map_or(head.as_str(), |(before, _)| before).to_string();
        intro = format!("{kept}\n[...]");
    }
    let table: Vec<String> =
        titles.iter().map(|t| format!("- {t}: load_skill(name=\"{name}\", section=\"{t}\")")).collect();
    format!(
        "{intro}\n\n[GUIDE OUTLINE: this guide is long ({} characters). Open only the sections this request needs:]\n{}",
        grouped(chars.len()),
        table.join("\n")
    )
}

/// `" ".join(text.lower().split())`
fn squashed(text: &str) -> String {
    pytext::split(&text.to_lowercase()).collect::<Vec<_>>().join(" ")
}

/// The `##` section whose title starts with `wanted` (case and spacing ignored), up to the next `##`.
pub fn section(body: &str, wanted: &str) -> Option<String> {
    let key = squashed(wanted);
    let chars: Vec<char> = body.chars().collect();
    let level2: Vec<Heading> = all_headings(body).into_iter().filter(|h| h.level == 2).collect();
    for (i, h) in level2.iter().enumerate() {
        if squashed(&h.title).starts_with(&key) {
            let end = level2.get(i + 1).map_or(chars.len(), |next| next.start);
            let part: String = chars[h.start..end].iter().collect();
            return Some(pytext::strip(&part).to_string());
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn finds_headings_like_the_regex() {
        assert_eq!(headings("intro\n## Pakai  \n### Rinci\n## Akhir\n####x\n#### y\n"), ["Pakai", "Akhir"]);
        assert_eq!(headings("##\nJudul di baris baru\n"), ["Judul di baris baru"]);
        assert_eq!(headings("##  "), [" "]);
        assert_eq!(headings("#  satu\n##judul"), Vec::<String>::new());
    }

    #[test]
    fn sections_and_outline() {
        let body = format!("Pembuka\n\n## Usage\nisi\n### Detail\nlagi\n## Lain\n{}", "x".repeat(13_000));
        assert_eq!(section(&body, "  USAGE ").unwrap(), "## Usage\nisi\n### Detail\nlagi");
        assert!(section(&body, "missing").is_none());
        let out = outline("big", &body);
        assert!(out.starts_with("Pembuka\n\n[GUIDE OUTLINE: this guide is long (13,"));
        assert!(out.ends_with("- Lain: load_skill(name=\"big\", section=\"Lain\")"));
        assert_eq!(outline("small", "## A\nshort"), "## A\nshort");
        assert_eq!(python_int(" 1_000 "), Some(1000));
        assert_eq!(python_int("1__0"), None);
        assert_eq!(grouped(1234567), "1,234,567");
    }
}
