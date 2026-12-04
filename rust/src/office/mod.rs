//! Office documents to Markdown: the text of every sheet, slide and page, in order, with tables as
//! Markdown tables. Ported from what brain/utils/extract.py got from MarkItDown, which took 35 s for a
//! 60,000-row workbook. Images are not handled here: Python takes them out of the archive.

mod docx;
mod pptx;
pub(crate) mod sheet;

use std::collections::HashMap;
use std::io::{Cursor, Read};

use zip::ZipArchive;

pub const SUFFIXES: [&str; 6] = [".xlsx", ".xlsm", ".xls", ".ods", ".docx", ".pptx"];

/// One part of an archive is read up to this many bytes; the rest is ignored as a zip bomb.
const MAX_PART_BYTES: u64 = 200 << 20;

const REL_NS: &str = "http://schemas.openxmlformats.org/officeDocument/2006/relationships";

pub fn to_markdown(data: &[u8], suffix: &str) -> Result<String, String> {
    match suffix {
        ".xlsx" | ".xlsm" | ".xls" | ".ods" => sheet::to_markdown(data),
        ".docx" => docx::to_markdown(&mut Package::open(data)?),
        ".pptx" => pptx::to_markdown(&mut Package::open(data)?),
        other => Err(format!("jenis file {other} belum dibaca Rust")),
    }
}

/// An Office Open XML package: a zip of XML parts linked by relationship files.
pub struct Package<'a> {
    zip: ZipArchive<Cursor<&'a [u8]>>,
}

/// One relationship: its type (the last segment of the URI) and the part or URL it points to.
pub struct Rel {
    pub kind: String,
    pub target: String,
}

impl<'a> Package<'a> {
    pub fn open(data: &'a [u8]) -> Result<Self, String> {
        ZipArchive::new(Cursor::new(data))
            .map(|zip| Self { zip })
            .map_err(|err| format!("bukan arsip Office yang utuh: {err}"))
    }

    /// The part as text, or None when the package does not have it.
    pub fn part(&mut self, name: &str) -> Option<String> {
        let file = self.zip.by_name(name).ok()?;
        let mut text = String::new();
        file.take(MAX_PART_BYTES).read_to_string(&mut text).ok()?;
        Some(text)
    }

    /// The relationships of `part`, by id. Targets are resolved to part names.
    pub fn rels(&mut self, part: &str) -> HashMap<String, Rel> {
        let (folder, file) = part.rsplit_once('/').unwrap_or(("", part));
        let path = if folder.is_empty() { format!("_rels/{file}.rels") } else { format!("{folder}/_rels/{file}.rels") };
        let Some(xml) = self.part(&path) else { return HashMap::new() };
        let Ok(doc) = roxmltree::Document::parse(&xml) else { return HashMap::new() };
        doc.descendants()
            .filter(|n| n.has_tag_name("Relationship"))
            .filter_map(|n| {
                let id = n.attribute("Id")?.to_string();
                let kind = n.attribute("Type").unwrap_or_default().rsplit('/').next().unwrap_or_default().to_string();
                let raw = n.attribute("Target").unwrap_or_default();
                let external = n.attribute("TargetMode") == Some("External");
                let target = if external { raw.to_string() } else { resolve(folder, raw) };
                Some((id, Rel { kind, target }))
            })
            .collect()
    }
}

/// `target` relative to the folder of the part that links to it, with `..` taken out.
fn resolve(folder: &str, target: &str) -> String {
    let mut parts: Vec<&str> =
        if target.starts_with('/') { Vec::new() } else { folder.split('/').filter(|p| !p.is_empty()).collect() };
    for piece in target.split('/') {
        match piece {
            "" | "." => {}
            ".." => {
                parts.pop();
            }
            other => parts.push(other),
        }
    }
    parts.join("/")
}

/// The relationship id an element points with (`r:id`, `r:embed`).
pub fn rel_id<'n>(node: roxmltree::Node<'n, '_>, name: &str) -> Option<&'n str> {
    node.attribute((REL_NS, name))
}

/// The first child with this local name (namespaces differ between Office versions, names do not).
pub fn child<'a, 'i>(node: roxmltree::Node<'a, 'i>, name: &str) -> Option<roxmltree::Node<'a, 'i>> {
    node.children().find(|n| n.tag_name().name() == name)
}

pub fn children<'a, 'i>(
    node: roxmltree::Node<'a, 'i>,
    name: &'static str,
) -> impl Iterator<Item = roxmltree::Node<'a, 'i>> {
    node.children().filter(move |n| n.tag_name().name() == name)
}

/// A table as Markdown, the first row as its header. Rows are padded to the widest one.
pub fn table(rows: &[Vec<String>]) -> String {
    let width = rows.iter().map(Vec::len).max().unwrap_or(0);
    if width == 0 {
        return String::new();
    }
    let mut out = String::with_capacity(
        rows.iter().map(|r| r.iter().map(|c| c.len() + 3).sum::<usize>() + 2).sum::<usize>() + width * 6,
    );
    let line = |cells: &[String], out: &mut String| {
        out.push('|');
        for i in 0..width {
            out.push(' ');
            out.push_str(&cell(cells.get(i).map_or("", String::as_str)));
            out.push_str(" |");
        }
        out.push('\n');
    };
    line(&rows[0], &mut out);
    out.push('|');
    for _ in 0..width {
        out.push_str(" --- |");
    }
    out.push('\n');
    for row in &rows[1..] {
        line(row, &mut out);
    }
    out.pop();
    out
}

/// One cell's text on one line, with the pipe that would end the cell escaped.
fn cell(text: &str) -> std::borrow::Cow<'_, str> {
    if !text.contains(['|', '\n', '\r', '\t', '\u{b}']) {
        return std::borrow::Cow::Borrowed(text.trim());
    }
    let flat: Vec<&str> = text.split(['\n', '\r', '\t', '\u{b}']).map(str::trim).filter(|p| !p.is_empty()).collect();
    std::borrow::Cow::Owned(flat.join(" ").replace('|', "\\|"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn resolves_relative_targets() {
        assert_eq!(resolve("ppt/slides", "../media/image1.png"), "ppt/media/image1.png");
        assert_eq!(resolve("ppt", "slides/slide1.xml"), "ppt/slides/slide1.xml");
        assert_eq!(resolve("word", "/word/media/a.png"), "word/media/a.png");
    }

    #[test]
    fn tables_pad_rows_and_escape_pipes() {
        let rows = vec![
            vec!["a".to_string(), "b".to_string()],
            vec!["x|y".to_string()],
            vec!["1\n2".to_string(), " 3 ".to_string()],
        ];
        assert_eq!(table(&rows), "| a | b |\n| --- | --- |\n| x\\|y |  |\n| 1 2 | 3 |");
    }
}
