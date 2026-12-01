//! Presentations (.pptx), in MarkItDown's layout: `<!-- Slide number: N -->`, the title as `# `, every
//! other shape's text top to bottom then left to right, tables and charts as Markdown tables, and the
//! speaker notes under `### Notes:`. A placeholder without its own position takes its layout's.

use std::collections::HashMap;

use roxmltree::{Document, Node};

use super::{Package, child, children, rel_id};

pub fn to_markdown(package: &mut Package) -> Result<String, String> {
    let presentation = package.part("ppt/presentation.xml").ok_or("ppt/presentation.xml tidak ada")?;
    let doc = Document::parse(&presentation).map_err(|err| format!("presentation.xml rusak: {err}"))?;
    let rels = package.rels("ppt/presentation.xml");
    let slides: Vec<String> = doc
        .descendants()
        .filter(|n| n.has_tag_name("sldId"))
        .filter_map(|n| rels.get(rel_id(n, "id")?).map(|rel| rel.target.clone()))
        .collect();

    let mut out = String::new();
    for (number, part) in slides.iter().enumerate() {
        out.push_str(&format!("\n\n<!-- Slide number: {} -->\n", number + 1));
        if let Some(slide) = Slide::read(package, part) {
            slide.write(package, &mut out);
        }
        trim_end(&mut out);
        if let Some(notes) = notes(package, part) {
            out.push_str("\n\n### Notes:\n");
            out.push_str(&notes);
            trim_end(&mut out);
        }
    }
    Ok(out.trim().to_string())
}

/// MarkItDown strips the whole text after each slide; only the end can change, so only it is trimmed.
fn trim_end(text: &mut String) {
    let keep = text.trim_end().len();
    text.truncate(keep);
}

struct Slide {
    part: String,
    xml: String,
    /// Positions of the layout's placeholders, by idx and by type, for placeholders that inherit theirs.
    by_idx: HashMap<String, (i64, i64)>,
    by_type: HashMap<String, (i64, i64)>,
}

impl Slide {
    fn read(package: &mut Package, part: &str) -> Option<Self> {
        let xml = package.part(part)?;
        let mut slide = Self { part: part.to_string(), xml, by_idx: HashMap::new(), by_type: HashMap::new() };
        let layout = package.rels(part).into_values().find(|rel| rel.kind == "slideLayout").map(|rel| rel.target);
        if let Some(layout) = layout {
            let master =
                package.rels(&layout).into_values().find(|rel| rel.kind == "slideMaster").map(|rel| rel.target);
            // The master first, so the layout's own positions override it.
            for source in master.iter().chain(std::iter::once(&layout)) {
                if let Some(xml) = package.part(source)
                    && let Ok(doc) = Document::parse(&xml)
                {
                    for shape in doc.descendants().filter(|n| n.has_tag_name("sp")) {
                        let (Some(ph), Some(pos)) = (placeholder(shape), own_position(shape)) else { continue };
                        if let Some(idx) = ph.attribute("idx") {
                            slide.by_idx.insert(idx.to_string(), pos);
                        }
                        slide.by_type.insert(ph_type(ph).to_string(), pos);
                    }
                }
            }
        }
        Some(slide)
    }

    fn write(&self, package: &mut Package, out: &mut String) {
        let Ok(doc) = Document::parse(&self.xml) else { return };
        let Some(tree) = doc.descendants().find(|n| n.has_tag_name("spTree")) else { return };
        let title = doc
            .descendants()
            .filter(|n| n.has_tag_name("sp"))
            .find(|n| placeholder(*n).is_some_and(|ph| matches!(ph_type(ph), "title" | "ctrTitle")));
        let charts = package.rels(&self.part);
        let mut chart_xml = HashMap::new();
        for node in doc.descendants().filter(|n| n.has_tag_name("chart")) {
            if let Some(rel) = rel_id(node, "id").and_then(|id| charts.get(id))
                && let Some(xml) = package.part(&rel.target)
            {
                chart_xml.insert(rel.target.clone(), xml);
            }
        }
        let context = Context { slide: self, title, charts: &charts, chart_xml: &chart_xml };
        context.shapes(tree, out);
    }

