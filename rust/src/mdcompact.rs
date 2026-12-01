//! Markdown made smaller without changing what it says, ported from brain/utils/markdown_compact.py
//! (`_render` and `_inline`). Python parses with markdown-it (CommonMark, HTML on, tables and
//! strikethrough); this reads the same document with pulldown-cmark and writes it back the same way:
//! comments, remote images, badges, rules, table padding and tracking parameters go; text, headings,
//! lists, tables, code and link targets stay. The Python side keeps the front matter, the size limit
//! and the "never longer" check.

use std::ops::Range;
use std::sync::OnceLock;

use pulldown_cmark::{CodeBlockKind, Event, HeadingLevel, LinkType, Options, Parser, Tag, TagEnd};
use regex::Regex;

struct Patterns {
    comment: Regex,
    img_tag: Regex,
    alt: Regex,
    tag: Regex,
    badge: Regex,
    tracking: Regex,
}

fn patterns() -> &'static Patterns {
    static PATTERNS: OnceLock<Patterns> = OnceLock::new();
    PATTERNS.get_or_init(|| Patterns {
        comment: Regex::new(r"(?s)<!--.*?-->").expect("valid"),
        img_tag: Regex::new(r"(?i)<img\b[^>]*>").expect("valid"),
        alt: Regex::new(r#"(?i)\balt=["']([^"']*)["']"#).expect("valid"),
        tag: Regex::new(r"<[^>]+>").expect("valid"),
        badge: Regex::new(r"(?i)shields\.io|badge|travis-ci|codecov\.io|circleci\.com").expect("valid"),
        tracking: Regex::new(r"(?i)^(utm_\w+|fbclid|gclid|mc_cid|mc_eid|ref_src)$").expect("valid"),
    })
}

/// `_html`: only comments and images go; other tags may be text, as in List<String>.
fn html(markup: &str) -> String {
    let p = patterns();
    let without_comments = p.comment.replace_all(markup, "");
    p.img_tag
        .replace_all(&without_comments, |caps: &regex::Captures| {
            p.alt.captures(&caps[0]).map(|alt| alt[1].to_string()).unwrap_or_default()
        })
        .into_owned()
}

/// `_image`: a remote or embedded image becomes its alt text (a badge nothing); a local one stays.
fn image(src: &str, alt: &str) -> String {
    if src.starts_with("http://") || src.starts_with("https://") || src.starts_with("data:") {
        return if patterns().badge.is_match(src) { String::new() } else { alt.to_string() };
    }
    format!("![{alt}]({src})")
}

// ── URLs as markdown-it and Python's urllib write them ──────────────────────────────────────────

/// markdown-it's `validateLink`: these schemes are not links at all (an image may be a data: picture).
fn valid_link(url: &str) -> bool {
    let lower = url.trim().to_lowercase();
    let bad = ["vbscript:", "javascript:", "file:", "data:"].iter().any(|p| lower.starts_with(p));
    let good_data = ["data:image/gif;", "data:image/png;", "data:image/jpeg;", "data:image/webp;"]
        .iter()
        .any(|p| lower.starts_with(p));
    !bad || good_data
}

/// mdurl's `encode` as markdown-it's `normalizeLink` calls it: ASCII outside the safe set and every
/// non-ASCII character percent-encoded, escapes already there kept.
fn normalize_link(url: &str) -> String {
    const SAFE: &str = ";/?:@&=+$,-_.!~*'()#";
    let chars: Vec<char> = url.chars().collect();
    let mut out = String::with_capacity(url.len());
    let mut i = 0;
    while i < chars.len() {
        let c = chars[i];
        if c == '%' && i + 2 < chars.len() && chars[i + 1].is_ascii_hexdigit() && chars[i + 2].is_ascii_hexdigit() {
            out.extend(&chars[i..i + 3]);
            i += 3;
            continue;
        }
        if c.is_ascii_alphanumeric() || SAFE.contains(c) {
            out.push(c);
        } else {
            let mut buf = [0u8; 4];
            for byte in c.encode_utf8(&mut buf).bytes() {
                out.push_str(&format!("%{byte:02X}"));
            }
        }
        i += 1;
    }
    out
}

