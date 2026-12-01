//! PDF pages as the objects pdfplumber works with: every character with its box, size and font, and
//! the rectangles and lines tables are found from. Read by pdfium (the C++ PDF engine of Chrome, the
//! library pypdfium2 ships), which replaces pdfminer: 80% of the time brain/utils/extract.py spent on a
//! PDF was pdfminer reading the page's content stream in Python.
//!
//! Coordinates are pdfplumber's: points, `top` and `bottom` measured down from the top of the page.

use std::path::Path;
use std::sync::{Mutex, OnceLock};

use pdfium_render::prelude::*;
use serde::Serialize;

#[derive(Serialize)]
pub struct Char {
    pub text: String,
    pub x0: f32,
    pub x1: f32,
    pub top: f32,
    pub bottom: f32,
    pub size: f32,
    pub fontname: String,
    pub upright: bool,
}

/// A painted path piece as pdfminer classifies it: "rect", "line" or "curve", with its points
/// (x, top) and how it is painted. pdfplumber finds table borders from these.
#[derive(Serialize)]
pub struct Shape {
    pub kind: &'static str,
    pub pts: Vec<(f32, f32)>,
    pub linewidth: f32,
    pub stroke: bool,
    pub fill: bool,
}

#[derive(Serialize)]
pub struct Page {
    pub width: f32,
    pub height: f32,
    pub chars: Vec<Char>,
    pub shapes: Vec<Shape>,
    /// Spaces pdfium made up from gaps: the page's spaces cannot be trusted to be the PDF's own.
    pub guessed_spaces: usize,
    /// The PDF's own spaces were put back from the content stream (crate::pdfspaces).
    pub real_spaces: bool,
}

/// The page's letters with the PDF's own spaces put back where the content stream has them
/// (crate::pdfspaces), or None when the glyph counts disagree and pdfminer should read the page.
fn with_real_spaces(chars: &[Char], hint: &crate::pdfspaces::Hint) -> Option<Vec<Char>> {
    let letters: Vec<&Char> = chars.iter().filter(|c| c.text != " ").collect();
    if letters.len() != hint.glyphs {
        return None;
    }
    let mut out = Vec::with_capacity(letters.len() + hint.spaces_after.len());
    let mut spaces = hint.spaces_after.iter().peekable();
    for (i, letter) in letters.iter().enumerate() {
        let mut count = 0;
        while spaces.next_if(|&&at| at == i).is_some() {
            count += 1;
        }
        if let Some(previous) = out.last().filter(|_| count > 0) {
            let run = spaces_between(previous, letter, count);
            out.extend(run);
        }
        // pdfminer's right edge: the glyph's advance from the font's widths, not pdfium's glyph box.
        let x1 = hint.advances.as_ref().and_then(|a| a.get(i)).map_or(letter.x1, |em| letter.x0 + em * letter.size);
        out.push(Char { text: letter.text.clone(), fontname: letter.fontname.clone(), x1, ..**letter });
    }
    let trailing = spaces.count();
    if let Some(previous) = out.last().filter(|_| trailing > 0) {
        let run = spaces_between(previous, previous, trailing);
        out.extend(run);
    }
    Some(out)
}

/// `count` space glyphs after `previous`, sharing the gap to the next letter on the line (several
/// spaces in a row must stay before that letter), else a quarter em each.
fn spaces_between(previous: &Char, next: &Char, count: usize) -> Vec<Char> {
    let same_line = (next.bottom - previous.bottom).abs() < 0.5 * previous.size.max(1.0);
    let step =
        if same_line && next.x0 > previous.x1 { (next.x0 - previous.x1) / count as f32 } else { 0.25 * previous.size };
    (0..count)
        .map(|k| {
            let x0 = previous.x1 + step * k as f32;
            Char { text: " ".to_string(), x0, x1: x0 + step, fontname: previous.fontname.clone(), ..*previous }
        })
        .collect()
}

/// Nested forms deeper than this are not looked into (a real page has two or three levels).
const MAX_FORM_DEPTH: usize = 8;

/// pdfium is one library per process and not safe to call from two threads at once.
static PDFIUM: OnceLock<Mutex<Pdfium>> = OnceLock::new();

