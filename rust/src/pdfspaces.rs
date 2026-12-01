//! Where a PDF's own space glyphs are, read from the page's content stream (lopdf).
//!
//! pdfium's text API drops real space glyphs in many PDFs and guesses spaces from gaps instead, which
//! glued words together ("AgenAIberbahasa") or split them. pdfminer, which pdfplumber reads, keeps
//! every glyph. So the worker walks the content stream the way pdfminer does (text operators, forms),
//! counts the glyphs each string shows, and notes after how many non-space glyphs each space comes.
//! When that count equals the letters pdfium reported, the spaces are put back between them; when it
//! does not, the page is left to pdfminer (brain/utils/pdf_native.py).

use std::collections::{BTreeMap, HashMap, HashSet};

use lopdf::content::Content;
use lopdf::{Dictionary, Document, Object};

/// Where the spaces go on one page: `spaces_after[i]` non-space glyphs come before space `i`.
pub struct Hint {
    pub glyphs: usize,
    pub spaces_after: Vec<usize>,
    /// Each non-space glyph's advance in em (width / 1000, times Tz), when every font on the page has
    /// a width table: pdfminer's right edge is x0 plus this times the size, not the glyph's box.
    pub advances: Option<Vec<f32>>,
}

/// How a font's codes are cut and which of them are spaces. None: a font this cannot read safely.
struct FontSpaces {
    width: usize,
    spaces: HashSet<u32>,
    /// Advance per code in 1/1000 em, and the one for codes not listed.
    advances: Option<(HashMap<u32, f32>, f32)>,
}

const MAX_DEPTH: usize = 8;

/// One hint per page, in page order; None for a page whose text could not be followed.
pub fn hints(data: &[u8]) -> Vec<Option<Hint>> {
    let Ok(doc) = Document::load_mem(data) else { return Vec::new() };
    doc.get_pages()
        .values()
        .map(|&page| {
            let fonts = doc.get_page_fonts(page).ok()?;
            let content = doc.get_page_content(page).ok()?;
            let xobjects = page_xobjects(&doc, page);
            let hint = Hint { glyphs: 0, spaces_after: Vec::new(), advances: Some(Vec::new()) };
            let mut walk = Walk { doc: &doc, scaling: 1.0, hint };
            walk.content(&content, &fonts, &xobjects, 0)?;
            Some(walk.hint)
        })
        .collect()
}

/// The page's XObjects by name (streams are always indirect objects).
fn page_xobjects(doc: &Document, page: lopdf::ObjectId) -> BTreeMap<Vec<u8>, lopdf::ObjectId> {
    let mut found = BTreeMap::new();
    if let Ok((own, inherited)) = doc.get_page_resources(page) {
        let dicts = own.into_iter().chain(inherited.iter().filter_map(|id| doc.get_dictionary(*id).ok()));
        for resources in dicts {
            if let Some(xobjects) = resolve(doc, resources.get(b"XObject").ok()).and_then(|o| o.as_dict().ok()) {
                for (name, object) in xobjects.iter() {
                    if let Object::Reference(id) = object {
                        found.entry(name.clone()).or_insert(*id);
                    }
                }
            }
        }
    }
    found
}

fn resolve<'a>(doc: &'a Document, object: Option<&'a Object>) -> Option<&'a Object> {
    let object = object?;
    match object {
        Object::Reference(id) => doc.get_object(*id).ok(),
        other => Some(other),
    }
}

struct Walk<'a> {
    doc: &'a Document,
    /// Tz / 100.
    scaling: f32,
    hint: Hint,
}