/// `urllib.parse.unquote(text.replace("+", " "))`, invalid UTF-8 replaced.
fn unquote_plus(text: &str) -> String {
    let bytes = text.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        match bytes[i] {
            b'+' => out.push(b' '),
            b'%' if i + 2 < bytes.len() => {
                let hex = std::str::from_utf8(&bytes[i + 1..i + 3]).ok().and_then(|h| u8::from_str_radix(h, 16).ok());
                match hex {
                    Some(value) => {
                        out.push(value);
                        i += 3;
                        continue;
                    }
                    None => out.push(b'%'),
                }
            }
            other => out.push(other),
        }
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

/// `urllib.parse.quote_plus(text, safe="")`.
fn quote_plus(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for byte in text.bytes() {
        match byte {
            b' ' => out.push('+'),
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'_' | b'.' | b'-' | b'~' => out.push(byte as char),
            _ => out.push_str(&format!("%{byte:02X}")),
        }
    }
    out
}

const USES_NETLOC: [&str; 26] = [
    "", "ftp", "http", "gopher", "nntp", "telnet", "imap", "wais", "file", "mms", "https", "shttp", "snews",
    "prospero", "rtsp", "rtsps", "rtspu", "rsync", "svn", "svn+ssh", "sftp", "nfs", "git", "git+ssh", "ws", "wss",
];

/// `_clean_url`: tracking parameters out of the query, the rest written back as urllib writes it.
fn clean_url(url: &str) -> String {
    // urlsplit: unsafe bytes out, leading controls and spaces out, then scheme, netloc, fragment, query.
    let cleaned: String = url.chars().filter(|c| !matches!(c, '\t' | '\r' | '\n')).collect();
    let mut rest = cleaned.trim_start_matches(|c: char| c <= ' ');
    let mut scheme = String::new();
    if let Some(colon) = rest.find(':') {
        let head = &rest[..colon];
        let first_ok = head.chars().next().is_some_and(|c| c.is_ascii_alphabetic());
        if colon > 0 && first_ok && head.chars().all(|c| c.is_ascii_alphanumeric() || "+-.".contains(c)) {
            scheme = head.to_ascii_lowercase();
            rest = &rest[colon + 1..];
        }
    }
    let mut netloc = "";
    if let Some(after) = rest.strip_prefix("//") {
        let end = after.find(['/', '?', '#']).unwrap_or(after.len());
        netloc = &after[..end];
        rest = &after[end..];
    }
    let (rest, fragment) = rest.split_once('#').unwrap_or((rest, ""));
    let Some((path, query)) = rest.split_once('?') else { return url.to_string() };
    if query.is_empty() {
        return url.to_string();
    }
    let tracking = &patterns().tracking;
    let kept: Vec<String> = query
        .split('&')
        .filter(|piece| !piece.is_empty())
        .map(|piece| {
            let (name, value) = piece.split_once('=').unwrap_or((piece, ""));
            (unquote_plus(name), unquote_plus(value))
        })
        .filter(|(name, _)| !tracking.is_match(name))
        .map(|(name, value)| format!("{}={}", quote_plus(&name), quote_plus(&value)))
        .collect();
    let query = kept.join("&");
    // urlunsplit
    let mut out = path.to_string();
    if !netloc.is_empty() {
        if !out.is_empty() && !out.starts_with('/') {
            out.insert(0, '/');
        }
        out = format!("//{netloc}{out}");
    } else if out.starts_with("//")
        || (!scheme.is_empty() && USES_NETLOC.contains(&scheme.as_str()) && (out.is_empty() || out.starts_with('/')))
    {
        out = format!("//{out}");
    }
    if !scheme.is_empty() {
        out = format!("{scheme}:{out}");
    }
    if !query.is_empty() {
        out = format!("{out}?{query}");
    }
    if !fragment.is_empty() {
        out = format!("{out}#{fragment}");
    }
    out
}

// ── the renderer ────────────────────────────────────────────────────────────────────────────────

/// One inline run being written (`_inline`): pieces, and the links still open.
#[derive(Default)]
struct Inline {
    out: Vec<String>,
    links: Vec<(Option<String>, usize, Range<usize>)>,
    /// Emphasis, strong and strikethrough markers still open, as written in the source.
    marks: Vec<String>,
    /// Inside an image: its alt is the label's source, so the events inside it are skipped.
    image_depth: usize,
}

impl Inline {
    fn text(self) -> String {
        self.out.concat().trim().to_string()
    }
}

struct Renderer<'a> {
    source: &'a str,
    lines: Vec<String>,
    prefixes: Vec<String>,
    counters: Vec<Option<u64>>,
    pending: Vec<String>,
    cells: Vec<String>,
    /// What the current inline run belongs to.
    inline: Option<Inline>,
    owner: Owner,
    heading: usize,
    code: Option<(String, String, String)>,
    html_block: Option<String>,
}

