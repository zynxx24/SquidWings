//! Large documents: find, read and pull out the part a person asks for.
//!
//! A 70 MB text holds what was asked somewhere in the middle; a model that reads from the top sees a
//! sliver of it and answers from the wrong part. These operations work on the whole file, each within the
//! two-second rule on 70 MB: the outline of a document, a ranked search (the question's words, an exact
//! phrase, or a pattern), a range of lines or a whole section, every email, phone number, date or amount in
//! it, and filters, groups and sums over a CSV or a workbook sheet.
//!
//! The worker keeps documents in memory (`KEEP_BYTES`, dropped after `IDLE`), keyed by path, size and
//! modification time, so the next question about the same file starts at once.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::fmt::Write as _;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::{Duration, Instant, SystemTime};

use memchr::memmem;
use rayon::prelude::*;
use regex::Regex;
use serde::Deserialize;
use serde_json::{Map, Value, json};

/// Memory the kept documents may use in all (text, folded text, line starts, tables).
const KEEP_BYTES: usize = 480 << 20;
/// A document not asked about for this long is dropped.
const IDLE: Duration = Duration::from_secs(20 * 60);
/// The largest file read: well above the upload limit.
const MAX_FILE_BYTES: u64 = 512 << 20;
/// A passage (what a search ranks) ends at a blank line once it has this much text, or at these caps.
const PASSAGE_MIN_CHARS: usize = 300;
const PASSAGE_MAX_CHARS: usize = 3000;
const PASSAGE_MAX_LINES: usize = 30;
/// The most text one answer carries; the model asks again for more.
const ANSWER_CHARS: usize = 60_000;
const SHOWN_PASSAGE_CHARS: usize = 2500;
const SHOWN_LINE_CHARS: usize = 400;
const MAX_HEADINGS_SHOWN: usize = 300;
/// A regex may compile to at most this much memory.
const REGEX_BYTES: usize = 50 << 20;

// ── reading and keeping documents ──────────────────────────────────

/// A document in memory: its text, the same text with letters folded to lowercase (byte for byte the
/// same length, so a hit in one is a hit in the other), where each line starts, and its passages.
pub struct Doc {
    text: String,
    folded: Vec<u8>,
    lines: Vec<usize>,
    /// Passages as (first line, end line), lines counted from 0, end not included.
    passages: Vec<(usize, usize)>,
    headings: OnceLock<Vec<Heading>>,
    /// Its tables: the one a table file is, or the Markdown tables a document's text holds.
    tables: OnceLock<Result<Vec<Table>, String>>,
}

#[derive(Clone)]
struct Heading {
    line: usize,
    level: usize,
    title: String,
}

type Key = (PathBuf, u64, Option<SystemTime>);

struct Kept<T> {
    key: Key,
    item: Arc<T>,
    used: Instant,
}

fn docs() -> &'static Mutex<Vec<Kept<Doc>>> {
    static DOCS: OnceLock<Mutex<Vec<Kept<Doc>>>> = OnceLock::new();
    DOCS.get_or_init(|| Mutex::new(Vec::new()))
}

fn books() -> &'static Mutex<Vec<Kept<Table>>> {
    static BOOKS: OnceLock<Mutex<Vec<Kept<Table>>>> = OnceLock::new();
    BOOKS.get_or_init(|| Mutex::new(Vec::new()))
}

/// Lowercase without changing any character's length in bytes: a letter whose lowercase is longer (or
/// several letters) stays as it is. Offsets in the folded text are offsets in the original.
pub fn fold(text: &str) -> Vec<u8> {
    let mut out = Vec::with_capacity(text.len());
    if text.is_ascii() {
        out.extend(text.bytes().map(|b| b.to_ascii_lowercase()));
        return out;
    }
    for c in text.chars() {
        if c.is_ascii() {
            out.push(c.to_ascii_lowercase() as u8);
            continue;
        }
        let mut lower = c.to_lowercase();
        let first = lower.next().unwrap_or(c);
        let same = lower.next().is_none() && first.len_utf8() == c.len_utf8();
        let mut buffer = [0u8; 4];
        out.extend_from_slice((if same { first } else { c }).encode_utf8(&mut buffer).as_bytes());
    }
    out
}

fn folded_string(text: &str) -> String {
    String::from_utf8(fold(text)).unwrap_or_default()
}

/// `fold` on every core: the text is cut at line ends, so no character is split.
fn fold_parallel(text: &str) -> Vec<u8> {
    const PIECE: usize = 4 << 20;
    if text.len() <= PIECE {
        return fold(text);
    }
    let mut cuts = vec![0];
    let mut last = 0;
    while last + PIECE < text.len() {
        let want = last + PIECE;
        last = memchr::memchr(b'\n', &text.as_bytes()[want..]).map_or(text.len(), |at| want + at + 1);
        cuts.push(last);
    }
    if last < text.len() {
        cuts.push(text.len());
    }
    let pieces: Vec<Vec<u8>> = cuts.par_windows(2).map(|w| fold(&text[w[0]..w[1]])).collect();
    pieces.concat()
}

fn line_text<'a>(text: &'a str, lines: &[usize], line: usize) -> &'a str {
    let start = lines[line];
    let end = lines.get(line + 1).map_or(text.len(), |next| next - 1);
    let body = &text[start..end.max(start)];
    body.strip_suffix('\n').unwrap_or(body).trim_end_matches('\r')
}

fn passages(text: &str, lines: &[usize]) -> Vec<(usize, usize)> {
    let mut out = Vec::new();
    let mut first = 0;
    let mut chars = 0;
    for line in 0..lines.len() {
        let body = line_text(text, lines, line);
        chars += body.len();
        let blank = body.trim().is_empty();
        if (blank && chars >= PASSAGE_MIN_CHARS) || line + 1 - first >= PASSAGE_MAX_LINES || chars >= PASSAGE_MAX_CHARS
        {
            out.push((first, line + 1));
            first = line + 1;
            chars = 0;
        }
    }
    if first < lines.len() {
        out.push((first, lines.len()));
    }
    out
}

/// The text of a file: UTF-8, UTF-16 with its mark, or Windows-1252 when it is not UTF-8 at all (old
/// exports). A file with NUL bytes near the start is not text.
fn decode(bytes: Vec<u8>) -> Result<String, String> {
    let utf16 = |rest: &[u8], big: bool| {
        let units: Vec<u16> = rest
            .chunks_exact(2)
            .map(|p| if big { u16::from_be_bytes([p[0], p[1]]) } else { u16::from_le_bytes([p[0], p[1]]) })
            .collect();
        String::from_utf16_lossy(&units)
    };
    match bytes.as_slice() {
        [0xFF, 0xFE, rest @ ..] => return Ok(utf16(rest, false)),
        [0xFE, 0xFF, rest @ ..] => return Ok(utf16(rest, true)),
        _ => {}
    }
    let start = if bytes.starts_with(&[0xEF, 0xBB, 0xBF]) { 3 } else { 0 };
    if memchr::memchr(0, &bytes[start..bytes.len().min(start + 8192)]).is_some() {
        return Err("file ini biner, bukan teks".into());
    }
    let body = &bytes[start..];
    if let Ok(text) = std::str::from_utf8(body) {
        return Ok(text.to_string());
    }
    let multibyte = body.utf8_chunks().any(|chunk| !chunk.valid().is_ascii());
    Ok(if multibyte {
        String::from_utf8_lossy(body).into_owned()
    } else {
        body.iter().map(|&b| char::from(b)).collect()
    })
}

impl Doc {
    pub fn from_text(text: String) -> Doc {
        let mut lines = Vec::new();
        if !text.is_empty() {
            lines.push(0);
            lines.extend(memchr::memchr_iter(b'\n', text.as_bytes()).map(|at| at + 1).filter(|&at| at < text.len()));
        }
        let folded = fold_parallel(&text);
        let passages = passages(&text, &lines);
        Doc { text, folded, lines, passages, headings: OnceLock::new(), tables: OnceLock::new() }
    }

    fn line_of(&self, offset: usize) -> usize {
        self.lines.partition_point(|&start| start <= offset).saturating_sub(1)
    }

    fn passage_of(&self, line: usize) -> usize {
        self.passages.partition_point(|&(first, _)| first <= line).saturating_sub(1)
    }

    fn line(&self, line: usize) -> &str {
        line_text(&self.text, &self.lines, line)
    }

    /// Lines `first..end` (from 0, end not included) as one text.
    fn range_text(&self, first: usize, end: usize) -> &str {
        if first >= end || first >= self.lines.len() {
            return "";
        }
        let stop = self.lines.get(end).map_or(self.text.len(), |&next| next);
        self.text[self.lines[first]..stop].trim_end_matches(['\n', '\r'])
    }

    /// The byte range of lines `first..end`.
    fn span(&self, first: usize, end: usize) -> (usize, usize) {
        (self.lines[first], self.lines.get(end).map_or(self.text.len(), |&next| next))
    }

    fn headings(&self) -> &[Heading] {
        self.headings.get_or_init(|| {
            (0..self.lines.len())
                .into_par_iter()
                .filter_map(|line| heading(self.line(line)).map(|(level, title)| Heading { line, level, title }))
                .collect()
        })
    }

    fn cost(&self) -> usize {
        let table = match self.tables.get() {
            Some(Ok(tables)) => tables.iter().map(Table::cost).sum(),
            _ => 0,
        };
        self.text.len() + self.folded.len() + self.lines.len() * 8 + self.passages.len() * 16 + table
    }
}

fn key_of(path: &Path) -> Result<Key, String> {
    let meta = std::fs::metadata(path).map_err(|err| format!("file tidak terbaca: {} ({err})", path.display()))?;
    if !meta.is_file() {
        return Err(format!("bukan file: {}", path.display()));
    }
    if meta.len() > MAX_FILE_BYTES {
        return Err(format!("file lebih dari {} MB", MAX_FILE_BYTES >> 20));
    }
    Ok((path.to_path_buf(), meta.len(), meta.modified().ok()))
}

/// The item kept for `key`, if any; drops what went idle or no longer matches its file.
fn find<T>(kept: &mut Vec<Kept<T>>, key: &Key) -> Option<Arc<T>> {
    let now = Instant::now();
    kept.retain(|entry| now.duration_since(entry.used) < IDLE && (entry.key.0 != key.0 || entry.key == *key));
    let entry = kept.iter_mut().find(|entry| entry.key == *key)?;
    entry.used = now;
    Some(Arc::clone(&entry.item))
}

fn keep<T>(kept: &mut Vec<Kept<T>>, key: Key, item: &Arc<T>, cost: impl Fn(&T) -> usize, budget: usize) {
    kept.retain(|entry| entry.key.0 != key.0);
    kept.push(Kept { key, item: Arc::clone(item), used: Instant::now() });
    kept.sort_by_key(|entry| entry.used);
    while kept.len() > 1 && kept.iter().map(|entry| cost(&entry.item)).sum::<usize>() > budget {
        kept.remove(0);
    }
}

/// The document at `path`, read now or kept from before; and whether it was kept.
pub fn open(path: &Path) -> Result<(Arc<Doc>, bool), String> {
    let key = key_of(path)?;
    if let Ok(mut kept) = docs().lock()
        && let Some(doc) = find(&mut kept, &key)
    {
        return Ok((doc, true));
    }
    let bytes = std::fs::read(path).map_err(|err| format!("file tidak terbaca: {err}"))?;
    let doc = Arc::new(Doc::from_text(decode(bytes)?));
    if let Ok(mut kept) = docs().lock() {
        keep(&mut kept, key, &doc, Doc::cost, KEEP_BYTES);
    }
    Ok((doc, false))
}

// ── small helpers ────────────────────────────────────────────────────

