//! Word documents (.docx), close to what MarkItDown (mammoth, then markdownify) gave: headings as `#`,
//! paragraphs, bullet and numbered lists, tables as Markdown tables, links, bold and italic, text
//! boxes after their paragraph, and footnotes and endnotes at the end. Deleted text is left out.

use std::collections::HashMap;

use roxmltree::{Document, Node};

use super::{Package, Rel, child, children, rel_id};

const PART: &str = "word/document.xml";

pub fn to_markdown(package: &mut Package) -> Result<String, String> {
    let xml = package.part(PART).ok_or("word/document.xml tidak ada")?;
    let doc = Document::parse(&xml).map_err(|err| format!("document.xml rusak: {err}"))?;
    let body = doc.descendants().find(|n| n.has_tag_name("body")).ok_or("dokumen tanpa isi")?;
    let styles = package.part("word/styles.xml").map(|xml| Styles::read(&xml)).unwrap_or_default();
    let numbering = package.part("word/numbering.xml").map(|xml| numbering(&xml)).unwrap_or_default();
    let rels = package.rels(PART);
    let mut writer =
        Writer { styles: &styles, numbering: &numbering, rels: &rels, blocks: Vec::new(), counters: HashMap::new() };
    writer.container(body);

    let mut out = String::new();
    for (i, block) in writer.blocks.iter().enumerate() {
        if i > 0 {
            let tight = block.list && writer.blocks[i - 1].list;
            out.push_str(if tight { "\n" } else { "\n\n" });
        }
        out.push_str(&block.text);
    }
    for (kind, part) in [("footnote", "word/footnotes.xml"), ("endnote", "word/endnotes.xml")] {
        let Some(xml) = package.part(part) else { continue };
        let Ok(notes) = Document::parse(&xml) else { continue };
        let no_links = HashMap::new();
        let mut note_writer = Writer {
            styles: &styles,
            numbering: &numbering,
            rels: &no_links,
            blocks: Vec::new(),
            counters: HashMap::new(),
        };
        for note in notes.descendants().filter(|n| n.has_tag_name(kind)) {
            let Some(id) = note.attribute((W, "id")).filter(|id| id.parse::<i64>().is_ok_and(|n| n > 0)) else {
                continue;
            };
            note_writer.blocks.clear();
            note_writer.container(note);
            let text: Vec<&str> = note_writer.blocks.iter().map(|b| b.text.as_str()).collect();
            if !text.is_empty() {
                out.push_str(&format!("\n\n[^{}{id}]: {}", if kind == "endnote" { "e" } else { "" }, text.join(" ")));
            }
        }
    }
    Ok(out.trim().to_string())
}

const W: &str = "http://schemas.openxmlformats.org/wordprocessingml/2006/main";

struct Block {
    text: String,
    list: bool,
}

#[derive(Default)]
struct Styles {
    /// style id -> (heading level, list numbering (numId, ilvl))
    heading: HashMap<String, usize>,
    list: HashMap<String, (String, usize)>,
}

impl Styles {
    fn read(xml: &str) -> Self {
        let mut styles = Self::default();
        let Ok(doc) = Document::parse(xml) else { return styles };
        for style in doc.descendants().filter(|n| n.has_tag_name("style")) {
            let Some(id) = style.attribute((W, "styleId")) else { continue };
            let name = child(style, "name").and_then(|n| n.attribute((W, "val"))).unwrap_or(id).to_lowercase();
            let level = match name.as_str() {
                "title" => Some(1),
                other => other
                    .strip_prefix("heading ")
                    .and_then(|n| n.trim().parse::<usize>().ok())
                    .filter(|n| (1..=6).contains(n)),
            };
            if let Some(level) = level {
                styles.heading.insert(id.to_string(), level);
            }
            if let Some(num) = child(style, "pPr").and_then(|p| child(p, "numPr"))
                && let Some(id_num) = child(num, "numId").and_then(|n| n.attribute((W, "val")))
            {
                let level =
                    child(num, "ilvl").and_then(|n| n.attribute((W, "val"))).and_then(|v| v.parse().ok()).unwrap_or(0);
                styles.list.insert(id.to_string(), (id_num.to_string(), level));
            }
        }
        styles
    }
}

