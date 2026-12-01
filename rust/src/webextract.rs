//! An HTML page to the readable Markdown the agent gets: tools/web_search/web_reader.py extract_page,
//! moved here from the Go worker (go/internal/webextract) with the same rules:
//!
//! - title from <title>; published date from the same meta names, then <time datetime>;
//! - script, style, nav, footer, aside, forms and the like are dropped, and so is any element whose
//!   class or id says nav, menu, sidebar, cookie, ads, share, comments...;
//! - the longest <article>/<main> (or [role=main]) is the body when it holds 500+ characters;
//! - links keep their text, images go, horizontal rules go;
//! - headings "# ", lists "- " and "N. " (nested by indent), quotes "> ", tables "|a|b|", code fenced
//!   as written; one blank line between blocks, none after a heading.

use std::sync::LazyLock;

use ego_tree::NodeRef;
use regex::Regex;
use scraper::{Html, Node};
use serde::Serialize;

#[derive(Serialize, Debug)]
pub struct Page {
    pub title: String,
    pub text: String,
    pub published: String,
}

const THIN_TEXT_CHARS: usize = 500;
/// Deeper than this, the page is read as flat text: real pages stay far below it, and the walk below
/// recurses once per level.
const MAX_DEPTH: usize = 400;
/// Open tags (counted roughly, before parsing) deeper than this skip the parser altogether.
const MAX_RAW_DEPTH: usize = 3000;

/// Tags that never nest (void) or that close themselves when the next one opens: not counted.
const UNCOUNTED: [&str; 24] = [
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr", "p",
    "li", "td", "th", "tr", "option", "dt", "dd", "!doctype", "image",
];

const BOILERPLATE_TAGS: [&str; 14] = [
    "script", "style", "noscript", "svg", "canvas", "iframe", "nav", "footer", "aside", "form", "button", "header",
    "template", "dialog",
];

static BOILERPLATE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
        r"(?i)(^|[-_ ])(nav|navbar|menu|sidebar|footer|cookie|consent|banner|advert|ads?|promo|related|share|social|subscribe|newsletter|breadcrumbs?|comments?|popup|modal)($|[-_ ])",
    )
    .expect("boilerplate pattern")
});

const DATE_META: [&str; 9] = [
    "article:published_time",
    "article:modified_time",
    "og:updated_time",
    "datePublished",
    "date",
    "pubdate",
    "publish-date",
    "dc.date",
    "parsely-pub-date",
];

/// Tags that start and end a paragraph of their own (markdownify writes them with blank lines around).
const BLOCK_TAGS: [&str; 19] = [
    "p",
    "div",
    "section",
    "article",
    "main",
    "figure",
    "figcaption",
    "address",
    "dl",
    "dt",
    "dd",
    "details",
    "summary",
    "center",
    "fieldset",
    "body",
    "html",
    "hgroup",
    "caption",
];

type Ref<'a> = NodeRef<'a, Node>;

fn name<'a>(node: Ref<'a>) -> Option<&'a str> {
    node.value().as_element().map(|e| e.name())
}

fn attr<'a>(node: Ref<'a>, key: &str) -> Option<&'a str> {
    node.value().as_element().and_then(|e| e.attr(key))
}

fn is(node: Ref, tag: &str) -> bool {
    name(node) == Some(tag)
}

fn is_block(node: Ref) -> bool {
    name(node).is_some_and(|n| BLOCK_TAGS.contains(&n))
}

pub fn extract(markup: &str) -> Page {
    if nesting_over(markup, MAX_RAW_DEPTH) {
        // The HTML parser slows down by the square of the nesting (200,000 levels: minutes). A page
        // like that is an attack, not an article: its text is taken in one linear pass instead.
        return Page { title: raw_title(markup), text: stripped(markup), published: String::new() };
    }
    let doc = Html::parse_document(markup);
    let root = doc.tree.root();
    let title: String = title_of(root).chars().take(200).collect();
    let published: String = published_of(root).chars().take(40).collect();
    if deepest(root) > MAX_DEPTH {
        // A page nested deeper than any real one (an attack on the recursion below): its text, flat.
        return Page { title, text: flat_text(root), published };
    }
    let body = main_content(root);
    let mut w = Writer::default();
    w.blocks(body);
    w.flush_paragraph();
    Page { title, text: w.lines.join("\n").trim().to_string(), published }
}