impl<'a> Walk<'a> {
    fn content(
        &mut self,
        data: &[u8],
        fonts: &BTreeMap<Vec<u8>, &'a Dictionary>,
        xobjects: &BTreeMap<Vec<u8>, lopdf::ObjectId>,
        depth: usize,
    ) -> Option<()> {
        let content = Content::decode(data).ok()?;
        let mut cache: BTreeMap<Vec<u8>, Option<FontSpaces>> = BTreeMap::new();
        let mut current: Option<Vec<u8>> = None;
        for op in &content.operations {
            match op.operator.as_str() {
                "Tz" => self.scaling = op.operands.first().and_then(number).unwrap_or(100.0) / 100.0,
                "Tf" => current = op.operands.first().and_then(|o| o.as_name().ok()).map(<[u8]>::to_vec),
                "Tj" | "'" | "\"" | "TJ" => {
                    let name = current.as_ref()?;
                    let font = cache.entry(name.clone()).or_insert_with(|| fonts.get(name).and_then(|f| self.font(f)));
                    let font = font.as_ref()?;
                    for operand in &op.operands {
                        match operand {
                            Object::String(bytes, _) => self.show(font, bytes),
                            Object::Array(items) => {
                                for item in items {
                                    if let Object::String(bytes, _) = item {
                                        self.show(font, bytes);
                                    }
                                }
                            }
                            _ => {}
                        }
                    }
                }
                "Do" if depth < MAX_DEPTH => {
                    let name = op.operands.first().and_then(|o| o.as_name().ok())?;
                    let Some(stream) = xobjects
                        .get(name)
                        .and_then(|id| self.doc.get_object(*id).ok())
                        .and_then(|o| o.as_stream().ok())
                    else {
                        continue;
                    };
                    if stream.dict.get(b"Subtype").and_then(Object::as_name).ok() != Some(b"Form".as_slice()) {
                        continue;
                    }
                    let inner = stream.decompressed_content().ok().unwrap_or_else(|| stream.content.clone());
                    let resources =
                        resolve(self.doc, stream.dict.get(b"Resources").ok()).and_then(|o| o.as_dict().ok());
                    let mut form_fonts = fonts.clone();
                    let mut form_xobjects = xobjects.clone();
                    if let Some(resources) = resources {
                        if let Some(own) = resolve(self.doc, resources.get(b"Font").ok()).and_then(|o| o.as_dict().ok())
                        {
                            for (key, value) in own.iter() {
                                if let Some(dict) = resolve(self.doc, Some(value)).and_then(|o| o.as_dict().ok()) {
                                    form_fonts.insert(key.clone(), dict);
                                }
                            }
                        }
                        if let Some(own) =
                            resolve(self.doc, resources.get(b"XObject").ok()).and_then(|o| o.as_dict().ok())
                        {
                            for (key, value) in own.iter() {
                                if let Object::Reference(id) = value {
                                    form_xobjects.insert(key.clone(), *id);
                                }
                            }
                        }
                    }
                    self.content(&inner, &form_fonts, &form_xobjects, depth + 1)?;
                }
                _ => {}
            }
        }
        Some(())
    }

    fn show(&mut self, font: &FontSpaces, bytes: &[u8]) {
        for code in bytes.chunks(font.width) {
            let value = code.iter().fold(0u32, |acc, &b| (acc << 8) | b as u32);
            if font.spaces.contains(&value) {
                self.hint.spaces_after.push(self.hint.glyphs);
            } else {
                self.hint.glyphs += 1;
                let advance = font.advances.as_ref().map(|(table, missing)| *table.get(&value).unwrap_or(missing));
                match (self.hint.advances.as_mut(), advance) {
                    (Some(list), Some(width)) => list.push(width / 1000.0 * self.scaling),
                    _ => self.hint.advances = None,
                }
            }
        }
    }

    fn font(&self, font: &Dictionary) -> Option<FontSpaces> {
        let subtype = font.get(b"Subtype").and_then(Object::as_name).ok()?;
        let to_unicode = resolve(self.doc, font.get(b"ToUnicode").ok())
            .and_then(|o| o.as_stream().ok())
            .and_then(|s| s.decompressed_content().ok().or_else(|| Some(s.content.clone())));
        match subtype {
            b"Type0" => {
                // Two-byte codes only (Identity-H/V); other CMaps cut codes by ranges: pdfminer reads those.
                let encoding = font.get(b"Encoding").and_then(Object::as_name).ok()?;
                if encoding != b"Identity-H" && encoding != b"Identity-V" {
                    return None;
                }
                Some(FontSpaces { width: 2, spaces: unicode_spaces(&to_unicode?, 2)?, advances: self.cid_widths(font) })
            }
            b"Type1" | b"TrueType" | b"MMType1" => {
                let spaces = match to_unicode {
                    Some(cmap) => unicode_spaces(&cmap, 1)?,
                    None => self.encoding_spaces(font),
                };
                Some(FontSpaces { width: 1, spaces, advances: self.simple_widths(font) })
            }
            _ => None, // Type3 and anything else
        }
    }

    /// FirstChar and Widths, and the descriptor's MissingWidth, as pdfminer reads a simple font.
    fn simple_widths(&self, font: &Dictionary) -> Option<(HashMap<u32, f32>, f32)> {
        let first = font.get(b"FirstChar").ok().and_then(number)? as u32;
        let widths = resolve(self.doc, font.get(b"Widths").ok())?.as_array().ok()?;
        let table = widths
            .iter()
            .enumerate()
            .filter_map(|(i, w)| Some((first + i as u32, number(resolve(self.doc, Some(w))?)?)))
            .collect();
        let missing = resolve(self.doc, font.get(b"FontDescriptor").ok())
            .and_then(|o| o.as_dict().ok())
            .and_then(|d| d.get(b"MissingWidth").ok())
            .and_then(number)
            .unwrap_or(0.0);
        Some((table, missing))
    }

