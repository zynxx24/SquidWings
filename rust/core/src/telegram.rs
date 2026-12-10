//! brain/agent/telegram_format.py ported, with chat_widgets.as_text: Telegram messages that read well on a
//! phone, and the page a message can open in Telegram.
//!
//! Telegram shows a small part of HTML (b, i, s, u, code, pre, a, blockquote), so Markdown from an agent
//! is turned into that, and a JSON result (rows from a Data table, an object from an HTTP call) into a
//! short list a person can scan. What does not fit a message goes to a web page, opened from a button:
//! `page_html` draws it. Nothing here sends anything; brain/agent/team_outputs.py does.
//!
//! The answers are Python's, character for character (tests/eval_data/telegram_format_golden.json.gz):
//! lengths and slices count characters, `str.strip()` and `str.lower()` are Python's, numbers print as
//! `str()`, `repr()` and `json.dumps()` print them, and JSON is read with `json.loads`' rules (`NaN`,
//! integers of any size up to 4,300 digits, the last of two equal keys in the first one's place). Two
//! differences are on purpose: a lone surrogate (not valid text) arrives as U+FFFD, and JSON nested deeper
//! than 1,000 levels is sent as text instead of read (Python read it until its stack ran out).

use crate::json::py_str;
pub use crate::json::{Json, dumps};
use crate::markdown::{self, Attr, Token};
use crate::pyre::{DOTALL, IGNORECASE, MULTILINE, Regex};
use crate::pytext;
use std::collections::{HashMap, HashSet};
use std::sync::OnceLock;

/// Telegram allows 4096 characters after the tags are read; leave room for them.
pub const MESSAGE_LIMIT: usize = 3800;
/// Rows of a table that a message shows before "dan N lainnya".
pub const SUMMARY_ROWS: i64 = 8;
/// Beyond this, a message with a web page shows a summary and a button.
pub const LONG_TEXT: usize = 1800;
/// Characters a phone shows in a monospace line.
const TABLE_WIDTH: usize = 34;
const TITLE_KEYS: [&str; 10] = ["nama", "name", "judul", "title", "produk", "product", "label", "kode", "code", "id"];
/// Deeper JSON is not read as JSON (see the module note).
const MAX_DEPTH: usize = 1000;
/// Python's limit on digits in a conversion between int and str.
const MAX_INT_DIGITS: usize = 4300;

/// An error Python raised, by its type.
#[derive(Debug, PartialEq)]
pub enum Error {
    Index(String),
    Overflow(String),
    Value(String),
}

type Result<T> = std::result::Result<T, Error>;

/// What to send: each part one message, HTML or plain text; `cut` when the full content did not fit
/// and the web page should be offered.
#[derive(Debug, PartialEq)]
pub struct Message {
    pub parts: Vec<String>,
    pub html: bool,
    pub cut: bool,
}

impl Json {
    /// `value in (None, "", [], {})`.
    fn is_empty_value(&self) -> bool {
        match self {
            Json::Null => true,
            Json::Str(s) => s.is_empty(),
            Json::List(items) => items.is_empty(),
            Json::Dict(items) => items.is_empty(),
            _ => false,
        }
    }
}

fn plain_number_key() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(^|_)(id|kode|code|hp|phone|telp|telepon|chat|nomor|no|nik|tahun|year|zip|pos)($|_)", IGNORECASE)
            .expect("plain number key pattern")
    })
}

/// A line that is only a link to this server ("[Buka aplikasi](/a/<token>/x.html)", "[Unduh x](/api/session/...)"):
/// it works in the web chat, but in Telegram it is dead text. The file and its app card arrive as their own
/// messages with real buttons, so the line goes.
fn local_link_line() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"^[ \t]*(?:!?\[[^\]\n]*\]\((?:/a/|/api/session/|/static/)[^)\s]*\)[ \t]*)+$", MULTILINE)
            .expect("local link pattern")
    })
}

/// A card block of brain/utils/chat_widgets.py: its kind and its lines.
fn widget_block() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"^```(pilihan|tempat|rute)[ \t]*\n(.*?)^```[ \t]*$", MULTILINE | DOTALL)
            .expect("widget block pattern")
    })
}

// ── Python's text rules ──────────────────────────────────────────────────────

/// `html.escape(text, quote=False)`.
fn esc(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for c in text.chars() {
        match c {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            c => out.push(c),
        }
    }
    out
}

/// `html.escape(text, quote=True)`.
fn attr(text: &str) -> String {
    esc(text).replace('"', "&quot;").replace('\'', "&#x27;")
}

fn lstrip(text: &str) -> &str {
    text.trim_start_matches(pytext::is_space)
}

fn chars(text: &str) -> usize {
    text.chars().count()
}

/// The first `n` characters (`text[:n]`).
fn head(text: &str, n: usize) -> &str {
    text.char_indices().nth(n).map_or(text, |(at, _)| &text[..at])
}

/// `re.sub(r"\n{3,}", "\n\n", text)`.
fn collapse_blank_lines(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut run = 0;
    for c in text.chars() {
        if c == '\n' {
            run += 1;
            if run <= 2 {
                out.push(c);
            }
        } else {
            run = 0;
            out.push(c);
        }
    }
    out
}

/// `seq[:n]` for a length: Python's slice end, negative counting from the end.
fn slice_end(len: usize, n: i64) -> usize {
    if n >= 0 { (n as usize).min(len) } else { len.saturating_sub(n.unsigned_abs() as usize) }
}

/// `f"{n:,}".replace(",", ".")` for an int given by its sign and digits.
fn thousands(negative: bool, digits: &str) -> String {
    let mut out = String::with_capacity(digits.len() + digits.len() / 3 + 1);
    if negative {
        out.push('-');
    }
    for (i, d) in digits.chars().enumerate() {
        if i > 0 && (digits.len() - i).is_multiple_of(3) {
            out.push('.');
        }
        out.push(d);
    }
    out
}