/// The first element, in document order, that `matches`; dropped page chrome is not looked into when
/// `visible` (the Go code removed it from the tree first).
fn find<'a>(node: Ref<'a>, visible: bool, matches: &dyn Fn(Ref<'a>) -> bool) -> Option<Ref<'a>> {
    // Iterative: this runs before the depth check, so it must not recurse.
    node.descendants()
        .find(|n| n.value().is_element() && matches(*n) && !(visible && n.ancestors().chain([*n]).any(dropped)))
}

/// True when the open tags in the raw markup nest deeper than `limit`. One pass over the bytes.
fn nesting_over(markup: &str, limit: usize) -> bool {
    let bytes = markup.as_bytes();
    let mut depth: usize = 0;
    let mut i = 0;
    while let Some(at) = memchr::memchr(b'<', &bytes[i..]) {
        let start = i + at + 1;
        let closing = bytes.get(start) == Some(&b'/');
        let name_start = if closing { start + 1 } else { start };
        let mut end = name_start;
        while end < bytes.len() && (bytes[end].is_ascii_alphanumeric() || bytes[end] == b'!') {
            end += 1;
        }
        i = end.max(start);
        if end == name_start {
            continue; // "<" as text, or a comment
        }
        let tag = markup[name_start..end].to_ascii_lowercase();
        if UNCOUNTED.contains(&tag.as_str()) {
            continue;
        }
        if closing {
            depth = depth.saturating_sub(1);
        } else {
            let self_closed =
                memchr::memchr(b'>', &bytes[end..]).is_some_and(|gt| gt > 0 && bytes[end + gt - 1] == b'/');
            if !self_closed {
                depth += 1;
                if depth > limit {
                    return true;
                }
            }
        }
    }
    false
}

/// The <title> of raw markup, without parsing.
fn raw_title(markup: &str) -> String {
    let lower = markup.to_ascii_lowercase();
    let Some(open) = lower.find("<title") else { return String::new() };
    let Some(gt) = lower[open..].find('>') else { return String::new() };
    let from = open + gt + 1;
    let to = lower[from..].find("</title").map_or(markup.len(), |n| from + n);
    collapse(&markup[from..to]).trim().chars().take(200).collect()
}

/// The text of raw markup in one linear pass: tags out, script, style and title with their content out.
fn stripped(markup: &str) -> String {
    let lower = markup.to_ascii_lowercase();
    let mut out = String::with_capacity(markup.len() / 4);
    let mut i = 0;
    while i < markup.len() {
        let Some(lt) = lower[i..].find('<') else {
            out.push_str(&markup[i..]);
            break;
        };
        out.push_str(&markup[i..i + lt]);
        let tag = i + lt;
        let skip_to = ["script", "style", "title"]
            .iter()
            .find(|t| lower[tag + 1..].starts_with(*t))
            .and_then(|t| lower[tag..].find(&format!("</{t}")).map(|n| tag + n));
        let from = skip_to.unwrap_or(tag);
        i = lower[from..].find('>').map_or(markup.len(), |gt| from + gt + 1);
        out.push(' ');
    }
    let text = out
        .replace("&nbsp;", " ")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", "\"")
        .replace("&#39;", "'")
        .replace("&amp;", "&");
    collapse(&text).trim().to_string()
}

/// The deepest element nesting in the page, counted without recursion.
fn deepest(root: Ref) -> usize {
    let (mut depth, mut most) = (0usize, 0usize);
    for edge in root.traverse() {
        match edge {
            ego_tree::iter::Edge::Open(_) => {
                depth += 1;
                most = most.max(depth);
            }
            ego_tree::iter::Edge::Close(_) => depth -= 1,
        }
    }
    most
}