fn pdfium(library: &Path) -> Result<&'static Mutex<Pdfium>, String> {
    if let Some(found) = PDFIUM.get() {
        return Ok(found);
    }
    let bindings = Pdfium::bind_to_library(library).map_err(|err| format!("pdfium tidak bisa dimuat: {err}"))?;
    Ok(PDFIUM.get_or_init(|| Mutex::new(Pdfium::new(bindings))))
}

pub fn pages(library: &Path, data: &[u8]) -> Result<Vec<Page>, String> {
    let engine = pdfium(library)?.lock().map_err(|_| "pdfium terkunci".to_string())?;
    let document = engine.load_pdf_from_byte_slice(data, None).map_err(|err| format!("PDF tidak terbaca: {err}"))?;
    let mut hints = crate::pdfspaces::hints(data).into_iter();
    let mut out = Vec::new();
    for page in document.pages().iter() {
        let hint = hints.next().flatten();
        let height = page.height().value;
        let width = page.width().value;
        let mut chars: Vec<Char> = Vec::new();
        let mut guessed_spaces = 0;
        if let Ok(text) = page.text() {
            for ch in text.chars().iter() {
                let Some(letter) = ch.unicode_char() else { continue };
                // pdfium marks a hyphen that ends a line as U+0002; the PDF (and pdfminer) has a hyphen.
                let letter = if letter == '\u{2}' { '-' } else { letter };
                let Ok(bounds) = ch.loose_bounds() else { continue };
                if ch.is_generated().unwrap_or(false) {
                    // A space pdfium made up from a gap. It also drops real space glyphs and re-places
                    // them this way, sometimes where none was and not always where one was, so a page
                    // with any of them is counted and left to pdfminer (brain/utils/pdf_native.py).
                    guessed_spaces += usize::from(letter == ' ');
                    continue;
                }
                let size = ch.scaled_font_size().value;
                // pdfminer's box: from the baseline plus the font's descent, exactly one font size tall.
                let descent = ch
                    .text_object()
                    .ok()
                    .and_then(|object| object.font().descent(PdfPoints::new(size)).ok())
                    .map_or(0.0, |d| d.value);
                let y0 = ch.origin_y().map_or(bounds.bottom().value, |y| y.value + descent);
                // x from the glyph's origin, as pdfminer has it; the loose box of a glyph set with
                // extra spacing starts at the previous glyph. The width is the box's.
                let width = bounds.right().value - bounds.left().value;
                let x0 = ch.origin_x().map_or(bounds.left().value, |x| x.value);
                // One glyph mapped to several letters (the ligature "fi"): pdfium gives each letter the
                // glyph's origin, pdfminer gives one character "fi". Joined, as pdfminer has it.
                if let Some(last) = chars.last_mut().filter(|last: &&mut Char| {
                    !letter.is_whitespace() && (last.x0 - x0).abs() < 0.01 && (last.bottom - (height - y0)).abs() < 0.01
                }) {
                    last.text.push(letter);
                    last.x1 = last.x1.max(x0 + width);
                    continue;
                }
                chars.push(Char {
                    text: letter.to_string(),
                    x0,
                    x1: x0 + width,
                    top: height - (y0 + size),
                    bottom: height - y0,
                    size,
                    fontname: ch.font_name(),
                    upright: ch.angle_degrees().map_or(true, |a| a.abs() < 0.01 || (a - 360.0).abs() < 0.01),
                });
            }
        }
        let mut shapes = Vec::new();
        for object in page.objects().iter() {
            collect_shapes(&object, &[], height, 0, &mut shapes);
        }
        let mut real_spaces = false;
        if let Some(placed) = hint.and_then(|hint| with_real_spaces(&chars, &hint)) {
            chars = placed;
            real_spaces = true;
        }
        out.push(Page { width, height, chars, shapes, guessed_spaces, real_spaces });
    }
    Ok(out)
}