fn floor_boundary(text: &str, mut at: usize) -> usize {
    at = at.min(text.len());
    while !text.is_char_boundary(at) {
        at -= 1;
    }
    at
}

fn clip(text: &str, max: usize) -> String {
    if text.len() <= max {
        return text.to_string();
    }
    format!("{} …", &text[..floor_boundary(text, max)])
}

/// About `width` bytes of `text` with byte `at` inside, marked where it was cut.
fn around(text: &str, at: usize, width: usize) -> String {
    if text.len() <= width {
        return text.to_string();
    }
    let start = floor_boundary(text, at.saturating_sub(width / 3));
    let end = floor_boundary(text, start + width);
    let before = if start > 0 { "… " } else { "" };
    let after = if end < text.len() { " …" } else { "" };
    format!("{before}{}{after}", &text[start..end])
}

const STOPWORDS: &[&str] = &[
    "yang",
    "dan",
    "di",
    "ke",
    "dari",
    "untuk",
    "dengan",
    "ini",
    "itu",
    "ada",
    "atau",
    "pada",
    "dalam",
    "tidak",
    "akan",
    "juga",
    "oleh",
    "karena",
    "sebagai",
    "adalah",
    "bahwa",
    "saya",
    "kami",
    "kita",
    "mereka",
    "dia",
    "nya",
    "tersebut",
    "dapat",
    "bisa",
    "sudah",
    "telah",
    "belum",
    "lebih",
    "secara",
    "atas",
    "bagi",
    "hal",
    "para",
    "the",
    "a",
    "an",
    "of",
    "to",
    "in",
    "for",
    "and",
    "or",
    "is",
    "are",
    "was",
    "were",
    "be",
    "on",
    "at",
    "by",
    "with",
    "as",
    "it",
    "this",
    "that",
    "from",
    "not",
    "no",
    "if",
    "then",
    "but",
    "so",
    "do",
    "does",
    "what",
    "where",
    "when",
    "who",
    "how",
    "which",
    "cari",
    "carikan",
    "tolong",
    "apa",
    "mana",
    "berapa",
    "siapa",
    "kapan",
    "bagaimana",
    "semua",
    "file",
    "dokumen",
    "isi",
    "tentang",
    "mengenai",
    "soal",
    "yg",
    "dgn",
    "utk",
    "tdk",
    "mohon",
    "minta",
    "tampilkan",
    "tunjukkan",
    "berikan",
    "sebutkan",
];

fn words(folded: &str) -> impl Iterator<Item = &str> {
    folded.split(|c: char| !c.is_alphanumeric()).filter(|w| !w.is_empty())
}

// ── outline ──────────────────────────────────────────────────────────

/// A line that looks like a heading: Markdown `#`, `BAB`/`Pasal`/`Bagian`/`Chapter`, a numbered title
/// ("3.2 Biaya"), or a short line in capitals.
fn heading(line: &str) -> Option<(usize, String)> {
    let trimmed = line.trim();
    if trimmed.len() < 3 || trimmed.len() > 120 {
        return None;
    }
    if let Some(rest) = trimmed.strip_prefix('#') {
        let level = 1 + rest.chars().take_while(|&c| c == '#').count();
        let title = rest.trim_start_matches('#');
        return (level <= 6 && title.starts_with(' ') && !title.trim().is_empty())
            .then(|| (level, title.trim().to_string()));
    }
    let short = trimmed.len() <= 80;
    let start: String = trimmed.chars().take(9).flat_map(char::to_lowercase).collect();
    for (word, level) in [("bab ", 1), ("chapter ", 1), ("bagian ", 2), ("part ", 2), ("pasal ", 3), ("section ", 3)] {
        if short && start.starts_with(word) {
            return Some((level, trimmed.to_string()));
        }
    }
    let digits = trimmed.bytes().take_while(|b| b.is_ascii_digit() || *b == b'.').count();
    let rest = trimmed[digits..].trim_start();
    if digits > 0
        && short
        && trimmed.as_bytes()[0].is_ascii_digit()
        && trimmed[digits..].starts_with(char::is_whitespace)
        && rest.chars().next().is_some_and(char::is_uppercase)
        && !rest.ends_with(['.', ',', ';', ':'])
    {
        let number = trimmed[..digits].trim_end_matches('.');
        return Some((1 + number.matches('.').count(), trimmed.to_string()));
    }
    let mut letters = 0;
    for c in trimmed.chars() {
        if c.is_alphabetic() {
            if !c.is_uppercase() {
                return None;
            }
            letters += 1;
        }
    }
    (letters >= 4 && trimmed.len() <= 60).then(|| (2, trimmed.to_string()))
}

/// The delimiter of a table file: the one that splits its header and most of its first lines (a cell may
/// go on in the next line) into the same number of fields.
fn delimiter(doc: &Doc) -> Option<u8> {
    let sample: Vec<&str> =
        (0..doc.lines.len().min(20)).map(|i| doc.line(i)).filter(|l| !l.trim().is_empty()).collect();
    if sample.len() < 2 {
        return None;
    }
    let mut best: Option<(u8, usize)> = None;
    for candidate in [b'\t', b';', b',', b'|'] {
        let counts: Vec<usize> = sample.iter().map(|l| split_record(l, candidate).len()).collect();
        let same = counts.iter().filter(|&&n| n == counts[0]).count();
        if counts[0] >= 2 && same * 2 > counts.len() && best.is_none_or(|(_, n)| counts[0] > n) {
            best = Some((candidate, counts[0]));
        }
    }
    best.map(|(d, _)| d)
}

/// The words that carry a document: most frequent across 16 slices of it, small words left out.
fn top_words(doc: &Doc) -> Vec<(String, usize)> {
    const SLICES: usize = 16;
    const SLICE: usize = 512 << 10;
    let mut counts: HashMap<&str, usize> = HashMap::new();
    let folded = std::str::from_utf8(&doc.folded).unwrap_or("");
    let step = (folded.len() / SLICES).max(SLICE);
    let mut at = 0;
    while at < folded.len() {
        let start = floor_boundary(folded, at);
        let end = floor_boundary(folded, start + SLICE);
        for word in words(&folded[start..end]) {
            if word.len() >= 4 && !STOPWORDS.contains(&word) && !word.bytes().all(|b| b.is_ascii_digit()) {
                *counts.entry(word).or_default() += 1;
            }
        }
        at += step;
    }
    let mut top: Vec<(&str, usize)> = counts.into_iter().collect();
    top.sort_by(|a, b| b.1.cmp(&a.1).then(a.0.cmp(b.0)));
    top.into_iter().take(30).map(|(w, n)| (w.to_string(), n)).collect()
}

pub fn outline(doc: &Doc) -> Value {
    let headings = doc.headings();
    let shown: Vec<Value> = headings
        .iter()
        .take(MAX_HEADINGS_SHOWN)
        .map(|h| json!({"line": h.line + 1, "level": h.level, "title": clip(&h.title, 120)}))
        .collect();
    let start: Vec<String> =
        (0..doc.lines.len().min(12)).map(|i| format!("{:>7}| {}", i + 1, clip(doc.line(i), 200))).collect();
    let mut answer = json!({
        "bytes": doc.text.len(),
        "chars": doc.text.chars().count(),
        "lines": doc.lines.len(),
        "headings": shown,
        "heading_count": headings.len(),
        "top_words": top_words(doc).into_iter().map(|(w, n)| json!([w, n])).collect::<Vec<_>>(),
        "start": start.join("\n"),
    });
    if headings.len() > MAX_HEADINGS_SHOWN {
        answer["headings_note"] = json!(format!(
            "{} judul lain tidak ditampilkan; cari dengan doc_search",
            headings.len() - MAX_HEADINGS_SHOWN
        ));
    }
    if !has_markdown_table(doc)
        && let Some(delimiter) = delimiter(doc)
    {
        answer["table"] = json!({
            "delimiter": (delimiter as char).to_string(),
            "columns": split_record(doc.line(0), delimiter),
            "rows": doc.lines.len().saturating_sub(1),
        });
    }
    answer
}

// ── search ───────────────────────────────────────────────────────────

#[derive(Deserialize)]
pub struct SearchArgs {
    pub query: String,
    #[serde(default = "smart")]
    pub mode: String,
    #[serde(default = "eight")]
    pub limit: usize,
    #[serde(default)]
    pub offset: usize,
    #[serde(default)]
    pub case_sensitive: bool,
    /// Lines shown before and after each hit of an exact or regex search.
    #[serde(default)]
    pub context: usize,
}

fn smart() -> String {
    "smart".into()
}

fn eight() -> usize {
    8
}

/// The words of a question worth looking for: folded, small words dropped, each once, in order.
pub fn terms(query: &str) -> Vec<String> {
    let folded = folded_string(query);
    let mut out: Vec<String> = Vec::new();
    for word in words(&folded) {
        if word.chars().count() >= 2 && !STOPWORDS.contains(&word) && !out.iter().any(|w| w == word) {
            out.push(word.to_string());
        }
    }
    if out.is_empty() {
        // Only small words: look for them anyway rather than for nothing.
        for word in words(&folded) {
            if !out.iter().any(|w| w == word) {
                out.push(word.to_string());
            }
        }
    }
    out.truncate(16);
    out
}

fn starts_word(folded: &[u8], at: usize) -> bool {
    let before = &folded[at.saturating_sub(4)..at];
    String::from_utf8_lossy(before).chars().next_back().is_none_or(|c| !c.is_alphanumeric())
}

/// Every place `needle` is found. A word of three letters or fewer must start a word, so "pt" is not
/// found inside "kepten"; a longer one may sit inside a word, so "bayar" finds "pembayaran".
fn places(folded: &[u8], needle: &str) -> Vec<usize> {
    let short = needle.chars().count() <= 3;
    memmem::find_iter(folded, needle.as_bytes()).filter(|&at| !short || starts_word(folded, at)).collect()
}

struct Scored {
    score: f64,
    held: usize,
    passage: usize,
    /// The first hit of the rarest word in the passage, to show the passage around it.
    focus: usize,
}