/// Every visible string in document order, whitespace collapsed, without recursion.
fn flat_text(root: Ref) -> String {
    let mut out = String::new();
    for node in root.descendants() {
        if let Some(text) = node.value().as_text() {
            let hidden =
                node.ancestors().any(|a| name(a).is_some_and(|t| t == "title" || BOILERPLATE_TAGS.contains(&t)));
            if !hidden {
                out.push_str(&collapse(text));
            }
        }
    }
    collapse(&out).trim().to_string()
}

/// get_text(" ", strip=True) of the first <title>: each string stripped, joined by a space.
fn title_of(root: Ref) -> String {
    let Some(title) = find(root, false, &|n| is(n, "title")) else { return String::new() };
    let parts: Vec<&str> =
        title.children().filter_map(|c| c.value().as_text()).map(|t| t.trim()).filter(|t| !t.is_empty()).collect();
    parts.join(" ")
}

fn published_of(root: Ref) -> String {
    for meta_name in DATE_META {
        for key in ["property", "name"] {
            if let Some(tag) = find(root, false, &|n| is(n, "meta") && attr(n, key) == Some(meta_name)) {
                let content = attr(tag, "content").unwrap_or_default();
                if !content.is_empty() {
                    return content.to_string();
                }
                break; // bs4: the property match is taken even when empty; then the name match is not tried
            }
        }
    }
    find(root, false, &|n| is(n, "time") && attr(n, "datetime").is_some())
        .and_then(|n| attr(n, "datetime"))
        .unwrap_or_default()
        .to_string()
}

/// Page chrome: a boilerplate tag, or an element whose class or id names it.
fn dropped(node: Ref) -> bool {
    let Some(tag) = name(node) else { return false };
    if BOILERPLATE_TAGS.contains(&tag) {
        return true;
    }
    if matches!(tag, "html" | "body" | "main" | "article") {
        return false;
    }
    let mut marks: Vec<&str> = attr(node, "class").unwrap_or_default().split_whitespace().collect();
    marks.push(attr(node, "id").unwrap_or_default());
    let marks = marks.join(" ");
    !marks.trim().is_empty() && BOILERPLATE.is_match(&marks)
}

/// The visible children: dropped chrome is skipped everywhere after the title and date are read.
fn kids<'a>(node: Ref<'a>) -> impl Iterator<Item = Ref<'a>> {
    node.children().filter(|c| !dropped(*c))
}

/// len(get_text(strip=True)): every string stripped and joined without a separator.
fn stripped_len(node: Ref) -> usize {
    if let Some(text) = node.value().as_text() {
        return text.trim().chars().count();
    }
    kids(node).map(stripped_len).sum()
}

fn main_content(root: Ref) -> Ref {
    fn collect<'a>(node: Ref<'a>, pick: &dyn Fn(Ref) -> bool, out: &mut Vec<Ref<'a>>) {
        if pick(node) {
            out.push(node);
        }
        for c in kids(node) {
            collect(c, pick, out);
        }
    }
    let mut candidates = Vec::new();
    collect(root, &|n| is(n, "article") || is(n, "main"), &mut candidates);
    if candidates.is_empty() {
        collect(root, &|n| n.value().is_element() && attr(n, "role") == Some("main"), &mut candidates);
    }
    let mut best: Option<(Ref, usize)> = None;
    for c in candidates {
        let len = stripped_len(c);
        if best.is_none_or(|(_, l)| len > l) {
            best = Some((c, len));
        }
    }
    if let Some((node, len)) = best
        && len >= THIN_TEXT_CHARS
    {
        return node;
    }
    find(root, true, &|n| is(n, "body")).unwrap_or(root)
}

