//! Workbooks (.xlsx, .xlsm, .xls, .ods): every sheet as `## name` and a Markdown table, the first row
//! as its header, like MarkItDown's pandas output. Unlike pandas, numbers keep Excel's 15 significant
//! digits (pandas cut them to 6), an empty cell stays empty (not `NaN`), and whole numbers stay whole.

use std::io::Cursor;

use calamine::{Data, Reader, open_workbook_auto_from_rs};
use chrono::{Datelike, Timelike};

pub fn to_markdown(data: &[u8]) -> Result<String, String> {
    let mut book =
        open_workbook_auto_from_rs(Cursor::new(data)).map_err(|err| format!("workbook tidak terbaca: {err}"))?;
    let mut parts = Vec::new();
    for name in book.sheet_names() {
        let range = match book.worksheet_range(&name) {
            Ok(range) => range,
            Err(err) => {
                parts.push(format!("## {name}\n\n[Sheet ini tidak terbaca: {err}]"));
                continue;
            }
        };
        let mut rows: Vec<Vec<String>> = range.rows().map(|row| row.iter().map(value).collect()).collect();
        trim(&mut rows);
        let table = super::table(&rows);
        parts.push(if table.is_empty() { format!("## {name}") } else { format!("## {name}\n{table}") });
    }
    Ok(parts.join("\n\n"))
}

/// Drops the empty rows at the end and the empty columns on the right (formatted but blank cells).
fn trim(rows: &mut Vec<Vec<String>>) {
    while rows.last().is_some_and(|row| row.iter().all(String::is_empty)) {
        rows.pop();
    }
    let width = rows.iter().map(|row| row.iter().rposition(|c| !c.is_empty()).map_or(0, |i| i + 1)).max().unwrap_or(0);
    for row in rows.iter_mut() {
        row.truncate(width);
    }
}

pub(crate) fn value(data: &Data) -> String {
    match data {
        Data::Empty => String::new(),
        Data::String(text) => text.clone(),
        Data::Int(number) => number.to_string(),
        Data::Float(number) => float(*number),
        Data::Bool(true) => "True".into(),
        Data::Bool(false) => "False".into(),
        Data::DateTime(moment) => {
            if moment.is_duration() {
                return duration(moment.as_f64());
            }
            match moment.as_datetime() {
                Some(stamp) => {
                    let day = format!("{:04}-{:02}-{:02}", stamp.year(), stamp.month(), stamp.day());
                    match (stamp.hour(), stamp.minute(), stamp.second()) {
                        (0, 0, 0) => day,
                        (h, m, s) => format!("{day} {h:02}:{m:02}:{s:02}"),
                    }
                }
                None => float(moment.as_f64()),
            }
        }
        Data::DateTimeIso(text) | Data::DurationIso(text) => text.clone(),
        Data::Error(error) => error.to_string(),
    }
}

/// A number as Excel shows it in a General cell: at most 15 significant digits, no trailing zeros.
fn float(number: f64) -> String {
    if !number.is_finite() {
        return number.to_string();
    }
    if number.fract() == 0.0 && number.abs() < 1e15 {
        return format!("{number:.0}");
    }
    let magnitude = number.abs().log10().floor() as i32;
    if !(-5..15).contains(&magnitude) {
        return format!("{number:e}");
    }
    let decimals = (14 - magnitude).clamp(0, 20) as usize;
    let text = format!("{number:.decimals$}");
    if text.contains('.') { text.trim_end_matches('0').trim_end_matches('.').to_string() } else { text }
}

fn duration(days: f64) -> String {
    let seconds = (days * 86_400.0).round() as i64;
    format!("{}:{:02}:{:02}", seconds / 3600, seconds % 3600 / 60, seconds % 60)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn numbers_read_like_excel() {
        assert_eq!(float(12.0), "12");
        assert_eq!(float(0.1 + 0.2), "0.3");
        assert_eq!(float(134.364244398), "134.364244398");
        assert_eq!(float(-2.5), "-2.5");
        assert_eq!(float(1e20), "1e20");
        assert_eq!(duration(1.5), "36:00:00");
    }

    #[test]
    fn trailing_blank_rows_and_columns_go() {
        let mut rows = vec![vec!["a".into(), "".into()], vec!["".into(), "".into()]];
        trim(&mut rows);
        assert_eq!(rows, vec![vec!["a".to_string()]]);
    }
}