/// Rank passages for a question: BM25 over its words (found inside words too), weighted up for passages
/// that hold more of the words, and more for the question's words side by side as in the question.
fn ranked(doc: &Doc, query: &str, limit: usize, offset: usize) -> Value {
    let terms = terms(query);
    let found: Vec<Vec<usize>> = terms.par_iter().map(|t| places(&doc.folded, t)).collect();
    // Per passage: how often each word is in it, and where each is first.
    let mut rows: HashMap<usize, (Vec<u32>, Vec<usize>)> = HashMap::new();
    let mut counts = Map::new();
    for (index, hits) in found.iter().enumerate() {
        counts.insert(terms[index].clone(), json!(hits.len()));
        for &at in hits {
            let passage = doc.passage_of(doc.line_of(at));
            let row = rows.entry(passage).or_insert_with(|| (vec![0; terms.len()], vec![usize::MAX; terms.len()]));
            row.0[index] += 1;
            row.1[index] = row.1[index].min(at);
        }
    }
    let pairs: Vec<HashSet<usize>> = terms
        .windows(2)
        .map(|pair| pair.join(" "))
        .collect::<Vec<_>>()
        .par_iter()
        .map(|phrase| places(&doc.folded, phrase).into_iter().map(|at| doc.passage_of(doc.line_of(at))).collect())
        .collect();
    let total = doc.passages.len().max(1) as f64;
    let df: Vec<f64> = (0..terms.len()).map(|i| rows.values().filter(|row| row.0[i] > 0).count() as f64).collect();
    let idf: Vec<f64> = df.iter().map(|&d| (1.0 + (total - d + 0.5) / (d + 0.5)).ln()).collect();
    let average = doc.text.len() as f64 / total;
    let mut scored: Vec<Scored> = rows
        .iter()
        .map(|(&passage, (tf, first))| {
            let (start, end) = doc.span(doc.passages[passage].0, doc.passages[passage].1);
            let length = (end - start) as f64 / average.max(1.0);
            let mut score = 0.0;
            let mut held = 0;
            let mut focus = (f64::MIN, usize::MAX);
            for (i, &n) in tf.iter().enumerate() {
                if n > 0 {
                    held += 1;
                    let n = f64::from(n);
                    score += idf[i] * n * 2.2 / (n + 1.2 * (0.25 + 0.75 * length));
                    if idf[i] > focus.0 {
                        focus = (idf[i], first[i]);
                    }
                }
            }
            let coverage = 1.0 + held as f64 / terms.len() as f64;
            score *= coverage * coverage;
            score *= 1.0 + 0.75 * pairs.iter().filter(|set| set.contains(&passage)).count() as f64;
            Scored { score, held, passage, focus: focus.1 }
        })
        .collect();
    scored.sort_by(|a, b| b.score.total_cmp(&a.score).then(a.passage.cmp(&b.passage)));
    let mut budget = ANSWER_CHARS;
    let mut hits = Vec::new();
    for item in scored.iter().skip(offset).take(limit) {
        let (first, end) = doc.passages[item.passage];
        let (start, _) = doc.span(first, end);
        let body = doc.range_text(first, end);
        let shown = around(body, item.focus.saturating_sub(start), SHOWN_PASSAGE_CHARS.min(budget.max(200)));
        budget = budget.saturating_sub(shown.len());
        hits.push(json!({
            "lines": [first + 1, end],
            "score": (item.score * 100.0).round() / 100.0,
            "words_found": item.held,
            "text": shown,
        }));
        if budget == 0 {
            break;
        }
    }
    json!({"mode": "smart", "terms": terms, "counts": counts, "passages_found": scored.len(), "offset": offset,
           "shown": hits.len(), "hits": hits})
}

/// Every line with the phrase or pattern, in order, with `context` lines around each.
fn listed(doc: &Doc, args: &SearchArgs, limit: usize, matches: Vec<usize>, mode: &str) -> Value {
    let total = matches.len();
    let mut lines: BTreeMap<usize, (usize, usize)> = BTreeMap::new();
    for at in matches {
        let line = doc.line_of(at);
        lines.entry(line).or_insert((at - doc.lines[line], 0)).1 += 1;
    }
    let context = args.context.min(5);
    let mut budget = ANSWER_CHARS;
    let mut hits = Vec::new();
    for (&line, &(at, count)) in lines.iter().skip(args.offset).take(limit) {
        let text = if context == 0 {
            around(doc.line(line), at, SHOWN_LINE_CHARS)
        } else {
            let first = line.saturating_sub(context);
            let last = (line + context).min(doc.lines.len() - 1);
            (first..=last)
                .map(|i| {
                    let body = if i == line {
                        around(doc.line(i), at, SHOWN_LINE_CHARS)
                    } else {
                        clip(doc.line(i), SHOWN_LINE_CHARS)
                    };
                    format!("{:>7}{} {body}", i + 1, if i == line { ">" } else { "|" })
                })
                .collect::<Vec<_>>()
                .join("\n")
        };
        budget = budget.saturating_sub(text.len());
        hits.push(json!({"line": line + 1, "count": count, "text": text}));
        if budget == 0 {
            break;
        }
    }
    json!({"mode": mode, "matches": total, "lines_found": lines.len(), "offset": args.offset, "shown": hits.len(),
           "hits": hits})
}

fn regex(pattern: &str, case_sensitive: bool) -> Result<Regex, String> {
    regex::RegexBuilder::new(pattern)
        .case_insensitive(!case_sensitive)
        .size_limit(REGEX_BYTES)
        .dfa_size_limit(REGEX_BYTES)
        .build()
        .map_err(|err| format!("pola regex salah: {err}"))
}

pub fn search(doc: &Doc, args: &SearchArgs) -> Result<Value, String> {
    if args.query.trim().is_empty() {
        return Err("query kosong: tulis kata atau kalimat yang dicari".into());
    }
    let limit = args.limit.clamp(1, 200);
    match args.mode.as_str() {
        "smart" => Ok(ranked(doc, &args.query, limit.min(30), args.offset)),
        "exact" => {
            let found = if args.case_sensitive {
                memmem::find_iter(doc.text.as_bytes(), args.query.as_bytes()).collect()
            } else {
                memmem::find_iter(&doc.folded, &fold(&args.query)).collect()
            };
            Ok(listed(doc, args, limit, found, "exact"))
        }
        "regex" => {
            let re = regex(&args.query, args.case_sensitive)?;
            Ok(listed(doc, args, limit, re.find_iter(&doc.text).map(|m| m.start()).collect(), "regex"))
        }
        other => Err(format!("mode harus smart, exact, atau regex, bukan {other}")),
    }
}

// ── read ─────────────────────────────────────────────────────────────

/// Lines `first..=last` (counted from 1), up to `ANSWER_CHARS`; numbered for reading, or exact for editing.
pub fn read(doc: &Doc, first: usize, last: usize, numbered: bool) -> Value {
    let total = doc.lines.len();
    let first = first.clamp(1, total.max(1));
    let last = last.clamp(first, total.max(first));
    let mut text = String::new();
    let mut shown_last = first - 1;
    for line in first..=last.min(total) {
        let body = doc.line(line - 1);
        if line > first && text.len() + body.len() > ANSWER_CHARS {
            break;
        }
        let body = clip(body, ANSWER_CHARS);
        if numbered {
            let _ = writeln!(text, "{line:>7}| {body}");
        } else {
            text.push_str(&body);
            text.push('\n');
        }
        shown_last = line;
    }
    text.truncate(text.trim_end_matches('\n').len());
    let mut answer = json!({"first_line": first, "last_line": shown_last, "total_lines": total, "text": text});
    if shown_last < last.min(total) {
        answer["more"] = json!(format!(
            "baris {} sampai {} belum ditampilkan; baca lagi mulai baris {}",
            shown_last + 1,
            last.min(total),
            shown_last + 1
        ));
    }
    answer
}

/// The section under the first heading whose title holds `title`, up to the next heading of its level.
pub fn section(doc: &Doc, title: &str) -> Result<Value, String> {
    let wanted = folded_string(title.trim());
    if wanted.is_empty() {
        return Err("judul bagian kosong".into());
    }
    let headings = doc.headings();
    let matching: Vec<usize> =
        (0..headings.len()).filter(|&i| folded_string(&headings[i].title).contains(&wanted)).collect();
    let Some(&index) = matching.first() else {
        return Err(format!("tidak ada judul yang memuat \"{title}\"; lihat doc_outline atau cari dengan doc_search"));
    };
    let start = &headings[index];
    let end = headings[index + 1..].iter().find(|h| h.level <= start.level).map_or(doc.lines.len(), |h| h.line);
    let mut answer = read(doc, start.line + 1, end, true);
    answer["section"] = json!(start.title);
    if matching.len() > 1 {
        answer["other_matches"] = json!(
            matching[1..]
                .iter()
                .take(20)
                .map(|&i| json!({"line": headings[i].line + 1, "title": headings[i].title}))
                .collect::<Vec<_>>()
        );
    }
    Ok(answer)
}

// ── extract ──────────────────────────────────────────────────────────

pub const KINDS: [&str; 9] = ["email", "url", "phone", "date", "money", "nik", "npwp", "percent", "ip"];

/// What `extract` knows how to find, by name. Word boundaries are ASCII ones: the fast engine keeps them.
fn pattern(kind: &str) -> Option<&'static Regex> {
    static PATTERNS: OnceLock<HashMap<&'static str, Regex>> = OnceLock::new();
    let all = PATTERNS.get_or_init(|| {
        let month = "jan(?:uari|uary)?|feb(?:ruari|ruary)?|mar(?:et|ch)?|apr(?:il)?|mei|may|jun(?:i|e)?|jul(?:i|y)?|\
                     agu(?:stus)?|ags|aug(?:ust)?|sep(?:tember)?|okt(?:ober)?|oct(?:ober)?|nov(?:ember)?|\
                     des(?:ember)?|dec(?:ember)?";
        let sources = [
            ("email", r"(?i-u)\b[a-z0-9._%+-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}\b".to_string()),
            ("url", r#"(?i)(?-u:\b)https?://[^\s<>"'()\[\]]+[^\s<>"'()\[\].,;:!?]"#.to_string()),
            ("phone", r"(?-u)(?:\+62|\b62|\b0)[ .-]?8\d{1,2}[ .-]?\d{3,4}[ .-]?\d{3,5}\b".to_string()),
            (
                "date",
                format!(
                    r"(?i-u)\b\d{{4}}-\d{{2}}-\d{{2}}\b|\b\d{{1,2}}[/.-]\d{{1,2}}[/.-](?:\d{{4}}|\d{{2}})\b|\b\d{{1,2}} (?:{month})\.? \d{{4}}\b"
                ),
            ),
            (
                "money",
                r"(?i-u)(?:\brp\.?|\bidr|\busd|us\$|\$)[ ]?\d{1,3}(?:[.,]\d{3})+(?:,\d{1,2}|,-)?|(?:\brp\.?|\bidr|\busd|us\$|\$)[ ]?\d+(?:[.,]\d{1,2})?(?: ?(?:juta|miliar|triliun|ribu|jt|rb)\b)?"
                    .to_string(),
            ),
            ("nik", r"(?-u)\b\d{16}\b".to_string()),
            ("npwp", r"(?-u)\b\d{2}\.\d{3}\.\d{3}\.\d-\d{3}\.\d{3}\b".to_string()),
            ("percent", r"(?-u)\b\d+(?:[.,]\d+)? ?%".to_string()),
            ("ip", r"(?-u)\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b".to_string()),
        ];
        sources.into_iter().filter_map(|(name, source)| Regex::new(&source).ok().map(|re| (name, re))).collect()
    });
    all.get(kind)
}

#[derive(Deserialize)]
pub struct ExtractArgs {
    #[serde(default)]
    pub kinds: Vec<String>,
    #[serde(default)]
    pub pattern: String,
    #[serde(default = "hundred")]
    pub limit: usize,
    /// Write every value found here as CSV (kind, value, count, lines).
    #[serde(default)]
    pub save: String,
}

fn hundred() -> usize {
    100
}

struct Found {
    value: String,
    count: usize,
    lines: Vec<usize>,
}

