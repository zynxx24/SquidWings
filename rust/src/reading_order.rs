//! Reading order for a page of positioned text, ported from brain/utils/reading_order.py (shared by OCR
//! and PDF text). A page set in columns is read a column at a time; a heading or footnote that runs
//! across the page stays where it is. A column split needs proof (a gutter almost no row reaches into,
//! and running text on both sides), so a table or a form is never read cell column by cell column.
//! Drop caps (`H ujan`) and letter-spaced headings (`P R O L O G`) are joined back into words.

use crate::pytext;

const GUTTER_LINES: f64 = 0.6;
const EDGE_SHARE: f64 = 0.15;
const MIN_COLUMN_LINES: usize = 3;
const MIN_WORDS_PER_LINE: f64 = 2.5;
const MAX_DEPTH: usize = 3;
const SIDE_BY_SIDE: f64 = 0.5;
const CROSSING_SHARE: f64 = 0.25;
const BINS: usize = 400;
pub const DROP_CAP_LINES: f64 = 1.8;
pub const STANDALONE_LETTERS: [char; 3] = ['A', 'I', 'O'];

/// One piece of a line, with its box in page units (y grows downwards).
#[derive(Clone, Debug, PartialEq)]
pub struct Span {
    pub x0: f64,
    pub top: f64,
    pub x1: f64,
    pub bottom: f64,
    pub text: String,
}

impl Span {
    pub fn height(&self) -> f64 {
        self.bottom - self.top
    }
}

fn median(values: impl Iterator<Item = f64>) -> f64 {
    let mut ordered: Vec<f64> = values.collect();
    ordered.sort_by(f64::total_cmp);
    ordered.get(ordered.len() / 2).copied().unwrap_or(0.0)
}

fn by_rows(spans: &[Span]) -> Vec<Span> {
    let mut out = spans.to_vec();
    out.sort_by(|a, b| a.top.total_cmp(&b.top).then(a.x0.total_cmp(&b.x0)));
    out
}

fn rows(spans: &[Span], line: f64) -> Vec<Vec<Span>> {
    let mut out: Vec<Vec<Span>> = Vec::new();
    for span in by_rows(spans) {
        match out.last_mut() {
            Some(row) if (span.top - row[0].top).abs() <= 0.5 * line => row.push(span),
            _ => out.push(vec![span]),
        }
    }
    out
}

fn merged(row: &[Span]) -> Span {
    let mut row = row.to_vec();
    row.sort_by(|a, b| a.x0.total_cmp(&b.x0));
    Span {
        x0: row.iter().map(|s| s.x0).fold(f64::MAX, f64::min),
        top: row.iter().map(|s| s.top).fold(f64::MAX, f64::min),
        x1: row.iter().map(|s| s.x1).fold(f64::MIN, f64::max),
        bottom: row.iter().map(|s| s.bottom).fold(f64::MIN, f64::max),
        text: row.iter().map(|s| s.text.as_str()).collect::<Vec<_>>().join(" "),
    }
}

/// The widest vertical band that almost no row reaches into, inside the middle of the text.
fn gutter(spans: &[Span], line: f64, row_count: usize) -> Option<(f64, f64)> {
    let left = spans.iter().map(|s| s.x0).fold(f64::MAX, f64::min);
    let right = spans.iter().map(|s| s.x1).fold(f64::MIN, f64::max);
    let width = right - left;
    if width <= 0.0 {
        return None;
    }
    let step = (width / BINS as f64).max(1e-6);
    let mut cover = vec![0usize; BINS + 1];
    for span in spans {
        let from = ((span.x0 - left) / step) as i64;
        let to = (BINS as i64).min(((span.x1 - left) / step) as i64);
        for b in from.max(0)..=to {
            cover[b as usize] += 1;
        }
    }
    let low = 1usize.max((CROSSING_SHARE * row_count as f64) as usize);
    let mut best: Option<(f64, f64)> = None;
    let mut run: i64 = -1;
    for b in 0..BINS + 2 {
        let empty = cover.get(b).is_some_and(|&count| count <= low);
        if empty && run < 0 {
            run = b as i64;
        } else if !empty && run >= 0 {
            let (x0, x1) = (left + run as f64 * step, left + b as f64 * step);
            let middle = (x0 + x1) / 2.0;
            if x1 - x0 >= GUTTER_LINES * line
                && left + EDGE_SHARE * width <= middle
                && middle <= right - EDGE_SHARE * width
                && best.is_none_or(|(bx0, bx1)| x1 - x0 > bx1 - bx0)
            {
                best = Some((x0, x1));
            }
            run = -1;
        }
    }
    best
}