/// The paths of one page object, and of every object inside a form, in page coordinates.
fn collect_shapes(object: &PdfPageObject, outer: &[PdfMatrix], height: f32, depth: usize, out: &mut Vec<Shape>) {
    if let Some(form) = object.as_x_object_form_object() {
        if depth >= MAX_FORM_DEPTH {
            return;
        }
        let mut chain = outer.to_vec();
        if let Ok(matrix) = form.matrix() {
            chain.insert(0, matrix); // applied after the child's own matrix
        }
        for child in form.iter() {
            collect_shapes(&child, &chain, height, depth + 1, out);
        }
        return;
    }
    let Some(path) = object.as_path_object() else { return };
    let own = path.matrix().ok();
    let place = |x: f32, y: f32| -> (f32, f32) {
        let (mut x, mut y) = (PdfPoints::new(x), PdfPoints::new(y));
        for matrix in own.iter().chain(outer.iter().rev()) {
            (x, y) = matrix.apply_to_points(x, y);
        }
        (round(x.value), round(height - y.value))
    };
    let stroke = path.is_stroked().unwrap_or(false);
    let fill = path.fill_mode().is_ok_and(|mode| !matches!(mode, PdfPathFillMode::None));
    let linewidth = path.stroke_width().map_or(0.0, |w| w.value);
    let mut piece: Vec<(f32, f32)> = Vec::new();
    let mut curved = false;
    let mut closed = false;
    let mut flush = |piece: &mut Vec<(f32, f32)>, curved: bool, closed: bool| {
        if piece.len() >= 2 {
            if closed && piece.first() != piece.last() {
                piece.push(piece[0]);
            }
            let kind = if curved {
                "curve"
            } else if piece.len() == 2 {
                "line"
            } else if is_rect(piece) {
                "rect"
            } else {
                "curve"
            };
            out.push(Shape { kind, pts: std::mem::take(piece), linewidth, stroke, fill });
        }
        piece.clear();
    };
    for segment in path.segments().iter() {
        let (x, y) = segment.point();
        let point = place(x.value, y.value);
        match segment.segment_type() {
            PdfPathSegmentType::MoveTo => {
                flush(&mut piece, curved, closed);
                curved = false;
                closed = false;
                piece.push(point);
            }
            PdfPathSegmentType::BezierTo => {
                curved = true;
                piece.push(point);
            }
            _ => piece.push(point),
        }
        closed |= segment.is_close();
    }
    flush(&mut piece, curved, closed);
}

/// Four corners (a fifth closing the box) joined by horizontal and vertical sides only.
fn is_rect(pts: &[(f32, f32)]) -> bool {
    let corners = if pts.len() == 5 && pts[0] == pts[4] { &pts[..4] } else { pts };
    corners.len() == 4
        && (0..4).all(|i| {
            let (a, b) = (corners[i], corners[(i + 1) % 4]);
            a.0 == b.0 || a.1 == b.1
        })
}

/// A thousandth of a point: enough, and equal sides then compare equal.
fn round(value: f32) -> f32 {
    (value * 1000.0).round() / 1000.0
}

/// text, x0, x1, top, bottom, size, font index, upright
pub type CompactChar<'a> = (&'a str, f32, f32, f32, f32, f32, usize, bool);

/// A page as the worker sends it: characters as arrays and font names once, so a 100-page book is a
/// few megabytes of JSON instead of tens.
#[derive(Serialize)]
pub struct CompactPage<'a> {
    pub width: f32,
    pub height: f32,
    pub fonts: Vec<&'a str>,
    pub chars: Vec<CompactChar<'a>>,
    pub shapes: &'a [Shape],
    pub guessed_spaces: usize,
    /// The PDF's own spaces were put back from the content stream (crate::pdfspaces).
    pub real_spaces: bool,
}

pub fn compact(page: &Page) -> CompactPage<'_> {
    let mut fonts: Vec<&str> = Vec::new();
    let mut index: std::collections::HashMap<&str, usize> = std::collections::HashMap::new();
    let chars = page
        .chars
        .iter()
        .map(|c| {
            let font = *index.entry(c.fontname.as_str()).or_insert_with(|| {
                fonts.push(c.fontname.as_str());
                fonts.len() - 1
            });
            (c.text.as_str(), c.x0, c.x1, c.top, c.bottom, c.size, font, c.upright)
        })
        .collect();
    CompactPage {
        width: page.width,
        height: page.height,
        fonts,
        chars,
        shapes: &page.shapes,
        guessed_spaces: page.guessed_spaces,
        real_spaces: page.real_spaces,
    }
}
