//! A PDF's objects and pages as pdfminer sees them (pdfminer/pdfparser.py, pdfdocument.py,
//! pdfpage.py).
//!
//! lopdf finds the objects (cross-reference tables and streams) and decodes stream data, but its
//! numbers are 32-bit floats; pdfminer's are 64-bit, and pdfplumber compares positions exactly. So
//! every object is parsed again here from the file's own bytes with the pdfminer tokenizer.

use std::cell::RefCell;
use std::collections::{HashMap, HashSet};
use std::ops::Deref;
use std::rc::Rc;

use lopdf::xref::XrefEntry;

use super::lex::{Builder, Built, Lexer, Obj, Tok};

/// Why a document is left to Python.
pub type Refused = String;

pub struct Doc<'a> {
    data: &'a [u8],
    lopdf: lopdf::Document,
    cache: RefCell<HashMap<u32, Rc<Obj>>>,
    streams: RefCell<HashMap<u32, Rc<Vec<u8>>>>,
    /// Objects being parsed now: an object stream that holds itself, directly or not, ends here.
    loading: RefCell<HashSet<u32>>,
}

/// An object found by resolving a reference, or the object itself.
pub enum Res<'a> {
    Here(&'a Obj),
    Loaded(Rc<Obj>),
}

impl Deref for Res<'_> {
    type Target = Obj;
    fn deref(&self) -> &Obj {
        match self {
            Res::Here(obj) => obj,
            Res::Loaded(obj) => obj,
        }
    }
}

static NULL: Obj = Obj::Null;

/// One page: its object number and its attributes with the inherited ones filled in.
pub struct PageRef {
    pub attrs: Obj,
}

impl<'a> Doc<'a> {
    pub fn open(data: &'a [u8]) -> Result<Self, Refused> {
        let lopdf = lopdf::Document::load_mem(data).map_err(|err| format!("lopdf: {err}"))?;
        if lopdf.is_encrypted() || lopdf.trailer.get(b"Encrypt").is_ok() {
            return Err("PDF terenkripsi".into());
        }
        Ok(Doc { data, lopdf, cache: RefCell::default(), streams: RefCell::default(), loading: RefCell::default() })
    }

    /// `resolve1`: follow references; a missing object is null.
    pub fn resolve<'b>(&'b self, obj: &'b Obj) -> Res<'b> {
        let mut current = Res::Here(obj);
        for _ in 0..32 {
            let Obj::Ref(id) = &*current else { return current };
            current = match self.object(*id) {
                Some(found) => Res::Loaded(found),
                None => Res::Here(&NULL),
            };
        }
        Res::Here(&NULL)
    }

    /// `resolve1(d.get(key))`.
    pub fn get<'b>(&'b self, dict: &'b Obj, key: &[u8]) -> Option<Res<'b>> {
        dict.get(key).map(|value| self.resolve(value))
    }

    /// An indirect object, parsed from the file.
    pub fn object(&self, id: u32) -> Option<Rc<Obj>> {
        if let Some(found) = self.cache.borrow().get(&id) {
            return Some(found.clone());
        }
        if !self.loading.borrow_mut().insert(id) {
            return None;
        }
        let parsed = self.parse_object(id).map(Rc::new);
        self.loading.borrow_mut().remove(&id);
        let parsed = parsed?;
        self.cache.borrow_mut().insert(id, parsed.clone());
        Some(parsed)
    }

    fn parse_object(&self, id: u32) -> Option<Obj> {
        match self.lopdf.reference_table.get(id)? {
            XrefEntry::Normal { offset, .. } => {
                let mut lexer = Lexer::new(self.data);
                lexer.pos = *offset as usize;
                // "12 0 obj"
                for _ in 0..3 {
                    lexer.next().ok()??;
                }
                let value = read_value(&mut lexer)?;
                if let Obj::Dict(_) = value
                    && let Ok(Some((_, Tok::Kw(word)))) = lexer.next()
                    && word == b"stream"
                {
                    return Some(Obj::Stream(Box::new(value), id));
                }
                Some(value)
            }
            XrefEntry::Compressed { container, index } => {
                let data = self.stream_data_of(*container)?;
                let holder = self.object(*container)?;
                let first = holder.get(b"First")?.int()? as usize;
                let count = holder.get(b"N")?.int()? as usize;
                let mut header = Lexer::new(&data);
                let mut pairs = Vec::new();
                for _ in 0..count * 2 {
                    match header.next().ok()?? {
                        (_, Tok::Int(v)) => pairs.push(v),
                        _ => return None,
                    }
                }
                let at = *pairs.get(*index as usize * 2 + 1)? as usize;
                let mut lexer = Lexer::new(&data);
                lexer.pos = first + at;
                read_value(&mut lexer)
            }
            _ => None,
        }
    }

    /// A stream's decoded data (`PDFStream.get_data`), or None when a filter is not one lopdf decodes.
    pub fn stream_data(&self, stream: &Obj) -> Option<Rc<Vec<u8>>> {
        match stream {
            Obj::Stream(_, id) => self.stream_data_of(*id),
            _ => None,
        }
    }