#[derive(Clone, Copy, PartialEq)]
enum Owner {
    None,
    Paragraph,
    Heading,
    Cell,
    /// Text straight inside a list item of a tight list: markdown-it's hidden paragraph.
    Loose,
}

impl<'a> Renderer<'a> {
    fn new(source: &'a str) -> Self {
        Self {
            source,
            lines: Vec::new(),
            prefixes: Vec::new(),
            counters: Vec::new(),
            pending: Vec::new(),
            cells: Vec::new(),
            inline: None,
            owner: Owner::None,
            heading: 0,
            code: None,
            html_block: None,
        }
    }

    fn emit(&mut self, text: &str) {
        let prefix = match self.pending.pop() {
            Some(marker) => {
                let outer = self.prefixes.len().saturating_sub(1);
                format!("{}{}", self.prefixes[..outer].concat(), marker)
            }
            None => self.prefixes.concat(),
        };
        self.lines.push(prefix + text);
    }

    fn blank(&mut self) {
        if self.lines.last().is_some_and(|line| !line.is_empty()) {
            self.lines.push(String::new());
        }
    }

    fn emit_block(&mut self, text: &str) {
        for line in text.split('\n') {
            self.emit(line);
        }
    }

    /// The source of a construct starting at `range`, for the markers pulldown does not report.
    fn slice(&self, range: &Range<usize>) -> &'a str {
        self.source.get(range.clone()).unwrap_or("")
    }

    fn start_inline(&mut self, owner: Owner) {
        self.inline = Some(Inline::default());
        self.owner = owner;
    }

    /// A tight list item's text ends where the next block starts.
    fn flush_loose(&mut self) {
        if self.owner == Owner::Loose {
            let text = self.inline.take().map(Inline::text).unwrap_or_default();
            self.owner = Owner::None;
            if !text.is_empty() {
                self.emit_block(&text);
            }
        }
    }

    fn push_inline(&mut self, piece: String) {
        if self.inline.is_none() {
            // Text outside a paragraph: a tight list item's (hidden) paragraph.
            self.start_inline(Owner::Loose);
        }
        if let Some(run) = self.inline.as_mut().filter(|run| run.image_depth == 0) {
            run.out.push(piece);
        }
    }

    fn event(&mut self, event: Event<'a>, range: Range<usize>) {
        if let Some((_, _, body)) = self.code.as_mut() {
            match event {
                Event::Text(text) => body.push_str(&text),
                Event::End(TagEnd::CodeBlock) => self.end_code(),
                _ => {}
            }
            return;
        }
        if let Some(body) = self.html_block.as_mut() {
            match event {
                Event::Html(text) | Event::Text(text) => body.push_str(&text),
                Event::End(TagEnd::HtmlBlock) => {
                    let body = self.html_block.take().unwrap_or_default();
                    let markup = html(&body).trim().to_string();
                    if !patterns().tag.replace_all(&markup, "").trim().is_empty() {
                        self.emit_block(&markup);
                        self.blank();
                    }
                }
                _ => {}
            }
            return;
        }
        match event {
            Event::Start(tag) => self.start(tag, range),
            Event::End(end) => self.end(end),
            Event::Text(text) => self.push_inline(text.into_string()),
            Event::Code(code) => {
                let ticks: String = self.slice(&range).chars().take_while(|&c| c == '`').collect();
                self.push_inline(format!("{ticks}{code}{ticks}"));
            }
            Event::InlineHtml(markup) | Event::Html(markup) => self.push_inline(html(&markup)),
            Event::SoftBreak => self.push_inline(" ".into()),
            Event::HardBreak => self.push_inline("\n".into()),
            _ => {}
        }
    }

    fn start(&mut self, tag: Tag<'a>, range: Range<usize>) {
        let inline_tag =
            matches!(tag, Tag::Emphasis | Tag::Strong | Tag::Strikethrough | Tag::Link { .. } | Tag::Image { .. });
        if !inline_tag {
            self.flush_loose();
        }
        match tag {
            Tag::Paragraph => self.start_inline(Owner::Paragraph),
            Tag::Heading { level, .. } => {
                self.heading = heading_level(level);
                self.start_inline(Owner::Heading);
            }
            Tag::TableCell => self.start_inline(Owner::Cell),
            Tag::CodeBlock(kind) => {
                let (fence, info) = match kind {
                    CodeBlockKind::Indented => ("```".to_string(), String::new()),
                    CodeBlockKind::Fenced(info) => {
                        let source = self.slice(&range);
                        let start = source.find(['`', '~']).unwrap_or(0);
                        let mark = source[start..].chars().next().unwrap_or('`');
                        let fence: String = source[start..].chars().take_while(|&c| c == mark).collect();
                        (if fence.is_empty() { "```".to_string() } else { fence }, info.into_string())
                    }
                };
                let language = info.trim().split(' ').next().unwrap_or("").to_string();
                self.code = Some((fence, language, String::new()));
            }
            Tag::HtmlBlock => self.html_block = Some(String::new()),
            Tag::BlockQuote(_) => self.prefixes.push("> ".into()),
            // markdown-it only records a start other than 1, and Python reads 0 as missing (`or 1`).
            Tag::List(start) => self.counters.push(start.map(|n| if n == 0 { 1 } else { n })),
            Tag::Item => {
                let number = self.counters.last().copied().flatten();
                let marker = match number {
                    None => "- ".to_string(),
                    Some(n) => format!("{n}. "),
                };
                if let Some(Some(n)) = self.counters.last_mut() {
                    *n += 1;
                }
                self.prefixes.push(" ".repeat(marker.chars().count()));
                self.pending.push(marker);
            }
            Tag::Emphasis | Tag::Strong | Tag::Strikethrough => {
                // Markers stay: dropping them would turn a*b*c into abc.
                let source = self.slice(&range);
                let mark = source.chars().next().unwrap_or('*');
                let run = source.chars().take_while(|&c| c == mark).count();
                let width = if matches!(tag, Tag::Emphasis) { 1 } else { run.clamp(1, 2) };
                let marker = mark.to_string().repeat(width);
                self.push_inline(marker.clone());
                if let Some(run) = self.inline.as_mut().filter(|run| run.image_depth == 0) {
                    run.marks.push(marker);
                }
            }
            Tag::Link { link_type, dest_url, .. } => {
                if self.inline.is_none() {
                    self.start_inline(Owner::Loose);
                }
                let href = match link_type {
                    LinkType::Email => format!("mailto:{dest_url}"),
                    _ => dest_url.into_string(),
                };
                let href = valid_link(&href).then(|| normalize_link(&href));
                if let Some(run) = self.inline.as_mut().filter(|run| run.image_depth == 0) {
                    let at = run.out.len();
                    run.links.push((href, at, range));
                }
            }
            Tag::Image { dest_url, .. } => {
                let source = self.slice(&range);
                let alt = image_label(source);
                let src = dest_url.into_string();
                let piece = if valid_link(&src) { image(&normalize_link(&src), &alt) } else { source.to_string() };
                self.push_inline(piece);
                if let Some(run) = self.inline.as_mut() {
                    run.image_depth += 1;
                }
            }
            _ => {}
        }
    }

    fn end(&mut self, end: TagEnd) {
        let inline_end =
            matches!(end, TagEnd::Emphasis | TagEnd::Strong | TagEnd::Strikethrough | TagEnd::Link | TagEnd::Image);
        if !inline_end {
            self.flush_loose();
        }
        match end {
            TagEnd::Paragraph => {
                let text = self.inline.take().map(Inline::text).unwrap_or_default();
                self.owner = Owner::None;
                if !text.is_empty() {
                    self.emit_block(&text);
                }
                self.blank();
            }
            TagEnd::Heading(_) => {
                let text = self.inline.take().map(Inline::text).unwrap_or_default();
                self.owner = Owner::None;
                self.blank();
                self.emit(&format!("{} {}", "#".repeat(self.heading), text));
            }
            TagEnd::TableCell => {
                let text = self.inline.take().map(Inline::text).unwrap_or_default();
                self.owner = Owner::None;
                self.cells.push(text);
            }
            TagEnd::TableHead => {
                let count = self.cells.len();
                self.emit_row();
                self.emit(&format!("|{}", "-|".repeat(count)));
            }
            TagEnd::TableRow => self.emit_row(),
            TagEnd::Table => self.blank(),
            TagEnd::BlockQuote(_) => {
                self.prefixes.pop();
            }
            TagEnd::List(_) => {
                self.counters.pop();
                if self.counters.is_empty() {
                    self.blank();
                }
            }
            TagEnd::Item => {
                self.prefixes.pop();
                self.pending.pop();
            }
            TagEnd::Emphasis | TagEnd::Strong | TagEnd::Strikethrough => {
                let marker = self.inline.as_mut().filter(|run| run.image_depth == 0).and_then(|run| run.marks.pop());
                if let Some(marker) = marker {
                    self.push_inline(marker);
                }
            }
            TagEnd::Link => self.end_link(),
            TagEnd::Image => {
                if let Some(run) = self.inline.as_mut() {
                    run.image_depth = run.image_depth.saturating_sub(1);
                }
            }
            _ => {}
        }
    }

    fn end_link(&mut self) {
        let source = self.source;
        let Some(run) = self.inline.as_mut() else { return };
        if run.image_depth > 0 {
            return;
        }
        let Some((href, start, range)) = run.links.pop() else { return };
        let start = start.min(run.out.len());
        let label: String = run.out.drain(start..).collect();
        let piece = match href {
            // Not a link to markdown-it (javascript:, file: ...): the source stays as text.
            None => source.get(range).unwrap_or("").to_string(),
            Some(href) if !label.is_empty() && !href.is_empty() && href != label => {
                format!("[{label}]({})", clean_url(&href))
            }
            Some(_) => label,
        };
        run.out.push(piece);
    }

    fn emit_row(&mut self) {
        let row = format!("|{}|", self.cells.join("|"));
        self.cells.clear();
        self.emit(&row);
    }

    fn end_code(&mut self) {
        let Some((fence, language, body)) = self.code.take() else { return };
        self.emit(&format!("{fence}{language}"));
        let prefix = self.prefixes.concat();
        for line in body.trim_end_matches('\n').split('\n') {
            self.lines.push(format!("{prefix}{line}"));
        }
        self.lines.push(format!("{prefix}{fence}"));
        self.blank();
    }
}