pub fn extract(doc: &Doc, args: &ExtractArgs) -> Result<Value, String> {
    let mut wanted: Vec<(String, Regex)> = Vec::new();
    for kind in &args.kinds {
        let kind = kind.trim().to_lowercase();
        if kind.is_empty() || wanted.iter().any(|(k, _)| *k == kind) {
            continue;
        }
        let re = pattern(&kind).ok_or_else(|| format!("jenis {kind} tidak dikenal (pilihan: {})", KINDS.join(", ")))?;
        wanted.push((kind, re.clone()));
    }
    if !args.pattern.trim().is_empty() {
        wanted.push(("pola".into(), regex(&args.pattern, false)?));
    }
    if wanted.is_empty() {
        return Err(format!("sebutkan kinds ({}) atau pattern", KINDS.join(", ")));
    }
    let found: Vec<(String, usize, Vec<Found>)> = wanted
        .par_iter()
        .map(|(kind, re)| {
            let mut values: Vec<Found> = Vec::new();
            let mut index: HashMap<&str, usize> = HashMap::new();
            let mut total = 0;
            for m in re.find_iter(&doc.text) {
                total += 1;
                let value = m.as_str().trim();
                let line = doc.line_of(m.start()) + 1;
                match index.get(value) {
                    Some(&i) => {
                        let item = &mut values[i];
                        item.count += 1;
                        if item.lines.len() < 10 && item.lines.last() != Some(&line) {
                            item.lines.push(line);
                        }
                    }
                    None => {
                        index.insert(value, values.len());
                        values.push(Found { value: value.to_string(), count: 1, lines: vec![line] });
                    }
                }
            }
            (kind.clone(), total, values)
        })
        .collect();
    let limit = args.limit.clamp(1, 2000);
    let mut kinds = Map::new();
    let mut budget = ANSWER_CHARS;
    for (kind, total, values) in &found {
        let mut shown = Vec::new();
        for item in values.iter().take(limit) {
            budget = budget.saturating_sub(item.value.len() + 40);
            if budget == 0 {
                break;
            }
            shown.push(json!({"value": item.value, "count": item.count, "lines": item.lines}));
        }
        kinds.insert(
            kind.clone(),
            json!({"found": total, "unique": values.len(), "shown": shown.len(), "values": shown}),
        );
    }
    let mut result = json!({"kinds": kinds});
    if !args.save.trim().is_empty() {
        let mut csv = String::from("jenis,nilai,jumlah,baris\n");
        let mut rows = 0;
        for (kind, _, values) in &found {
            for item in values {
                let lines = item.lines.iter().map(usize::to_string).collect::<Vec<_>>().join(" ");
                let _ = writeln!(csv, "{},{},{},{}", field(kind), field(&item.value), item.count, field(&lines));
                rows += 1;
            }
        }
        std::fs::write(&args.save, csv).map_err(|err| format!("hasil tidak bisa disimpan: {err}"))?;
        result["saved"] = json!(args.save);
        result["saved_rows"] = json!(rows);
    }
    Ok(result)
}

/// A CSV field, quoted when it must be.
fn field(text: &str) -> String {
    if text.contains([',', '"', '\n', '\r']) { format!("\"{}\"", text.replace('"', "\"\"")) } else { text.to_string() }
}

// ── tables ───────────────────────────────────────────────────────────

/// A table with every cell in one string: about the size of its text, however many rows it has.
pub struct Table {
    pub columns: Vec<String>,
    /// The words over a document's table ("DATA MURID ... 2026/2027"); empty for a table file.
    pub title: String,
    /// Rows of a document's table that hold one cell across the table (a note, a signature): kept out of the
    /// rows, with their line.
    pub notes: Vec<(u32, String)>,
    /// Empty cells per column.
    empty: Vec<u32>,
    /// A sheet or a document's table, where a merged cell keeps its value in its first row only.
    merges: bool,
    cells: String,
    /// Where each cell ends in `cells`.
    ends: Vec<u32>,
    /// The first cell of each row in `ends`.
    rows: Vec<u32>,
    /// The line (text) or row (sheet) each row came from, counted from 1, to cite it.
    origin: Vec<u32>,
}

impl Table {
    fn new(columns: Vec<String>) -> Table {
        Table {
            columns,
            title: String::new(),
            notes: Vec::new(),
            empty: Vec::new(),
            merges: false,
            cells: String::new(),
            ends: Vec::new(),
            rows: Vec::new(),
            origin: Vec::new(),
        }
    }

    fn len(&self) -> usize {
        self.rows.len()
    }

    fn start_row(&mut self, origin: usize) {
        self.rows.push(self.ends.len() as u32);
        self.origin.push(origin as u32);
    }

    fn push_cell(&mut self, cell: &str) {
        let cell = cell.trim();
        if cell.is_empty() {
            let column = self.ends.len() - self.rows.last().map_or(0, |&first| first as usize);
            if self.empty.len() <= column {
                self.empty.resize(column + 1, 0);
            }
            self.empty[column] += 1;
        }
        self.cells.push_str(cell);
        self.ends.push(self.cells.len() as u32);
    }

    /// The cells of one row.
    fn width(&self, row: usize) -> usize {
        let last = self.rows.get(row + 1).map_or(self.ends.len(), |&next| next as usize);
        last - self.rows[row] as usize
    }

    /// The table with the empty cells of `columns` holding the value above them: a merged cell spread over
    /// the rows it covers.
    fn filled_down(&self, columns: &[usize]) -> Table {
        let mut out = Table::new(self.columns.clone());
        out.merges = self.merges;
        let reach = columns.iter().max().map_or(0, |&at| at + 1);
        let mut above: Vec<Option<usize>> = vec![None; reach];
        for row in 0..self.len() {
            out.start_row(self.origin[row] as usize);
            for column in 0..self.width(row).max(reach) {
                let cell = self.cell(row, column);
                if !columns.contains(&column) {
                    out.push_cell(cell);
                } else if cell.is_empty() {
                    let from = above.get(column).copied().flatten();
                    out.push_cell(from.map_or("", |from| self.cell(from, column)));
                } else {
                    if let Some(slot) = above.get_mut(column) {
                        *slot = Some(row);
                    }
                    out.push_cell(cell);
                }
            }
        }
        out
    }

    pub fn cell(&self, row: usize, column: usize) -> &str {
        let first = self.rows[row] as usize;
        let last = self.rows.get(row + 1).map_or(self.ends.len(), |&next| next as usize);
        let index = first + column;
        if index >= last {
            return "";
        }
        let start = if index == 0 { 0 } else { self.ends[index - 1] as usize };
        &self.cells[start..self.ends[index] as usize]
    }

    fn cost(&self) -> usize {
        let notes: usize = self.notes.iter().map(|(_, note)| note.len() + 8).sum();
        self.cells.len() + self.ends.len() * 4 + self.rows.len() * 8 + self.title.len() + notes
    }

    /// Appends one record of a delimited line (quotes as in RFC 4180).
    fn push_record(&mut self, record: &str, delimiter: u8, origin: usize, field: &mut String) {
        self.start_row(origin);
        field.clear();
        let delimiter = delimiter as char;
        let mut quoted = false;
        let mut chars = record.chars().peekable();
        while let Some(c) = chars.next() {
            match c {
                '"' if quoted && chars.peek() == Some(&'"') => {
                    field.push('"');
                    chars.next();
                }
                '"' if quoted => quoted = false,
                '"' if field.trim().is_empty() => {
                    field.clear();
                    quoted = true;
                }
                c if c == delimiter && !quoted => {
                    self.push_cell(field);
                    field.clear();
                }
                c => field.push(c),
            }
        }
        self.push_cell(field);
    }
}

/// One record of a delimited line, as owned fields.
pub fn split_record(line: &str, delimiter: u8) -> Vec<String> {
    let mut table = Table::new(Vec::new());
    table.push_record(line, delimiter, 1, &mut String::new());
    (0..table.ends.len()).map(|i| table.cell(0, i).to_string()).collect()
}

/// The tables of a text: the Markdown tables of a document (a PDF, Word or PowerPoint file's text), or the
/// whole file when it is a delimited table.
fn tables_from_text(doc: &Doc) -> Result<Vec<Table>, String> {
    if has_markdown_table(doc) {
        return Ok(markdown_tables(doc));
    }
    let delimiter = delimiter(doc).ok_or(
        "file ini tidak berisi tabel: bukan CSV, TSV, atau kolom dipisah ; atau |, dan tidak ada tabel Markdown \
         (baris |...| dengan garis |---|) di dalamnya",
    )?;
    Ok(vec![delimited(doc, delimiter)])
}

/// A delimited text as a table: the first line names the columns; a quoted field may span lines.
fn delimited(doc: &Doc, delimiter: u8) -> Table {
    let mut table = Table::new(split_record(doc.line(0), delimiter));
    let mut field = String::new();
    let mut line = 1;
    while line < doc.lines.len() {
        let start = line;
        let body = doc.line(line);
        line += 1;
        if body.trim().is_empty() {
            continue;
        }
        if memchr::memchr_iter(b'"', body.as_bytes()).count().is_multiple_of(2) {
            table.push_record(body, delimiter, start + 1, &mut field);
            continue;
        }
        // An odd number of quotes: the record goes on in the next lines.
        let mut record = body.to_string();
        while !record.matches('"').count().is_multiple_of(2) && line < doc.lines.len() {
            record.push('\n');
            record.push_str(doc.line(line));
            line += 1;
        }
        table.push_record(&record, delimiter, start + 1, &mut field);
    }
    table
}

// ── Markdown tables in a document ────────────────────────────────────

/// A table this wide or wider has notes: a row with one cell filled across it is a title, a note or a
/// signature, not a record.
const NOTE_WIDTH: usize = 3;

fn is_markdown_row(line: &str) -> bool {
    line.trim_start().starts_with('|')
}

/// The cells of a Markdown table row `|a|b|`: the outer pipes dropped, `\|` kept as a pipe in the cell.
fn markdown_cells(line: &str) -> Vec<String> {
    let inner = line.trim();
    let inner = inner.strip_prefix('|').unwrap_or(inner);
    let mut cells = Vec::new();
    let mut cell = String::new();
    let mut chars = inner.chars().peekable();
    while let Some(c) = chars.next() {
        match c {
            '\\' if chars.peek() == Some(&'|') => {
                cell.push('|');
                chars.next();
            }
            '|' => cells.push(std::mem::take(&mut cell).trim().to_string()),
            c => cell.push(c),
        }
    }
    // A row that lost its closing pipe still has its last cell.
    if !cell.trim().is_empty() {
        cells.push(cell.trim().to_string());
    }
    cells
}

/// The rule under a Markdown table's header: `|---|:---:|`, `|-|-|`.
fn is_markdown_rule(line: &str) -> bool {
    if !is_markdown_row(line) {
        return false;
    }
    let cells = markdown_cells(line);
    !cells.is_empty()
        && cells.iter().all(|cell| {
            let dashes = cell.trim_start_matches(':').trim_end_matches(':');
            !dashes.is_empty() && dashes.bytes().all(|b| b == b'-')
        })
}

/// Whether the text holds a Markdown table: a row with the rule right under it.
fn has_markdown_table(doc: &Doc) -> bool {
    (1..doc.lines.len()).into_par_iter().any(|line| {
        let row = doc.line(line - 1);
        is_markdown_row(row) && !is_markdown_rule(row) && is_markdown_rule(doc.line(line))
    })
}

fn filled(cells: &[String]) -> usize {
    cells.iter().filter(|cell| !cell.is_empty()).count()
}

/// A header names the columns: most of its cells are filled, and with words, not numbers.
fn is_header(cells: &[String]) -> bool {
    let full = filled(cells);
    full >= 2 && full * 2 >= cells.len() && cells.iter().all(|cell| cell.is_empty() || number(cell).is_none())
}

/// Every Markdown table of a document. A PDF's table goes on over its pages as one block a page, each under
/// the page's heading: a block as wide as the table before it, opening with a record or with that table's
/// header again, carries it on.
fn markdown_tables(doc: &Doc) -> Vec<Table> {
    let mut tables: Vec<Table> = Vec::new();
    let mut block: Vec<(usize, Vec<String>)> = Vec::new();
    let mut ruled = false;
    for line in 0..=doc.lines.len() {
        let text = if line < doc.lines.len() { doc.line(line) } else { "" };
        if is_markdown_row(text) {
            if is_markdown_rule(text) {
                ruled = true;
            } else {
                block.push((line, markdown_cells(text)));
            }
            continue;
        }
        if ruled && !block.is_empty() {
            add_block(&mut tables, std::mem::take(&mut block));
        }
        block.clear();
        ruled = false;
    }
    tables
}

