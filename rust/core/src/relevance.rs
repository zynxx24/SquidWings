//! Port of brain/harness/relevance.py: BM25 over weighted fields, and inverse document frequency for
//! exact trigger phrases. Every score is the float Python computes: sums run in the same order, and
//! `sum()` is Python's compensated one (crate::pytext::fsum_like_python).

use crate::pytext;
use std::collections::{HashMap, HashSet};

const K1: f64 = 1.2;
const B: f64 = 0.75;
const PREFIX_MIN: usize = 5;

/// `[a-z0-9]+` runs of the lowercased text, longer than one letter.
pub fn words(text: &str) -> Vec<String> {
    word_slices(&text.to_lowercase()).map(String::from).collect()
}

/// The words of an already lowercased text, borrowed.
fn word_slices(lowered: &str) -> impl Iterator<Item = &str> {
    lowered.split(|c: char| !(c.is_ascii_lowercase() || c.is_ascii_digit())).filter(|w| w.len() > 1)
}

fn is_word_byte(b: u8) -> bool {
    b.is_ascii_lowercase() || b.is_ascii_digit()
}

/// Where `phrase` (already lowercased) stands as a whole word in `text`, as character offsets: the
/// matches of `(?<![a-z0-9])<phrase>(?![a-z0-9])`, left to right, without overlap.
fn phrase_spans(phrase: &str, text: &str) -> Vec<(usize, usize)> {
    let (hay, needle) = (text.as_bytes(), phrase.as_bytes());
    let width = phrase.chars().count();
    let finder = memchr::memmem::Finder::new(needle);
    let mut spans = Vec::new();
    let (mut from, mut seen_bytes, mut seen_chars) = (0usize, 0usize, 0usize);
    while from <= hay.len() {
        let Some(found) = finder.find(&hay[from..]) else { break };
        let start = from + found;
        let end = start + needle.len();
        // A byte of 0x80 or more belongs to a non-ASCII character, which is never [a-z0-9].
        let clear_before = start == 0 || !is_word_byte(hay[start - 1]);
        let clear_after = end == hay.len() || !is_word_byte(hay[end]);
        if clear_before && clear_after && !needle.is_empty() {
            seen_chars += text[seen_bytes..start].chars().count();
            seen_bytes = start;
            spans.push((seen_chars, seen_chars + width));
            from = end;
        } else {
            // The regex tries the next character; a phrase always starts on a character boundary.
            let step = text[start..].chars().next().map_or(1, char::len_utf8);
            from = start + step;
        }
    }
    spans
}

/// `has_phrase(phrase, text)`: the phrase, lowercased, stands as a whole word in `text` (taken as is).
pub fn has_phrase(phrase: &str, text: &str) -> bool {
    !phrase_spans(&phrase.to_lowercase(), text).is_empty()
}

/// Terms of one document in first-seen order, as the Python dict keeps them.
#[derive(Default)]
struct Terms {
    slot: HashMap<String, usize>,
    freq: Vec<f64>,
}

impl Terms {
    fn add(&mut self, word: &str, weight: f64) {
        match self.slot.get(word) {
            Some(&i) => self.freq[i] += weight,
            None => {
                self.slot.insert(word.to_string(), self.freq.len());
                // Python: tf.get(w, 0.0) + weight
                self.freq.push(0.0 + weight);
            }
        }
    }

    fn get(&self, word: &str) -> f64 {
        self.slot.get(word).map_or(0.0, |&i| self.freq[i])
    }
}

pub struct Index {
    ids: Vec<String>,
    at: HashMap<String, usize>,
    terms: Vec<Terms>,
    length: Vec<f64>,
    df: HashMap<String, usize>,
    avg: f64,
    by_prefix: HashMap<String, Vec<String>>,
}