/// (numId, level) -> numbered (true) or bullet (false).
fn numbering(xml: &str) -> HashMap<(String, usize), bool> {
    let mut out = HashMap::new();
    let Ok(doc) = Document::parse(xml) else { return out };
    let mut abstracts: HashMap<&str, HashMap<usize, bool>> = HashMap::new();
    for abs in doc.descendants().filter(|n| n.has_tag_name("abstractNum")) {
        let Some(id) = abs.attribute((W, "abstractNumId")) else { continue };
        let levels = children(abs, "lvl")
            .filter_map(|lvl| {
                let level = lvl.attribute((W, "ilvl"))?.parse().ok()?;
                let format = child(lvl, "numFmt").and_then(|n| n.attribute((W, "val"))).unwrap_or("bullet");
                Some((level, !matches!(format, "bullet" | "none")))
            })
            .collect();
        abstracts.insert(id, levels);
    }
    for num in doc.descendants().filter(|n| n.has_tag_name("num")) {
        let (Some(id), Some(abs)) =
            (num.attribute((W, "numId")), child(num, "abstractNumId").and_then(|n| n.attribute((W, "val"))))
        else {
            continue;
        };
        for (level, numbered) in abstracts.get(abs).into_iter().flatten() {
            out.insert((id.to_string(), *level), *numbered);
        }
    }
    out
}

struct Writer<'s> {
    styles: &'s Styles,
    numbering: &'s HashMap<(String, usize), bool>,
    rels: &'s HashMap<String, Rel>,
    blocks: Vec<Block>,
    /// Items numbered so far per (numId, level): Word keeps counting across the document for one
    /// numId, and a deeper level starts again under each new item above it.
    counters: HashMap<(String, usize), usize>,
}

#[derive(Clone, Copy, PartialEq, Default)]
struct Format {
    bold: bool,
    italic: bool,
    strike: bool,
}

struct Piece {
    text: String,
    format: Format,
    link: Option<String>,
}

impl Writer<'_> {
    /// The body, a table cell, a content control, a text box or a note: blocks in order.
    fn container(&mut self, node: Node) {
        for item in node.children() {
            match item.tag_name().name() {
                "p" => self.paragraph(item),
                "tbl" => self.table(item),
                "sdt" => {
                    if let Some(content) = child(item, "sdtContent") {
                        self.container(content);
                    }
                }
                "customXml" | "ins" | "smartTag" => self.container(item),
                _ => {}
            }
        }
    }

    fn paragraph(&mut self, p: Node) {
        let props = child(p, "pPr");
        let style = props.and_then(|pp| child(pp, "pStyle")).and_then(|s| s.attribute((W, "val")));
        let mut pieces = Vec::new();
        let mut boxes = Vec::new();
        self.inline(p, Format::default(), None, &mut pieces, &mut boxes);
        let text = render(&pieces);
        if !text.trim().is_empty() {
            let heading = style.and_then(|s| self.styles.heading.get(s)).copied();
            let list = props
                .and_then(|pp| child(pp, "numPr"))
                .and_then(|num| {
                    let id = child(num, "numId")?.attribute((W, "val"))?.to_string();
                    let level = child(num, "ilvl")
                        .and_then(|n| n.attribute((W, "val")))
                        .and_then(|v| v.parse().ok())
                        .unwrap_or(0);
                    Some((id, level))
                })
                .or_else(|| style.and_then(|s| self.styles.list.get(s)).cloned())
                .filter(|(id, _)| id != "0");
            let line = text.trim();
            if let Some(level) = heading {
                self.blocks
                    .push(Block { text: format!("{} {}", "#".repeat(level), line.replace('\n', " ")), list: false });
            } else if let Some((id, level)) = list {
                let marker = if self.numbering.get(&(id.clone(), level)).copied().unwrap_or(false) {
                    self.counters.retain(|(other, deeper), _| other != &id || *deeper <= level);
                    let count = self.counters.entry((id, level)).or_insert(0);
                    *count += 1;
                    format!("{count}.")
                } else {
                    "-".to_string()
                };
                let indent = "    ".repeat(level.min(8));
                self.blocks.push(Block { text: format!("{indent}{marker} {}", line.replace('\n', " ")), list: true });
            } else {
                self.blocks.push(Block { text: line.to_string(), list: false });
            }
        }
        for text_box in boxes {
            self.container(text_box);
        }
    }

    fn inline<'a, 'i>(
        &self,
        node: Node<'a, 'i>,
        format: Format,
        link: Option<&str>,
        pieces: &mut Vec<Piece>,
        boxes: &mut Vec<Node<'a, 'i>>,
    ) {
        for item in node.children() {
            match item.tag_name().name() {
                "r" => self.run(item, format, link, pieces, boxes),
                "hyperlink" => {
                    let target = rel_id(item, "id")
                        .and_then(|id| self.rels.get(id))
                        .map(|rel| rel.target.clone())
                        .or_else(|| item.attribute((W, "anchor")).map(|a| format!("#{a}")));
                    self.inline(item, format, target.as_deref().or(link), pieces, boxes);
                }
                "ins" | "smartTag" | "customXml" | "fldSimple" | "bdo" | "dir" => {
                    self.inline(item, format, link, pieces, boxes)
                }
                "sdt" => {
                    if let Some(content) = child(item, "sdtContent") {
                        self.inline(content, format, link, pieces, boxes);
                    }
                }
                _ => {} // del (deleted text), pPr, bookmarks, proofing marks
            }
        }
    }

    fn run<'a, 'i>(
        &self,
        run: Node<'a, 'i>,
        format: Format,
        link: Option<&str>,
        pieces: &mut Vec<Piece>,
        boxes: &mut Vec<Node<'a, 'i>>,
    ) {
        let mut format = format;
        if let Some(props) = child(run, "rPr") {
            format.bold |= on(child(props, "b"));
            format.italic |= on(child(props, "i"));
            format.strike |= on(child(props, "strike")) || on(child(props, "dstrike"));
        }
        let mut text = String::new();
        for item in run.children() {
            match item.tag_name().name() {
                "t" => text.push_str(item.text().unwrap_or_default()),
                "tab" | "ptab" => text.push('\t'),
                "br" | "cr" if item.attribute((W, "type")) != Some("page") => text.push('\n'),
                "noBreakHyphen" => text.push('-'),
                "footnoteReference" => text.push_str(&format!("[^{}]", item.attribute((W, "id")).unwrap_or("?"))),
                "endnoteReference" => text.push_str(&format!("[^e{}]", item.attribute((W, "id")).unwrap_or("?"))),
                "drawing" | "pict" | "AlternateContent" => {
                    // A text box inside a picture: its paragraphs follow this one. Only the first
                    // choice of an AlternateContent, so a box is not read twice.
                    let scope =
                        if item.tag_name().name() == "AlternateContent" { child(item, "Choice") } else { Some(item) };
                    if let Some(scope) = scope {
                        boxes.extend(scope.descendants().filter(|n| n.has_tag_name("txbxContent")));
                    }
                }
                _ => {} // delText, instrText (field codes), fldChar, rPr
            }
        }
        if !text.is_empty() {
            pieces.push(Piece { text, format, link: link.map(str::to_string) });
        }
    }

    fn table(&mut self, tbl: Node) {
        let mut rows = Vec::new();
        for tr in children(tbl, "tr") {
            let mut row = Vec::new();
            for tc in children(tr, "tc") {
                let mut cell = Writer {
                    styles: self.styles,
                    numbering: self.numbering,
                    rels: self.rels,
                    blocks: Vec::new(),
                    counters: HashMap::new(),
                };
                cell.container(tc);
                let text: Vec<String> = cell.blocks.into_iter().map(|b| b.text).collect();
                row.push(text.join(" "));
                let span = child(tc, "tcPr")
                    .and_then(|p| child(p, "gridSpan"))
                    .and_then(|g| g.attribute((W, "val")))
                    .and_then(|v| v.parse::<usize>().ok())
                    .unwrap_or(1);
                row.extend(std::iter::repeat_n(String::new(), span.clamp(1, 64) - 1));
            }
            rows.push(row);
        }
        let table = super::table(&rows);
        if !table.is_empty() {
            self.blocks.push(Block { text: table, list: false });
        }
    }
}