fn add_block(tables: &mut Vec<Table>, block: Vec<(usize, Vec<String>)>) {
    let width = block.iter().map(|(_, cells)| cells.len()).max().unwrap_or(0);
    if width < 2 {
        return;
    }
    let rows: Vec<(usize, Vec<String>)> = block
        .into_iter()
        .map(|(line, mut cells)| {
            cells.resize(width, String::new());
            (line, cells)
        })
        .collect();
    // Rows over the header with one cell across the table are its title.
    let mut at = 0;
    let mut title: Vec<&str> = Vec::new();
    while at < rows.len() && width >= NOTE_WIDTH && filled(&rows[at].1) <= 1 {
        title.extend(rows[at].1.iter().filter(|cell| !cell.is_empty()).map(String::as_str));
        at += 1;
    }
    let title = title.join(" ");
    let header = rows.get(at).is_some_and(|(_, cells)| is_header(cells));
    let goes_on = tables.last().is_some_and(|last| {
        last.columns.len() == width
            && (title.is_empty() || title == last.title)
            && (!header || rows[at].1 == last.columns)
    });
    if !goes_on {
        let columns = (0..width)
            .map(|i| match &rows.get(at) {
                Some((_, cells)) if header && !cells[i].is_empty() => cells[i].clone(),
                _ => format!("kolom {}", i + 1),
            })
            .collect();
        let mut table = Table::new(columns);
        table.title = title;
        table.merges = true;
        tables.push(table);
    }
    let Some(table) = tables.last_mut() else { return };
    let first = at + usize::from(header);
    for (line, cells) in rows.iter().skip(first) {
        match filled(cells) {
            0 => continue,
            1 if width >= NOTE_WIDTH => {
                let note = cells.iter().find(|cell| !cell.is_empty()).cloned().unwrap_or_default();
                table.notes.push((*line as u32 + 1, note));
            }
            _ => {
                table.start_row(line + 1);
                for cell in cells {
                    table.push_cell(cell);
                }
            }
        }
    }
}

/// A sheet of an Excel or OpenDocument workbook (the first, or the one named), kept like a document.
fn workbook(path: &Path, sheet: &str) -> Result<(Arc<Table>, bool), String> {
    use calamine::{Reader, open_workbook_auto};
    let mut key = key_of(path)?;
    key.0 = PathBuf::from(format!("{}\u{0}{}", path.display(), sheet.trim().to_lowercase()));
    if let Ok(mut kept) = books().lock()
        && let Some(table) = find(&mut kept, &key)
    {
        return Ok((table, true));
    }
    let mut book = open_workbook_auto(path).map_err(|err| format!("workbook tidak terbaca: {err}"))?;
    let names = book.sheet_names().to_vec();
    let name = if sheet.trim().is_empty() {
        names.first().cloned().ok_or("workbook tanpa sheet")?
    } else {
        names
            .iter()
            .find(|n| n.trim().eq_ignore_ascii_case(sheet.trim()))
            .cloned()
            .ok_or_else(|| format!("sheet {sheet} tidak ada (yang ada: {})", names.join(", ")))?
    };
    let range = book.worksheet_range(&name).map_err(|err| format!("sheet {name} tidak terbaca: {err}"))?;
    let first_row = range.start().map_or(0, |(row, _)| row as usize);
    let mut rows = range.rows().enumerate();
    // The header is the first row with a value in it.
    let columns = loop {
        match rows.next() {
            Some((_, row)) if row.iter().all(|c| matches!(c, calamine::Data::Empty)) => continue,
            Some((_, row)) => break row.iter().map(crate::office::sheet::value).collect::<Vec<_>>(),
            None => break Vec::new(),
        }
    };
    let mut table = Table::new(columns);
    table.merges = true;
    for (index, row) in rows {
        if row.iter().all(|c| matches!(c, calamine::Data::Empty)) {
            continue;
        }
        table.start_row(first_row + index + 1);
        for cell in row {
            table.push_cell(&crate::office::sheet::value(cell));
        }
    }
    let table = Arc::new(table);
    if let Ok(mut kept) = books().lock() {
        keep(&mut kept, key, &table, Table::cost, KEEP_BYTES / 2);
    }
    Ok((table, false))
}

/// A number as people write it: "Rp 1.234.567,89", "1,234,567.89", "12,5%", "(1.000)", "Rp 5.000,-".
pub fn number(text: &str) -> Option<f64> {
    let mut t = text.trim();
    let mut negative = false;
    if let Some(inner) = t.strip_prefix('(').and_then(|s| s.strip_suffix(')')) {
        negative = true;
        t = inner.trim();
    }
    for sign in ['-', '\u{2212}'] {
        if let Some(rest) = t.strip_prefix(sign) {
            negative = !negative;
            t = rest.trim_start();
        }
    }
    for prefix in ["rp.", "rp", "idr", "usd", "us$", "$", "€", "£"] {
        if t.len() >= prefix.len() && t.is_char_boundary(prefix.len()) && t[..prefix.len()].eq_ignore_ascii_case(prefix)
        {
            t = t[prefix.len()..].trim_start();
            if let Some(rest) = t.strip_prefix('-') {
                negative = !negative;
                t = rest.trim_start();
            }
            break;
        }
    }
    t = t.strip_suffix('%').map_or(t, str::trim_end);
    t = t.strip_suffix(",-").or_else(|| t.strip_suffix(".-")).unwrap_or(t);
    if !t.as_bytes().first().is_some_and(u8::is_ascii_digit) || !t.as_bytes().last().is_some_and(u8::is_ascii_digit) {
        return None;
    }
    let mut clean = String::with_capacity(t.len());
    let (mut dots, mut commas) = (0, 0);
    for b in t.bytes() {
        match b {
            b'0'..=b'9' => clean.push(b as char),
            b'.' => {
                dots += 1;
                clean.push('.');
            }
            b',' => {
                commas += 1;
                clean.push(',');
            }
            b' ' => {}
            _ => return None,
        }
    }
    let tail = |sep: char| clean.rsplit(sep).next().map_or(0, str::len);
    let leading_zero = clean.starts_with("0.") || clean.starts_with("0,");
    let normal = match (dots, commas) {
        (0, 0) => clean,
        (_, 0) if !leading_zero && (dots > 1 || tail('.') == 3) => clean.replace('.', ""),
        (_, 0) => clean,
        (0, _) if !leading_zero && (commas > 1 || tail(',') == 3) => clean.replace(',', ""),
        (0, _) => clean.replace(',', "."),
        _ if clean.rfind(',') > clean.rfind('.') => clean.replace('.', "").replace(',', "."),
        _ => clean.replace(',', ""),
    };
    let value: f64 = normal.parse().ok()?;
    Some(if negative { -value } else { value })
}

/// A date as people write it, as YYYYMMDD: "2026-03-14", "14/03/2026", "14-3-2026", "14 Maret 2026".
pub fn date(text: &str) -> Option<u32> {
    let t = text.trim();
    let t = t.get(..10).filter(|_| t.len() == 10 || t.as_bytes()[10] == b' ').unwrap_or(t);
    let parts: Vec<&str> = t.split(['-', '/', '.', ' ']).filter(|p| !p.is_empty()).collect();
    if parts.len() != 3 {
        return None;
    }
    let num = |p: &str| p.parse::<u32>().ok();
    let (year, month, day) = if parts[0].len() == 4 {
        (num(parts[0])?, num(parts[1])?, num(parts[2])?)
    } else {
        let month = num(parts[1]).or_else(|| month_named(parts[1]))?;
        (num(parts[2]).filter(|_| parts[2].len() == 4)?, month, num(parts[0])?)
    };
    ((1..=12).contains(&month) && (1..=31).contains(&day) && (1000..=9999).contains(&year))
        .then_some(year * 10_000 + month * 100 + day)
}

fn month_named(word: &str) -> Option<u32> {
    let word = word.to_lowercase();
    let names = [
        ["jan", "jan"],
        ["feb", "feb"],
        ["mar", "mar"],
        ["apr", "apr"],
        ["mei", "may"],
        ["jun", "jun"],
        ["jul", "jul"],
        ["agu", "aug"],
        ["sep", "sep"],
        ["okt", "oct"],
        ["nov", "nov"],
        ["des", "dec"],
    ];
    let head: String = word.chars().take(3).collect();
    names
        .iter()
        .position(|pair| pair.contains(&head.as_str()) || (head == "ags" && pair[0] == "agu"))
        .map(|i| i as u32 + 1)
}

#[derive(Deserialize, Default)]
pub struct Condition {
    pub column: String,
    #[serde(default = "equals")]
    pub op: String,
    #[serde(default)]
    pub value: Value,
}

fn equals() -> String {
    "=".into()
}

#[derive(Deserialize, Default)]
pub struct Aggregate {
    pub column: String,
    #[serde(default = "sum")]
    pub op: String,
}

fn sum() -> String {
    "sum".into()
}

#[derive(Deserialize, Default)]
pub struct TableArgs {
    #[serde(default)]
    pub filters: Vec<Condition>,
    #[serde(default)]
    pub select: Vec<String>,
    #[serde(default)]
    pub group_by: Vec<String>,
    #[serde(default)]
    pub aggregate: Vec<Aggregate>,
    #[serde(default)]
    pub order_by: String,
    #[serde(default)]
    pub desc: bool,
    #[serde(default = "fifty")]
    pub limit: usize,
    #[serde(default)]
    pub sheet: String,
    /// Write every resulting row here as CSV.
    #[serde(default)]
    pub save: String,
    /// Which table of a document, from 1 (0 is the first too).
    #[serde(default)]
    pub table: usize,
    /// Columns whose empty cells take the value above them: merged cells, kept in their first row only.
    #[serde(default)]
    pub fill_down: Vec<String>,
}

fn fifty() -> usize {
    50
}

fn column(table: &Table, name: &str) -> Result<usize, String> {
    let wanted = name.trim();
    table
        .columns
        .iter()
        .position(|c| c.trim().eq_ignore_ascii_case(wanted))
        .or_else(|| table.columns.iter().position(|c| c.trim().to_lowercase() == wanted.to_lowercase()))
        .ok_or_else(|| format!("kolom {name} tidak ada (yang ada: {})", table.columns.join(", ")))
}

fn text_of(value: &Value) -> String {
    match value {
        Value::String(s) => s.clone(),
        Value::Null => String::new(),
        other => other.to_string(),
    }
}

#[derive(Clone, Copy, PartialEq)]
enum Op {
    Eq,
    Ne,
    Gt,
    Ge,
    Lt,
    Le,
    Contains,
    NotContains,
    StartsWith,
    EndsWith,
    In,
    Empty,
    NotEmpty,
}

/// A condition ready to test a cell: its value read once as text, number and date.
struct Test {
    column: usize,
    op: Op,
    text: String,
    number: Option<f64>,
    date: Option<u32>,
    list: Vec<String>,
}

const OPS: &str = "= != > >= < <= contains not_contains starts_with ends_with in empty not_empty";

impl Test {
    fn new(table: &Table, condition: &Condition) -> Result<Test, String> {
        let op = match condition.op.trim().to_lowercase().as_str() {
            "=" | "==" | "eq" => Op::Eq,
            "!=" | "<>" | "ne" => Op::Ne,
            ">" | "gt" => Op::Gt,
            ">=" | "gte" => Op::Ge,
            "<" | "lt" => Op::Lt,
            "<=" | "lte" => Op::Le,
            "contains" | "like" => Op::Contains,
            "not_contains" => Op::NotContains,
            "starts_with" => Op::StartsWith,
            "ends_with" => Op::EndsWith,
            "in" => Op::In,
            "empty" => Op::Empty,
            "not_empty" => Op::NotEmpty,
            other => return Err(format!("op {other} tidak dikenal (pilihan: {OPS})")),
        };
        let text = text_of(&condition.value).trim().to_lowercase();
        let list = match &condition.value {
            Value::Array(items) => items.iter().map(|item| text_of(item).trim().to_lowercase()).collect(),
            _ => text.split(',').map(|item| item.trim().to_string()).collect(),
        };
        Ok(Test { column: column(table, &condition.column)?, op, number: number(&text), date: date(&text), text, list })
    }