/// The digits of `int(value)` for a whole, finite float.
fn float_int_digits(value: f64) -> String {
    let magnitude = value.abs();
    if magnitude < 9.007_199_254_740_992e15 {
        return format!("{}", magnitude as u64);
    }
    // magnitude = mantissa * 2^exponent exactly, exponent > 0 here: double a base 1e9 number that many times.
    let bits = magnitude.to_bits();
    let exponent = ((bits >> 52) & 0x7ff) as i64 - 1075;
    let mantissa = (bits & ((1 << 52) - 1)) | (1 << 52);
    let mut limbs: Vec<u64> = vec![mantissa % 1_000_000_000, mantissa / 1_000_000_000 % 1_000_000_000];
    limbs.push(mantissa / 1_000_000_000_000_000_000);
    for _ in 0..exponent {
        let mut carry = 0;
        for limb in limbs.iter_mut() {
            let doubled = *limb * 2 + carry;
            *limb = doubled % 1_000_000_000;
            carry = doubled / 1_000_000_000;
        }
        if carry > 0 {
            limbs.push(carry);
        }
    }
    while limbs.len() > 1 && limbs.last() == Some(&0) {
        limbs.pop();
    }
    let mut out = limbs.last().map_or_else(String::new, u64::to_string);
    for limb in limbs.iter().rev().skip(1) {
        out.push_str(&format!("{limb:09}"));
    }
    out
}

// ── JSON, read as the json module does ───────────────────────────────────────

/// The reader of CPython's `_json` scanner (strict mode), over characters.
struct Reader<'a> {
    s: &'a [char],
    depth: usize,
}

/// Why reading stopped: not JSON (`json.loads` raised ValueError), or nested deeper than MAX_DEPTH.
enum Stop {
    Invalid,
    Deep,
}

impl Reader<'_> {
    fn at(&self, i: usize) -> Option<char> {
        self.s.get(i).copied()
    }

    fn skip_space(&self, mut i: usize) -> usize {
        while matches!(self.at(i), Some(' ' | '\t' | '\n' | '\r')) {
            i += 1;
        }
        i
    }

    fn literal(&self, i: usize, word: &str) -> bool {
        word.chars().enumerate().all(|(k, c)| self.at(i + k) == Some(c))
    }

    fn value(&mut self, i: usize) -> std::result::Result<(Json, usize), Stop> {
        match self.at(i) {
            Some('"') => self.string(i + 1).map(|(s, end)| (Json::Str(s), end)),
            Some('{') => self.nested(i, true),
            Some('[') => self.nested(i, false),
            Some('n') if self.literal(i, "null") => Ok((Json::Null, i + 4)),
            Some('t') if self.literal(i, "true") => Ok((Json::Bool(true), i + 4)),
            Some('f') if self.literal(i, "false") => Ok((Json::Bool(false), i + 5)),
            Some('N') if self.literal(i, "NaN") => Ok((Json::Float(f64::NAN), i + 3)),
            Some('I') if self.literal(i, "Infinity") => Ok((Json::Float(f64::INFINITY), i + 8)),
            Some('-') if self.literal(i, "-Infinity") => Ok((Json::Float(f64::NEG_INFINITY), i + 9)),
            Some(_) => self.number(i),
            None => Err(Stop::Invalid),
        }
    }

    fn number(&self, start: usize) -> std::result::Result<(Json, usize), Stop> {
        let digit = |i: usize| self.at(i).is_some_and(|c| c.is_ascii_digit());
        let mut i = start;
        if self.at(i) == Some('-') {
            i += 1;
        }
        match self.at(i) {
            Some('1'..='9') => {
                while digit(i) {
                    i += 1;
                }
            }
            Some('0') => i += 1,
            _ => return Err(Stop::Invalid),
        }
        let mut is_float = false;
        if self.at(i) == Some('.') && digit(i + 1) {
            is_float = true;
            i += 2;
            while digit(i) {
                i += 1;
            }
        }
        if matches!(self.at(i), Some('e' | 'E')) {
            let mut j = i + 1;
            if matches!(self.at(j), Some('-' | '+')) {
                j += 1;
            }
            if digit(j) {
                while digit(j) {
                    j += 1;
                }
                is_float = true;
                i = j;
            }
        }
        let text: String = self.s[start..i].iter().collect();
        if is_float {
            // Correctly rounded, and past the largest float it is infinity, as float() makes it.
            return text.parse::<f64>().map(|f| (Json::Float(f), i)).map_err(|_| Stop::Invalid);
        }
        let count = text.trim_start_matches('-').len();
        if count > MAX_INT_DIGITS {
            return Err(Stop::Invalid);
        }
        Ok((Json::int(&text), i))
    }

    fn hex4(&self, i: usize) -> Option<u32> {
        let mut value = 0;
        for k in 0..4 {
            value = value * 16 + self.at(i + k)?.to_digit(16)?;
        }
        Some(value)
    }

    /// The string whose first character is at `i` (after the quote), and the index after its end quote.
    fn string(&self, mut i: usize) -> std::result::Result<(String, usize), Stop> {
        let mut out = String::new();
        loop {
            let c = self.at(i).ok_or(Stop::Invalid)?;
            i += 1;
            match c {
                '"' => return Ok((out, i)),
                '\\' => {
                    let e = self.at(i).ok_or(Stop::Invalid)?;
                    i += 1;
                    match e {
                        '"' | '\\' | '/' => out.push(e),
                        'b' => out.push('\u{8}'),
                        'f' => out.push('\u{c}'),
                        'n' => out.push('\n'),
                        'r' => out.push('\r'),
                        't' => out.push('\t'),
                        'u' => {
                            let mut code = self.hex4(i).ok_or(Stop::Invalid)?;
                            i += 4;
                            if (0xd800..0xdc00).contains(&code)
                                && self.at(i) == Some('\\')
                                && self.at(i + 1) == Some('u')
                            {
                                let low = self.hex4(i + 2).ok_or(Stop::Invalid)?;
                                if (0xdc00..0xe000).contains(&low) {
                                    code = 0x10000 + ((code - 0xd800) << 10) + (low - 0xdc00);
                                    i += 6;
                                }
                            }
                            out.push(char::from_u32(code).unwrap_or('\u{fffd}'));
                        }
                        _ => return Err(Stop::Invalid),
                    }
                }
                c if (c as u32) < 0x20 => return Err(Stop::Invalid),
                c => out.push(c),
            }
        }
    }

    /// An object (`dict`) or an array starting at `i`.
    fn nested(&mut self, i: usize, object: bool) -> std::result::Result<(Json, usize), Stop> {
        self.depth += 1;
        if self.depth > MAX_DEPTH {
            return Err(Stop::Deep);
        }
        let close = if object { '}' } else { ']' };
        let mut list = Vec::new();
        let mut dict: Vec<(String, Json)> = Vec::new();
        let mut places: HashMap<String, usize> = HashMap::new();
        let mut i = self.skip_space(i + 1);
        if self.at(i) == Some(close) {
            self.depth -= 1;
            let empty = if object { Json::Dict(dict) } else { Json::List(list) };
            return Ok((empty, i + 1));
        }
        loop {
            if object {
                if self.at(i) != Some('"') {
                    return Err(Stop::Invalid);
                }
                let (key, after) = self.string(i + 1)?;
                i = self.skip_space(after);
                if self.at(i) != Some(':') {
                    return Err(Stop::Invalid);
                }
                let (item, after) = self.value(self.skip_space(i + 1))?;
                match places.get(&key) {
                    Some(&at) => dict[at].1 = item,
                    None => {
                        places.insert(key.clone(), dict.len());
                        dict.push((key, item));
                    }
                }
                i = after;
            } else {
                let (item, after) = self.value(i)?;
                list.push(item);
                i = after;
            }
            i = self.skip_space(i);
            match self.at(i) {
                Some(c) if c == close => break,
                Some(',') => i = self.skip_space(i + 1),
                _ => return Err(Stop::Invalid),
            }
            if self.at(i) == Some(close) {
                return Err(Stop::Invalid); // a trailing comma
            }
        }
        self.depth -= 1;
        Ok((if object { Json::Dict(dict) } else { Json::List(list) }, i + 1))
    }
}