    fn position(&self, shape: Node) -> (i64, i64) {
        if let Some(pos) = own_position(shape) {
            return pos;
        }
        let Some(ph) = placeholder(shape) else { return (i64::MIN, i64::MIN) };
        ph.attribute("idx")
            .and_then(|idx| self.by_idx.get(idx))
            .or_else(|| self.by_type.get(ph_type(ph)))
            .copied()
            .unwrap_or((i64::MIN, i64::MIN))
    }
}

struct Context<'s, 'a, 'i> {
    slide: &'s Slide,
    title: Option<Node<'a, 'i>>,
    charts: &'s HashMap<String, super::Rel>,
    chart_xml: &'s HashMap<String, String>,
}

impl Context<'_, '_, '_> {
    /// The shapes of a tree or group, top to bottom, then left to right.
    fn shapes(&self, tree: Node, out: &mut String) {
        let mut shapes: Vec<Node> = tree
            .children()
            .filter_map(|n| match n.tag_name().name() {
                "sp" | "pic" | "graphicFrame" | "grpSp" | "cxnSp" => Some(n),
                // A shape newer Office versions wrap: the first choice is what PowerPoint shows.
                "AlternateContent" => child(n, "Choice").and_then(|c| c.children().find(Node::is_element)),
                _ => None,
            })
            .collect();
        shapes.sort_by_key(|n| self.slide.position(*n));
        for shape in shapes {
            self.shape(shape, out);
        }
    }

    fn shape(&self, shape: Node, out: &mut String) {
        match shape.tag_name().name() {
            "grpSp" => self.shapes(shape, out),
            "graphicFrame" => {
                if let Some(tbl) = shape.descendants().find(|n| n.has_tag_name("tbl")) {
                    let rows: Vec<Vec<String>> = children(tbl, "tr")
                        .map(|tr| children(tr, "tc").map(|tc| paragraphs(tc).join("\n")).collect())
                        .collect();
                    let table = super::table(&rows);
                    if !table.is_empty() {
                        out.push_str(&table);
                        out.push('\n');
                    }
                } else if let Some(chart) = shape.descendants().find(|n| n.has_tag_name("chart")) {
                    let xml = rel_id(chart, "id")
                        .and_then(|id| self.charts.get(id))
                        .and_then(|rel| self.chart_xml.get(&rel.target));
                    out.push_str(
                        &xml.and_then(|xml| chart_markdown(xml))
                            .unwrap_or_else(|| "\n\n[unsupported chart]\n\n".into()),
                    );
                }
            }
            "sp" => {
                let Some(body) = child(shape, "txBody") else { return };
                let text = paragraphs(body).join("\n");
                if self.title == Some(shape) {
                    if !text.trim().is_empty() {
                        out.push_str("# ");
                        out.push_str(text.trim_start());
                        out.push('\n');
                    }
                } else {
                    out.push_str(&text);
                    out.push('\n');
                }
            }
            _ => {} // pictures are read from the archive by Python; connectors hold no text
        }
    }
}

/// The text of each `a:p` under `node` (a text body or a table cell), line breaks kept.
fn paragraphs(node: Node) -> Vec<String> {
    node.descendants()
        .filter(|n| {
            n.has_tag_name("p") && n.tag_name().namespace().is_some_and(|ns| ns.ends_with("/drawingml/2006/main"))
        })
        .map(|p| {
            let mut text = String::new();
            for run in p.children() {
                match run.tag_name().name() {
                    "r" | "fld" => text.extend(children(run, "t").filter_map(|t| t.text())),
                    "br" => text.push('\n'),
                    _ => {}
                }
            }
            text
        })
        .collect()
}

fn placeholder<'a, 'i>(shape: Node<'a, 'i>) -> Option<Node<'a, 'i>> {
    let props = shape.children().find(|n| n.tag_name().name().starts_with("nv"))?;
    child(child(props, "nvPr")?, "ph")
}

