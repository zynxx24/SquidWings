//! References in an answer or a document: find them, compare them with the real work, and check that a
//! paper argues from them. Text only; looking a work up is tools/web_search/scholar.py.
//!
//! A cheap model invents sources that look right: a real journal, a plausible title, a DOI that points at
//! another paper. So nothing here trusts the shape of a reference. An entry counts as real only when an
//! index, a page that was read, or the user's own text has the same title, author and year.

use regex::Regex;
use std::collections::{BTreeSet, HashSet};
use std::sync::LazyLock;
use unicode_normalization::{UnicodeNormalization, char::is_combining_mark};

/// Titles at least this alike are the same work (a subtitle left out, a typo).
const SAME_TITLE: f64 = 0.86;
/// Alike enough that the writer probably meant this work and got the title wrong.
const NEAR_TITLE: f64 = 0.6;
/// A text shorter than this is an answer, not a paper, so its structure is not judged.
const PAPER_CHARS: usize = 2_500;
const DISCUSSION_CHARS: usize = 900;

macro_rules! re {
    ($name:ident, $pattern:expr) => {
        static $name: LazyLock<Regex> = LazyLock::new(|| Regex::new($pattern).expect("pattern"));
    };
}

#[derive(Debug, Clone, Default, PartialEq)]
pub struct Entry {
    pub raw: String,
    pub title: String,
    pub authors: Vec<String>,
    pub year: String,
    pub doi: String,
    pub url: String,
    /// "Nomor 20 Tahun 2003" of a law or regulation, which no scholarly index has.
    pub law: Option<(String, String)>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Cite {
    pub name: String,
    pub year: String,
    /// "et al.", "dkk." or two names: a citation in any text, not a film or a place with its year.
    pub strong: bool,
}

#[derive(Debug, Default)]
pub struct Refs {
    pub urls: Vec<String>,
    pub dois: Vec<String>,
    pub entries: Vec<Entry>,
    pub cites: Vec<Cite>,
    pub has_list: bool,
}

/// A published work as an index describes it.
#[derive(Debug, Clone, Default)]
pub struct Work {
    pub title: String,
    pub authors: Vec<String>,
    /// Every year the index gives (online, print): citing any of them is right. Empty for a book, whose
    /// editions an index rarely lists.
    pub years: Vec<String>,
}

#[derive(Debug, PartialEq)]
pub enum Verdict {
    Same,
    /// The work exists but the entry describes it wrongly: what is wrong, in words for the model.
    Wrong(Vec<String>),
    /// Another work with a similar title.
    Near,
    Other,
}

// ─── the request ──────────────────────────────────────────────────────

re!(
    RESEARCH,
    concat!(
        r"\b(?:skripsi|tesis|thesis|disertasi|dissertation|artikel ilmiah|jurnal ilmiah|artikel jurnal|research paper|",
        r"conference paper|paper ilmiah|prosiding|proposal (?:penelitian|skripsi|tesis|riset|disertasi)|naskah publikasi|",
        r"karya tulis ilmiah|kti|pkm|tugas akhir)\b"
    )
);
re!(PAPER, r"\b(?:tulis|nulis|buat|bikin|susun|write|draft|review|cari|find)\w*\b.{0,24}\bpapers?\b(?:[^.\-]|$)");
re!(
    ACADEMIC,
    concat!(
        r"\b(?:makalah|esai|essay|karya ilmiah|laporan (?:penelitian|praktikum|riset)|tinjauan pustaka|kajian pustaka|",
        r"kajian teori|kajian literatur|studi literatur|landasan teori|literature review|daftar pustaka|bibliografi|",
        r"bibliography|sitasi|citations?|peer[- ]review\w*|sinta|scopus|penelitian terdahulu|state of the art|kebaruan|",
        r"novelty|research gap|(?:referensi|sumber|kutipan|rujukan) (?:jurnal|ilmiah|buku|skripsi|akademik|ahli|terpercaya)|",
        r"menurut (?:para )?ahli|(?:with|dengan|pakai|beserta|sertakan|disertai) (?:references|referensi|sitasi|sumber|rujukan))\b"
    )
);
re!(JOURNAL, r"\b(?:jurnal|journals?|papers?)\b");
re!(
    LEDGER,
    concat!(
        r"\bjurnal (?:umum|penyesuaian|penutup|khusus|pembalik|akuntansi|transaksi|pembelian|penjualan|kas|koreksi|harian|",
        r"mengajar|membaca|pribadi)\b|\bjournal (?:entry|entries)\b|\bpaper[- ]trading\b|\bpaper\.js\b"
    )
);
re!(
    ASKS,
    concat!(
        r"\b(?:buat|bikin|tulis|nulis|susun|kerjakan|kerjain|lengkapi|lanjut|revisi|perbaiki|cari|beri|kasih|minta|rangkum|",
        r"ringkas|review|analisis|analisa|bahas|jelas|sebut|tambah|carikan|bantu|parafrase|kembangkan|selesaikan|",
        r"write|draft|find|give|create|make|list|summari[sz]e|explain|analy[sz]e|search)"
    )
);
re!(
    CODE,
    concat!(
        r"\b(?:aplikasi|website|web|sistem informasi|laravel|react|coding|kode|program|script|database|api|bug|error|fitur|",
        r"frontend|backend|android|flutter|source code|deploy)\b"
    )
);
re!(
    WRITING,
    concat!(
        r"\b(?:bab \w+|naskah|tulis|nulis|tulisan|daftar pustaka|pembahasan|latar belakang|pendahuluan|tinjauan|kajian|",
        r"makalah|jurnal|abstrak|esai|essay|referensi|sitasi|rumusan masalah|metodologi|paragraf)\b"
    )
);

/// "research" for a thesis or an article that must add something new, "academic" for other work that needs
/// sources (an essay, a literature list), "" for everything else.
pub fn request_kind(text: &str) -> &'static str {
    let text = text.to_lowercase();
    let text = LEDGER.replace_all(&text, " ");
    if !ASKS.is_match(&text) || (CODE.is_match(&text) && !WRITING.is_match(&text)) {
        return "";
    }
    if RESEARCH.is_match(&text) || PAPER.is_match(&text) {
        return "research";
    }
    if ACADEMIC.is_match(&text) || JOURNAL.is_match(&text) { "academic" } else { "" }
}

// ─── reading the text ─────────────────────────────────────────────────