impl Index {
    /// `docs`: (id, [(text, weight), ...]) in the mapping's order. A word in a field of weight 3 counts
    /// as three.
    pub fn new(docs: Vec<(String, Vec<(String, f64)>)>) -> Self {
        let mut index = Index {
            ids: Vec::new(),
            at: HashMap::new(),
            terms: Vec::new(),
            length: Vec::new(),
            df: HashMap::new(),
            avg: 1.0,
            by_prefix: HashMap::new(),
        };
        for (id, fields) in docs {
            let mut tf = Terms::default();
            for (text, weight) in fields {
                for w in word_slices(&text.to_lowercase()) {
                    tf.add(w, weight);
                }
            }
            let total = pytext::fsum_like_python(tf.freq.iter().copied());
            let length = if total == 0.0 { 1.0 } else { total };
            // A repeated id replaces the earlier document in its place, as assigning to a dict does.
            match index.at.get(&id) {
                Some(&i) => {
                    index.terms[i] = tf;
                    index.length[i] = length;
                }
                None => {
                    index.at.insert(id.clone(), index.ids.len());
                    index.ids.push(id);
                    index.terms.push(tf);
                    index.length.push(length);
                }
            }
        }
        let mut first_seen: Vec<String> = Vec::new();
        for tf in &index.terms {
            for word in tf.slot.keys() {
                match index.df.get_mut(word) {
                    Some(count) => *count += 1,
                    None => {
                        index.df.insert(word.clone(), 1);
                        first_seen.push(word.clone());
                    }
                }
            }
        }
        if !index.length.is_empty() {
            index.avg = pytext::fsum_like_python(index.length.iter().copied()) / index.length.len() as f64;
        }
        for term in first_seen {
            if term.len() >= PREFIX_MIN {
                index.by_prefix.entry(term[..PREFIX_MIN].to_string()).or_default().push(term);
            }
        }
        index
    }

    pub fn len(&self) -> usize {
        self.ids.len()
    }

    pub fn is_empty(&self) -> bool {
        self.ids.is_empty()
    }

    pub fn idf(&self, term: &str) -> f64 {
        let n = self.ids.len() as i64;
        let df = self.df.get(term).copied().unwrap_or(0) as i64;
        (1.0 + ((n - df) as f64 + 0.5) / (df as f64 + 0.5)).ln()
    }

    /// BM25 of one document for the query terms, each term taking its best match among itself and
    /// longer vocabulary words that start with it (those count 0.7).
    pub fn score(&self, doc_id: &str, query_terms: &[String]) -> f64 {
        let Some(&i) = self.at.get(doc_id) else {
            return 0.0;
        };
        let (tf, length) = (&self.terms[i], self.length[i]);
        if tf.freq.is_empty() {
            return 0.0;
        }
        let mut total = 0.0;
        for term in query_terms {
            let mut best = 0.0f64;
            let family = if term.len() >= PREFIX_MIN && term.is_char_boundary(PREFIX_MIN) {
                self.by_prefix.get(&term[..PREFIX_MIN])
            } else {
                None
            };
            let longer = family.into_iter().flatten().filter(|w| *w != term && w.starts_with(term.as_str()));
            for candidate in std::iter::once(term).chain(longer) {
                let freq = tf.get(candidate);
                if freq == 0.0 {
                    continue;
                }
                let part = self.idf(candidate) * freq * (K1 + 1.0) / (freq + K1 * (1.0 - B + B * length / self.avg));
                let part = part * if candidate == term { 1.0 } else { 0.7 };
                if part > best {
                    best = part;
                }
            }
            total += best;
        }
        total
    }

    /// The best documents for a free-text query, highest score first, ties by id. `limit` slices like
    /// Python's `[:limit]` (a negative one drops from the end).
    pub fn rank(&self, query: &str, limit: i64, min_score: f64, only: Option<Vec<String>>) -> Vec<(String, f64)> {
        let mut seen = HashSet::new();
        let terms: Vec<String> = words(query).into_iter().filter(|w| seen.insert(w.clone())).collect();
        if terms.is_empty() {
            return Vec::new();
        }
        let pool = only.unwrap_or_else(|| self.ids.clone());
        let mut scored: Vec<(String, f64)> = pool
            .into_iter()
            .map(|id| {
                let s = self.score(&id, &terms);
                (id, s)
            })
            .filter(|(_, s)| *s > min_score)
            .collect();
        scored.sort_by(|a, b| b.1.partial_cmp(&a.1).unwrap_or(std::cmp::Ordering::Equal).then_with(|| a.0.cmp(&b.0)));
        let keep = if limit >= 0 {
            (limit as usize).min(scored.len())
        } else {
            scored.len().saturating_sub(limit.unsigned_abs() as usize)
        };
        scored.truncate(keep);
        scored
    }
}

pub struct TriggerWeights {
    triggers: HashMap<String, Vec<String>>,
    count: usize,
    df: HashMap<String, usize>,
}