    fn order(&self, cell: &str) -> Option<std::cmp::Ordering> {
        if let (Some(a), Some(b)) = (self.number, number(cell)) {
            return b.partial_cmp(&a);
        }
        if let (Some(a), Some(b)) = (self.date, date(cell)) {
            return Some(b.cmp(&a));
        }
        None
    }

    fn holds(&self, cell: &str) -> bool {
        use std::cmp::Ordering::{Equal, Greater, Less};
        let same =
            || if cell.is_ascii() { cell.eq_ignore_ascii_case(&self.text) } else { cell.to_lowercase() == self.text };
        match self.op {
            Op::Eq => self.order(cell).map_or_else(same, |o| o == Equal),
            Op::Ne => self.order(cell).map_or_else(|| !same(), |o| o != Equal),
            Op::Gt => self.order(cell) == Some(Greater),
            Op::Ge => matches!(self.order(cell), Some(Greater | Equal)),
            Op::Lt => self.order(cell) == Some(Less),
            Op::Le => matches!(self.order(cell), Some(Less | Equal)),
            Op::Contains => cell.to_lowercase().contains(&self.text),
            Op::NotContains => !cell.to_lowercase().contains(&self.text),
            Op::StartsWith => cell.to_lowercase().starts_with(&self.text),
            Op::EndsWith => cell.to_lowercase().ends_with(&self.text),
            Op::In => {
                let lower = cell.to_lowercase();
                self.list.contains(&lower)
            }
            Op::Empty => cell.is_empty(),
            Op::NotEmpty => !cell.is_empty(),
        }
    }
}

fn rounded(value: f64) -> Value {
    let value = (value * 1e6).round() / 1e6;
    if value.fract() == 0.0 && value.abs() < 9e15 { json!(value as i64) } else { json!(value) }
}

/// Neumaier's compensated sum: a million amounts add up to the rupiah.
fn total(numbers: impl Iterator<Item = f64>) -> f64 {
    let (mut sum, mut fix) = (0.0f64, 0.0f64);
    for x in numbers {
        let t = sum + x;
        fix += if sum.abs() >= x.abs() { (sum - t) + x } else { (x - t) + sum };
        sum = t;
    }
    sum + fix
}

/// One aggregate over the cells of a group.
fn aggregate(cells: &[&str], op: &str) -> Result<Value, String> {
    let numbers = || cells.iter().filter_map(|c| number(c));
    Ok(match op {
        "count" => json!(cells.iter().filter(|c| !c.is_empty()).count()),
        "count_distinct" => {
            let seen: HashSet<String> = cells.iter().filter(|c| !c.is_empty()).map(|c| c.to_lowercase()).collect();
            json!(seen.len())
        }
        "sum" => rounded(total(numbers())),
        "avg" | "mean" => {
            let n = numbers().count();
            if n == 0 { Value::Null } else { rounded(total(numbers()) / n as f64) }
        }
        "min" => numbers().reduce(f64::min).map_or(Value::Null, rounded),
        "max" => numbers().reduce(f64::max).map_or(Value::Null, rounded),
        other => return Err(format!("agregat {other} tidak dikenal (pilihan: count count_distinct sum avg min max)")),
    })
}

/// A sort key for a cell: numbers first in numeric order, then dates, then text.
#[derive(PartialEq, PartialOrd)]
enum SortKey {
    Number(f64),
    Date(u32),
    Text(String),
}

fn sort_key(cell: &str) -> SortKey {
    number(cell)
        .map(SortKey::Number)
        .or_else(|| date(cell).map(SortKey::Date))
        .unwrap_or_else(|| SortKey::Text(cell.to_lowercase()))
}

fn value_key(value: &Value) -> SortKey {
    match value {
        Value::Number(n) => SortKey::Number(n.as_f64().unwrap_or(0.0)),
        other => sort_key(&text_of(other)),
    }
}

fn header_at(header: &[String], wanted: &str) -> Option<usize> {
    let wanted = wanted.trim().to_lowercase();
    header.iter().position(|h| h.to_lowercase() == wanted).or_else(|| {
        let inside = format!("({wanted})");
        let found: Vec<usize> = (0..header.len()).filter(|&i| header[i].to_lowercase().ends_with(&inside)).collect();
        (found.len() == 1).then(|| found[0])
    })
}

fn write_csv(path: &str, header: &[String], rows: impl Iterator<Item = Vec<String>>) -> Result<usize, String> {
    use std::io::Write as _;
    let file = std::fs::File::create(path).map_err(|err| format!("hasil tidak bisa disimpan: {err}"))?;
    let mut out = std::io::BufWriter::new(file);
    let mut count = 0;
    let line = |cells: &[String]| cells.iter().map(|c| field(c)).collect::<Vec<_>>().join(",");
    writeln!(out, "{}", line(header)).map_err(|err| err.to_string())?;
    for row in rows {
        writeln!(out, "{}", line(&row)).map_err(|err| err.to_string())?;
        count += 1;
    }
    out.flush().map_err(|err| format!("hasil tidak bisa disimpan: {err}"))?;
    Ok(count)
}

pub fn query(table: &Table, args: &TableArgs) -> Result<Value, String> {
    let filled;
    let table = if args.fill_down.is_empty() {
        table
    } else {
        let columns: Vec<usize> = args.fill_down.iter().map(|name| column(table, name)).collect::<Result<_, _>>()?;
        filled = table.filled_down(&columns);
        &filled
    };
    let mut answer = answer_of(table, args)?;
    if args.fill_down.is_empty()
        && let Some(hint) = merged_hint(table)
    {
        answer["hint"] = json!(hint);
    }
    Ok(answer)
}

/// Columns empty in many rows yet filled in some, in a sheet or a document's table: most likely merged
/// cells, whose value sits in the first row they cover.
fn merged_hint(table: &Table) -> Option<String> {
    let rows = table.len();
    if !table.merges || rows < 6 {
        return None;
    }
    let sparse: Vec<(&str, usize)> = table
        .empty
        .iter()
        .enumerate()
        .map(|(at, &empty)| (at, empty as usize))
        .filter(|&(at, empty)| at < table.columns.len() && empty * 3 > rows && empty + 2 <= rows)
        .map(|(at, empty)| (table.columns[at].as_str(), empty))
        .collect();
    if sparse.is_empty() {
        return None;
    }
    let counted: Vec<String> =
        sparse.iter().map(|(name, empty)| format!("{name} (kosong di {empty} dari {rows} baris)")).collect();
    let names: Vec<String> = sparse.iter().map(|(name, _)| format!("\"{name}\"")).collect();
    Some(format!(
        "Kolom {} sering kosong. Kalau itu sel gabungan (di PDF atau Excel isinya hanya ada di baris pertama \
         kelompoknya), ulangi dengan fill_down: [{}] supaya baris di bawahnya ikut terisi.",
        counted.join(", "),
        names.join(", ")
    ))
}

fn answer_of(table: &Table, args: &TableArgs) -> Result<Value, String> {
    let tests: Vec<Test> = args.filters.iter().map(|c| Test::new(table, c)).collect::<Result<_, _>>()?;
    let matched: Vec<usize> = (0..table.len())
        .into_par_iter()
        .filter(|&row| tests.iter().all(|t| t.holds(table.cell(row, t.column))))
        .collect();
    let limit = args.limit.clamp(1, 1000);
    let mut answer =
        json!({"columns_in_file": table.columns, "rows_total": table.len(), "rows_matched": matched.len()});
    if args.group_by.is_empty() && args.aggregate.is_empty() {
        let picked: Vec<usize> = if args.select.is_empty() {
            (0..table.columns.len()).collect()
        } else {
            args.select.iter().map(|name| column(table, name)).collect::<Result<_, _>>()?
        };
        let mut order = matched;
        if !args.order_by.trim().is_empty() {
            let at = column(table, &args.order_by)?;
            let mut keyed: Vec<(SortKey, usize)> =
                order.par_iter().map(|&row| (sort_key(table.cell(row, at)), row)).collect();
            keyed.sort_by(|a, b| {
                let o = a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal).then(a.1.cmp(&b.1));
                if args.desc { o.reverse() } else { o }
            });
            order = keyed.into_iter().map(|(_, row)| row).collect();
        }
        let mut header = vec!["baris".to_string()];
        header.extend(picked.iter().map(|&at| table.columns.get(at).cloned().unwrap_or_default()));
        let mut budget = ANSWER_CHARS;
        let mut rows = Vec::new();
        for &row in order.iter().take(limit) {
            let mut out = vec![json!(table.origin[row])];
            for &at in &picked {
                let cell = table.cell(row, at);
                budget = budget.saturating_sub(cell.len() + 4);
                out.push(json!(cell));
            }
            rows.push(out);
            if budget == 0 {
                break;
            }
        }
        answer["columns"] = json!(header);
        answer["shown"] = json!(rows.len());
        answer["rows"] = json!(rows);
        if !args.save.trim().is_empty() {
            let lines = order.iter().map(|&row| {
                let mut cells = vec![table.origin[row].to_string()];
                cells.extend(picked.iter().map(|&at| table.cell(row, at).to_string()));
                cells
            });
            answer["saved_rows"] = json!(write_csv(&args.save, &header, lines)?);
            answer["saved"] = json!(args.save);
        }
        return Ok(answer);
    }
    let keys: Vec<usize> = args.group_by.iter().map(|name| column(table, name)).collect::<Result<_, _>>()?;
    let sums: Vec<(usize, String)> = args
        .aggregate
        .iter()
        .map(|a| column(table, &a.column).map(|at| (at, a.op.trim().to_lowercase())))
        .collect::<Result<_, _>>()?;
    for (_, op) in &sums {
        aggregate(&[], op)?;
    }
    let mut groups: Vec<(Vec<&str>, Vec<usize>)> = Vec::new();
    let mut index: HashMap<Vec<&str>, usize> = HashMap::new();
    for &row in &matched {
        let key: Vec<&str> = keys.iter().map(|&at| table.cell(row, at)).collect();
        match index.get(&key) {
            Some(&i) => groups[i].1.push(row),
            None => {
                index.insert(key.clone(), groups.len());
                groups.push((key, vec![row]));
            }
        }
    }
    if keys.is_empty() && groups.is_empty() {
        groups.push((Vec::new(), Vec::new()));
    }
    let mut header: Vec<String> = keys.iter().map(|&at| table.columns[at].clone()).collect();
    header.push("jumlah_baris".into());
    header.extend(sums.iter().map(|(at, op)| format!("{op}({})", table.columns[*at])));
    let mut rows: Vec<Vec<Value>> = groups
        .par_iter()
        .map(|(key, members)| {
            let mut out: Vec<Value> = key.iter().map(|k| json!(k)).collect();
            out.push(json!(members.len()));
            for (at, op) in &sums {
                let cells: Vec<&str> = members.iter().map(|&row| table.cell(row, *at)).collect();
                out.push(aggregate(&cells, op).unwrap_or(Value::Null));
            }
            out
        })
        .collect();
    if !args.order_by.trim().is_empty() {
        let at = header_at(&header, &args.order_by)
            .ok_or_else(|| format!("order_by {} bukan kolom hasil (yang ada: {})", args.order_by, header.join(", ")))?;
        rows.sort_by(|a, b| {
            let o = value_key(&a[at]).partial_cmp(&value_key(&b[at])).unwrap_or(std::cmp::Ordering::Equal);
            if args.desc { o.reverse() } else { o }
        });
    }
    if !args.save.trim().is_empty() {
        let lines = rows.iter().map(|row| row.iter().map(text_of).collect());
        answer["saved_rows"] = json!(write_csv(&args.save, &header, lines)?);
        answer["saved"] = json!(args.save);
    }
    answer["columns"] = json!(header);
    answer["groups"] = json!(rows.len());
    rows.truncate(limit);
    answer["shown"] = json!(rows.len());
    answer["rows"] = json!(rows);
    Ok(answer)
}

