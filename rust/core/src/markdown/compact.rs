//! brain/utils/markdown_compact.py: Markdown written back in fewer tokens without changing what it says,
//! from the markdown-it tokens (HTML on). Comments, remote and embedded images, badges, horizontal rules,
//! table padding, tracking parameters in links and repeated blank lines go; text, headings, lists, tables,
//! code, emphasis and link targets stay. `fit_markdown` then keeps every heading and the sections that
//! matter most for a size limit.

use super::{Attr, PARALLEL_FROM_BYTES, Token, inline_bytes, parse};
use crate::{pyre, pytext, pyurl};
use rayon::prelude::*;
use std::collections::HashSet;
use std::sync::OnceLock;

const MAX_INPUT_CHARS: usize = 2_000_000;

struct Patterns {
    alt: pyre::Regex,
    badge: pyre::Regex,
    tracking: pyre::Regex,
    word: pyre::Regex,
}

fn patterns() -> &'static Patterns {
    static PATTERNS: OnceLock<Patterns> = OnceLock::new();
    PATTERNS.get_or_init(|| {
        let re = |p: &str, flags: u32| pyre::Regex::new(p, flags).expect("markdown_compact pattern");
        Patterns {
            alt: re(r#"\balt=["']([^"']*)["']"#, pyre::IGNORECASE),
            badge: re(r"shields\.io|badge|travis-ci|codecov\.io|circleci\.com", pyre::IGNORECASE),
            tracking: re(r"^(utm_\w+|fbclid|gclid|mc_cid|mc_eid|ref_src)$", pyre::IGNORECASE),
            word: re(r"\w[\w.]{2,}", 0),
        }
    })
}

/// `_clean_url`: tracking parameters out of the query; `Err` where `urlsplit` raises.
fn clean_url(url: &str) -> Result<String, String> {
    let mut parts = pyurl::urlsplit(url)?;
    if parts.query.is_empty() {
        return Ok(url.to_string());
    }
    let tracking = &patterns().tracking;
    let kept: Vec<(String, String)> =
        pyurl::parse_qsl(&parts.query, true).into_iter().filter(|(k, _)| tracking.search(k).is_none()).collect();
    parts.query = pyurl::urlencode(&kept);
    Ok(pyurl::urlunsplit(&parts))
}

/// `_image`: a remote or embedded image is its alt text (a badge is nothing); a local one stays.
fn image(src: &str, alt: &str) -> String {
    if src.starts_with("http://") || src.starts_with("https://") || src.starts_with("data:") {
        return if patterns().badge.search(src).is_some() { String::new() } else { alt.to_string() };
    }
    format!("![{alt}]({src})")
}

/// `_COMMENT_RE.sub("", text)`, `<!--.*?-->` with DOTALL: each "<!--" to the first "-->" after it.
/// Without such a "-->", no later "<!--" has one either.
fn drop_comments(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut rest = text;
    while let Some(open) = rest.find("<!--") {
        let Some(close) = rest[open + 4..].find("-->") else { break };
        out.push_str(&rest[..open]);
        rest = &rest[open + 4 + close + 3..];
    }
    out.push_str(rest);
    out
}

/// `_IMG_TAG_RE` (`<img\b[^>]*>`, IGNORECASE) at byte `at`, where `text[at..]` starts with '<': the
/// match's end. Under IGNORECASE `i` also matches 'İ' and 'ı'; `\b` after the `g` means no `\w` follows.
fn img_tag_end(text: &str, at: usize) -> Option<usize> {
    let mut chars = text[at + 1..].char_indices();
    let mut next = || chars.next().map(|(_, c)| c);
    let name = matches!(next()?, 'I' | 'i' | '\u{130}' | '\u{131}')
        && matches!(next()?, 'M' | 'm')
        && matches!(next()?, 'G' | 'g');
    if !name {
        return None;
    }
    let after = at + 1 + text[at + 1..].char_indices().nth(3).map_or(text.len() - at - 1, |(i, _)| i);
    if text[after..].chars().next().is_some_and(pytext::is_word) {
        return None;
    }
    text[after..].find('>').map(|close| after + close + 1)
}

/// `_IMG_TAG_RE.sub(alt, text)`: each image tag becomes its alt text (`_ALT_RE`).
fn images_to_alt(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut done = 0;
    let mut from = 0;
    while let Some(open) = text[from..].find('<').map(|i| from + i) {
        match img_tag_end(text, open) {
            Some(end) => {
                let tag = &text[open..end];
                out.push_str(&text[done..open]);
                let alt = patterns().alt.search(tag).and_then(|m| m.group(&tag.chars().collect::<Vec<_>>(), 1));
                out.push_str(&alt.unwrap_or_default());
                done = end;
                from = end;
            }
            None => from = open + 1,
        }
    }
    out.push_str(&text[done..]);
    out
}