    fn stream_data_of(&self, id: u32) -> Option<Rc<Vec<u8>>> {
        if let Some(found) = self.streams.borrow().get(&id) {
            return Some(found.clone());
        }
        let generation = match self.lopdf.reference_table.get(id)? {
            XrefEntry::Normal { generation, .. } => *generation,
            _ => 0,
        };
        let lopdf::Object::Stream(stream) = self.lopdf.get_object((id, generation)).ok()? else { return None };
        let data = if stream.dict.get(b"Filter").is_err() {
            stream.content.clone()
        } else {
            stream.decompressed_content().ok()?
        };
        let data = Rc::new(data);
        self.streams.borrow_mut().insert(id, data.clone());
        Some(data)
    }

    /// The pages in order (`PDFPage.create_pages`): a depth-first walk of the page tree from the
    /// catalog, each page given the attributes it inherits.
    pub fn pages(&self) -> Result<Vec<PageRef>, Refused> {
        let root = match self.lopdf.trailer.get(b"Root") {
            Ok(lopdf::Object::Reference((id, _))) => *id,
            _ => return Err("tanpa katalog".into()),
        };
        let catalog = self.object(root).ok_or("katalog tidak terbaca")?;
        let pages_root = catalog.get(b"Pages").ok_or("tanpa /Pages")?;
        let mut found = Vec::new();
        let mut visited = HashSet::new();
        self.walk(pages_root, &catalog, &mut visited, &mut found, 0);
        if found.is_empty() {
            return Err("pohon halaman kosong".into());
        }
        Ok(found)
    }

    fn walk(&self, node: &Obj, parent: &Obj, visited: &mut HashSet<u32>, out: &mut Vec<PageRef>, depth: usize) {
        if depth > 64 {
            return;
        }
        let Obj::Ref(id) = node else { return };
        if !visited.insert(*id) {
            return;
        }
        let resolved = self.resolve(node);
        let Obj::Dict(own) = &*resolved else { return };
        let mut attrs = own.clone();
        for (key, value) in parent.entries() {
            let inheritable = matches!(key.as_slice(), b"Resources" | b"MediaBox" | b"CropBox" | b"Rotate");
            if inheritable && !attrs.iter().any(|(k, _)| k == key) {
                attrs.push((key.clone(), value.clone()));
            }
        }
        let attrs = Obj::Dict(attrs);
        let kind = attrs.get(b"Type").or_else(|| attrs.get(b"type")).and_then(|t| t.name().map(<[u8]>::to_vec));
        match kind.as_deref() {
            Some(b"Pages") if attrs.get(b"Kids").is_some() => {
                let kids = match &*self.resolve(attrs.get(b"Kids").unwrap_or(&NULL)) {
                    Obj::Array(items) => items.clone(),
                    _ => Vec::new(),
                };
                for kid in &kids {
                    self.walk(kid, &attrs, visited, out, depth + 1);
                }
            }
            Some(b"Page") => out.push(PageRef { attrs }),
            _ => {}
        }
    }
}

/// One object from the tokens (`PDFParser`): `R` makes a reference, `null` a null.
fn read_value(lexer: &mut Lexer<'_>) -> Option<Obj> {
    let mut builder = Builder::default();
    loop {
        let (_, tok) = lexer.next().ok()??;
        if builder.depth() == 0
            && let Tok::Int(id) = tok
        {
            // "12 0 R" at the top: a reference, else the number itself.
            let save = lexer.pos;
            if let (Ok(Some((_, Tok::Int(_)))), Ok(Some((_, Tok::Kw(word))))) = (lexer.next(), lexer.next())
                && word == b"R"
            {
                return Some(Obj::Ref(id as u32));
            }
            lexer.pos = save;
            return Some(Obj::Int(id));
        }
        match builder.feed(tok).ok()? {
            Built::Pending => {}
            Built::Keyword(word) => match word.as_slice() {
                b"R" => {
                    let pair = builder.pop(2);
                    if let [Obj::Int(id), _] = pair.as_slice() {
                        builder.push(Obj::Ref(*id as u32));
                    }
                }
                b"null" => builder.push(Obj::Null),
                _ if builder.depth() == 0 => return builder.stack.pop(),
                _ => builder.push(Obj::Kw(word)),
            },
        }
        if builder.depth() == 0 && !builder.stack.is_empty() {
            return builder.stack.pop();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn values_keep_full_precision() {
        let mut lexer = Lexer::new(b"<< /MediaBox [0 0 595.276 841.89] /Font 5 0 R /X null >> endobj");
        let value = read_value(&mut lexer).unwrap();
        let Some(Obj::Array(items)) = value.get(b"MediaBox") else { panic!() };
        assert_eq!(items[2], Obj::Real(595.276));
        assert_eq!(value.get(b"Font"), Some(&Obj::Ref(5)));
        assert_eq!(value.get(b"X"), None);
        let mut lexer = Lexer::new(b"12 0 R");
        assert_eq!(read_value(&mut lexer), Some(Obj::Ref(12)));
        let mut lexer = Lexer::new(b"12 endobj");
        assert_eq!(read_value(&mut lexer), Some(Obj::Int(12)));
    }
}