fn side_by_side(left: &[Span], right: &[Span]) -> bool {
    let top_of = |side: &[Span]| side.iter().map(|s| s.top).fold(f64::MAX, f64::min);
    let bottom_of = |side: &[Span]| side.iter().map(|s| s.bottom).fold(f64::MIN, f64::max);
    let top = top_of(left).max(top_of(right));
    let bottom = bottom_of(left).min(bottom_of(right));
    let shorter = (bottom_of(left) - top_of(left)).min(bottom_of(right) - top_of(right));
    bottom - top >= SIDE_BY_SIDE * shorter
}

fn running_text(spans: &[Span]) -> bool {
    if spans.len() < MIN_COLUMN_LINES {
        return false;
    }
    spans.iter().map(|s| pytext::split(&s.text).count()).sum::<usize>() as f64 / spans.len() as f64
        >= MIN_WORDS_PER_LINE
}

fn split(spans: &[Span], depth: usize) -> (Vec<Vec<Span>>, bool) {
    let line = Some(median(spans.iter().map(Span::height))).filter(|v| *v != 0.0).unwrap_or(1.0);
    let all_rows = rows(spans, line);
    let found = if depth < MAX_DEPTH && all_rows.len() >= 2 * MIN_COLUMN_LINES {
        gutter(spans, line, all_rows.len())
    } else {
        None
    };
    let Some((g0, g1)) = found else { return (vec![by_rows(spans)], false) };
    let middle = (g0 + g1) / 2.0;
    let reach = 0.5 * line;
    let crosses = |s: &Span| {
        let centre = (s.x0 + s.x1) / 2.0;
        (g0 <= centre && centre <= g1) || (s.x0 <= g0 - reach && s.x1 >= g1 + reach)
    };

    struct State {
        blocks: Vec<Vec<Span>>,
        flowing: bool,
        split: bool,
    }
    let flow = |state: &mut State, spans: Vec<Span>| {
        if state.flowing {
            if let Some(last) = state.blocks.last_mut() {
                last.extend(spans);
            }
        } else {
            state.blocks.push(spans);
        }
        state.flowing = true;
    };
    let close = |state: &mut State, left: &[Span], right: &[Span], raw: &[Span]| {
        if raw.is_empty() {
            return;
        }
        if running_text(left) && running_text(right) && side_by_side(left, right) {
            for side in [left, right] {
                let (inner, _) = split(side, depth + 1);
                state.blocks.extend(inner);
            }
            state.split = true;
            state.flowing = false;
        } else {
            flow(state, by_rows(raw));
        }
    };

    let mut state = State { blocks: Vec::new(), flowing: false, split: false };
    let (mut left, mut right, mut raw): (Vec<Span>, Vec<Span>, Vec<Span>) = (Vec::new(), Vec::new(), Vec::new());
    for row in &all_rows {
        let west: Vec<Span> = row.iter().filter(|s| (s.x0 + s.x1) / 2.0 < middle).cloned().collect();
        let east: Vec<Span> = row.iter().filter(|s| (s.x0 + s.x1) / 2.0 >= middle).cloned().collect();
        let bridged = !west.is_empty()
            && !east.is_empty()
            && east.iter().map(|s| s.x0).fold(f64::MAX, f64::min) - west.iter().map(|s| s.x1).fold(f64::MIN, f64::max)
                < (g1 - g0) / 2.0;
        if bridged || row.iter().any(crosses) {
            close(&mut state, &left, &right, &raw);
            left.clear();
            right.clear();
            raw.clear();
            flow(&mut state, vec![merged(row)]);
            continue;
        }
        raw.extend(row.iter().cloned());
        if !west.is_empty() {
            left.push(merged(&west));
        }
        if !east.is_empty() {
            right.push(merged(&east));
        }
    }
    close(&mut state, &left, &right, &raw);
    (state.blocks, state.split)
}

/// The spans grouped into blocks in reading order, and whether the page has columns.
pub fn blocks(spans: &[Span]) -> (Vec<Vec<Span>>, bool) {
    if spans.is_empty() {
        return (Vec::new(), false);
    }
    let (found, did_split) = split(spans, 0);
    if did_split { (found, true) } else { (vec![by_rows(spans)], false) }
}

/// A block's text, one line per row.
pub fn lines(block: &[Span]) -> Vec<String> {
    let line = Some(median(block.iter().map(Span::height))).filter(|v| *v != 0.0).unwrap_or(1.0);
    rows(block, line).iter().map(|row| merged(row).text).collect()
}