/// The lines and the prefix stack of brain/utils/markdown_compact.py _render.
#[derive(Default)]
struct Writer {
    lines: Vec<String>,
    prefixes: Vec<String>,
    pending: Vec<String>, // list markers waiting for their item's first line
    item_depth: usize,    // open list items: their paragraphs are tight (no blank line after them)
    inline: String,
}

impl Writer {
    fn emit(&mut self, text: &str) {
        let line = match self.pending.pop() {
            Some(marker) => format!("{}{marker}{text}", self.prefixes[..self.prefixes.len() - 1].concat()),
            None => format!("{}{text}", self.prefixes.concat()),
        };
        self.lines.push(line);
    }

    fn blank(&mut self) {
        if self.lines.last().is_some_and(|l| !l.is_empty()) {
            self.lines.push(String::new());
        }
    }

    /// The text gathered since the last block, if any, as one paragraph.
    fn flush_paragraph(&mut self) {
        let text = std::mem::take(&mut self.inline);
        let text = text.trim();
        if text.is_empty() {
            return;
        }
        self.emit(text);
        if self.item_depth == 0 {
            self.blank();
        }
    }

    fn blocks(&mut self, node: Ref) {
        for c in kids(node) {
            self.node(c);
        }
    }

    fn node(&mut self, node: Ref) {
        if let Some(text) = node.value().as_text() {
            self.inline.push_str(&collapse(text));
            return;
        }
        let Some(tag) = name(node) else { return };
        match tag {
            "h1" | "h2" | "h3" | "h4" | "h5" | "h6" => {
                self.flush_paragraph();
                let level: usize = tag[1..].parse().unwrap_or(1);
                let text = inline_text(node);
                let text = text.trim();
                if !text.is_empty() {
                    self.blank();
                    self.emit(&format!("{} {text}", "#".repeat(level)));
                }
            }
            "ul" | "ol" => {
                self.flush_paragraph();
                self.list(node);
            }
            "blockquote" => {
                self.flush_paragraph();
                self.prefixes.push("> ".into());
                self.blocks(node);
                self.flush_paragraph();
                self.prefixes.pop();
            }
            "pre" => {
                self.flush_paragraph();
                self.emit("```");
                let code = raw_text(node);
                let prefix = self.prefixes.concat();
                for line in code.trim_end_matches('\n').split('\n') {
                    self.lines.push(format!("{prefix}{line}"));
                }
                self.lines.push(format!("{prefix}```"));
                self.blank();
            }
            "table" => {
                self.flush_paragraph();
                self.table(node);
            }
            "hr" | "img" => {} // dropped, as markdown_compact does
            "br" => self.inline.push(' '),
            _ if is_block(node) => {
                self.flush_paragraph();
                self.blocks(node);
                self.flush_paragraph();
            }
            _ => self.inline.push_str(&inline_of(node)),
        }
    }

    fn list(&mut self, node: Ref) {
        let mut number: Option<i64> = None;
        if is(node, "ol") {
            number = Some(attr(node, "start").and_then(|v| v.trim().parse().ok()).unwrap_or(1));
        }
        for li in kids(node).filter(|n| is(*n, "li")) {
            let marker = match number.as_mut() {
                Some(n) => {
                    *n += 1;
                    format!("{}. ", *n - 1)
                }
                None => "- ".to_string(),
            };
            self.prefixes.push(" ".repeat(marker.len()));
            self.pending.push(marker);
            self.item_depth += 1;
            self.blocks(li);
            self.flush_paragraph();
            self.item_depth -= 1;
            self.prefixes.pop();
            self.pending.pop(); // an empty item writes nothing, as in markdown_compact
        }
        if self.item_depth == 0 {
            self.blank();
        }
    }