/// The tables of a text, parsed once and kept with it.
fn tables_of<'a>(path: &Path, doc: &'a Arc<Doc>) -> Result<&'a [Table], String> {
    let mut fresh = false;
    let parsed = doc.tables.get_or_init(|| {
        fresh = true;
        tables_from_text(doc)
    });
    // The tables were just parsed: count them against the memory budget now.
    if fresh
        && let Ok(mut kept_docs) = docs().lock()
        && let Ok(key) = key_of(path)
    {
        keep(&mut kept_docs, key, doc, Doc::cost, KEEP_BYTES);
    }
    parsed.as_deref().map_err(Clone::clone)
}

/// One table of a document in a few words, to pick it by its number.
fn table_summary(number: usize, table: &Table) -> Value {
    let lines = match (table.origin.first(), table.origin.last()) {
        (Some(first), Some(last)) => format!("{first}-{last}"),
        _ => String::new(),
    };
    json!({
        "table": number,
        "title": clip(&table.title, 160),
        "columns": table.columns,
        "rows": table.len(),
        "lines": lines,
    })
}

/// The table of a file: a workbook's sheet, a delimited text, or one of the Markdown tables of a document.
pub fn table_query(path: &Path, args: &TableArgs) -> Result<(Value, bool), String> {
    let suffix = path.extension().and_then(|s| s.to_str()).unwrap_or("").to_lowercase();
    if matches!(suffix.as_str(), "xlsx" | "xlsm" | "xls" | "xlsb" | "ods") {
        let (table, kept) = workbook(path, &args.sheet)?;
        return Ok((query(&table, args)?, kept));
    }
    let (doc, kept) = open(path)?;
    let tables = tables_of(path, &doc)?;
    let pick = args.table.max(1);
    let table = tables
        .get(pick - 1)
        .ok_or_else(|| format!("tabel {pick} tidak ada: file ini berisi {} tabel (lihat doc_outline)", tables.len()))?;
    let mut answer = query(table, args)?;
    if !table.title.is_empty() {
        answer["title"] = json!(clip(&table.title, 300));
    }
    if tables.len() > 1 {
        answer["table"] = json!(pick);
        answer["tables_in_file"] =
            json!(tables.iter().enumerate().map(|(i, t)| table_summary(i + 1, t)).collect::<Vec<_>>());
    }
    if !table.notes.is_empty() {
        let notes: Vec<Value> =
            table.notes.iter().take(10).map(|(line, note)| json!({"baris": line, "text": clip(note, 300)})).collect();
        answer["notes"] = json!(notes);
        answer["notes_why"] =
            json!("baris di dalam tabel yang hanya berisi satu sel melintang (catatan, tanda tangan); bukan data");
    }
    Ok((answer, kept))
}

// ── the worker's operations ──────────────────────────────────────────

fn path_of(args: &Value) -> Result<PathBuf, String> {
    let path = args.get("path").and_then(Value::as_str).unwrap_or_default();
    if path.is_empty() {
        return Err("path kosong".into());
    }
    Ok(PathBuf::from(path))
}

fn parsed<T: serde::de::DeserializeOwned>(args: &Value, what: &str) -> Result<T, String> {
    serde_json::from_value(args.clone()).map_err(|err| format!("argumen {what} salah: {err}"))
}

fn number_arg(args: &Value, name: &str, default: usize) -> usize {
    args.get(name).and_then(Value::as_u64).map_or(default, |n| n as usize)
}

/// One `doc_*` request of the worker: the answer, with the time it took and whether the file was kept.
pub fn handle(op: &str, args: &Value) -> Result<Value, String> {
    let started = Instant::now();
    let path = path_of(args)?;
    let (mut answer, kept) = match op {
        "doc_table" => table_query(&path, &parsed(args, "doc_table")?)?,
        _ => {
            let (doc, kept) = open(&path)?;
            let answer = match op {
                "doc_outline" => {
                    let mut answer = outline(&doc);
                    if has_markdown_table(&doc)
                        && let Ok(tables) = tables_of(&path, &doc)
                    {
                        answer["tables"] =
                            json!(tables.iter().enumerate().map(|(i, t)| table_summary(i + 1, t)).collect::<Vec<_>>());
                    }
                    answer
                }
                "doc_search" => search(&doc, &parsed(args, "doc_search")?)?,
                "doc_read" => {
                    let title = args.get("section").and_then(Value::as_str).unwrap_or_default();
                    if title.trim().is_empty() {
                        let first = number_arg(args, "start_line", 1);
                        let last = number_arg(args, "end_line", 0);
                        let last = if last == 0 { first + 199 } else { last };
                        read(&doc, first, last, args.get("numbered").and_then(Value::as_bool).unwrap_or(true))
                    } else {
                        section(&doc, title)?
                    }
                }
                "doc_extract" => extract(&doc, &parsed(args, "doc_extract")?)?,
                other => return Err(format!("op tidak dikenal: {other}")),
            };
            (answer, kept)
        }
    };
    answer["millis"] = json!(started.elapsed().as_millis() as u64);
    answer["kept"] = json!(kept);
    Ok(answer)
}

pub const OPS_NAMES: [&str; 5] = ["doc_outline", "doc_search", "doc_read", "doc_extract", "doc_table"];

#[cfg(test)]
mod tests {
    use super::*;

    fn doc(text: &str) -> Doc {
        Doc::from_text(text.to_string())
    }

    fn ask(query: &str, mode: &str) -> SearchArgs {
        SearchArgs { query: query.into(), mode: mode.into(), limit: 10, offset: 0, case_sensitive: false, context: 0 }
    }

    #[test]
    fn folding_keeps_every_offset() {
        let text = "Ğİ ÄÖÜ ß Straße ÉCOLE İstanbul ΑΘΗΝΑ";
        let folded = fold(text);
        assert_eq!(folded.len(), text.len());
        let back = String::from_utf8(folded).expect("utf8");
        assert!(back.contains("äöü") && back.contains("école") && back.contains("αθηνα"));
        let big = "Baris Pertama Ä\n".repeat(400_000);
        assert_eq!(fold_parallel(&big), fold(&big));
    }

    #[test]
    fn text_is_decoded_whatever_it_was_saved_as() {
        assert_eq!(decode(b"\xEF\xBB\xBFhalo".to_vec()).unwrap(), "halo");
        assert_eq!(decode(vec![0xFF, 0xFE, b'h', 0, b'i', 0]).unwrap(), "hi");
        assert_eq!(decode(b"caf\xE9".to_vec()).unwrap(), "café", "Windows-1252 export");
        assert_eq!(decode(b"caf\xC3\xA9 \xFF".to_vec()).unwrap(), "café \u{FFFD}");
        assert!(decode(b"PK\x03\x04\0\0".to_vec()).is_err());
    }

    #[test]
    fn lines_passages_and_ranges_line_up() {
        let d = doc("satu\ndua\r\n\ntiga\n");
        assert_eq!(d.lines, [0, 5, 10, 11]);
        assert_eq!((d.line(1), d.line(2), d.line(3)), ("dua", "", "tiga"));
        assert_eq!(d.line_of(6), 1);
        assert_eq!(d.range_text(1, 4), "dua\r\n\ntiga");
        let long: String = (0..100).map(|i| format!("baris {i}\n")).collect();
        let d = doc(&long);
        assert!(d.passages.iter().all(|(a, b)| b - a <= PASSAGE_MAX_LINES));
        assert_eq!(d.passages.last().map(|p| p.1), Some(100));
        assert!(doc("").lines.is_empty());
    }

    #[test]
    fn headings_are_found_in_their_usual_shapes() {
        assert_eq!(heading("## Biaya Proyek"), Some((2, "Biaya Proyek".into())));
        assert_eq!(heading("BAB III METODE"), Some((1, "BAB III METODE".into())));
        assert_eq!(heading("Pasal 12"), Some((3, "Pasal 12".into())));
        assert_eq!(heading("3.2 Rincian Anggaran"), Some((2, "3.2 Rincian Anggaran".into())));
        assert_eq!(heading("RINGKASAN EKSEKUTIF"), Some((2, "RINGKASAN EKSEKUTIF".into())));
        assert_eq!(heading("12 orang hadir dalam rapat."), None);
        assert_eq!(heading("2026 Penjualan naik tajam."), None);
        assert_eq!(heading("#hashtag"), None);
    }

    #[test]
    fn smart_search_ranks_the_passage_that_answers() {
        let mut text = String::new();
        for i in 0..2000 {
            let _ = writeln!(text, "Catatan rutin nomor {i} tentang kegiatan kantor harian dan pembayaran listrik.\n");
        }
        text.push_str(
            "Pasal 9 Pembayaran\nPembayaran termin kedua sebesar Rp 250.000.000 dibayar paling lambat 30 hari.\n\n",
        );
        for i in 0..2000 {
            let _ = writeln!(text, "Lampiran {i}: daftar hadir peserta termin pelatihan.\n");
        }
        let d = doc(&text);
        let found = search(&d, &ask("kapan termin kedua dibayar?", "smart")).expect("found");
        assert!(found["hits"][0]["text"].as_str().unwrap().contains("termin kedua"), "{found}");
        assert_eq!(found["terms"], json!(["termin", "kedua", "dibayar"]));
        assert_eq!(found["counts"]["dibayar"], 1);
        // A longer word may sit inside another: "bayar" is in "pembayaran" and "dibayar".
        let inside = search(&d, &ask("bayar", "smart")).expect("found");
        assert_eq!(inside["counts"]["bayar"], 2000 + 3);
        // A short one must start a word.
        assert_eq!(places(b"kepten pt abc", "pt"), [7]);
    }

    #[test]
    fn a_hit_in_a_very_long_line_is_shown_around_it() {
        let text = format!("{}JARUM{}", "a ".repeat(50_000), " b".repeat(50_000));
        let found = search(&doc(&text), &ask("jarum", "smart")).expect("found");
        let shown = found["hits"][0]["text"].as_str().unwrap();
        assert!(shown.contains("JARUM") && shown.len() < SHOWN_PASSAGE_CHARS + 10, "{}", shown.len());
    }

    #[test]
    fn exact_and_regex_list_every_line() {
        let d = doc("Invoice INV-001 lunas\nTidak ada\ninvoice INV-002 dan INV-003\n");
        let exact = search(&d, &ask("INVOICE", "exact")).expect("found");
        assert_eq!((exact["matches"].as_u64(), exact["lines_found"].as_u64()), (Some(2), Some(2)));
        assert_eq!(exact["hits"][1]["line"], 3);
        let pattern = search(&d, &ask(r"INV-\d{3}", "regex")).expect("found");
        assert_eq!(pattern["matches"], 3);
        assert_eq!(pattern["hits"][1]["count"], 2);
        let around = search(&d, &SearchArgs { context: 1, ..ask("tidak", "exact") }).expect("found");
        assert_eq!(
            around["hits"][0]["text"],
            "      1| Invoice INV-001 lunas\n      2> Tidak ada\n      3| invoice INV-002 dan INV-003"
        );
        assert!(search(&d, &ask("(", "regex")).is_err());
        assert!(search(&d, &ask("  ", "smart")).is_err());
        assert!(search(&d, &ask("x", "fuzzy")).is_err());
    }