/// `<w:b/>` is on, `<w:b w:val="0"/>` and `false` are off.
fn on(node: Option<Node>) -> bool {
    node.is_some_and(|n| !matches!(n.attribute((W, "val")), Some("0" | "false" | "off" | "none")))
}

/// The pieces as Markdown, neighbours with the same look merged so `**a****b**` does not happen.
fn render(pieces: &[Piece]) -> String {
    let mut merged: Vec<Piece> = Vec::new();
    for piece in pieces {
        match merged.last_mut() {
            Some(last) if last.format == piece.format && last.link == piece.link => last.text.push_str(&piece.text),
            _ => merged.push(Piece { text: piece.text.clone(), format: piece.format, link: piece.link.clone() }),
        }
    }
    let mut out = String::new();
    for piece in &merged {
        let core = piece.text.trim();
        if core.is_empty() {
            out.push_str(&piece.text);
            continue;
        }
        let start = piece.text.len() - piece.text.trim_start().len();
        let end = piece.text.trim_end().len();
        let mut marked = core.to_string();
        let f = piece.format;
        if f.strike {
            marked = format!("~~{marked}~~");
        }
        if f.italic {
            marked = format!("*{marked}*");
        }
        if f.bold {
            marked = format!("**{marked}**");
        }
        if let Some(link) = &piece.link {
            marked = format!("[{marked}]({link})");
        }
        out.push_str(&piece.text[..start]);
        out.push_str(&marked);
        out.push_str(&piece.text[end..]);
    }
    out
}
