//! A PDF's text from A to Z in Rust: the content streams read the way pdfminer reads them, then
//! pdfplumber's words, lines and tables, then the page blocks brain/utils/extract.py writes. The
//! answer is meant to be the one Python gives, to the character; a page this code cannot promise
//! that for (a turned page, a Chinese, Japanese or Korean font without its own map, a broken
//! stream) comes back as None, and Python reads it with pdfminer.
//!
//! Python still adds the images and decides when a page is a scan.

mod doc;
mod font;
mod interp;
mod lex;
mod page;
mod plumber;

use std::cell::RefCell;
use std::collections::HashMap;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::rc::Rc;

use doc::{Doc, PageRef, Refused};
use lex::Obj;

/// The blocks of every page, or None for a page left to Python. Err when the whole document is.
pub fn pages(data: &[u8]) -> Result<Vec<Option<Vec<String>>>, Refused> {
    let doc = Doc::open(data)?;
    let found = doc.pages()?;
    let fonts = RefCell::new(HashMap::new());
    Ok(found
        .iter()
        .map(|page| {
            // A bug here must cost one page, not the worker.
            match catch_unwind(AssertUnwindSafe(|| read_page(&doc, &fonts, page).and_then(page::blocks))) {
                Ok(Ok(blocks)) => Some(blocks),
                Ok(Err(_)) | Err(_) => None,
            }
        })
        .collect())
}

/// The numbers of a box (`parse_rect` of resolved values), or None.
fn rect(doc: &Doc<'_>, value: Option<&Obj>) -> Option<[f64; 4]> {
    let value = doc.resolve(value?);
    let Obj::Array(items) = &*value else { return None };
    if items.len() != 4 {
        return None;
    }
    let mut out = [0.0; 4];
    for (slot, item) in out.iter_mut().zip(items) {
        *slot = doc.resolve(item).number()?;
    }
    Some(out)
}

fn read_page(
    doc: &Doc<'_>,
    fonts: &RefCell<HashMap<u32, Rc<font::Font>>>,
    page: &PageRef,
) -> Result<plumber::Page, Refused> {
    let attrs = &page.attrs;
    if let Some(rotate) = attrs.get(b"Rotate") {
        let turned = doc.resolve(rotate).number().ok_or("Rotate bukan angka")?;
        if turned.rem_euclid(360.0) != 0.0 {
            return Err("halaman diputar".into());
        }
    }
    let mediabox = rect(doc, attrs.get(b"MediaBox")).ok_or("MediaBox tidak terbaca")?;
    if mediabox[0] > mediabox[2] || mediabox[1] > mediabox[3] {
        return Err("MediaBox terbalik".into());
    }
    let resources = match attrs.get(b"Resources") {
        Some(value) => (*doc.resolve(value)).clone(),
        None => Obj::Dict(Vec::new()),
    };
    let contents: Vec<Obj> = match attrs.get(b"Contents") {
        None => Vec::new(),
        Some(value) => match &*doc.resolve(value) {
            Obj::Array(items) => items.clone(),
            _ => vec![value.clone()],
        },
    };
    let device = interp::Device::new(doc, fonts);
    device.run_page(&resources, &contents, mediabox)?;
    let layout = device.layout.into_inner();
    plumber::Page::new(&layout, &plumber::Geometry::new(mediabox))
}