/// `parse_json`: a text that is a JSON object or array, read; None for anything else.
pub fn parse_json(text: &str) -> Option<Json> {
    let stripped = pytext::strip(text);
    if !(stripped.starts_with('{') || stripped.starts_with('[')) {
        return None;
    }
    let s: Vec<char> = stripped.chars().collect();
    let mut reader = Reader { s: &s, depth: 0 };
    match reader.value(0) {
        Ok((value, end)) if reader.skip_space(end) == s.len() => Some(value),
        _ => None,
    }
}

/// `json.loads(text)` for any value; None where it raised (text that is not one JSON value, or nested
/// deeper than MAX_DEPTH).
pub fn loads(text: &str) -> Option<Json> {
    let s: Vec<char> = text.chars().collect();
    let mut reader = Reader { s: &s, depth: 0 };
    let start = reader.skip_space(0);
    match reader.value(start) {
        Ok((value, end)) if reader.skip_space(end) == s.len() => Some(value),
        _ => None,
    }
}

// ── JSON as something to read ────────────────────────────────────────────────

fn is_plain_number_key(key: &str) -> bool {
    plain_number_key().is_match(key)
}

/// `_show`: one value the way a person reads it.
fn show(key: &str, value: &Json) -> Result<String> {
    match value {
        Json::Bool(b) => return Ok(if *b { "ya" } else { "tidak" }.into()),
        Json::Int { negative, digits } if !is_plain_number_key(key) => {
            if digits.parse::<f64>().map_or(true, f64::is_infinite) {
                return Err(Error::Overflow("int too large to convert to float".into()));
            }
            return Ok(if digits.len() >= 4 { thousands(*negative, digits) } else { py_str(value) });
        }
        Json::Float(f) if !is_plain_number_key(key) => {
            return Ok(if f.is_finite() && f.fract() == 0.0 && f.abs() >= 1000.0 {
                thousands(*f < 0.0, &float_int_digits(*f))
            } else {
                pytext::float_repr(*f)
            });
        }
        Json::Str(s)
            if chars(s) >= 4
                && s.chars().all(pytext::is_decimal)
                && !is_plain_number_key(key)
                && !s.starts_with('0') =>
        {
            let count = chars(s);
            if count > MAX_INT_DIGITS {
                return Err(Error::Value(format!(
                    "Exceeds the limit ({MAX_INT_DIGITS} digits) for integer string conversion: value has {count} \
                     digits; use sys.set_int_max_str_digits() to increase the limit"
                )));
            }
            let ascii: String =
                s.chars().filter_map(|c| pytext::decimal_value(c).and_then(|d| char::from_digit(d, 10))).collect();
            let digits = ascii.trim_start_matches('0');
            return Ok(thousands(false, if digits.is_empty() { "0" } else { digits }));
        }
        _ => {}
    }
    Ok(match value {
        Json::Dict(items) => title_of(items).map_or_else(|| dumps(value, None), |(_, title)| title),
        Json::List(items) => format!("{} item", items.len()),
        Json::Null => String::new(),
        other => py_str(other),
    })
}