    fn table(&mut self, node: Ref) {
        fn rows(node: Ref, out: &mut Vec<Vec<String>>) {
            if is(node, "tr") {
                let cells = kids(node)
                    .filter(|c| is(*c, "td") || is(*c, "th"))
                    .map(|c| inline_text(c).trim().to_string())
                    .collect();
                out.push(cells);
                return;
            }
            for c in kids(node) {
                rows(c, out);
            }
        }
        let mut all = Vec::new();
        rows(node, &mut all);
        for (i, cells) in all.iter().enumerate() {
            self.emit(&format!("|{}|", cells.join("|")));
            if i == 0 {
                self.emit(&format!("|{}", "-|".repeat(cells.len())));
            }
        }
        if !all.is_empty() {
            self.blank();
        }
    }
}

/// markdownify's whitespace rule for text outside <pre>: runs of ASCII whitespace become one space.
fn collapse(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut space = false;
    for c in text.chars() {
        if matches!(c, ' ' | '\t' | '\n' | '\r' | '\u{c}') {
            if !space {
                out.push(' ');
                space = true;
            }
            continue;
        }
        space = false;
        out.push(c);
    }
    out
}

/// The inline Markdown of an element's content, blocks inside it flattened to spaces.
fn inline_text(node: Ref) -> String {
    let mut out = String::new();
    for c in kids(node) {
        if let Some(text) = c.value().as_text() {
            out.push_str(&collapse(text));
        } else if c.value().is_element() && (is_block(c) || is(c, "br")) {
            out.push(' ');
            out.push_str(&inline_text(c));
            out.push(' ');
        } else if c.value().is_element() {
            out.push_str(&inline_of(c));
        }
    }
    collapse(&out)
}

/// One inline element: emphasis keeps its markers, links keep their text, images go.
fn inline_of(node: Ref) -> String {
    let tag = name(node).unwrap_or_default();
    match tag {
        "img" | "hr" => return String::new(),
        "br" => return " ".into(),
        "code" | "kbd" | "samp" | "tt" => {
            let text = raw_text(node);
            if text.trim().is_empty() {
                return text;
            }
            return format!("`{}`", collapse(&text));
        }
        _ => {}
    }
    let inner = inline_text(node);
    let marker = match tag {
        "strong" | "b" => "**",
        "em" | "i" => "*",
        "del" | "s" | "strike" => "~~",
        _ => return inner,
    };
    let trimmed = inner.trim();
    if trimmed.is_empty() {
        return inner;
    }
    let lead = &inner[..inner.len() - inner.trim_start_matches(' ').len()];
    let tail = &inner[inner.trim_end_matches(' ').len()..];
    format!("{lead}{marker}{trimmed}{marker}{tail}")
}