re!(URL, r#"(?i)https?://[^\s<>"`|\]]+"#);
re!(DOI, r#"(?i)\b10\.\d{4,9}/[^\s<>"`|\]]+"#);
re!(DOI_HOST, r"(?i)^https?://(?:dx\.|www\.)?doi\.org/(10\.\S+)$");
re!(YEAR, r"\b(1[89]\d\d|20\d\d)[a-z]?\b");
re!(
    LIST_HEADING,
    concat!(
        r"^(?:daftar (?:pustaka|referensi|rujukan|bacaan|sumber)|referensi|rujukan|pustaka|kepustakaan|bibliografi|sumber|",
        r"sumber (?:rujukan|referensi|bacaan|pustaka)|references|reference list|bibliography|works cited|",
        r"literature cited|sources)$"
    )
);
re!(NUMBERING, r"^(?:bab\s+)?(?:[ivxlc]+|\d+(?:\.\d+)*|[a-z])[.)]\s+");
re!(BULLET, r"^\s*(?:[-*+•]\s+|\d{1,3}[.)]\s+|\[\d{1,3}\]\s*)");
re!(NUMBERED_CITE, r"\[(\d{1,3}(?:\s*[,–-]\s*\d{1,3})*)\]");
re!(
    SOURCE_WORDS,
    concat!(
        r"(?i)\b(?:jurnal|journal|prosiding|proceedings|conference|vol\.?|volume|hlm\.?|hal\.?|pp\.?|doi|issn|isbn|",
        r"penerbit|publisher|transactions on|review of|university press)\b"
    )
);
re!(AUTHOR_FIELD, r"(?im)^[\s>*_•+-]*(?:penulis|pengarang|authors?|oleh)\W{1,6}(.+)$");
re!(TITLE_FIELD, r"(?im)^[\s>*_•+\d.-]*(?:judul|title)\W{1,6}(.+)$");
re!(QUOTED, r#"[“"”]([^“"”]{12,300})[“"”]"#);
re!(BOLD, r"\*\*([^*]{12,300})\*\*");
re!(APA_YEAR, r"\(\s*(1[89]\d\d|20\d\d)[a-z]?(?:,[^)]{1,30})?\s*\)\s*[.,:]?\s*");
re!(PLAIN_YEAR, r"[.,]\s+(1[89]\d\d|20\d\d)[a-z]?\s*[.,:]\s+");
re!(
    APA_NAME,
    r"(\p{Lu}[\p{L}'’\-]+(?:\s\p{L}[\p{L}'’\-]+){0,3}),\s*(?:\p{Lu}\p{Ll}?\.?[\s\-]*)+(?:[,&;.]|$|\bdan\b|\band\b)"
);
re!(APA_LINE, r"^\p{Lu}[\p{L}'’\- ]+,\s*\p{Lu}\..{0,300}?\(\s*(?:1[89]|20)\d\d");
re!(
    LAW,
    concat!(
        r"(?i)\b(?:undang-undang|uu|peraturan|perpres|permen\w*|perda|pp|keputusan|keppres)\b.{0,80}?",
        r"\b(?:nomor|no\.?)\s*(\d{1,4}).{0,20}?\btahun\s*((?:19|20)\d\d)"
    )
);
re!(GROUPED, r"\(([^()]{3,240}?\b(?:1[89]|20)\d\d[a-z]?[^()]{0,40})\)");
re!(
    IN_GROUP,
    concat!(
        r"^(?:lihat |dalam |cf\. |see |e\.g\.,? |misalnya |seperti )?(\p{Lu}[\p{L}'’.\-]*(?:[ ,&]+[\p{L}'’.\-]+){0,9}?)",
        r"(,| et al\.?,?| dkk\.?,?)\s*((?:1[89]|20)\d\d)[a-z]?(?:\s*[,:].*)?$"
    )
);
re!(
    NARRATIVE,
    concat!(
        r"(\p{Lu}[\p{L}'’\-]+(?:(?:,? (?:dan|and|&))? \p{Lu}[\p{L}'’\-]+){0,3})( et al\.?,?| dkk\.?,?| and colleagues)?",
        r"\s\(((?:1[89]|20)\d\d)[a-z]?(?:\s*[,:][^)]{0,40})?\)"
    )
);
re!(TWO_NAMES, r"(?: & | dan | and )");

fn trim_link(found: &str) -> &str {
    let mut s = found;
    loop {
        let cut = s.trim_end_matches(['.', ',', ';', ':', '!', '?', '*', '_', '\'', '’', '”']);
        let cut = match cut.strip_suffix(')') {
            Some(rest) if cut.matches(')').count() > cut.matches('(').count() => rest,
            _ => cut,
        };
        let cut = cut.strip_suffix('}').unwrap_or(cut);
        if cut.len() == s.len() {
            return s;
        }
        s = cut;
    }
}

/// The address after a Markdown link's "](": "[a](https://x.id)" must not swallow the bracket.
fn links(text: &str) -> Vec<String> {
    URL.find_iter(text).map(|m| trim_link(m.as_str()).to_string()).collect()
}

/// A link to the reader's own machine, or one written as an example.
fn not_a_source(url: &str) -> bool {
    let rest = url.split_once("://").map_or("", |(_, r)| r).to_lowercase();
    let host = rest.split(['/', '?', '#', ':']).next().unwrap_or("");
    let example = ["example.com", "example.org", "example.net"];
    !host.contains('.')
        || host.bytes().all(|b| b.is_ascii_digit() || b == b'.')
        || [".local", ".localhost", ".test", ".example", ".internal"].iter().any(|s| host.ends_with(s))
        || example.iter().any(|e| host == *e || host.ends_with(&format!(".{e}")))
        || rest.contains(['{', '$', '…'])
        || rest.contains("...")
        || rest.contains("your-")
        || rest.contains("xxx")
}

/// The text without code, where a link or a name with a year means nothing. A block marked as text stays,
/// and so does an unmarked one inside the reference list: "in APA format" often comes back in a fence.
fn prose(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let (mut fence, mut keep, mut in_list) = (false, true, false);
    for line in text.lines() {
        let bare = line.trim_start();
        if let Some(info) = bare.strip_prefix("```").or_else(|| bare.strip_prefix("~~~")) {
            fence = !fence;
            let lang = info.trim().to_lowercase();
            keep =
                !fence || matches!(lang.as_str(), "text" | "txt" | "markdown" | "md") || (lang.is_empty() && in_list);
            out.push('\n');
            continue;
        }
        if !fence && let Some((_, title)) = heading(line) {
            in_list = LIST_HEADING.is_match(&title);
        }
        if keep {
            // Inline code: `http://localhost:8000`, `Foo (2020)`.
            let mut code = false;
            for part in line.split('`') {
                if !code {
                    out.push_str(part);
                }
                code = !code;
            }
        }
        out.push('\n');
    }
    out
}

/// (level, lowercased title) of a heading line: "## 4. Pembahasan", "**Daftar Pustaka**", "Daftar Pustaka:".
fn heading(line: &str) -> Option<(usize, String)> {
    let bare = line.trim();
    let level = bare.bytes().take_while(|&b| b == b'#').count();
    let marked = level > 0 && bare[level..].starts_with(' ');
    let bold = bare.starts_with("**") && bare.trim_end_matches(':').ends_with("**") && bare.matches("**").count() == 2;
    let title = bare.trim_matches(['#', '*', '_', ':', ' ']).to_lowercase();
    let title = NUMBERING.replace(&title, "").trim().trim_end_matches(':').to_string();
    if title.is_empty() || title.chars().count() > 120 {
        return None;
    }
    if marked {
        Some((level, title))
    } else if (bold && !bare.ends_with(".**")) || (LIST_HEADING.is_match(&title) && !title.contains("http")) {
        Some((7, title))
    } else {
        None
    }
}

/// Lowercased words without accents or punctuation, for comparing titles and names.
pub fn tokens(text: &str) -> Vec<String> {
    let plain: String = text.nfkd().filter(|c| !is_combining_mark(*c)).flat_map(char::to_lowercase).collect();
    plain.split(|c: char| !c.is_alphanumeric()).filter(|w| !w.is_empty()).map(String::from).collect()
}

fn clean(text: &str) -> String {
    text.trim().trim_matches(['*', '_', '"', '“', '”', '\'', '.', ',', ' ', '[', ']']).trim().to_string()
}

/// The end of a title that starts at 0: the first sentence end, or where italics open (the journal).
fn title_end(text: &str) -> usize {
    let mut italic = text.starts_with(['*', '_']);
    let start = usize::from(italic);
    for (i, c) in text.char_indices().skip(start) {
        let rest = &text[i + c.len_utf8()..];
        match c {
            '*' | '_' if italic => return i,
            '*' | '_' if text[..i].ends_with([' ', '.']) => return i,
            '.' | '?' | '!' if rest.is_empty() || rest.starts_with([' ', '*', '_', '\n']) => {
                // "vs. ", "St. ": an abbreviation is not the end.
                let word = text[..i].rsplit([' ', '*']).next().unwrap_or("");
                if c == '.' && word.chars().count() <= 2 && word.chars().all(char::is_alphabetic) && !rest.is_empty() {
                    continue;
                }
                return i;
            }
            '\n' => return i,
            _ => italic = italic && c != '\n',
        }
    }
    text.len()
}

fn split_names(text: &str) -> Vec<String> {
    let text = text.replace(" dan ", ",").replace(" and ", ",").replace(['&', ';'], ",");
    text.split(',')
        .map(clean)
        .filter(|n| !matches!(n.to_lowercase().as_str(), "" | "et al" | "dkk" | "eds" | "ed" | "(eds" | "others"))
        .filter(|n| tokens(n).iter().any(|t| t.chars().count() > 1 && !t.bytes().all(|b| b.is_ascii_digit())))
        .collect()
}

fn parse_entry(raw: &str) -> Entry {
    let body = BULLET.replace(raw.trim(), "").trim().to_string();
    let mut entry = Entry { raw: body.clone(), ..Entry::default() };
    for url in links(&body) {
        if let Some(doi) = DOI_HOST.captures(&url) {
            entry.doi = trim_link(&doi[1]).to_lowercase();
        } else if entry.url.is_empty() && !not_a_source(&url) {
            entry.url = url;
        }
    }
    let text = URL.replace_all(&body, " ").to_string();
    if entry.doi.is_empty()
        && let Some(doi) = DOI.find(&text)
    {
        entry.doi = trim_link(doi.as_str()).to_lowercase();
    }
    let text = DOI.replace_all(&text, " ").to_string();
    entry.law = LAW.captures(&text).map(|c| (c[1].to_string(), c[2].to_string()));

    let apa = APA_YEAR.captures(&text);
    let plain = PLAIN_YEAR.captures(&text);
    let quoted = QUOTED.captures(&text).map(|c| c[1].to_string()).filter(|t| tokens(t).len() >= 2);
    let field = TITLE_FIELD.captures(&text).map(|c| c[1].to_string());
    let bold = BOLD.captures(&text).map(|c| c[1].to_string()).filter(|t| tokens(t).len() >= 3);
    let dated = apa.as_ref().or(plain.as_ref());
    entry.year = match dated {
        Some(c) => c[1].to_string(),
        // The last year: "vol. 1998, no. 3, 2021" ends with the year of the work.
        None => YEAR.captures_iter(&text).last().map_or(String::new(), |c| c[1].to_string()),
    };
    let after = dated.and_then(|c| c.get(0)).map(|m| &text[m.end()..]).unwrap_or("");
    let after_title = clean(&after[..title_end(after)]);
    // "Judul" (2020) has its title before the year; what follows is the journal.
    let leads_with_title = bold.as_ref().is_some_and(|t| text.trim_start_matches(['*', ' ']).starts_with(t.as_str()));
    entry.title = field
        .or_else(|| if leads_with_title { bold.clone() } else { None })
        .or(quoted)
        .or_else(|| (tokens(&after_title).len() >= 2).then(|| after_title.clone()))
        .or(bold)
        .unwrap_or(after_title);
    entry.title = clean(&entry.title);

    let before = if let Some(c) = AUTHOR_FIELD.captures(&text) {
        c[1].to_string()
    } else if leads_with_title {
        String::new()
    } else if let Some(m) = dated.and_then(|c| c.get(0)) {
        text[..m.start()].to_string()
    } else {
        text.split(['"', '“']).next().filter(|part| part.len() < text.len()).unwrap_or("").to_string()
    };
    // The people stand before the title, also when the year comes last: A. Budi, "Judul," Jurnal, 2020.
    let before = match before.find(&entry.title) {
        Some(at) if !entry.title.is_empty() => before[..at].to_string(),
        _ => before,
    };
    entry.authors = APA_NAME.captures_iter(&before).map(|c| c[1].to_string()).collect();
    if entry.authors.is_empty() && before.chars().count() < 300 {
        entry.authors = split_names(&before);
    }
    entry
}

/// A block that describes a publication although no "Daftar Pustaka" stands above it: the usual answer to
/// "carikan 5 jurnal tentang ...".
fn reads_as_entry(block: &str) -> bool {
    let first = BULLET.replace(block, "").to_string();
    let bare = first.trim_start_matches(['*', '_']);
    YEAR.is_match(block)
        && (APA_LINE.is_match(bare)
            || (AUTHOR_FIELD.is_match(block) && (SOURCE_WORDS.is_match(block) || TITLE_FIELD.is_match(block)))
            || (SOURCE_WORDS.is_match(block) && (QUOTED.is_match(block) || BOLD.is_match(block)))
            || (DOI.is_match(block) && BULLET.is_match(block)))
}

/// Entries of a reference list: one per bullet, per paragraph, or per line when each line has its own year.
fn list_entries(lines: &[&str]) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    let mut blank = true;
    for line in lines {
        let bare = line.trim();
        if bare.is_empty() {
            blank = true;
            continue;
        }
        let starts = BULLET.is_match(line) && !line.starts_with([' ', '\t']);
        let full = out.last().is_some_and(|e| YEAR.is_match(e) && (YEAR.is_match(bare) || e.contains("http")));
        let name_first = bare.starts_with(|c: char| c.is_uppercase() || c == '*' || c == '[');
        if starts || blank || out.is_empty() || (full && name_first && !line.starts_with([' ', '\t'])) {
            out.push(bare.to_string());
        } else if let Some(last) = out.last_mut() {
            last.push('\n');
            last.push_str(bare);
        }
        blank = false;
    }
    out.retain(|e| e.chars().count() >= 20 && e.chars().any(char::is_alphabetic) && !e.starts_with('|'));
    out
}

/// A list item with the indented lines under it, or one paragraph.
fn blocks(lines: &[&str]) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    let mut open = false;
    for line in lines {
        if line.trim().is_empty() {
            continue;
        }
        let top = !line.starts_with([' ', '\t']);
        let item = BULLET.is_match(line);
        // "Penulis: ..." on its own line belongs to the title above it, indented or not.
        let field = AUTHOR_FIELD.is_match(line) || (!item && SOURCE_WORDS.is_match(line) && line.contains(':'));
        if (top && !(open && field)) || out.is_empty() {
            out.push((*line).to_string());
            open = item || heading(line).is_some() || line.trim_start().starts_with("**");
        } else if let Some(last) = out.last_mut() {
            last.push('\n');
            last.push_str(line);
        }
    }
    out
}

fn push_cite(cites: &mut Vec<Cite>, name: &str, year: &str, strong: bool) {
    let name = name.trim().trim_end_matches(',').to_string();
    if let Some(known) = cites.iter_mut().find(|c| c.name == name && c.year == year) {
        known.strong |= strong;
    } else if tokens(&name).iter().any(|t| t.chars().count() > 1) {
        cites.push(Cite { name, year: year.to_string(), strong });
    }
}

const NOT_AUTHORS: &str = "januari februari maret april mei juni juli agustus september oktober november desember january \
february march may june july august october december tahun pada sejak hingga sampai periode bab tabel gambar figure table \
pasal nomor ayat covid in since";
/// Sentence openers that stand before a name: "Menurut Santoso (2020)".
const OPENERS: &str =
    "menurut penelitian studi hasil temuan teori dalam oleh namun sementara sedangkan dan as by study";

fn cites_in(text: &str) -> Vec<Cite> {
    let months: HashSet<&str> = NOT_AUTHORS.split(' ').collect();
    let openers: HashSet<&str> = OPENERS.split(' ').collect();
    let mut cites = Vec::new();
    for group in GROUPED.captures_iter(text) {
        for part in group[1].split(';') {
            if let Some(c) = IN_GROUP.captures(part.trim()) {
                let first = tokens(&c[1]).into_iter().next().unwrap_or_default();
                if !months.contains(first.as_str()) && !c[1].bytes().any(|b| b.is_ascii_digit()) {
                    push_cite(&mut cites, &c[1], &c[3], &c[2] != "," || TWO_NAMES.is_match(&c[1]));
                }
            }
        }
    }
    for c in NARRATIVE.captures_iter(text) {
        let mut words: Vec<&str> = c[1].split(' ').collect();
        while words.len() > 1 && openers.contains(words[0].to_lowercase().as_str()) {
            words.remove(0);
        }
        let first = words[0].to_lowercase();
        if !months.contains(first.as_str()) && !openers.contains(first.as_str()) {
            push_cite(&mut cites, &words.join(" "), &c[3], c.get(2).is_some());
        }
    }
    cites
}

fn unique(items: impl IntoIterator<Item = String>) -> Vec<String> {
    let mut seen = HashSet::new();
    items.into_iter().filter(|i| seen.insert(i.clone())).collect()
}

/// Everything in `text` that claims a source.
pub fn extract(text: &str) -> Refs {
    let text = prose(text);
    let lines: Vec<&str> = text.lines().collect();
    let mut refs = Refs::default();
    let (mut list, mut body): (Vec<&str>, Vec<&str>) = (Vec::new(), Vec::new());
    let mut inside = false;
    for line in &lines {
        if let Some((_, title)) = heading(line) {
            if LIST_HEADING.is_match(&title) {
                inside = true;
                refs.has_list = true;
                continue;
            }
            // "**Judul artikel**" inside the list is an entry, a real heading ends the list.
            if inside && line.trim_start().starts_with('#') {
                inside = false;
            }
        }
        if inside { list.push(line) } else { body.push(line) }
    }
    refs.entries = list_entries(&list)
        .iter()
        .map(|e| parse_entry(e))
        .filter(|e| !e.year.is_empty() || !e.doi.is_empty() || !e.url.is_empty() || tokens(&e.raw).len() >= 5)
        .collect();
    refs.entries.extend(blocks(&body).iter().filter(|b| reads_as_entry(b)).map(|b| parse_entry(b)));
    for url in links(&text) {
        if let Some(doi) = DOI_HOST.captures(&url) {
            refs.dois.push(trim_link(&doi[1]).to_lowercase());
        } else if !not_a_source(&url) {
            refs.urls.push(url);
        }
    }
    let bare = URL.replace_all(&text, " ");
    refs.dois.extend(DOI.find_iter(&bare).map(|m| trim_link(m.as_str()).to_lowercase()));
    refs.urls = unique(refs.urls);
    refs.dois = unique(refs.dois);
    refs.cites = cites_in(&URL.replace_all(&body.join("\n"), " "));
    refs
}

// ─── comparing ────────────────────────────────────────────────────────

/// How alike two titles are, 0 to 1. A left-out subtitle still counts as the same title, but only a subtitle:
/// "Attention is all you need" is not "Attention is all you need 2.0: ...".
pub fn title_likeness(a: &str, b: &str) -> f64 {
    let (left, right) = (tokens(a), tokens(b));
    if left.is_empty() || right.is_empty() {
        return 0.0;
    }
    let (short, long, long_text) = if left.len() <= right.len() { (&left, &right, b) } else { (&right, &left, a) };
    if short.len() >= 3
        && long_text
            .match_indices([':', '.', '?', '(', '–', '—', ';', '-', '/'])
            .any(|(at, _)| &tokens(&long_text[..at]) == short)
    {
        return 0.95;
    }
    let mut rest = long.clone();
    let shared = short.iter().filter(|w| rest.iter().position(|r| r == *w).map(|i| rest.remove(i)).is_some()).count();
    2.0 * shared as f64 / (left.len() + right.len()) as f64
}

fn contains_run(hay: &[String], needle: &[String]) -> bool {
    !needle.is_empty() && hay.windows(needle.len()).any(|w| w == needle)
}

/// The name parts that identify a person: words, not initials.
fn name_parts(name: &str) -> Vec<String> {
    let all = tokens(name);
    let long: Vec<String> = all.iter().filter(|t| t.chars().count() > 2).cloned().collect();
    if long.is_empty() { all } else { long }
}

/// Is `entry` this work, and does it describe it correctly?
pub fn judge(entry: &Entry, work: &Work) -> Verdict {
    let likeness = if entry.title.is_empty() {
        let title = tokens(&work.title);
        if title.len() >= 5 && contains_run(&tokens(&entry.raw), &title) { 1.0 } else { 0.0 }
    } else {
        title_likeness(&entry.title, &work.title)
    };
    if likeness < NEAR_TITLE {
        return Verdict::Other;
    }
    if likeness < SAME_TITLE {
        return Verdict::Near;
    }
    let mut wrong = Vec::new();
    if !entry.year.is_empty() && !work.years.is_empty() && !work.years.contains(&entry.year) {
        wrong.push(format!("tahun tertulis {}, sebenarnya {}", entry.year, work.years.join(" atau ")));
    }
    let people: HashSet<String> = work.authors.iter().flat_map(|a| tokens(a)).collect();
    if !people.is_empty() {
        let strangers: Vec<&str> = entry
            .authors
            .iter()
            .filter(|a| !name_parts(a).iter().any(|p| people.contains(p)))
            .map(String::as_str)
            .collect();
        if !strangers.is_empty() && strangers.len() == entry.authors.len() {
            // Nobody in common: a review, a homage or a namesake, not this work described wrongly.
            return Verdict::Near;
        }
        if !strangers.is_empty() {
            let real: Vec<&str> = work.authors.iter().take(6).map(String::as_str).collect();
            wrong.push(format!(
                "penulis {} tidak ada di karya ini; penulisnya {}",
                strangers.join(", "),
                real.join(", ")
            ));
        }
    }
    if wrong.is_empty() { Verdict::Same } else { Verdict::Wrong(wrong) }
}

/// Texts the turn really had in front of it (pages read, search results, the user's own words), ready to be
/// asked whether an entry or a citation comes from them.
pub struct Evidence {
    docs: Vec<(Vec<String>, HashSet<String>)>,
    raw: Vec<String>,
}

impl Evidence {
    pub fn new(docs: &[String]) -> Self {
        let read = docs
            .iter()
            .map(|d| {
                let words = tokens(d);
                let set = words.iter().cloned().collect();
                (words, set)
            })
            .collect();
        Evidence { docs: read, raw: docs.iter().map(|d| d.to_lowercase()).collect() }
    }

    pub fn is_empty(&self) -> bool {
        self.docs.is_empty()
    }

    /// A link or DOI that appears in one of the texts.
    pub fn has_link(&self, link: &str) -> bool {
        let wanted = link.to_lowercase();
        let wanted = wanted.split('#').next().unwrap_or("").trim_end_matches('/');
        let wanted = wanted.split_once("://").map_or(wanted, |(_, r)| r).trim_start_matches("www.");
        !wanted.is_empty()
            && self.raw.iter().any(|doc| {
                doc.match_indices(wanted).any(|(i, _)| {
                    // The whole address, not the start of a longer one.
                    let next = doc[i + wanted.len()..].trim_start_matches('/').chars().next();
                    let slash = doc[i + wanted.len()..].starts_with('/');
                    next.is_none_or(|c| !(c.is_alphanumeric() || matches!(c, '-' | '_' | '%') || (slash && c == '?')))
                        && !doc[i + wanted.len()..].starts_with('.')
                        || next == Some('.') && !doc[i + wanted.len() + 1..].starts_with(|c: char| c.is_alphanumeric())
                })
            })
    }

    /// The title, an author and the year of `entry` stand together in one text.
    pub fn has_entry(&self, entry: &Entry) -> bool {
        self.docs.iter().any(|(words, set)| {
            if let Some((number, year)) = &entry.law {
                return contains_run(words, &["nomor".into(), number.clone(), "tahun".into(), year.clone()])
                    || contains_run(words, &["no".into(), number.clone(), "tahun".into(), year.clone()]);
            }
            let title = tokens(&entry.title);
            let author = entry.authors.iter().any(|a| name_parts(a).iter().any(|p| set.contains(p)));
            let year = entry.year.is_empty() || set.contains(&entry.year);
            let enough = if title.len() >= 3 { entry.authors.is_empty() || author } else { author };
            contains_run(words, &title) && enough && year
        })
    }

    /// A text that names the author and has the year close by.
    pub fn has_cite(&self, cite: &Cite) -> bool {
        let names = name_parts(&cite.name);
        self.docs.iter().any(|(words, set)| {
            set.contains(&cite.year)
                && names.iter().any(|n| set.contains(n) && n != "dan" && n != "and")
                && words.iter().enumerate().any(|(i, w)| {
                    *w == cite.year
                        && words[i.saturating_sub(40)..(i + 40).min(words.len())].iter().any(|w| names.contains(w))
                })
        })
    }
}

/// The list has this citation: its year, and one of its names.
fn listed(cite: &Cite, entry: &Entry) -> bool {
    let people: HashSet<String> = if entry.authors.is_empty() {
        tokens(&entry.raw).into_iter().take(40).collect()
    } else {
        entry.authors.iter().flat_map(|a| tokens(a)).collect()
    };
    entry.year == cite.year && name_parts(&cite.name).iter().any(|p| p != "dan" && p != "and" && people.contains(p))
}

/// Citations that no entry of the list explains.
pub fn unlisted(refs: &Refs) -> Vec<&Cite> {
    refs.cites.iter().filter(|c| !refs.entries.iter().any(|e| listed(c, e))).collect()
}

// ─── the paper itself ─────────────────────────────────────────────────

re!(INTRO, r"\b(?:pendahuluan|latar belakang|introduction|background)\b");
re!(
    LATER,
    r"\b(?:metode|metodologi|method\w*|hasil|results?|pembahasan|diskusi|discussion|simpulan|kesimpulan|conclusions?|penutup)\b"
);
re!(DISCUSSION, r"\b(?:pembahasan|diskusi|discussion)\b");
re!(
    COMPARES,
    concat!(
        r"(?i)\b(?:sejalan|selaras|berbeda|bertentangan|sebaliknya|namun|tetapi|akan tetapi|meskipun|dibandingkan|mendukung|",
        r"memperkuat|menguatkan|konsisten|bertolak belakang|in line with|consistent with|contrary|contrast|however|unlike|",
        r"whereas|differs?|supports?|contradicts?)\b"
    )
);
re!(
    NOVELTY,
    concat!(
        r"(?i)\b(?:kebaruan|novelty|celah (?:penelitian|riset)|kesenjangan (?:penelitian|riset)|(?:research )?gap|",
        r"state of the art|belum (?:pernah |banyak |ada )*(?:penelitian|studi|diteliti|dikaji|dibahas|menguji|meneliti)|",
        r"has not been|have not|no (?:prior|previous) (?:study|work))\b"
    )
);
re!(
    CONTRIBUTION,
    r"(?i)\b(?:kontribusi|berkontribusi|sumbangan|contributions?|contributes?|manfaat (?:teoretis|teoritis|praktis))\b"
);

fn listing(items: &[String]) -> String {
    let more = if items.len() > 8 { format!(" dan {} lagi", items.len() - 8) } else { String::new() };
    format!("{}{more}", items.iter().take(8).cloned().collect::<Vec<_>>().join("; "))
}

/// Distinct sources cited in `text`, "[3]" included.
fn sources_in(text: &str) -> usize {
    let mut seen: BTreeSet<String> = cites_in(text).into_iter().map(|c| format!("{} {}", c.name, c.year)).collect();
    for c in NUMBERED_CITE.captures_iter(text) {
        seen.extend(c[1].split([',', '-', '–']).map(|n| format!("#{}", n.trim())));
    }
    seen.len()
}

/// What keeps a paper from arguing from its sources. Empty for a short answer.
pub fn paper_findings(text: &str, kind: &str) -> Vec<String> {
    let prose = prose(text);
    let refs = extract(text);
    let mut out = Vec::new();
    // What stands above the first heading is text too.
    let mut sections: Vec<(usize, String, String)> = vec![(0, String::new(), String::new())];
    for line in prose.lines() {
        match heading(line) {
            Some((level, title)) => sections.push((level, title, String::new())),
            None => {
                if let Some((_, _, body)) = sections.last_mut() {
                    body.push_str(line);
                    body.push('\n');
                }
            }
        }
    }
    let written: Vec<&(usize, String, String)> = sections.iter().filter(|s| !LIST_HEADING.is_match(&s.1)).collect();
    let body: String = written.iter().map(|s| s.2.as_str()).collect::<Vec<_>>().join("\n");
    let is_paper = !kind.is_empty() && written.len() > 2 && body.chars().count() >= PAPER_CHARS;
    let numbered: BTreeSet<usize> = NUMBERED_CITE
        .captures_iter(&body)
        .flat_map(|c| c[1].split([',', '-', '–']).filter_map(|n| n.trim().parse().ok()).collect::<Vec<usize>>())
        .collect();

    if !kind.is_empty() && (refs.has_list || is_paper) {
        let missing: Vec<String> = unlisted(&refs).iter().map(|c| format!("{} ({})", c.name, c.year)).collect();
        if !missing.is_empty() {
            out.push(format!("Disitasi di teks tetapi tidak ada di daftar pustaka: {}.", listing(&missing)));
        }
        let beyond: Vec<String> =
            numbered.iter().filter(|&&n| n == 0 || n > refs.entries.len()).map(|n| format!("[{n}]")).collect();
        if refs.has_list && !beyond.is_empty() {
            out.push(format!("Nomor sitasi tanpa entri di daftar pustaka: {}.", listing(&beyond)));
        }
    }
    if !is_paper {
        return out;
    }
    if refs.cites.is_empty() && numbered.is_empty() {
        out.push(
            "Naskah ini tidak menyitasi satu sumber pun. Cari sumbernya, lalu sitasi di kalimat yang memakainya."
                .into(),
        );
    } else if !refs.has_list {
        out.push("Naskah ini menyitasi sumber tetapi tidak punya daftar pustaka.".into());
    } else if numbered.is_empty() {
        let unused: Vec<String> = refs
            .entries
            .iter()
            .filter(|e| !refs.cites.iter().any(|c| listed(c, e)))
            .map(|e| if e.title.is_empty() { e.raw.chars().take(80).collect() } else { e.title.clone() })
            .collect();
        if !unused.is_empty() {
            out.push(format!("Ada di daftar pustaka tetapi tidak pernah disitasi di teks: {}.", listing(&unused)));
        }
    }

    if let Some(at) = sections.iter().position(|s| DISCUSSION.is_match(&s.1) && !LIST_HEADING.is_match(&s.1)) {
        let level = sections[at].0;
        let mut text = sections[at].2.clone();
        for s in sections[at + 1..].iter().take_while(|s| s.0 > level && !LIST_HEADING.is_match(&s.1)) {
            text.push_str(&s.2);
        }
        let mut lacks = Vec::new();
        if text.chars().count() < DISCUSSION_CHARS {
            lacks.push("terlalu pendek untuk menjelaskan mengapa hasilnya begitu");
        }
        if sources_in(&text) < 2 {
            lacks.push("belum memakai sedikitnya dua sumber");
        }
        if !COMPARES.is_match(&text) {
            lacks.push("belum membandingkan temuan dengan studi lain (sejalan, berbeda, dan sebabnya)");
        }
        if !lacks.is_empty() {
            out.push(format!("Pembahasan masih dangkal: {}.", lacks.join("; ")));
        }
    }

    let has = |pattern: &Regex| written.iter().any(|s| pattern.is_match(&s.1));
    if kind == "research" && has(&INTRO) && has(&LATER) {
        let paragraphs: Vec<&str> = body.split("\n\n").filter(|p| !p.trim().is_empty()).collect();
        let titled = written.iter().any(|s| NOVELTY.is_match(&s.1) && sources_in(&s.2) >= 2);
        let spots: Vec<usize> = (0..paragraphs.len()).filter(|&i| NOVELTY.is_match(paragraphs[i])).collect();
        if spots.is_empty() && !has(&NOVELTY) {
            out.push(
                "Kebaruan belum tertulis: sebut studi terdahulu yang paling dekat, apa yang belum mereka jawab, dan apa \
                 yang baru di sini."
                    .into(),
            );
        } else if !titled
            && !spots.iter().any(|&i| {
                let near = paragraphs[i.saturating_sub(1)..(i + 2).min(paragraphs.len())].join("\n");
                sources_in(&near) >= 2
            })
        {
            out.push(
                "Kebaruan diklaim tanpa pembanding: sebut sedikitnya dua studi terdahulu di paragraf itu dan bedanya \
                 dengan tulisan ini."
                    .into(),
            );
        }
        if !CONTRIBUTION.is_match(&body) && !has(&CONTRIBUTION) {
            out.push("Kontribusi belum tertulis: untuk siapa hasilnya berguna, dan apa yang bertambah bagi teori atau praktik.".into());
        }
    }
    out
}

// ─── writing a reference ──────────────────────────────────────────────

/// "Budi Santoso" -> "Santoso, B."; "Santoso, Budi" the same; a single name or an institution stays.
fn apa_name(name: &str) -> String {
    let (family, given) = match name.split_once(',') {
        Some((family, given)) => (family.trim().to_string(), given.trim().to_string()),
        None => match name.trim().rsplit_once(' ') {
            Some((given, family)) if name.split(' ').count() <= 4 => (family.to_string(), given.to_string()),
            _ => return name.trim().to_string(),
        },
    };
    let initials: Vec<String> =
        given.split([' ', '.']).filter_map(|w| w.chars().next()).map(|c| format!("{}.", c.to_uppercase())).collect();
    if initials.is_empty() { family } else { format!("{family}, {}", initials.join(" ")) }
}

/// The fields of a reference as APA 7 writes them.
pub struct Citation<'a> {
    pub title: &'a str,
    pub authors: &'a [String],
    pub year: &'a str,
    pub container: &'a str,
    pub volume: &'a str,
    pub issue: &'a str,
    pub pages: &'a str,
    pub publisher: &'a str,
    pub doi: &'a str,
    pub url: &'a str,
}