fn heading_level(level: HeadingLevel) -> usize {
    match level {
        HeadingLevel::H1 => 1,
        HeadingLevel::H2 => 2,
        HeadingLevel::H3 => 3,
        HeadingLevel::H4 => 4,
        HeadingLevel::H5 => 5,
        HeadingLevel::H6 => 6,
    }
}

/// An image's alt as markdown-it keeps it: the label's source, between `![` and its closing `]`.
fn image_label(source: &str) -> String {
    let Some(body) = source.strip_prefix("![") else { return String::new() };
    let mut depth = 0usize;
    let mut escaped = false;
    for (i, c) in body.char_indices() {
        match c {
            _ if escaped => escaped = false,
            '\\' => escaped = true,
            '[' => depth += 1,
            ']' if depth == 0 => return body[..i].to_string(),
            ']' => depth -= 1,
            _ => {}
        }
    }
    String::new()
}

/// The document written back compactly (`_render(_parser.parse(text))`).
pub fn render(text: &str) -> String {
    let options = Options::ENABLE_TABLES | Options::ENABLE_STRIKETHROUGH;
    let mut renderer = Renderer::new(text);
    for (event, range) in Parser::new_ext(text, options).into_offset_iter() {
        renderer.event(event, range);
    }
    renderer.flush_loose();
    renderer.lines.join("\n").trim().to_string()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn links_are_encoded_like_markdown_it() {
        assert_eq!(normalize_link("https://contoh.id/a b?x=é"), "https://contoh.id/a%20b?x=%C3%A9");
        assert_eq!(normalize_link("a%20b%zz"), "a%20b%25zz");
        assert!(!valid_link(" JavaScript:alert(1)") && valid_link("data:image/png;base64,AA"));
    }

    #[test]
    fn tracking_parameters_go_and_the_query_is_written_as_urllib_writes_it() {
        assert_eq!(clean_url("https://a.id/p?utm_source=x&id=7&q=kopi+susu#s"), "https://a.id/p?id=7&q=kopi+susu#s");
        assert_eq!(clean_url("https://a.id/p?fbclid=1"), "https://a.id/p");
        assert_eq!(clean_url("HTTPS://a.id/p?a=%2F&b"), "https://a.id/p?a=%2F&b=");
        assert_eq!(clean_url("https://a.id/plain"), "https://a.id/plain");
    }

    #[test]
    fn a_document_keeps_its_content_in_fewer_characters() {
        let text = "# Judul\n\n\n\nTeks  dengan [tautan](https://a.id?utm_medium=x).\n\n---\n\n| a | b |\n|---|---|\n| 1 | 2 |\n";
        assert_eq!(render(text), "# Judul\nTeks  dengan [tautan](https://a.id).\n\n|a|b|\n|-|-|\n|1|2|");
    }
}