/// A drop cap is its own tall box beside the first line of a chapter: joined to that line's first word.
/// Spans are told apart by identity, as Python's `is` does, so two equal boxes stay two.
pub fn join_drop_caps(spans: &[Span]) -> Vec<Span> {
    let line = median(spans.iter().map(Span::height));
    if line == 0.0 {
        return spans.to_vec();
    }
    // (identity, span): the originals keep their index, a joined span gets a new one
    let mut out: Vec<(usize, Span)> = spans.iter().cloned().enumerate().collect();
    let mut next_id = spans.len();
    for (cap_id, cap) in spans.iter().enumerate() {
        let letter = pytext::strip(&cap.text);
        let mut chars = letter.chars();
        let (Some(_), None) = (chars.next(), chars.next()) else { continue };
        if !pytext::is_upper(letter) || cap.height() < DROP_CAP_LINES * line {
            continue;
        }
        let first = out
            .iter()
            .enumerate()
            .filter(|(_, (id, s))| {
                *id != cap_id
                    && s.x0 >= cap.x1 - line * 0.2
                    && s.x0 - cap.x1 < 2.0 * line
                    && cap.top - line * 0.5 <= s.top
                    && s.top <= cap.top + line * 0.8
            })
            .min_by(|a, b| a.1.1.top.total_cmp(&b.1.1.top).then(a.1.1.x0.total_cmp(&b.1.1.x0)))
            .map(|(i, _)| i);
        let Some(first) = first else { continue };
        let target = &out[first].1;
        if !target.text.chars().next().is_some_and(|c| pytext::is_lower(&c.to_string())) {
            continue;
        }
        let glue = if letter.chars().all(|c| STANDALONE_LETTERS.contains(&c)) { " " } else { "" };
        let joined = Span {
            x0: cap.x0,
            top: target.top,
            x1: target.x1,
            bottom: target.bottom,
            text: format!("{letter}{glue}{}", target.text),
        };
        out[first] = (next_id, joined);
        next_id += 1;
        out.retain(|(id, _)| *id != cap_id);
    }
    out.into_iter().map(|(_, s)| s).collect()
}

/// `P R O L O G` -> `PROLOG`: four or more single letters one space apart, standing alone
/// (`(?<![\w.])(?:[^\W\d_] ){3,}[^\W\d_](?![\w.])` with Python's Unicode classes).
pub fn join_spaced_letters(text: &str) -> String {
    let is_word_char = pytext::is_word;
    let is_letter = pytext::is_word_letter;
    let chars: Vec<char> = text.chars().collect();
    let mut out = String::with_capacity(text.len());
    let mut i = 0;
    while i < chars.len() {
        let before_ok = i == 0 || !(is_word_char(chars[i - 1]) || chars[i - 1] == '.');
        if before_ok && is_letter(chars[i]) {
            // Letters at i, i+2, i+4 ... with single spaces between.
            let mut end = i;
            let mut count = 1;
            while end + 2 < chars.len() && chars[end + 1] == ' ' && is_letter(chars[end + 2]) {
                end += 2;
                count += 1;
            }
            // Back off until the run is followed by neither a word character nor a dot.
            while count >= 4 {
                let after = chars.get(end + 1).copied();
                if after.is_none_or(|c| !(is_word_char(c) || c == '.')) {
                    break;
                }
                end -= 2;
                count -= 1;
            }
            if count >= 4 {
                out.extend(chars[i..=end].iter().filter(|c| **c != ' '));
                i = end + 1;
                continue;
            }
        }
        out.push(chars[i]);
        i += 1;
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn span(x0: f64, top: f64, x1: f64, text: &str) -> Span {
        Span { x0, top, x1, bottom: top + 10.0, text: text.into() }
    }

    #[test]
    fn spaced_letters_join_only_when_they_stand_alone() {
        assert_eq!(join_spaced_letters("P R O L O G"), "PROLOG");
        assert_eq!(join_spaced_letters("Bab P R O L O G satu"), "Bab PROLOG satu");
        assert_eq!(join_spaced_letters("a b c"), "a b c");
        assert_eq!(join_spaced_letters("xA B C D"), "xA B C D");
    }

    #[test]
    fn two_columns_are_read_one_after_the_other() {
        let mut spans = vec![span(0.0, 0.0, 400.0, "Judul yang melintang di atas halaman")];
        for i in 0..6 {
            let top = 20.0 + i as f64 * 14.0;
            spans.push(span(0.0, top, 180.0, &format!("kiri baris {i} dengan kata")));
            spans.push(span(220.0, top, 400.0, &format!("kanan baris {i} dengan kata")));
        }
        let (found, columns) = blocks(&spans);
        assert!(columns);
        let text: Vec<String> = found.iter().flat_map(|b| lines(b)).collect();
        assert_eq!(text[0], "Judul yang melintang di atas halaman");
        assert_eq!(text[1], "kiri baris 0 dengan kata");
        assert_eq!(text[7], "kanan baris 0 dengan kata");
    }

    #[test]
    fn a_drop_cap_joins_its_word() {
        let spans = vec![
            Span { x0: 0.0, top: 0.0, x1: 20.0, bottom: 30.0, text: "H".into() },
            span(22.0, 2.0, 200.0, "ujan turun sore itu"),
            span(22.0, 14.0, 200.0, "dan angin berhembus"),
            span(0.0, 34.0, 200.0, "pelan sekali"),
        ];
        let joined = join_drop_caps(&spans);
        assert!(joined.iter().any(|s| s.text == "Hujan turun sore itu"));
        assert_eq!(joined.len(), 3);
    }
}