/// `_title_of`: the field that names a record, and its text.
fn title_of(record: &[(String, Json)]) -> Option<(String, String)> {
    let lowered: Vec<String> = record.iter().map(|(key, _)| pytext::lower(key)).collect();
    for wanted in TITLE_KEYS {
        for ((key, value), low) in record.iter().zip(&lowered) {
            let usable =
                !matches!(value, Json::Null | Json::Dict(_) | Json::List(_)) && *value != Json::Str(String::new());
            if low == wanted && usable {
                return Some((key.clone(), py_str(value)));
            }
        }
    }
    record.iter().find_map(|(key, value)| match value {
        Json::Str(s) if !pytext::strip(s).is_empty() => Some((key.clone(), s.clone())),
        _ => None,
    })
}

/// `_record`: a record as a bold title and its other fields.
fn record(items: &[(String, Json)], bullet: &str) -> Result<String> {
    let title = title_of(items);
    let mut lines = Vec::new();
    for (key, value) in items {
        let is_title = title.as_ref().is_some_and(|(name, _)| name == key);
        if key.starts_with('_') || is_title || value.is_empty_value() {
            continue;
        }
        lines.push(format!("{}: {}", esc(&key.replace('_', " ")), esc(&show(key, value)?)));
    }
    let head = match &title {
        Some((_, text)) => format!("{bullet}<b>{}</b>", esc(text)),
        None => pytext::rstrip(bullet).to_string(),
    };
    let pad = if bullet.is_empty() { "" } else { "   " };
    let mut out = head;
    for line in lines {
        out.push('\n');
        out.push_str(pad);
        out.push_str(&line);
    }
    Ok(pytext::strip(&out).to_string())
}

/// A JSON value as a short message, and whether something was left out.
pub fn json_to_html(data: &Json, rows: i64) -> Result<(String, bool)> {
    match data {
        Json::List(items) if items.is_empty() => Ok(("<i>Tidak ada data.</i>".into(), false)),
        Json::List(items) if items.iter().all(|item| matches!(item, Json::Dict(_))) => {
            let shown = &items[..slice_end(items.len(), rows)];
            let mut blocks = Vec::with_capacity(shown.len());
            for item in shown {
                if let Json::Dict(fields) = item {
                    blocks.push(record(fields, "• ")?);
                }
            }
            let more = items.len() - shown.len();
            let mut text = blocks.join("\n\n");
            if more > 0 {
                text.push_str(&format!("\n\n<i>dan {more} lainnya</i>"));
            }
            Ok((text, more > 0))
        }
        Json::List(items) => {
            let shown = &items[..slice_end(items.len(), rows.saturating_mul(2))];
            let lines =
                shown.iter().map(|item| Ok(format!("• {}", esc(&show("", item)?)))).collect::<Result<Vec<_>>>()?;
            let more = items.len() - shown.len();
            let mut text = lines.join("\n");
            if more > 0 {
                text.push_str(&format!("\n<i>dan {more} lainnya</i>"));
            }
            Ok((text, more > 0))
        }
        Json::Dict(items) => Ok((record(items, "")?, false)),
        other => Ok((esc(&py_str(other)), false)),
    }
}

// ── Markdown to Telegram HTML ────────────────────────────────────────────────

fn safe_link(href: &str) -> &str {
    if href.starts_with("http://") || href.starts_with("https://") || href.starts_with("tg://") { href } else { "" }
}

fn attr_text(token: &Token, name: &str) -> String {
    token.attr(name).map(Attr::text).unwrap_or_default()
}

fn inline(tokens: &[Token]) -> String {
    let mut out = String::new();
    let mut links: Vec<bool> = Vec::new();
    for token in tokens {
        match token.kind {
            "text" => out.push_str(&esc(&token.content)),
            "code_inline" => out.push_str(&format!("<code>{}</code>", esc(&token.content))),
            "softbreak" | "hardbreak" => out.push('\n'),
            "strong_open" => out.push_str("<b>"),
            "strong_close" => out.push_str("</b>"),
            "em_open" => out.push_str("<i>"),
            "em_close" => out.push_str("</i>"),
            "s_open" => out.push_str("<s>"),
            "s_close" => out.push_str("</s>"),
            "link_open" => {
                let href = attr_text(token, "href");
                let href = safe_link(&href);
                links.push(!href.is_empty());
                if !href.is_empty() {
                    out.push_str(&format!("<a href=\"{}\">", attr(href)));
                }
            }
            "link_close" => {
                if links.pop() == Some(true) {
                    out.push_str("</a>");
                }
            }
            "image" => {
                let alt = if token.content.is_empty() { "gambar" } else { &token.content };
                let src = attr_text(token, "src");
                let src = safe_link(&src);
                if src.is_empty() {
                    out.push_str(&esc(alt));
                } else {
                    out.push_str(&format!("<a href=\"{}\">{}</a>", attr(src), esc(alt)));
                }
            }
            _ => out.push_str(&esc(&token.content)),
        }
    }
    out
}

fn plain(tokens: &[Token]) -> String {
    tokens.iter().map(|t| if t.kind == "softbreak" { " " } else { t.content.as_str() }).collect()
}