    /// The descendant font's W array and DW (1000 when absent), as pdfminer reads a CID font.
    fn cid_widths(&self, font: &Dictionary) -> Option<(HashMap<u32, f32>, f32)> {
        let first = resolve(self.doc, font.get(b"DescendantFonts").ok())?.as_array().ok()?.first()?;
        let descendant = resolve(self.doc, Some(first))?.as_dict().ok()?;
        let default = descendant.get(b"DW").ok().and_then(number).unwrap_or(1000.0);
        let mut table = HashMap::new();
        if let Some(w) = resolve(self.doc, descendant.get(b"W").ok()).and_then(|o| o.as_array().ok()) {
            let items: Vec<&Object> = w.iter().filter_map(|o| resolve(self.doc, Some(o))).collect();
            let mut i = 0;
            while i < items.len() {
                let start = number(items[i])? as u32;
                match items.get(i + 1)? {
                    Object::Array(list) => {
                        for (k, value) in list.iter().enumerate() {
                            table.insert(start + k as u32, number(resolve(self.doc, Some(value))?)?);
                        }
                        i += 2;
                    }
                    end => {
                        let (end, value) = (number(end)? as u32, number(items.get(i + 2)?)?);
                        for code in start..=end.min(start + 65_535) {
                            table.insert(code, value);
                        }
                        i += 3;
                    }
                }
            }
        }
        Some((table, default))
    }

    /// Codes a simple font without ToUnicode draws a space with: 32, unless Differences renames it, and
    /// any code Differences names `space`.
    fn encoding_spaces(&self, font: &Dictionary) -> HashSet<u32> {
        let mut spaces: HashSet<u32> = HashSet::from([32]);
        let Some(differences) = resolve(self.doc, font.get(b"Encoding").ok())
            .and_then(|o| o.as_dict().ok())
            .and_then(|d| resolve(self.doc, d.get(b"Differences").ok()))
            .and_then(|o| o.as_array().ok())
        else {
            return spaces;
        };
        let mut code = 0u32;
        for item in differences {
            match item {
                Object::Integer(n) => code = *n as u32,
                Object::Name(name) => {
                    if name == b"space" {
                        spaces.insert(code);
                    } else {
                        spaces.remove(&code);
                    }
                    code += 1;
                }
                _ => {}
            }
        }
        spaces
    }
}

fn number(object: &Object) -> Option<f32> {
    object.as_float().ok().or_else(|| object.as_i64().ok().map(|n| n as f32))
}

/// Codes a ToUnicode CMap maps to U+0020, for codes `width` bytes long. None: a CMap this cannot read.
fn unicode_spaces(cmap: &[u8], width: usize) -> Option<HashSet<u32>> {
    let text = String::from_utf8_lossy(cmap);
    let mut spaces = HashSet::new();
    let hex = |token: &str| -> Option<(u32, usize)> {
        let inner = token.strip_prefix('<')?.strip_suffix('>')?;
        Some((u32::from_str_radix(inner, 16).ok()?, inner.len() / 2))
    };
    let mut section = "";
    let tokens: Vec<String> = text
        .replace('<', " <")
        .replace('>', "> ")
        .replace('[', " [ ")
        .replace(']', " ] ")
        .split_whitespace()
        .map(str::to_string)
        .collect();
    let mut i = 0;
    while i < tokens.len() {
        let token = tokens[i].as_str();
        match token {
            "beginbfchar" | "beginbfrange" | "begincodespacerange" => section = token,
            "endbfchar" | "endbfrange" | "endcodespacerange" => section = "",
            _ if section == "beginbfchar" => {
                let (code, size) = hex(token)?;
                let (target, _) = hex(tokens.get(i + 1)?)?;
                if size != width {
                    return None;
                }
                if target == 0x20 {
                    spaces.insert(code);
                }
                i += 2;
                continue;
            }
            _ if section == "beginbfrange" => {
                let (low, size) = hex(token)?;
                let (high, _) = hex(tokens.get(i + 1)?)?;
                if size != width {
                    return None;
                }
                if tokens.get(i + 2)? == "[" {
                    let mut j = i + 3;
                    let mut code = low;
                    while tokens.get(j)? != "]" {
                        if hex(&tokens[j])?.0 == 0x20 {
                            spaces.insert(code);
                        }
                        code += 1;
                        j += 1;
                    }
                    i = j + 1;
                    continue;
                }
                let (start, _) = hex(tokens.get(i + 2)?)?;
                if start <= 0x20 && 0x20 - start <= high.saturating_sub(low) {
                    spaces.insert(low + (0x20 - start));
                }
                i += 3;
                continue;
            }
            _ => {}
        }
        i += 1;
    }
    Some(spaces)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_tounicode_cmap_gives_its_space_codes() {
        let cmap =
            b"begincmap 2 beginbfchar <0003> <0020> <0004> <0041> endbfchar 1 beginbfrange <0010> <0012> <001F> \
                     <0020> <0021> [<0061> <0020>] endbfrange endcmap";
        let spaces = unicode_spaces(cmap, 2).unwrap();
        assert_eq!(spaces, HashSet::from([3, 0x11, 0x21]));
        assert!(unicode_spaces(b"beginbfchar <03> <0020> endbfchar", 2).is_none(), "one-byte codes in a two-byte font");
    }
}