/// `_TAG_RE.sub("", text)`, `<[^>]+>`: a '<' to the first '>' after it, with something in between.
fn drop_tags(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut rest = text;
    while let Some(open) = rest.find('<') {
        let after = &rest[open + 1..];
        match after.find('>') {
            None => break,
            Some(0) => {
                out.push_str(&rest[..=open]);
                rest = after;
            }
            Some(close) => {
                out.push_str(&rest[..open]);
                rest = &after[close + 1..];
            }
        }
    }
    out.push_str(rest);
    out
}

/// `_html`: only comments and images go; other tags may be text, as in List<String>.
fn html(markup: &str) -> String {
    images_to_alt(&drop_comments(markup))
}

fn attr_text(token: &Token, name: &str) -> String {
    token.attr(name).map(Attr::text).unwrap_or_default()
}

/// `text.strip()` without a copy when there is nothing to strip.
fn stripped(text: String) -> String {
    let kept = pytext::strip(&text);
    if kept.len() == text.len() { text } else { kept.to_string() }
}

/// `_inline`: an inline token's children written back (Python joins a list; one buffer here, a link's
/// label being everything written since its `link_open`).
fn inline(token: &Token) -> Result<String, String> {
    let mut out = String::with_capacity(token.content.len());
    let mut links: Vec<(String, usize)> = Vec::new();
    for child in token.children.as_deref().unwrap_or(&[]) {
        match child.kind {
            "text" => out.push_str(&child.content),
            "code_inline" => {
                out.push_str(&child.markup);
                out.push_str(&child.content);
                out.push_str(&child.markup);
            }
            "softbreak" => out.push(' '),
            "hardbreak" => out.push('\n'),
            "image" => out.push_str(&image(&attr_text(child, "src"), &child.content)),
            "html_inline" => out.push_str(&html(&child.content)),
            "link_open" => links.push((attr_text(child, "href"), out.len())),
            "link_close" if !links.is_empty() => {
                let (href, start) = links.pop().expect("checked");
                let label = out.split_off(start);
                if !label.is_empty() && !href.is_empty() && href != label {
                    out.push_str(&format!("[{label}]({})", clean_url(&href)?));
                } else {
                    out.push_str(&label);
                }
            }
            // Emphasis markers stay: dropping them would turn a*b*c into abc.
            _ if !child.markup.is_empty() => out.push_str(&child.markup),
            _ => {}
        }
    }
    Ok(stripped(out))
}

/// Python's `lines` list, kept as the text `"\n".join(lines)` makes of it.
#[derive(Default)]
struct Lines {
    text: String,
    count: usize,
    last_empty: bool,
}

impl Lines {
    /// `lines.append("".join(parts))`.
    fn push(&mut self, parts: &[&str]) {
        if self.count > 0 {
            self.text.push('\n');
        }
        let before = self.text.len();
        for part in parts {
            self.text.push_str(part);
        }
        self.last_empty = self.text.len() == before;
        self.count += 1;
    }
}

/// The lines written so far, with the prefix of every open block quote and list item (joined once per
/// change, not once per line) and the marker the next line of a new list item starts with.
#[derive(Default)]
struct Writer {
    lines: Lines,
    prefixes: Vec<String>,
    prefix: String,
    outer_prefix: String,
    pending: Vec<String>,
}

impl Writer {
    fn push_prefix(&mut self, prefix: String) {
        self.prefixes.push(prefix);
        self.joined();
    }

    fn pop_prefix(&mut self) {
        self.prefixes.pop();
        self.joined();
    }

    fn joined(&mut self) {
        self.prefix = self.prefixes.concat();
        self.outer_prefix = self.prefixes[..self.prefixes.len().saturating_sub(1)].concat();
    }

    fn emit(&mut self, text: &str) {
        match self.pending.pop() {
            Some(marker) => self.lines.push(&[&self.outer_prefix, &marker, text]),
            None => self.lines.push(&[&self.prefix, text]),
        }
    }

    /// Blank lines inside code are appended directly, so they are never merged.
    fn blank(&mut self) {
        if self.lines.count > 0 && !self.lines.last_empty {
            self.lines.push(&[]);
        }
    }

    fn emit_block(&mut self, text: &str) {
        for line in text.split('\n') {
            self.emit(line);
        }
    }
}