/// A small table as aligned monospace; a wide one as a block per row, which a phone shows without scrolling.
fn table(rows: &[Vec<String>]) -> String {
    let Some(head) = rows.first() else { return String::new() };
    let widths: Vec<usize> =
        (0..head.len()).map(|i| rows.iter().map(|r| r.get(i).map_or(0, |c| chars(c))).max().unwrap_or(0)).collect();
    if widths.iter().sum::<usize>() + 2 * widths.len().saturating_sub(1) <= TABLE_WIDTH {
        let mut lines: Vec<String> = rows
            .iter()
            .map(|row| {
                let cells: Vec<String> = row
                    .iter()
                    .enumerate()
                    .map(|(i, cell)| format!("{cell}{}", " ".repeat(widths[i].saturating_sub(chars(cell)))))
                    .collect();
                pytext::rstrip(&cells.join("  ")).to_string()
            })
            .collect();
        lines.insert(1, widths.iter().map(|w| "─".repeat(*w)).collect::<Vec<_>>().join("  "));
        return format!("<pre>{}</pre>", esc(&lines.join("\n")));
    }
    let blocks: Vec<String> = rows[1..]
        .iter()
        .map(|row| {
            let title = row.first().map_or("", String::as_str);
            let rest: Vec<String> = row
                .iter()
                .enumerate()
                .skip(1)
                .filter(|(i, cell)| *i < head.len() && !cell.is_empty())
                .map(|(i, cell)| format!("{}: {}", esc(&head[i]), esc(cell)))
                .collect();
            let mut block = format!("<b>{}</b>", esc(title));
            if !rest.is_empty() {
                block.push('\n');
                block.push_str(&rest.join("\n"));
            }
            block
        })
        .collect();
    blocks.join("\n\n")
}

/// `[\w+#-]{1,20}` matched whole: a language name that is safe in a class.
fn is_language(text: &str) -> bool {
    let count = chars(text);
    (1..=20).contains(&count) && text.chars().all(|c| pytext::is_word(c) || matches!(c, '+' | '#' | '-'))
}

struct Level {
    ordered: bool,
    n: i64,
}

/// Markdown as the HTML Telegram accepts. Headings become bold lines, lists get bullets, tables fit a phone.
pub fn markdown_to_html(text: &str) -> String {
    let tokens = markdown::parse(text, false);
    let children = |at: usize| tokens.get(at).and_then(|t| t.children.as_deref()).unwrap_or(&[]);
    let mut out: Vec<String> = Vec::new();
    let mut lists: Vec<Level> = Vec::new();
    let mut rows: Option<Vec<Vec<String>>> = None;
    let mut row: Vec<String> = Vec::new();
    let mut index = 0;
    while index < tokens.len() {
        let token = &tokens[index];
        match token.kind {
            "heading_open" => {
                out.push(format!("<b>{}</b>\n\n", inline(children(index + 1))));
                index += 3;
                continue;
            }
            "paragraph_open" => {
                let ending = if lists.is_empty() { "\n\n" } else { "\n" };
                out.push(inline(children(index + 1)) + ending);
                index += 3;
                continue;
            }
            "bullet_list_open" | "ordered_list_open" => {
                let start = match token.attr("start") {
                    Some(Attr::Int(n)) if *n != 0 => *n,
                    Some(Attr::Text(s)) if !s.is_empty() => s.parse().unwrap_or(1),
                    _ => 1,
                };
                lists.push(Level { ordered: token.kind == "ordered_list_open", n: start });
            }
            "bullet_list_close" | "ordered_list_close" => {
                lists.pop();
                if lists.is_empty() {
                    out.push("\n".into());
                }
            }
            "list_item_open" => {
                let depth = lists.len();
                if let Some(level) = lists.last_mut() {
                    let marker = if level.ordered {
                        format!("{}.", level.n)
                    } else if depth == 1 {
                        "•".into()
                    } else {
                        "◦".into()
                    };
                    level.n += 1;
                    out.push(format!("{}{marker} ", "   ".repeat(depth - 1)));
                }
            }
            "blockquote_open" => out.push("<blockquote>".into()),
            "blockquote_close" => {
                if let Some(last) = out.last_mut() {
                    let kept = last.trim_end_matches('\n').len();
                    last.truncate(kept);
                }
                out.push("</blockquote>\n\n".into());
            }
            "fence" | "code_block" => {
                let language = pytext::strip(&token.info).split(' ').next().unwrap_or("");
                let class = if is_language(language) {
                    format!(" class=\"language-{}\"", attr(language))
                } else {
                    String::new()
                };
                out.push(format!("<pre><code{class}>{}</code></pre>\n\n", esc(pytext::rstrip(&token.content))));
            }
            "hr" => out.push("──────────\n\n".into()),
            "table_open" => rows = Some(Vec::new()),
            "tr_open" => row = Vec::new(),
            "inline" if rows.is_some() => {
                row.push(pytext::strip(&plain(token.children.as_deref().unwrap_or(&[]))).to_string());
            }
            "tr_close" => {
                if let Some(rows) = rows.as_mut() {
                    rows.push(std::mem::take(&mut row));
                }
            }
            "table_close" => {
                if let Some(done) = rows.take() {
                    out.push(table(&done) + "\n\n");
                }
            }
            _ => {}
        }
        index += 1;
    }
    pytext::strip(&collapse_blank_lines(&out.concat())).to_string()
}

// ── A message, ready to send ─────────────────────────────────────────────────

/// Markdown cut into pieces at blank lines outside code blocks, so each piece converts on its own.
fn split(text: &str, limit: usize) -> Vec<String> {
    let mut pieces: Vec<String> = Vec::new();
    let mut current: Vec<&str> = Vec::new();
    let mut size = 0;
    let mut fence = false;
    let early = limit as f64 * 0.6;
    for line in text.split('\n') {
        if lstrip(line).starts_with("```") {
            fence = !fence;
        }
        if !fence && pytext::strip(line).is_empty() && size as f64 > early {
            pieces.push(current.join("\n"));
            current.clear();
            size = 0;
            continue;
        }
        let length = chars(line);
        if size + length > limit && !current.is_empty() && !fence {
            pieces.push(current.join("\n"));
            current.clear();
            size = 0;
        }
        current.push(line);
        size += length + 1;
    }
    if !current.is_empty() {
        pieces.push(current.join("\n"));
    }
    pieces.retain(|p| !pytext::strip(p).is_empty());
    pieces
}

