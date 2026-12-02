//! One PDF page as Markdown blocks, the way brain/utils/extract.py builds them from pdfplumber:
//! the text top to bottom with each data table where it stands, a page in columns a column at a
//! time, drop caps and letter-spaced headings joined back into words.

use super::plumber::{Page, Table};
use crate::pytext;
use crate::reading_order::{self, DROP_CAP_LINES, STANDALONE_LETTERS, Span};

const SIZE_DIGITS: usize = 3;
const MIN_TABLE_FILL: f64 = 0.6;

/// `_page_blocks` after `_steady_sizes`.
pub fn blocks(mut page: Page) -> Result<Vec<String>, String> {
    page.round_sizes(SIZE_DIGITS);
    let whole = text(&page);
    let mut tables: Vec<(Table, Vec<Vec<Option<String>>>)> = page
        .find_tables()
        .into_iter()
        .map(|t| {
            let rows = t.extract(&page.chars);
            (t, rows)
        })
        .filter(|(_, rows)| is_data_table(rows))
        .collect();
    tables.sort_by(|a, b| a.0.bbox()[1].partial_cmp(&b.0.bbox()[1]).unwrap_or(std::cmp::Ordering::Equal));
    if tables.is_empty() {
        let columns = if whole.is_empty() { None } else { column_blocks(&page) };
        return Ok(match columns {
            Some(found) if !found.is_empty() => found,
            _ if whole.is_empty() => Vec::new(),
            _ => vec![whole],
        });
    }
    let [left, mut top, right, bottom] = page.bbox;
    let mut out = Vec::new();
    for (table, rows) in &tables {
        let bbox = table.bbox();
        if bbox[1] > top {
            out.push(text(&page.crop([left, top, right, bbox[1]])?));
        }
        out.push(table_markdown(rows));
        if bbox[3] > top {
            top = bbox[3];
        }
    }
    if top < bottom {
        out.push(text(&page.crop([left, top, right, bottom])?));
    }
    out.retain(|block| !block.is_empty());
    Ok(if letters(&out.join(" ")) >= letters(&whole) { out } else { vec![whole] })
}

fn letters(text: &str) -> usize {
    text.chars().filter(|&c| pytext::is_alnum(c)).count()
}

/// `_is_data_table`: at least two rows and two columns, mostly filled.
fn is_data_table(rows: &[Vec<Option<String>>]) -> bool {
    let cells: Vec<&Option<String>> = rows.iter().flatten().collect();
    let filled = cells.iter().filter(|c| c.as_deref().is_some_and(|t| !t.is_empty())).count();
    rows.len() >= 2 && rows[0].len() >= 2 && filled as f64 >= cells.len() as f64 * MIN_TABLE_FILL
}

/// `_table_markdown`.
fn table_markdown(rows: &[Vec<Option<String>>]) -> String {
    let rows: Vec<Vec<String>> = rows
        .iter()
        .map(|row| {
            row.iter().map(|cell| pytext::split(cell.as_deref().unwrap_or("")).collect::<Vec<_>>().join(" ")).collect()
        })
        .collect();
    let Some(head) = rows.first().filter(|r| !r.is_empty()) else { return String::new() };
    let mut lines = vec![format!("|{}|", head.join("|")), format!("|{}", "-|".repeat(head.len()))];
    lines.extend(rows[1..].iter().map(|r| format!("|{}|", r.join("|"))));
    lines.join("\n")
}

/// `_text`: the page's lines with Markdown line breaks, drop caps joined to their word.
fn text(page: &Page) -> String {
    let raw = page.extract_text();
    let mut text = raw
        .split('\n')
        .filter(|line| !pytext::strip(line).is_empty())
        .map(pytext::rstrip)
        .collect::<Vec<_>>()
        .join("  \n");
    for letter in drop_caps(page) {
        text = join_cap(&text, &letter);
    }
    reading_order::join_spaced_letters(&text)
}

/// `re.sub(rf"(?m)^{letter} (?=[^\W\d_A-Z])", letter, text, count=1)`.
fn join_cap(text: &str, letter: &str) -> String {
    let pattern = format!("{letter} ");
    let mut at = 0;
    loop {
        if text[at..].starts_with(&pattern)
            && let Some(next) = text[at + pattern.len()..].chars().next()
            && pytext::is_word_letter(next)
            && !next.is_ascii_uppercase()
        {
            return format!("{}{}{}", &text[..at], letter, &text[at + pattern.len()..]);
        }
        match text[at..].find('\n') {
            Some(newline) => at += newline + 1,
            None => return text.to_string(),
        }
    }
}

/// `_drop_caps`: single capitals set far bigger than the text around them, in page order.
fn drop_caps(page: &Page) -> Vec<String> {
    let mut sizes: Vec<f64> =
        page.chars.iter().filter(|c| !pytext::strip(&c.text).is_empty()).map(|c| c.size).collect();
    if sizes.is_empty() {
        return Vec::new();
    }
    sizes.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    let body = sizes[sizes.len() / 2];
    page.chars
        .iter()
        .filter(|c| {
            let mut chars = c.text.chars();
            let single =
                matches!((chars.next(), chars.next()), (Some(only), None) if !STANDALONE_LETTERS.contains(&only));
            single && pytext::is_upper(&c.text) && c.size >= DROP_CAP_LINES * body
        })
        .map(|c| c.text.clone())
        .collect()
}

/// `_column_blocks`: the page a column at a time, or None when it has no columns.
fn column_blocks(page: &Page) -> Option<Vec<String>> {
    let spans: Vec<Span> = page
        .extract_words()
        .into_iter()
        .map(|w| Span { x0: w.x0, top: w.top, x1: w.x1, bottom: w.bottom, text: w.text })
        .collect();
    let (found, columns) = reading_order::blocks(&reading_order::join_drop_caps(&spans));
    if !columns {
        return None;
    }
    Some(
        found
            .iter()
            .map(|block| reading_order::join_spaced_letters(&reading_order::lines(block).join("  \n")))
            .collect(),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn drop_cap_joins_the_first_matching_line_only() {
        assert_eq!(join_cap("H ujan\nH ari", "H"), "Hujan\nH ari");
        assert_eq!(join_cap("x H ujan\nH ari", "H"), "x H ujan\nHari");
        assert_eq!(join_cap("H Ujan", "H"), "H Ujan");
        assert_eq!(join_cap("H 1", "H"), "H 1");
    }

    #[test]
    fn table_markdown_has_a_header_row() {
        let rows = vec![vec![Some("a  b".into()), None], vec![Some("1".into()), Some("2".into())]];
        assert_eq!(table_markdown(&rows), "|a b||\n|-|-|\n|1|2|");
        assert!(is_data_table(&rows));
    }
}