/// `_render(tokens)`.
fn render(tokens: &[Token]) -> Result<String, String> {
    // A big document's inline tokens are written back first, on every core, and taken in order below,
    // so the first link urlsplit refuses is still the one reported.
    let mut written: Vec<Option<Result<String, String>>> = if inline_bytes(tokens) >= PARALLEL_FROM_BYTES {
        tokens.par_iter().map(|t| (t.kind == "inline").then(|| inline(t))).collect()
    } else {
        Vec::new()
    };
    let mut write_back =
        |index: usize| written.get_mut(index).and_then(Option::take).unwrap_or_else(|| inline(&tokens[index]));
    let mut w = Writer::default();
    let mut counters: Vec<Option<i64>> = Vec::new();
    let mut cells: Vec<String> = Vec::new();
    for (index, token) in tokens.iter().enumerate() {
        let following = tokens.get(index + 1);
        match token.kind {
            "heading_open" if following.is_some() => {
                w.blank();
                let level = token.tag[1..].parse::<usize>().unwrap_or(1);
                let text = write_back(index + 1)?;
                w.emit(&format!("{} {text}", "#".repeat(level)));
            }
            "paragraph_open" if following.is_some() => {
                let text = write_back(index + 1)?;
                if !text.is_empty() {
                    w.emit_block(&text);
                }
            }
            "paragraph_close" if !token.hidden => w.blank(),
            "fence" | "code_block" => {
                let fence = if token.markup.is_empty() { "```" } else { token.markup.as_str() };
                let language =
                    if token.info.is_empty() { "" } else { pytext::strip(&token.info).split(' ').next().unwrap_or("") };
                w.emit(&format!("{fence}{language}"));
                for line in token.content.trim_end_matches('\n').split('\n') {
                    w.lines.push(&[&w.prefix, line]);
                }
                w.lines.push(&[&w.prefix, fence]);
                w.blank();
            }
            "html_block" => {
                let markup = html(&token.content);
                let markup = pytext::strip(&markup);
                if !pytext::strip(&drop_tags(markup)).is_empty() {
                    w.emit_block(markup);
                    w.blank();
                }
            }
            "blockquote_open" => w.push_prefix("> ".into()),
            "blockquote_close" => w.pop_prefix(),
            "bullet_list_open" => counters.push(None),
            "ordered_list_open" => {
                // `int(token.attrGet("start") or 1)`: a start of 0 reads as missing.
                let start = match token.attr("start") {
                    Some(Attr::Int(n)) if *n != 0 => *n,
                    _ => 1,
                };
                counters.push(Some(start));
            }
            "bullet_list_close" | "ordered_list_close" => {
                counters.pop();
                if counters.is_empty() {
                    w.blank();
                }
            }
            "list_item_open" => {
                let number = counters.last().copied().flatten();
                let marker = match number {
                    None => "- ".to_string(),
                    Some(n) => format!("{n}. "),
                };
                if let (Some(n), Some(last)) = (number, counters.last_mut()) {
                    *last = Some(n + 1);
                }
                w.push_prefix(" ".repeat(marker.chars().count()));
                w.pending.push(marker);
            }
            "list_item_close" => {
                w.pop_prefix();
                w.pending.pop();
            }
            "th_open" | "td_open" if following.is_some() => cells.push(write_back(index + 1)?),
            "tr_close" => {
                w.emit(&format!("|{}|", cells.join("|")));
                let count = cells.len();
                cells.clear();
                if following.is_some_and(|f| f.kind == "thead_close") {
                    w.emit(&format!("|{}", "-|".repeat(count)));
                }
            }
            "table_close" => w.blank(),
            _ => {}
        }
    }
    Ok(stripped(w.lines.text))
}

/// `_FRONT_MATTER_RE` (`\A---\n.*?\n---\n`, DOTALL): the front matter's length in bytes.
fn front_matter(text: &str) -> usize {
    match text.strip_prefix("---\n") {
        Some(rest) => rest.find("\n---\n").map_or(0, |i| 4 + i + 5),
        None => 0,
    }
}

/// `compact_markdown(text)`: the same content in fewer tokens, never longer; with the reason when the
/// renderer gave up and the text came back as it was.
pub fn compact_markdown(text: &str) -> (String, Option<String>) {
    let length = text.chars().count();
    if pytext::strip(text).is_empty() || length > MAX_INPUT_CHARS {
        return (text.to_string(), None);
    }
    let split = front_matter(text);
    let (front, body) = text.split_at(split);
    let tokens = parse(body, true);
    let written = render(&tokens);
    if inline_bytes(&tokens) >= PARALLEL_FROM_BYTES {
        // Freeing tens of thousands of tokens is the caller's wait for nothing: a pool thread does it.
        rayon::spawn(move || drop(tokens));
    }
    match written {
        Ok(rendered) => {
            let compacted = if front.is_empty() { rendered } else { format!("{front}{rendered}") };
            if compacted.chars().count() < length { (compacted, None) } else { (text.to_string(), None) }
        }
        Err(reason) => (text.to_string(), Some(reason)),
    }
}

/// `text[:limit]` with Python's slice rules for a negative limit.
fn head(text: &str, limit: i64) -> String {
    let n = text.chars().count() as i64;
    let end = if limit < 0 { (n + limit).max(0) } else { limit.min(n) };
    text.chars().take(end as usize).collect()
}