/// Plain text cut at a line break past the middle of `limit`, or at `limit`.
fn hard_split(text: &str, limit: usize) -> Vec<String> {
    let mut parts = Vec::new();
    let mut rest: Vec<char> = pytext::strip(text).chars().collect();
    while rest.len() > limit {
        let cut = rest[..limit].iter().rposition(|c| *c == '\n').filter(|at| *at > limit / 2).unwrap_or(limit);
        parts.push(rest[..cut].iter().collect());
        let after = rest[cut..].iter().position(|c| !pytext::is_space(*c)).map_or(rest.len(), |at| cut + at);
        rest.drain(..after);
    }
    if !rest.is_empty() {
        parts.push(rest.into_iter().collect());
    }
    parts
}

/// Lines that only link to this server, removed.
pub fn drop_local_links(text: &str) -> String {
    let kept = local_link_line().sub_with(text, 0, |_, _| String::new());
    pytext::strip(&collapse_blank_lines(&kept)).to_string()
}

/// chat_widgets.as_text: the answer for a place that cannot draw cards (Telegram, the terminal): choices
/// become a list, a card its fallback lines.
pub fn as_text(markdown: &str) -> String {
    widget_block().sub_with(markdown, 0, |chars, m| {
        let kind = m.group(chars, 1).unwrap_or_default();
        let body = m.group(chars, 2).unwrap_or_default();
        let mut lines: Vec<&str> =
            pytext::splitlines(&body).into_iter().map(pytext::strip).filter(|l| !l.is_empty()).collect();
        if kind == "pilihan" {
            return lines
                .iter()
                .map(|line| {
                    let text =
                        if pytext::lower(line) == "@lokasi" { "Kirim lokasimu, atau tulis alamatnya" } else { line };
                    format!("- {text}")
                })
                .collect::<Vec<_>>()
                .join("\n");
        }
        let is_id = |line: &str| line.len() == 10 && line.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'));
        if lines.first().is_some_and(|first| is_id(first)) {
            lines.remove(0);
        }
        lines.join("\n\n")
    })
}

/// What to send for `text`. `style` "auto" makes it read well, "plain" sends it as it is. With `summarize`
/// (a web page can hold the rest), long text or a long table becomes one short message.
pub fn compose(text: &str, style: &str, summarize: bool) -> Result<Message> {
    let dropped = drop_local_links(&as_text(text));
    let text = if dropped.is_empty() { text } else { &dropped };
    if style == "plain" {
        return Ok(Message { parts: hard_split(text, MESSAGE_LIMIT), html: false, cut: false });
    }
    if let Some(data) = parse_json(text) {
        let (body, cut) = json_to_html(&data, if summarize { SUMMARY_ROWS } else { 40 })?;
        if !summarize && chars(&body) > MESSAGE_LIMIT {
            let mut parts: Vec<String> = split(text, MESSAGE_LIMIT).iter().map(|p| markdown_to_html(p)).collect();
            if parts.is_empty() {
                parts.push(esc(head(text, MESSAGE_LIMIT)));
            }
            return Ok(Message { parts, html: true, cut: true });
        }
        return Ok(Message { parts: vec![body], html: true, cut });
    }
    if summarize && chars(text) > LONG_TEXT {
        let pieces = split(text, LONG_TEXT);
        let first = pieces.first().ok_or_else(|| Error::Index("list index out of range".into()))?;
        let part = markdown_to_html(first) + "\n\n<i>…bersambung di halaman lengkap</i>";
        return Ok(Message { parts: vec![part], html: true, cut: true });
    }
    let mut parts: Vec<String> = split(text, MESSAGE_LIMIT).iter().map(|p| markdown_to_html(p)).collect();
    if parts.is_empty() {
        parts.push(String::new());
    }
    Ok(Message { parts, html: true, cut: false })
}

// ── Telegram's limits ────────────────────────────────────────────────────────

/// An open tag as (name, opening tag); None for one that is flattened away.
type Tag = Option<(String, String)>;

/// A place a message can be cut: the byte and the characters before it, and the tags open there.
struct Cut {
    at: usize,
    count: usize,
    open: Vec<Tag>,
}

fn closers(open: &[Tag]) -> String {
    open.iter().rev().flatten().map(|(name, _)| format!("</{name}>")).collect()
}

fn openers(open: &[Tag]) -> String {
    open.iter().flatten().map(|(_, tag)| tag.as_str()).collect()
}

fn shows_text(part: &str) -> bool {
    let mut inside = false;
    part.chars().any(|c| {
        match c {
            '<' => inside = true,
            '>' => inside = false,
            _ => return !inside && !pytext::is_space(c),
        }
        false
    })
}