impl TriggerWeights {
    pub fn new(triggers: Vec<(String, Vec<String>)>) -> Self {
        let mut by_id: HashMap<String, Vec<String>> = HashMap::new();
        for (id, phrases) in triggers {
            by_id.insert(id, phrases);
        }
        let mut df = HashMap::new();
        for phrases in by_id.values() {
            let distinct: HashSet<String> =
                phrases.iter().filter(|p| !p.is_empty()).map(|p| p.to_lowercase()).collect();
            for p in distinct {
                *df.entry(p).or_insert(0) += 1;
            }
        }
        TriggerWeights { count: by_id.len(), triggers: by_id, df }
    }

    /// Whether `doc_id` was given (with or without phrases).
    pub fn contains(&self, doc_id: &str) -> bool {
        self.triggers.contains_key(doc_id)
    }

    pub fn weight(&self, phrase: &str) -> f64 {
        let n = self.count.max(1);
        let df = self.df.get(&phrase.to_lowercase()).copied().unwrap_or(1).max(1);
        let multiword = if words(phrase).len() > 1 { 1.5 } else { 1.0 };
        (1.0 + (1.0 + n as f64 / df as f64).ln()) * multiword
    }

    /// Sum of matched trigger weights. Overlapping matches count once, the longest phrase winning.
    pub fn score(&self, doc_id: &str, text: &str) -> f64 {
        let Some(phrases) = self.triggers.get(doc_id) else {
            return 0.0;
        };
        let lowered = text.to_lowercase();
        let mut spans: Vec<(usize, usize, &str)> = Vec::new();
        for phrase in phrases.iter().filter(|p| !p.is_empty()) {
            for (start, end) in phrase_spans(&phrase.to_lowercase(), &lowered) {
                spans.push((start, end, phrase));
            }
        }
        spans.sort_by_key(|&(start, end, _)| (std::cmp::Reverse(end - start), start));
        let mut taken: Vec<(usize, usize)> = Vec::new();
        let mut counted: HashSet<&str> = HashSet::new();
        let mut total = 0.0;
        for (start, end, phrase) in spans {
            if counted.contains(phrase) || taken.iter().any(|&(s, e)| start < e && s < end) {
                continue;
            }
            taken.push((start, end));
            counted.insert(phrase);
            total += self.weight(phrase);
        }
        total
    }

    pub fn matched(&self, doc_id: &str, text: &str) -> Vec<String> {
        let lowered = text.to_lowercase();
        self.triggers
            .get(doc_id)
            .into_iter()
            .flatten()
            .filter(|p| !p.is_empty() && has_phrase(p, &lowered))
            .cloned()
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn docs() -> Vec<(String, Vec<(String, f64)>)> {
        vec![
            ("gsap".into(), vec![("gsap".into(), 3.0), ("animasi timeline".into(), 2.0)]),
            ("desain".into(), vec![("desain".into(), 3.0), ("desain web animasikan".into(), 1.0)]),
            ("kosong".into(), vec![("!".into(), 1.0)]),
        ]
    }

    #[test]
    fn words_are_lowercase_runs() {
        assert_eq!(words("Buat GSAP-3 a b9"), ["buat", "gsap", "b9"]);
    }

    #[test]
    fn prefix_and_ties() {
        let index = Index::new(docs());
        assert_eq!(index.len(), 3);
        let ranked = index.rank("animasi", 10, 0.0, None);
        assert_eq!(ranked[0].0, "gsap");
        assert_eq!(ranked.len(), 2); // "animasikan" counts for desain
        assert!(index.rank("zzz", 10, 0.0, None).is_empty());
        assert_eq!(index.rank("animasi", -1, 0.0, None).len(), 1);
    }

    #[test]
    fn phrases_are_whole_words() {
        assert!(has_phrase("Landing Page", "a landing page."));
        assert!(!has_phrase("page", "pages"));
        assert_eq!(phrase_spans("aa", "aaa aa"), [(4, 6)]);
        assert_eq!(phrase_spans("é", "é xé é"), [(0, 1), (5, 6)]);
    }

    #[test]
    fn longest_trigger_wins() {
        let tw = TriggerWeights::new(vec![
            ("a".into(), vec!["landing page".into(), "page".into()]),
            ("b".into(), vec!["page".into()]),
        ]);
        let long = tw.weight("landing page");
        assert_eq!(tw.score("a", "Landing Page now"), long);
        // The first "page" lies inside "landing page"; the second one counts.
        assert_eq!(tw.score("a", "landing page and page"), long + tw.weight("page"));
        assert_eq!(tw.matched("a", "one page"), ["page"]);
    }
}