fn ph_type<'a>(ph: Node<'a, '_>) -> &'a str {
    ph.attribute("type").unwrap_or("body")
}

/// (top, left) from the shape's own transform, in EMU.
fn own_position(shape: Node) -> Option<(i64, i64)> {
    let xfrm = match shape.tag_name().name() {
        "graphicFrame" => child(shape, "xfrm"),
        "grpSp" => child(child(shape, "grpSpPr")?, "xfrm"),
        _ => child(child(shape, "spPr")?, "xfrm"),
    }?;
    let off = child(xfrm, "off")?;
    Some((off.attribute("y")?.parse().ok()?, off.attribute("x")?.parse().ok()?))
}

/// A chart's data as MarkItDown writes it: `### Chart: title` and a Category column per series.
fn chart_markdown(xml: &str) -> Option<String> {
    let doc = Document::parse(xml).ok()?;
    let chart = doc.descendants().find(|n| n.has_tag_name("chart"))?;
    let mut md = String::from("\n\n### Chart");
    if let Some(title) = child(chart, "title") {
        let text: String = title.descendants().filter(|n| n.has_tag_name("t")).filter_map(|n| n.text()).collect();
        if !text.is_empty() {
            md.push_str(": ");
            md.push_str(&text);
        }
    }
    md.push_str("\n\n");
    let plot = doc.descendants().find(|n| n.has_tag_name("plotArea"))?;
    let first = plot.children().find(|n| n.tag_name().name().ends_with("Chart"))?;
    let series: Vec<Node> = children(first, "ser").collect();
    let categories = series.first().and_then(|s| child(*s, "cat")).map(points).unwrap_or_default();
    let mut header = vec!["Category".to_string()];
    let mut columns = Vec::new();
    for ser in &series {
        header.push(
            child(*ser, "tx")
                .map(|tx| tx.descendants().filter(|n| n.has_tag_name("v")).filter_map(|n| n.text()).collect())
                .unwrap_or_default(),
        );
        columns.push(child(*ser, "val").map(points).unwrap_or_default());
    }
    let mut rows = vec![format!("| {} |", header.join(" | ")), format!("|{}|", vec!["---"; header.len()].join("|"))];
    for (idx, category) in categories.iter().enumerate() {
        let mut row = vec![category.clone()];
        row.extend(columns.iter().map(|col| col.get(idx).cloned().unwrap_or_else(|| "None".into())));
        rows.push(format!("| {} |", row.join(" | ")));
    }
    md.push_str(&rows.join("\n"));
    Some(md)
}

/// The cached values of a category or value reference, in point order.
fn points(node: Node) -> Vec<String> {
    let Some(cache) = node.descendants().find(|n| matches!(n.tag_name().name(), "strCache" | "numCache" | "lvl"))
    else {
        return Vec::new();
    };
    let count = child(cache, "ptCount").and_then(|n| n.attribute("val")).and_then(|v| v.parse::<usize>().ok());
    let pts: Vec<(usize, String)> = children(cache, "pt")
        .filter_map(|pt| {
            Some((pt.attribute("idx")?.parse().ok()?, child(pt, "v")?.text().unwrap_or_default().to_string()))
        })
        .collect();
    let len = count.unwrap_or_else(|| pts.iter().map(|(i, _)| i + 1).max().unwrap_or(0)).min(1 << 20);
    let mut values = vec![String::new(); len];
    for (idx, value) in pts {
        if idx < len {
            values[idx] = value;
        }
    }
    values
}

/// The speaker notes of a slide, when there is text in them.
fn notes(package: &mut Package, slide: &str) -> Option<String> {
    let part = package.rels(slide).into_values().find(|rel| rel.kind == "notesSlide")?.target;
    let xml = package.part(&part)?;
    let doc = Document::parse(&xml).ok()?;
    let body = doc
        .descendants()
        .filter(|n| n.has_tag_name("sp"))
        .find(|n| placeholder(*n).is_some_and(|ph| ph.attribute("type") == Some("body")))?;
    let text = paragraphs(child(body, "txBody")?).join("\n");
    (!text.trim().is_empty()).then_some(text)
}