/// Telegram HTML as messages it accepts: each at most `limit` characters (UTF-16 units, an entity counted
/// once) and valid on its own, with the open tags closed at a cut and opened again after it. A cut falls at a
/// line break, else a space. A quote in a quote and a link in a link, which Telegram refuses, are flattened,
/// and a message with nothing to read is dropped.
pub fn fit(html: &str, limit: usize) -> Vec<String> {
    let limit = limit.max(2);
    let mut parts = Vec::new();
    let mut open: Vec<Tag> = Vec::new();
    let mut current = String::new();
    let mut count = 0;
    let (mut line, mut space): (Option<Cut>, Option<Cut>) = (None, None);
    let mut rest = html;
    while let Some(first) = rest.chars().next() {
        if let Some(end) = (first == '<').then(|| rest.find('>')).flatten() {
            let tag = &rest[..=end];
            rest = &rest[end + 1..];
            if tag.starts_with("</") {
                if let Some(Some((name, _))) = open.pop() {
                    current.push_str(&format!("</{name}>"));
                }
            } else {
                let name = tag[1..tag.len() - 1].split(' ').next().unwrap_or_default().to_string();
                let nested =
                    matches!(name.as_str(), "a" | "blockquote") && open.iter().flatten().any(|(n, _)| *n == name);
                if nested {
                    open.push(None);
                } else {
                    current.push_str(tag);
                    open.push(Some((name, tag.to_string())));
                }
            }
            continue;
        }
        let entity = (first == '&').then(|| rest.find(';')).flatten().filter(|end| *end <= 10);
        let (unit, width) = match entity {
            Some(end) => (&rest[..=end], if rest.starts_with("&#") { 2 } else { 1 }),
            None => (&rest[..first.len_utf8()], first.len_utf16()),
        };
        if count > 0 && count + width > limit {
            let good = |cut: &Cut| cut.count > limit / 2;
            let cut = line.take().filter(good).or_else(|| space.take().filter(good));
            let (at, kept, tags) = match cut {
                Some(cut) => (cut.at, cut.count, cut.open),
                None => (current.len(), count, open.clone()),
            };
            let after = current.split_off(at);
            current.push_str(&closers(&tags));
            parts.push(std::mem::replace(&mut current, openers(&tags) + &after));
            count -= kept;
            (line, space) = (None, None);
        }
        current.push_str(unit);
        count += width;
        rest = &rest[unit.len()..];
        if unit == "\n" {
            line = Some(Cut { at: current.len(), count, open: open.clone() });
        } else if unit == " " {
            space = Some(Cut { at: current.len(), count, open: open.clone() });
        }
    }
    current.push_str(&closers(&open));
    parts.push(current);
    parts.retain(|part| shows_text(part));
    parts
}

// ── The page a button opens ──────────────────────────────────────────────────

fn cell(value: Option<&Json>) -> Result<String> {
    Ok(match value {
        Some(Json::Dict(items)) => {
            esc(&title_of(items).map_or_else(|| dumps(&Json::Dict(items.clone()), None), |t| t.1))
        }
        Some(Json::List(items)) => {
            let shown = items[..items.len().min(20)].iter().map(|v| show("", v)).collect::<Result<Vec<_>>>()?;
            esc(&shown.join(", "))
        }
        Some(Json::Str(s)) => esc(s),
        Some(other) => esc(&show("", other)?),
        None => String::new(),
    })
}

/// The content of a page: rows as a table, an object as a list of fields, anything else as Markdown.
pub fn body_html(text: &str) -> Result<String> {
    match parse_json(text) {
        Some(Json::List(records)) if !records.is_empty() && records.iter().all(|r| matches!(r, Json::Dict(_))) => {
            let mut columns: Vec<&str> = Vec::new();
            let mut seen: HashSet<&str> = HashSet::new();
            let dicts: Vec<&Vec<(String, Json)>> =
                records.iter().filter_map(|r| if let Json::Dict(d) = r { Some(d) } else { None }).collect();
            for fields in &dicts {
                for (key, _) in fields.iter() {
                    if !key.starts_with('_') && seen.insert(key) {
                        columns.push(key);
                    }
                }
            }
            let head: String = columns.iter().map(|c| format!("<th>{}</th>", esc(&c.replace('_', " ")))).collect();
            let mut body = String::new();
            for fields in &dicts {
                let lookup: HashMap<&str, &Json> = fields.iter().map(|(k, v)| (k.as_str(), v)).collect();
                body.push_str("<tr>");
                for column in &columns {
                    body.push_str(&format!("<td>{}</td>", cell(lookup.get(column).copied())?));
                }
                body.push_str("</tr>");
            }
            Ok(format!(
                "<p class=\"count\">{} baris</p><div class=\"scroll\"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>",
                records.len()
            ))
        }
        Some(Json::Dict(fields)) => {
            let mut items = String::new();
            for (key, value) in fields.iter().filter(|(k, _)| !k.starts_with('_')) {
                items.push_str(&format!("<dt>{}</dt><dd>{}</dd>", esc(&key.replace('_', " ")), cell(Some(value))?));
            }
            Ok(format!("<dl>{items}</dl>"))
        }
        Some(data) => Ok(format!("<pre>{}</pre>", esc(&dumps(&data, Some(2))))),
        None => Ok(markdown::render(text, false, true)),
    }
}