pub fn apa(work: &Citation<'_>) -> String {
    let names: Vec<String> = work.authors.iter().map(|a| apa_name(a)).collect();
    let people = match names.len() {
        0 => String::new(),
        1 => names[0].clone(),
        n if n <= 20 => format!("{}, & {}", names[..n - 1].join(", "), names[n - 1]),
        n => format!("{}, ... {}", names[..19].join(", "), names[n - 1]),
    };
    let year = if work.year.is_empty() { "n.d." } else { work.year };
    let dot = |s: &str| if s.ends_with(['.', '?', '!']) { s.to_string() } else { format!("{s}.") };
    let mut out = if people.is_empty() { String::new() } else { format!("{} ({year}). ", dot(&people)) };
    if work.container.is_empty() {
        out.push_str(&dot(&format!("*{}*", work.title.trim_end_matches('.'))));
        if people.is_empty() {
            out.push_str(&format!(" ({year})."));
        }
        if !work.publisher.is_empty() {
            out.push_str(&format!(" {}", dot(work.publisher)));
        }
    } else {
        out.push_str(&dot(work.title));
        if people.is_empty() {
            out.push_str(&format!(" ({year})."));
        }
        out.push_str(&format!(" *{}*", work.container));
        if !work.volume.is_empty() {
            out.push_str(&format!(", *{}*", work.volume));
        }
        if !work.issue.is_empty() {
            out.push_str(&format!("({})", work.issue));
        }
        if !work.pages.is_empty() {
            out.push_str(&format!(", {}", work.pages.replace('-', "–")));
        }
        out.push('.');
    }
    if !work.doi.is_empty() {
        out.push_str(&format!(" https://doi.org/{}", work.doi));
    } else if !work.url.is_empty() {
        out.push_str(&format!(" {}", work.url));
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn work(title: &str, authors: &[&str], years: &[&str]) -> Work {
        Work {
            title: title.into(),
            authors: authors.iter().map(|a| a.to_string()).collect(),
            years: years.iter().map(|y| y.to_string()).collect(),
        }
    }

    #[test]
    fn knows_which_requests_need_sources() {
        for text in [
            "buatkan skripsi tentang media sosial",
            "bikinin bab 2 skripsi",
            "tulis artikel ilmiah tentang stunting",
            "buat paper tentang machine learning",
            "susun proposal penelitian pertanian",
            "tolong tulis latar belakang tugas akhir aplikasi kasir",
        ] {
            assert_eq!(request_kind(text), "research", "{text}");
        }
        for text in [
            "buatkan makalah tentang pancasila",
            "carikan 5 jurnal tentang stunting",
            "cari jurnal sinta 2 tentang UMKM",
            "jelaskan inflasi dengan referensi",
            "buat esai lingkungan beserta daftar pustaka",
        ] {
            assert_eq!(request_kind(text), "academic", "{text}");
        }
        for text in [
            "buatkan jurnal umum dari transaksi ini",
            "buat jurnal penyesuaian perusahaan dagang",
            "mulai paper trading xauusd",
            "apa itu skripsi",
            "buatkan aplikasi laravel untuk skripsi saya",
            "buat wallpaper gunung",
            "perbaiki bug di website saya",
            "halo apa kabar",
            "bikin animasi paper.js",
        ] {
            assert_eq!(request_kind(text), "", "{text}");
        }
    }

    #[test]
    fn reads_the_usual_formats() {
        let text = "Isi.\n\n## Daftar Pustaka\n\n\
            Santoso, B., & Wijaya, C. D. (2020). Pengaruh media sosial terhadap prestasi belajar. *Jurnal Pendidikan*, 5(2), 10-20. https://doi.org/10.1234/jp.v5i2.99\n\
            Sugiyono. (2019). *Metode penelitian kuantitatif, kualitatif, dan R&D*. Alfabeta.\n\
            [3] A. Vaswani and N. Shazeer, \"Attention is all you need,\" in Proc. NeurIPS, 2017, pp. 5998-6008.\n\
            Republik Indonesia. (2003). Undang-Undang Nomor 20 Tahun 2003 tentang Sistem Pendidikan Nasional.\n";
        let refs = extract(text);
        assert!(refs.has_list);
        assert_eq!(refs.entries.len(), 4, "{:#?}", refs.entries);
        let [a, b, c, d] = &refs.entries[..] else { panic!() };
        assert_eq!((a.title.as_str(), a.year.as_str()), ("Pengaruh media sosial terhadap prestasi belajar", "2020"));
        assert_eq!(a.authors, ["Santoso", "Wijaya"]);
        assert_eq!(a.doi, "10.1234/jp.v5i2.99");
        assert_eq!(
            (b.title.as_str(), b.authors.join("")),
            ("Metode penelitian kuantitatif, kualitatif, dan R&D", "Sugiyono".into())
        );
        assert_eq!((c.title.as_str(), c.year.as_str()), ("Attention is all you need", "2017"));
        assert_eq!(c.authors, ["A. Vaswani", "N. Shazeer"]);
        assert_eq!(d.law, Some(("20".into(), "2003".into())));
    }

    #[test]
    fn finds_publications_listed_in_an_answer() {
        let text = "Berikut jurnalnya:\n\n1. **Pengaruh Media Sosial terhadap Remaja Kota**\n   - Penulis: Budi Santoso, Citra Dewi\n   \
            - Tahun: 2021\n   - Jurnal: Jurnal Psikologi Indonesia\n\n2. **Dampak Gawai pada Anak Usia Dini** - Rina (2020), Jurnal Anak, Vol. 3\n";
        let refs = extract(text);
        assert_eq!(refs.entries.len(), 2, "{:#?}", refs.entries);
        assert_eq!(refs.entries[0].title, "Pengaruh Media Sosial terhadap Remaja Kota");
        assert_eq!(refs.entries[0].authors, ["Budi Santoso", "Citra Dewi"]);
        assert_eq!(refs.entries[0].year, "2021");
        assert_eq!(refs.entries[1].title, "Dampak Gawai pada Anak Usia Dini");
    }

    #[test]
    fn links_are_read_whole_and_code_is_not_a_source() {
        let text = "Lihat [Bali](https://id.wikipedia.org/wiki/Bali_(pulau)), https://bps.go.id/data. Buka http://localhost:8000 \
            dan https://example.com/x, `https://kode.id/a`.\n```py\nrequests.get('https://api.kode.id')\n```\nDOI 10.1038/nature14539.";
        let refs = extract(text);
        assert_eq!(refs.urls, ["https://id.wikipedia.org/wiki/Bali_(pulau)", "https://bps.go.id/data"]);
        assert_eq!(refs.dois, ["10.1038/nature14539"]);
    }

    #[test]
    fn citations_are_told_from_films_dates_and_places() {
        let refs = extract(
            "Menurut Santoso (2020) dan studi lain (Wijaya et al., 2019; Kim & Lee, 2021), film itu (Januari 2020) ramai. \
             Avatar (2009) laris. Pada (tahun 2018) turun.",
        );
        let got: Vec<(String, bool)> =
            refs.cites.iter().map(|c| (format!("{} {}", c.name, c.year), c.strong)).collect();
        assert_eq!(
            got,
            [
                ("Wijaya 2019".to_string(), true),
                ("Kim & Lee 2021".to_string(), true),
                ("Santoso 2020".to_string(), false),
                ("Avatar 2009".to_string(), false),
            ]
        );
    }

    #[test]
    fn an_entry_is_compared_with_the_real_work() {
        let real = work("Deep learning", &["Yann LeCun", "Yoshua Bengio", "Geoffrey Hinton"], &["2015"]);
        let entry = |raw: &str| parse_entry(raw);
        assert_eq!(
            judge(&entry("LeCun, Y., Bengio, Y., & Hinton, G. (2015). Deep learning. *Nature*, 521, 436."), &real),
            Verdict::Same
        );
        let Verdict::Wrong(why) = judge(&entry("LeCun, Y., & Santoso, B. (2017). Deep learning. *Nature*."), &real)
        else {
            panic!()
        };
        assert!(why[0].contains("2017") && why[0].contains("2015") && why[1].contains("Santoso"), "{why:?}");
        assert_eq!(
            judge(&entry("LeCun, Y. (2015). Deep learning for rice fields in Bali. *Nature*."), &real),
            Verdict::Other
        );
        let long = work("Media sosial dan prestasi belajar siswa: studi di Bali", &["I Made Budi"], &["2020"]);
        assert_eq!(
            judge(&entry("Budi, I. M. (2020). Media sosial dan prestasi belajar siswa. *Jurnal X*."), &long),
            Verdict::Same
        );
        assert_eq!(
            judge(&entry("Budi, I. M. (2020). Media sosial dan prestasi kerja karyawan. *Jurnal X*."), &long),
            Verdict::Other
        );
    }

    #[test]
    fn a_namesake_is_another_work() {
        let entry = parse_entry("Vaswani, A., & Shazeer, N. (2017). Attention is all you need. *NeurIPS*.");
        assert_eq!(
            judge(&entry, &work("Attention Is All You Need 2.0: Cognitive Gacha", &["I. Other"], &["2026"])),
            Verdict::Near
        );
        assert_eq!(judge(&entry, &work("Attention Is All You Need", &["Some Reviewer"], &["2022"])), Verdict::Near);
        assert_eq!(
            judge(&entry, &work("Attention is all you need", &["Ashish Vaswani", "Noam Shazeer"], &["2017"])),
            Verdict::Same
        );
    }

    #[test]
    fn evidence_needs_title_author_and_year_in_one_text() {
        let seen = Evidence::new(&[
            "Pengaruh Media Sosial terhadap Belajar oleh Budi Santoso, 2020 https://jurnal.id/a/12".into(),
            "UU Nomor 20 Tahun 2003 tentang Sisdiknas".into(),
        ]);
        let entry = |raw: &str| parse_entry(raw);
        assert!(seen.has_entry(&entry("Santoso, B. (2020). Pengaruh media sosial terhadap belajar. *J*.")));
        assert!(!seen.has_entry(&entry("Santoso, B. (2022). Pengaruh media sosial terhadap belajar. *J*.")));
        assert!(!seen.has_entry(&entry("Dewi, C. (2020). Pengaruh media sosial terhadap belajar. *J*.")));
        assert!(
            seen.has_entry(&entry("Republik Indonesia. (2003). Undang-Undang Nomor 20 Tahun 2003 tentang Sisdiknas."))
        );
        assert!(!seen.has_entry(&entry("Republik Indonesia. (2005). Undang-Undang Nomor 14 Tahun 2005 tentang Guru.")));
        assert!(seen.has_link("https://www.jurnal.id/a/12/") && !seen.has_link("https://jurnal.id/a/1"));
        let cite = |name: &str, year: &str| Cite { name: name.into(), year: year.into(), strong: true };
        assert!(seen.has_cite(&cite("Santoso", "2020")) && !seen.has_cite(&cite("Santoso", "2019")));
    }

    fn paper(novelty: &str, discussion: &str) -> String {
        let filler = "Kalimat isi yang menjelaskan keadaan di lapangan dengan rinci dan runtut. ".repeat(30);
        format!(
            "# Pendahuluan\n\n{filler}(Santoso, 2020).\n\n{novelty}\n\n# Metode\n\n{filler}\n\n# Pembahasan\n\n{discussion}\n\n\
             # Daftar Pustaka\n\nSantoso, B. (2020). Media sosial dan belajar siswa. *Jurnal A*, 1(1), 1-9.\n\
             Wijaya, C. (2019). Gawai dan prestasi siswa SMA. *Jurnal B*, 2(1), 1-9.\n"
        )
    }

    #[test]
    fn a_shallow_paper_is_told_what_is_missing() {
        let shallow = paper("Topik ini penting.", "Hasilnya baik.");
        let found = paper_findings(&shallow, "research").join("\n");
        for part in [
            "Pembahasan masih dangkal",
            "Kebaruan belum tertulis",
            "Kontribusi belum tertulis",
            "tidak pernah disitasi",
        ] {
            assert!(found.contains(part), "{part}: {found}");
        }
        let deep =
            "Temuan ini sejalan dengan Santoso (2020), tetapi berbeda dari Wijaya (2019) karena sampelnya lain. "
                .repeat(12);
        let novelty = "Santoso (2020) meneliti SMP dan Wijaya (2019) meneliti gawai; belum ada penelitian di desa. Kebaruan tulisan \
            ini ada di lokasinya. Kontribusi praktisnya untuk guru desa.";
        assert_eq!(paper_findings(&paper(novelty, &deep), "research"), Vec::<String>::new());
        let claimed = paper("Kebaruan penelitian ini tinggi. Kontribusi besar.", &deep);
        assert!(paper_findings(&claimed, "research").join("").contains("tanpa pembanding"));
        // An essay needs sources and depth, not a novelty claim; a chat answer needs neither.
        assert!(!paper_findings(&shallow, "academic").join("").contains("Kebaruan"));
        assert!(paper_findings(&shallow, "").is_empty() && paper_findings("Jawaban singkat.", "research").is_empty());
    }

    #[test]
    fn citations_must_be_in_the_list() {
        let text = "Menurut Dewi (2021) benar.\n\n## Referensi\n\nSantoso, B. (2020). Media sosial dan belajar. *Jurnal A*, 1(1).\n";
        assert!(paper_findings(text, "academic")[0].contains("Dewi (2021)"));
        let numbered =
            "Benar [1], juga [4].\n\n## Referensi\n\n[1] B. Santoso, \"Media sosial dan belajar,\" Jurnal A, 2020.\n";
        assert!(paper_findings(numbered, "academic")[0].contains("[4]"));
    }

    #[test]
    fn writes_apa() {
        let authors = ["Budi Santoso".to_string(), "Dewi, Citra Ayu".into()];
        let base = Citation {
            title: "Media sosial",
            authors: &authors,
            year: "2020",
            container: "Jurnal A",
            volume: "5",
            issue: "2",
            pages: "10-20",
            publisher: "",
            doi: "10.1/x",
            url: "",
        };
        assert_eq!(
            apa(&base),
            "Santoso, B., & Dewi, C. A. (2020). Media sosial. *Jurnal A*, *5*(2), 10–20. https://doi.org/10.1/x"
        );
        let one = ["Sugiyono".to_string()];
        let book = Citation {
            title: "Metode penelitian",
            authors: &one,
            container: "",
            publisher: "Alfabeta",
            doi: "",
            ..base
        };
        assert_eq!(apa(&book), "Sugiyono. (2020). *Metode penelitian*. Alfabeta.");
    }
}