    #[test]
    fn reading_lines_and_sections() {
        let d = doc(&(1..=10).map(|i| format!("isi {i}\n")).collect::<String>());
        assert_eq!(read(&d, 3, 4, true)["text"], "      3| isi 3\n      4| isi 4");
        assert_eq!(read(&d, 3, 4, false)["text"], "isi 3\nisi 4");
        assert_eq!(read(&d, 9, 99, true)["last_line"], 10);
        let wide = doc(&format!("{0}\n{0}\n{0}\n", "x".repeat(40_000)));
        assert!(read(&wide, 1, 3, true)["more"].is_string());
        let book = doc("# Buku\n\n## Bab Satu\nisi satu\n### Rinci\nrinci\n## Bab Dua\nisi dua\n");
        let part = section(&book, "bab satu").expect("found");
        assert_eq!(part["text"], "      3| ## Bab Satu\n      4| isi satu\n      5| ### Rinci\n      6| rinci");
        assert!(section(&book, "bab tiga").is_err());
        assert_eq!(section(&book, "bab").expect("found")["other_matches"][0]["line"], 7);
    }

    #[test]
    fn extract_finds_contacts_dates_and_amounts() {
        let d =
            doc("Hubungi budi@contoh.co.id atau 0812-3456-7890.\nTanggal 17 Agustus 2026, total Rp 1.250.000,00.\n\
                     Kirim ke budi@contoh.co.id, NIK 3171012345678901, situs https://contoh.co.id/a.\n");
        let args = |kinds: &[&str]| ExtractArgs {
            kinds: kinds.iter().map(|k| k.to_string()).collect(),
            pattern: String::new(),
            limit: 10,
            save: String::new(),
        };
        let found = extract(&d, &args(&["email", "phone", "date", "money", "nik", "url"])).expect("found");
        let kinds = &found["kinds"];
        assert_eq!(kinds["email"]["found"], 2);
        assert_eq!(kinds["email"]["values"][0], json!({"value": "budi@contoh.co.id", "count": 2, "lines": [1, 3]}));
        assert_eq!(kinds["phone"]["values"][0]["value"], "0812-3456-7890");
        assert_eq!(kinds["date"]["values"][0]["value"], "17 Agustus 2026");
        assert_eq!(kinds["money"]["values"][0]["value"], "Rp 1.250.000,00");
        assert_eq!(kinds["nik"]["unique"], 1);
        assert_eq!(kinds["url"]["values"][0]["value"], "https://contoh.co.id/a");
        assert!(extract(&d, &args(&["ktp"])).is_err());
        assert!(extract(&d, &args(&[])).is_err());
    }

    #[test]
    fn numbers_and_dates_are_read_the_way_people_write_them() {
        assert_eq!(number("Rp 1.234.567,89"), Some(1_234_567.89));
        assert_eq!(number("1,234,567.89"), Some(1_234_567.89));
        assert_eq!(number("1.500"), Some(1500.0));
        assert_eq!(number("0.125"), Some(0.125));
        assert_eq!(number("12,5%"), Some(12.5));
        assert_eq!(number("(1.000)"), Some(-1000.0));
        assert_eq!(number("Rp 5.000,-"), Some(5000.0));
        assert_eq!(number("-3.75"), Some(-3.75));
        for bad in ["abc", "", "2026-01-02", "1.2.3a", "Rp"] {
            assert_eq!(number(bad), None, "{bad}");
        }
        assert_eq!(date("2026-03-14"), Some(20260314));
        assert_eq!(date("14/03/2026"), Some(20260314));
        assert_eq!(date("14 Maret 2026"), Some(20260314));
        assert_eq!(date("2026-03-14 08:00:00"), Some(20260314));
        assert_eq!(date("14/13/2026"), None);
        assert_eq!(date("1.500"), None);
    }

    fn sales() -> Table {
        let d =
            doc("Tanggal;Cabang;Produk;Nilai\n2026-01-02;Denpasar;Kopi;Rp 1.000.000\n2026-01-03;Badung;Teh;250.000\n\
                     2026-02-04;Denpasar;\"Teh; hijau\nmelati\";Rp 2.500.000\n\n2026-03-05;Gianyar;Kopi;750.000\n");
        tables_from_text(&d).expect("table").remove(0)
    }

    #[test]
    fn a_table_keeps_quoted_cells_and_cites_lines() {
        let table = sales();
        assert_eq!(table.columns, ["Tanggal", "Cabang", "Produk", "Nilai"]);
        assert_eq!(table.len(), 4);
        assert_eq!(table.cell(2, 2), "Teh; hijau\nmelati");
        assert_eq!(table.origin, [2, 3, 4, 7]);
        assert_eq!(table.cell(0, 9), "");
        assert_eq!(split_record("a,\"b,\"\"c\"\"\", d ", b','), ["a", "b,\"c\"", "d"]);
    }

    #[test]
    fn a_table_is_filtered_sorted_grouped_and_summed() {
        let table = sales();
        let filter = |column: &str, op: &str, value: Value| Condition { column: column.into(), op: op.into(), value };
        let big = query(
            &table,
            &TableArgs { filters: vec![filter("nilai", ">=", json!("1000000"))], limit: 10, ..Default::default() },
        )
        .expect("rows");
        assert_eq!(big["rows_matched"], 2);
        assert_eq!(big["rows"][0][0], 2, "the line the row came from");
        let dated = query(
            &table,
            &TableArgs {
                filters: vec![filter("Tanggal", ">=", json!("01/02/2026")), filter("Produk", "contains", json!("teh"))],
                select: vec!["Cabang".into()],
                ..Default::default()
            },
        )
        .expect("rows");
        assert_eq!(dated["rows"], json!([[4, "Denpasar"]]));
        let sorted = query(&table, &TableArgs { order_by: "Nilai".into(), desc: true, limit: 2, ..Default::default() })
            .expect("rows");
        assert_eq!(sorted["rows"][0][4], "Rp 2.500.000");
        let grouped = query(
            &table,
            &TableArgs {
                group_by: vec!["Cabang".into()],
                aggregate: vec![Aggregate { column: "Nilai".into(), op: "sum".into() }],
                order_by: "Nilai".into(),
                desc: true,
                ..Default::default()
            },
        )
        .expect("groups");
        assert_eq!(grouped["rows"][0], json!(["Denpasar", 2, 3_500_000]));
        assert_eq!(grouped["groups"], 3);
        let whole = query(
            &table,
            &TableArgs {
                aggregate: vec![Aggregate { column: "Nilai".into(), op: "avg".into() }],
                ..Default::default()
            },
        )
        .expect("total");
        assert_eq!(whole["rows"][0], json!([4, 1_125_000]));
        assert!(
            query(&table, &TableArgs { filters: vec![filter("harga", "=", json!(1))], ..Default::default() }).is_err()
        );
        assert!(
            query(&table, &TableArgs { filters: vec![filter("Nilai", "~", json!(1))], ..Default::default() }).is_err()
        );
        assert!(
            query(
                &table,
                &TableArgs {
                    aggregate: vec![Aggregate { column: "Nilai".into(), op: "median".into() }],
                    ..Default::default()
                }
            )
            .is_err()
        );
    }

    /// A PDF's table as the upload's text holds it: a title row over the header, the table going on over
    /// the pages under each page's heading, merged cells filled in their first row only, a signature row
    /// inside the table, and a second table without a header.
    fn pdf_text() -> Doc {
        let mut text =
            String::from("## Halaman 1\n|DAFTAR PESERTA MAGANG 2026||||\n|-|-|-|-|\n|No|Nama|Tempat|Pembimbing|\n");
        text.push_str("|1|Ayu|Hotel Kenanga|Bu Sari, S.Pd|\n|2|Budi|Hotel Kenanga||\n|3|Citra|Kafe Melati||\n");
        text.push_str("\nKolom yang terpotong\n\n![halaman 1](gambar.jpg)\n\n## Halaman 2\n");
        text.push_str("|4|Dewa|Kafe Melati|Pak Oka, S.T|\n|-|-|-|-|\n|5|Eka|Toko A \\| B||\n|6|Fajar|Toko C||\n");
        text.push_str("|7|Gita|Toko C||\n|Badung, 1 Desember 2026 Kepala Sekolah||||\n\n## Halaman 3\n");
        text.push_str("|No|Nama|Tempat|Pembimbing|\n|---|---|---|---|\n|8|Hana|Toko D|Bu Rina|\n\n## Halaman 4\n");
        text.push_str("|1|Bu Sari, S.Pd|2|Hotel Kenanga|Kafe Melati|\n|-|-|-|-|-|\n|2|Pak Oka, S.T|1|Toko C||\n");
        doc(&text)
    }

    #[test]
    fn a_documents_tables_are_read_across_its_pages() {
        let d = pdf_text();
        assert!(has_markdown_table(&d) && delimiter(&d).is_none());
        let tables = tables_from_text(&d).expect("tables");
        assert_eq!(tables.len(), 2, "pages 1 to 3 hold one table, page 4 another");
        let people = &tables[0];
        assert_eq!(people.title, "DAFTAR PESERTA MAGANG 2026");
        assert_eq!(people.columns, ["No", "Nama", "Tempat", "Pembimbing"]);
        let names: Vec<&str> = (0..people.len()).map(|row| people.cell(row, 1)).collect();
        assert_eq!(names, ["Ayu", "Budi", "Citra", "Dewa", "Eka", "Fajar", "Gita", "Hana"]);
        assert_eq!(people.cell(4, 2), "Toko A | B", "an escaped pipe stays in its cell");
        assert_eq!(people.origin[3], 14, "rows cite their line in the text");
        assert_eq!(people.notes, [(19, "Badung, 1 Desember 2026 Kepala Sekolah".to_string())]);
        let plan = &tables[1];
        assert_eq!(plan.columns, ["kolom 1", "kolom 2", "kolom 3", "kolom 4", "kolom 5"], "no header: numbered");
        assert_eq!((plan.len(), plan.cell(0, 1)), (2, "Bu Sari, S.Pd"));

        let grouped =
            query(people, &TableArgs { group_by: vec!["pembimbing".into()], limit: 10, ..Default::default() })
                .expect("groups");
        assert_eq!(grouped["rows"][1], json!(["", 5]), "merged cells left empty");
        let hint = grouped["hint"].as_str().expect("a hint about merged cells");
        assert!(hint.contains("Pembimbing (kosong di 5 dari 8 baris)") && hint.contains("fill_down"), "{hint}");
        let merged = query(
            people,
            &TableArgs {
                group_by: vec!["Pembimbing".into()],
                fill_down: vec!["Pembimbing".into()],
                limit: 10,
                ..Default::default()
            },
        )
        .expect("groups");
        assert_eq!(merged["rows"], json!([["Bu Sari, S.Pd", 3], ["Pak Oka, S.T", 4], ["Bu Rina", 1]]));
        assert!(merged.get("hint").is_none());
        assert!(query(people, &TableArgs { fill_down: vec!["Guru".into()], ..Default::default() }).is_err());

        let file = doc("|Nama|Nilai|\n|:---|---:|\n|Ayu|90|\n|Budi|85|\n");
        let tables = tables_from_text(&file).expect("a Markdown file");
        assert_eq!((tables[0].columns.clone(), tables[0].len()), (vec!["Nama".to_string(), "Nilai".to_string()], 2));
        assert!(tables_from_text(&doc("judul\nhanya teks\n| bukan tabel |\n")).is_err());
        let sheet = tables_from_text(&doc("a|b|c\n1|2|3\n4|5|6\n")).expect("a | separated file");
        assert_eq!(sheet[0].columns, ["a", "b", "c"]);
        assert!(merged_hint(&sheet[0]).is_none(), "a table file has no merged cells");
    }

    #[test]
    fn compensated_sums_keep_every_rupiah() {
        let amounts = std::iter::repeat_n(0.1, 1_000_000);
        assert_eq!(rounded(total(amounts)), json!(100_000));
    }
}