const PAGE_TOP: &str = r#"<!doctype html>
<html lang="id"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="robots" content="noindex">
<title>"#;
const PAGE_MIDDLE: &str = r#"</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
:root { color-scheme: light dark; --bg: var(--tg-theme-bg-color, #fbfaf7); --text: var(--tg-theme-text-color, #1d1b17);
  --hint: var(--tg-theme-hint-color, #6b665c); --link: var(--tg-theme-link-color, #1f6f5c); --line: color-mix(in srgb, var(--text) 14%, transparent);
  --soft: var(--tg-theme-secondary-bg-color, #f1eee6); }
@media (prefers-color-scheme: dark) { :root { --bg: var(--tg-theme-bg-color, #161512); --text: var(--tg-theme-text-color, #ece8de);
  --hint: var(--tg-theme-hint-color, #a39d90); --link: var(--tg-theme-link-color, #7fd1b9); --soft: var(--tg-theme-secondary-bg-color, #22201b); } }
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--text); font: 16px/1.55 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }
main { max-width: 760px; margin: 0 auto; padding: 20px 16px 48px; }
header { margin-bottom: 18px; padding-bottom: 14px; border-bottom: 1px solid var(--line); }
h1 { margin: 0; font-size: 22px; line-height: 1.25; letter-spacing: -0.01em; }
.sub { margin: 4px 0 0; color: var(--hint); font-size: 13.5px; }
a { color: var(--link); }
h2, h3 { margin: 22px 0 8px; font-size: 18px; }
p, ul, ol { margin: 0 0 12px; }
blockquote { margin: 0 0 12px; padding: 4px 12px; border-left: 3px solid var(--link); color: var(--hint); }
code { padding: 1px 5px; border-radius: 5px; background: var(--soft); font: 13.5px ui-monospace, SFMono-Regular, Menlo, monospace; }
pre { padding: 12px; overflow-x: auto; border-radius: 10px; background: var(--soft); font: 13px/1.5 ui-monospace, SFMono-Regular, Menlo, monospace; }
pre code { padding: 0; background: none; }
.scroll { overflow-x: auto; border: 1px solid var(--line); border-radius: 10px; }
table { width: 100%; border-collapse: collapse; font-size: 14px; font-variant-numeric: tabular-nums; }
th, td { padding: 8px 10px; border-bottom: 1px solid var(--line); text-align: left; vertical-align: top; white-space: nowrap; }
th { position: sticky; top: 0; background: var(--soft); color: var(--hint); font-size: 12.5px; font-weight: 600; text-transform: capitalize; }
tr:last-child td { border-bottom: 0; }
.count { color: var(--hint); font-size: 13px; }
dl { display: grid; grid-template-columns: max-content 1fr; gap: 8px 16px; margin: 0; }
dt { color: var(--hint); text-transform: capitalize; }
dd { margin: 0; overflow-wrap: anywhere; }
img { max-width: 100%; border-radius: 10px; }
</style></head>
<body><main><header><h1>"#;
const PAGE_END: &str = r#"
</main>
<script>try { const app = window.Telegram && window.Telegram.WebApp; if (app) { app.ready(); app.expand(); } } catch (e) { /* opened outside Telegram */ }</script>
</body></html>"#;

/// A whole page for Telegram's in-app window or a browser. Colours follow the Telegram theme when there is one.
pub fn page_html(title: &str, subtitle: &str, text: &str) -> Result<String> {
    let title = esc(title);
    let subtitle = if subtitle.is_empty() { String::new() } else { format!("<p class=\"sub\">{}</p>", esc(subtitle)) };
    let body = body_html(text)?;
    Ok(format!("{PAGE_TOP}{title}{PAGE_MIDDLE}{title}</h1>{subtitle}</header>\n{body}{PAGE_END}"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn json_is_read_as_the_json_module_reads_it() {
        assert_eq!(parse_json("[-0]"), Some(Json::List(vec![Json::int("0")])));
        assert_eq!(
            parse_json(r#"{"a":1,"b":2,"a":3}"#),
            Some(Json::Dict(vec![("a".into(), Json::int("3")), ("b".into(), Json::int("2"))]))
        );
        assert_eq!(parse_json("[1e400]"), Some(Json::List(vec![Json::Float(f64::INFINITY)])));
        for bad in ["[1,]", "[01]", "{\"a\": 1,}", "[\"\t\"]", "[1.]", "{1: 2}", "[] x", "[\"\\x\"]"] {
            assert_eq!(parse_json(bad), None, "{bad}");
        }
        let deep = format!("{}{}", "[".repeat(MAX_DEPTH + 1), "]".repeat(MAX_DEPTH + 1));
        assert_eq!(parse_json(&deep), None, "too deep to read is sent as text");
        let deepest = "[".repeat(200_000);
        assert_eq!(parse_json(&deepest), None, "never recurses past MAX_DEPTH");
    }

    #[test]
    fn fit_cuts_where_telegram_accepts_it() {
        assert_eq!(fit("<b>halo</b>", 100), ["<b>halo</b>"]);
        assert_eq!(
            fit("<pre><code class=\"language-py\">satu\ndua\ntiga</code></pre>", 9),
            [
                "<pre><code class=\"language-py\">satu\ndua\n</code></pre>",
                "<pre><code class=\"language-py\">tiga</code></pre>"
            ]
        );
        assert_eq!(fit("aaaa bbbb cccc", 11), ["aaaa bbbb ", "cccc"]);
        assert_eq!(fit("&amp;&amp;&amp;", 2), ["&amp;&amp;", "&amp;"]);
        assert_eq!(fit("😀😀😀", 4), ["😀😀", "😀"]);
        assert_eq!(fit("<blockquote>a <blockquote>b</blockquote></blockquote>", 100), ["<blockquote>a b</blockquote>"]);
        assert_eq!(fit("<a href=\"u\">a <a href=\"v\">b</a> c</a>", 100), ["<a href=\"u\">a b c</a>"]);
        assert_eq!(fit("<blockquote></blockquote>", 100), Vec::<String>::new());
    }

    #[test]
    fn numbers_print_as_python_prints_them() {
        assert_eq!(float_int_digits(1e20), "100000000000000000000");
        assert_eq!(float_int_digits(2f64.powi(70)), "1180591620717411303424");
        assert_eq!(thousands(true, "1234567"), "-1.234.567");
        assert_eq!(show("harga", &Json::Float(1234.0)).unwrap(), "1.234");
        assert_eq!(show("id", &Json::int("12345")).unwrap(), "12345");
        assert_eq!(show("total", &Json::Str("١٢٣٤".into())).unwrap(), "1.234");
        assert_eq!(
            dumps(&Json::List(vec![Json::Float(f64::NAN), Json::Str("\u{1}\"".into())]), None),
            r#"[NaN, "\u0001\""]"#
        );
    }
}