/// `^#{1,6} `.
fn is_heading_line(line: &str) -> bool {
    let hashes = line.bytes().take_while(|&b| b == b'#').count();
    (1..=6).contains(&hashes) && line.as_bytes().get(hashes) == Some(&b' ')
}

fn words(text: &str) -> HashSet<String> {
    patterns().word.findall(&pytext::lower(text)).into_iter().filter_map(|g| g.into_iter().next()).collect()
}

/// `fit_markdown(text, limit, query)`: compacted, then every heading and the sections that matter most.
pub fn fit_markdown(text: &str, limit: i64, query: &str) -> (String, Option<String>) {
    let (compacted, warning) = compact_markdown(text);
    let length = compacted.chars().count() as i64;
    if length <= limit {
        return (compacted, warning);
    }
    let mut sections: Vec<Vec<&str>> = vec![Vec::new()];
    let mut in_fence = false;
    for line in compacted.split('\n') {
        let lead = line.trim_start_matches(pytext::is_space);
        if lead.starts_with("```") || lead.starts_with("~~~") {
            in_fence = !in_fence;
        }
        if !in_fence && is_heading_line(line) {
            sections.push(Vec::new());
        }
        sections.last_mut().expect("never empty").push(line);
    }
    if sections.len() < 3 {
        let omitted = length - limit;
        return (format!("{}\n[... {omitted} karakter dilewati]", head(&compacted, limit)), warning);
    }
    let wanted = words(query);
    let bodies: Vec<String> = sections.iter().map(|s| s.join("\n")).collect();
    let headings: i64 = sections.iter().filter_map(|s| s.first()).map(|h| h.chars().count() as i64 + 1).sum();
    let mut remaining = (limit - headings).max(0);
    let scores: Vec<usize> = bodies.iter().map(|b| words(b).intersection(&wanted).count()).collect();
    let mut order: Vec<usize> = (0..bodies.len()).collect();
    // Earlier sections win ties, because documents usually open with the summary.
    order.sort_by_key(|&i| (std::cmp::Reverse(scores[i]), i));
    let mut kept = vec![false; bodies.len()];
    for index in order {
        let size = bodies[index].chars().count() as i64;
        if size <= remaining {
            kept[index] = true;
            remaining -= size;
        }
    }
    let mut parts: Vec<String> = Vec::new();
    for (index, section) in sections.iter().enumerate() {
        if kept[index] {
            parts.push(bodies[index].clone());
        } else if let Some(first) = section.first() {
            let skipped = bodies[index].chars().count() as i64 - first.chars().count() as i64;
            parts.push(if skipped > 0 {
                format!("{first}\n[... {skipped} karakter dilewati]")
            } else {
                first.to_string()
            });
        }
    }
    (parts.join("\n"), warning)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tracking_parameters_go_and_the_query_is_written_as_urllib_writes_it() {
        assert_eq!(
            clean_url("https://a.id/p?utm_source=x&id=7&q=kopi+susu#s").unwrap(),
            "https://a.id/p?id=7&q=kopi+susu#s"
        );
        assert_eq!(clean_url("https://a.id/p?fbclid=1").unwrap(), "https://a.id/p");
        assert_eq!(clean_url("HTTPS://a.id/p?a=%2F&b").unwrap(), "https://a.id/p?a=%2F&b=");
        assert_eq!(clean_url("https://a.id/plain").unwrap(), "https://a.id/plain");
    }

    #[test]
    fn comments_images_and_tags_go_as_the_python_patterns_take_them() {
        assert_eq!(drop_comments("a<!-- x -->b<!-->c-->d<!-- open"), "abd<!-- open");
        assert_eq!(drop_comments("<!---->x<!--a--><!--"), "x<!--");
        assert_eq!(images_to_alt("<p><IMG src=a alt='Logo'></p><img>x"), "<p>Logo</p>x");
        assert_eq!(
            images_to_alt("<imgx><img_ a><\u{130}mg alt=\"T\"><img\u{b2}><img-a><img"),
            "<imgx><img_ a>T<img\u{b2}><img"
        );
        assert_eq!(drop_tags("a<b>c<>d<<e>f<g"), "ac<>df<g");
    }

    #[test]
    fn a_document_keeps_its_content_in_fewer_characters() {
        let text = "# Judul\n\n\n\nTeks  dengan [tautan](https://a.id?utm_medium=x).\n\n---\n\n| a | b |\n|---|---|\n| 1 | 2 |\n";
        assert_eq!(compact_markdown(text).0, "# Judul\nTeks  dengan [tautan](https://a.id).\n\n|a|b|\n|-|-|\n|1|2|");
        assert_eq!(front_matter("---\nname: x\n---\nbody"), 16);
        assert_eq!(front_matter("---\n---\n"), 0);
    }
}