/// Every string under the node as written (for <pre> and <code>).
fn raw_text(node: Ref) -> String {
    let mut out = String::new();
    fn walk(node: Ref, out: &mut String) {
        if let Some(text) = node.value().as_text() {
            out.push_str(text);
        }
        if is(node, "br") {
            out.push('\n');
        }
        for c in kids(node) {
            walk(c, out);
        }
    }
    walk(node, &mut out);
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    // The page used to calibrate against Python (web_reader.extract_page with markdownify and
    // markdown_compact); WANT is Python's output for it, byte for byte.
    const CALIBRATION: &str = r#"<html><head><title>  Judul   Halaman </title><meta property="article:published_time" content="2026-11-29T10:00:00Z"></head><body>
<nav class="menu">Beranda | Kontak</nav>
<div class="share-buttons">Bagikan</div>
<article><h1>Berita <em>Besar</em></h1>
<p>Paragraf   pertama dengan <a href="https://x.test?utm_source=a">tautan</a> dan <strong>tebal</strong> serta <i>miring</i>.<br>Baris kedua.</p>
<div>Teks di div <span>dan span</span></div>
<ul><li>Satu</li><li>Dua<ul><li>Dua A</li></ul></li></ul>
<ol start="3"><li>Tiga</li><li>Empat</li></ol>
<blockquote><p>Kutipan penting</p></blockquote>
<pre><code class="language-python">def f():
    return 1_000 * 2</code></pre>
<p>Kode <code>x_y</code> dan bintang * serta garis_bawah.</p>
<table><thead><tr><th>A</th><th>B</th></tr></thead><tbody><tr><td>1</td><td>2</td></tr></tbody></table>
<hr><img src="https://x.test/a.png" alt="gambar"><h3>Sub</h3><p>Akhir.</p>
<section><p>Seksi</p></section><figure><figcaption>Keterangan</figcaption></figure>
</article><footer>Hak cipta</footer></body></html>"#;

    const WANT: &str = "# Berita *Besar*\n\
Paragraf pertama dengan tautan dan **tebal** serta *miring*. Baris kedua.\n\n\
Teks di div dan span\n\n\
- Satu\n- Dua\n  - Dua A\n\n\
3. Tiga\n4. Empat\n\n\
> Kutipan penting\n\n\
```\ndef f():\n    return 1_000 * 2\n```\n\n\
Kode `x_y` dan bintang * serta garis_bawah.\n\n\
|A|B|\n|-|-|\n|1|2|\n\n\
### Sub\nAkhir.\n\n\
Seksi\n\n\
Keterangan";

    #[test]
    fn matches_python_on_the_calibration_page() {
        let page = extract(CALIBRATION);
        assert_eq!((page.title.as_str(), page.published.as_str()), ("Judul   Halaman", "2026-11-29T10:00:00Z"));
        assert_eq!(page.text, WANT);
    }

    #[test]
    fn chrome_goes_and_the_longest_article_wins() {
        let long = "Isi utama artikel yang panjang. ".repeat(30);
        let page = extract(&format!(
            r#"<html><body><div id="cookie-consent">Terima cookie</div><div class="sidebar-left">Menu</div>
            <article><p>Pendek.</p></article><article><p>{long}</p></article>
            <div class="related-posts">Lainnya</div><script>alert(1)</script></body></html>"#
        ));
        for gone in ["Terima cookie", "Menu", "Lainnya", "alert", "Pendek."] {
            assert!(!page.text.contains(gone), "{gone} should be gone");
        }
        assert!(page.text.starts_with("Isi utama artikel"));
    }

    #[test]
    fn thin_article_falls_back_to_the_body_and_dates_come_from_time() {
        let page = extract(
            r#"<html><body><p>Teks di luar.</p><article><p>Kecil.</p></article><time datetime="2026-01-02">2 Jan</time></body></html>"#,
        );
        assert!(page.text.contains("Teks di luar."));
        assert_eq!(page.published, "2026-01-02");
    }

    #[test]
    fn a_page_nested_too_deep_is_read_as_flat_text_without_crashing() {
        let depth = 200_000;
        let page = extract(&format!(
            "<title>T</title>{}isi dalam{}<script>x()</script>",
            "<div>".repeat(depth),
            "</div>".repeat(depth)
        ));
        assert_eq!((page.title.as_str(), page.text.as_str()), ("T", "isi dalam"));
        let middle = extract(&format!("<title>M</title>{}isi{}", "<div>".repeat(1000), "</div>".repeat(1000)));
        assert_eq!(middle.text, "isi", "deeper than the walk allows but parsed: flat text from the tree");
    }

    #[test]
    fn ordinary_pages_are_not_mistaken_for_deep_ones() {
        let unclosed = "<p>satu ".repeat(5000) + &"<li>dua <br> <img src=x> ".repeat(5000);
        assert!(!nesting_over(&unclosed, MAX_RAW_DEPTH));
        assert!(nesting_over(&"<div>".repeat(MAX_RAW_DEPTH + 1), MAX_RAW_DEPTH));
        assert!(!nesting_over(&"<div/>".repeat(MAX_RAW_DEPTH + 1), MAX_RAW_DEPTH));
    }

    #[test]
    fn broken_markup_still_reads() {
        let page = extract("<p>Satu<p>Dua <b>tebal<li>tiga");
        for want in ["Satu", "Dua", "tebal", "tiga"] {
            assert!(page.text.contains(want), "missing {want} in {:?}", page.text);
        }
    }
}
