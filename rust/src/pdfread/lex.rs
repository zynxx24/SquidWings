//! PostScript tokens and objects as pdfminer reads them (pdfminer/psparser.py `PSBaseParser`,
//! `PSStackParser`, and pdfminer/pdfinterp.py `PDFContentParser` for inline images).
//!
//! The quirks are kept on purpose, because pdfplumber sees what pdfminer makes of a stream: a lone
//! `-` is no number, an odd hex digit stands for itself (`<4>` is byte 4), an unknown escape drops
//! the character after the backslash, and an octal escape above 255 stops the page.

/// One object on the operand stack.
#[derive(Clone, Debug, PartialEq)]
pub enum Obj {
    Int(i64),
    Real(f64),
    Bool(bool),
    Name(Vec<u8>),
    Str(Vec<u8>),
    Kw(Vec<u8>),
    Array(Vec<Obj>),
    Dict(Vec<(Vec<u8>, Obj)>),
    /// A `{ ... }` procedure (CMaps, Type 1 font headers).
    Proc(Vec<Obj>),
    /// An inline image (`BI ... ID ... EI`): only its place on the stack matters.
    Inline,
    /// `null` in a document object.
    Null,
    /// `12 0 R`: an indirect object, by number.
    Ref(u32),
    /// A stream: its dictionary (an `Obj::Dict`) and the object it is, for its data.
    Stream(Box<Obj>, u32),
}

impl Obj {
    /// `safe_float`: numbers and booleans, and strings Python's `float()` reads.
    pub fn float(&self) -> Option<f64> {
        match self {
            Obj::Int(v) => Some(*v as f64),
            Obj::Real(v) => Some(*v),
            Obj::Bool(v) => Some(f64::from(u8::from(*v))),
            Obj::Str(bytes) => std::str::from_utf8(bytes).ok()?.trim().parse().ok(),
            _ => None,
        }
    }

    /// `isinstance(x, (int, float))` (a Python bool is an int too).
    pub fn number(&self) -> Option<f64> {
        match self {
            Obj::Int(v) => Some(*v as f64),
            Obj::Real(v) => Some(*v),
            Obj::Bool(v) => Some(f64::from(u8::from(*v))),
            _ => None,
        }
    }

    /// The entries of a dictionary, or of a stream's dictionary (`PDFStream.get`).
    pub fn entries(&self) -> &[(Vec<u8>, Obj)] {
        match self {
            Obj::Dict(entries) => entries,
            Obj::Stream(dict, _) => dict.entries(),
            _ => &[],
        }
    }

    /// `dict.get(key)` on a dictionary or a stream.
    pub fn get(&self, key: &[u8]) -> Option<&Obj> {
        self.entries().iter().find(|(k, _)| k == key).map(|(_, v)| v)
    }

    /// A name's text (`literal_name`).
    pub fn name(&self) -> Option<&[u8]> {
        match self {
            Obj::Name(name) => Some(name),
            _ => None,
        }
    }

    /// `isinstance(x, int)`.
    pub fn int(&self) -> Option<i64> {
        match self {
            Obj::Int(v) => Some(*v),
            Obj::Bool(v) => Some(i64::from(*v)),
            _ => None,
        }
    }
}

/// A token, before arrays and dictionaries are built.
#[derive(Clone, Debug, PartialEq)]
pub enum Tok {
    Int(i64),
    Real(f64),
    Bool(bool),
    Name(Vec<u8>),
    Str(Vec<u8>),
    Kw(Vec<u8>),
}

/// The tokenizer stopped on something pdfminer raises on: the page cannot be read the same way.
#[derive(Debug)]
pub struct Malformed;

fn is_space(c: u8) -> bool {
    matches!(c, b' ' | b'\t' | b'\n' | b'\r' | 0x0b | 0x0c)
}

fn ends_literal(c: u8) -> bool {
    matches!(c, b'#' | b'/' | b'%' | b'[' | b']' | b'(' | b')' | b'<' | b'>' | b'{' | b'}') || is_space(c)
}

fn ends_keyword(c: u8) -> bool {
    ends_literal(c)
}

fn hex_value(c: u8) -> Option<u8> {
    (c as char).to_digit(16).map(|v| v as u8)
}

pub struct Lexer<'a> {
    data: &'a [u8],
    pub pos: usize,
}

impl<'a> Lexer<'a> {
    pub fn new(data: &'a [u8]) -> Self {
        Lexer { data, pos: 0 }
    }

    fn peek(&self) -> Option<u8> {
        self.data.get(self.pos).copied()
    }

    /// The next token with the place it starts, or None at the end.
    pub fn next(&mut self) -> Result<Option<(usize, Tok)>, Malformed> {
        loop {
            while self.peek().is_some_and(is_space) {
                self.pos += 1;
            }
            let Some(c) = self.peek() else { return Ok(None) };
            let start = self.pos;
            self.pos += 1;
            match c {
                b'%' => {
                    while self.peek().is_some_and(|c| c != b'\r' && c != b'\n') {
                        self.pos += 1;
                    }
                }
                b'/' => return Ok(Some((start, Tok::Name(self.literal())))),
                b'-' | b'+' | b'0'..=b'9' => {
                    if let Some(tok) = self.number(c) {
                        return Ok(Some((start, tok)));
                    }
                }
                b'.' => {
                    if let Some(tok) = self.float(vec![b'.']) {
                        return Ok(Some((start, tok)));
                    }
                }
                b'(' => {
                    if let Some(text) = self.string()? {
                        return Ok(Some((start, Tok::Str(text))));
                    }
                }
                b'<' => {
                    if self.peek() == Some(b'<') {
                        self.pos += 1;
                        return Ok(Some((start, Tok::Kw(b"<<".to_vec()))));
                    }
                    if let Some(bytes) = self.hex_string() {
                        return Ok(Some((start, Tok::Str(bytes))));
                    }
                }
                b'>' => {
                    if self.peek() == Some(b'>') {
                        self.pos += 1;
                        return Ok(Some((start, Tok::Kw(b">>".to_vec()))));
                    }
                }
                0 => {}
                c if c.is_ascii_alphabetic() => {
                    let begin = self.pos - 1;
                    while self.peek().is_some_and(|c| !ends_keyword(c)) {
                        self.pos += 1;
                    }
                    let word = &self.data[begin..self.pos];
                    let tok = match word {
                        b"true" => Tok::Bool(true),
                        b"false" => Tok::Bool(false),
                        _ => Tok::Kw(word.to_vec()),
                    };
                    return Ok(Some((start, tok)));
                }
                c => return Ok(Some((start, Tok::Kw(vec![c])))),
            }
        }
    }

    fn literal(&mut self) -> Vec<u8> {
        let mut name = Vec::new();
        while let Some(c) = self.peek() {
            if c == b'#' {
                self.pos += 1;
                let mut hex = Vec::new();
                while hex.len() < 2 {
                    match self.peek().and_then(hex_value) {
                        Some(v) => {
                            hex.push(v);
                            self.pos += 1;
                        }
                        None => break,
                    }
                }
                if !hex.is_empty() {
                    name.push(hex.iter().fold(0u8, |acc, v| acc * 16 + v));
                }
                continue;
            }
            if ends_literal(c) {
                break;
            }
            name.push(c);
            self.pos += 1;
        }
        name
    }

    fn digits(&mut self, into: &mut Vec<u8>) {
        while let Some(c) = self.peek().filter(u8::is_ascii_digit) {
            into.push(c);
            self.pos += 1;
        }
    }

    fn number(&mut self, first: u8) -> Option<Tok> {
        let mut text = vec![first];
        self.digits(&mut text);
        if self.peek() == Some(b'.') {
            self.pos += 1;
            text.push(b'.');
            return self.float(text);
        }
        let text = std::str::from_utf8(&text).ok()?;
        match text.parse::<i64>() {
            Ok(v) => Some(Tok::Int(v)),
            // Python's int() has no limit; a number this long only ever comes back as a float.
            Err(_) => text.parse::<f64>().ok().filter(|_| text.bytes().any(|c| c.is_ascii_digit())).map(Tok::Real),
        }
    }

    fn float(&mut self, mut text: Vec<u8>) -> Option<Tok> {
        self.digits(&mut text);
        let text = std::str::from_utf8(&text).ok()?;
        // float("-.") and float(".") fail in Python, and no token is made.
        if !text.bytes().any(|c| c.is_ascii_digit()) {
            return None;
        }
        text.parse::<f64>().ok().map(Tok::Real)
    }

    /// A `( ... )` string; None when the data ends inside it (pdfminer then drops it).
    fn string(&mut self) -> Result<Option<Vec<u8>>, Malformed> {
        let mut out = Vec::new();
        let mut depth = 1;
        while let Some(c) = self.peek() {
            self.pos += 1;
            match c {
                b'\\' => {
                    let mut octal = 0u32;
                    let mut digits = 0;
                    while digits < 3 {
                        match self.peek() {
                            Some(d @ b'0'..=b'7') => {
                                octal = octal * 8 + u32::from(d - b'0');
                                digits += 1;
                                self.pos += 1;
                            }
                            _ => break,
                        }
                    }
                    if digits > 0 {
                        if octal > 255 {
                            return Err(Malformed); // pdfminer asserts chrcode < 256
                        }
                        out.push(octal as u8);
                        continue;
                    }
                    let Some(e) = self.peek() else { break };
                    self.pos += 1;
                    match e {
                        b'b' => out.push(8),
                        b't' => out.push(9),
                        b'n' => out.push(10),
                        b'f' => out.push(12),
                        b'r' => out.push(13),
                        b'(' | b')' | b'\\' => out.push(e),
                        b'\r' if self.peek() == Some(b'\n') => self.pos += 1,
                        _ => {} // any other character after a backslash is dropped
                    }
                }
                b'(' => {
                    depth += 1;
                    out.push(c);
                }
                b')' => {
                    depth -= 1;
                    if depth == 0 {
                        return Ok(Some(out));
                    }
                    out.push(c);
                }
                _ => out.push(c),
            }
        }
        Ok(None)
    }

    /// A `< ... >` hex string; the `>` is left for the next token, as pdfminer does.
    fn hex_string(&mut self) -> Option<Vec<u8>> {
        let mut digits = Vec::new();
        loop {
            match self.peek() {
                Some(c) if is_space(c) => self.pos += 1,
                Some(c) if hex_value(c).is_some() => {
                    digits.push(c);
                    self.pos += 1;
                }
                Some(_) => break,
                None => return None,
            }
        }
        Some(
            digits
                .chunks(2)
                .map(|pair| pair.iter().fold(0u8, |acc, &c| acc.wrapping_mul(16) + hex_value(c).unwrap_or(0)))
                .collect(),
        )
    }

    /// pdfminer's `get_inline_data`: the image data after `ID`, up to `EI` and a space (or `~>` for
    /// ASCII85). The parser goes on after it.
    pub fn skip_inline(&mut self, id_at: usize, ascii85: bool) -> bool {
        let target: &[u8] = if ascii85 { b"~>" } else { b"EI" };
        let mut at = (id_at + 3).min(self.data.len());
        loop {
            let Some(found) = memchr::memchr(target[0], &self.data[at..]) else {
                self.pos = self.data.len();
                return false;
            };
            // As pdfminer reads it: the byte after the first one must be the second, and the byte
            // after that a space; a byte that fails is used up, so "EEI " is not found.
            let next = at + found + 1;
            match self.data.get(next) {
                Some(&c) if c == target[1] => match self.data.get(next + 1) {
                    Some(&w) if w.is_ascii_whitespace() || w == 0x0b => {
                        self.pos = next + 2;
                        return true;
                    }
                    Some(_) => at = next + 2,
                    None => break,
                },
                Some(_) => at = next + 1,
                None => break,
            }
        }
        self.pos = self.data.len();
        false
    }
}

/// Arrays and dictionaries nested deeper than this are refused (dropping them would overflow the stack).
const MAX_NESTING: usize = 256;

/// Arrays, dictionaries and procedures built from tokens (`PSStackParser.nextobject`). Every other
/// keyword goes back to the caller, which does what its parser's `do_keyword` does with it.
#[derive(Default)]
pub struct Builder {
    context: Vec<(u8, Vec<Obj>)>,
    pub stack: Vec<Obj>,
}

/// What the builder made of one token.
pub enum Built {
    /// Nothing to do yet (a value was pushed, or an array opened or closed).
    Pending,
    /// A keyword, for the caller's `do_keyword`.
    Keyword(Vec<u8>),
}

impl Builder {
    pub fn depth(&self) -> usize {
        self.context.len()
    }

    pub fn open(&mut self, kind: u8) {
        let outer = std::mem::take(&mut self.stack);
        self.context.push((kind, outer));
    }

    /// `end_type`: a mismatched closer is ignored (pdfminer only raises in strict mode).
    pub fn close(&mut self, kind: u8) -> Option<Vec<Obj>> {
        if self.context.last().map(|(k, _)| *k) != Some(kind) {
            return None;
        }
        let (_, outer) = self.context.pop()?;
        Some(std::mem::replace(&mut self.stack, outer))
    }

    pub fn push(&mut self, obj: Obj) {
        self.stack.push(obj);
    }

    /// Feed one token. A dictionary with an odd number of items stops the page, as in pdfminer.
    pub fn feed(&mut self, tok: Tok) -> Result<Built, Malformed> {
        if let Tok::Kw(word) = &tok
            && matches!(word.as_slice(), b"[" | b"<<" | b"{")
            && self.context.len() >= MAX_NESTING
        {
            return Err(Malformed); // nesting this deep is an attack, not a document; Python judges it
        }
        match tok {
            Tok::Int(v) => self.push(Obj::Int(v)),
            Tok::Real(v) => self.push(Obj::Real(v)),
            Tok::Bool(v) => self.push(Obj::Bool(v)),
            Tok::Name(v) => self.push(Obj::Name(v)),
            Tok::Str(v) => self.push(Obj::Str(v)),
            Tok::Kw(word) => match word.as_slice() {
                b"[" => self.open(b'a'),
                b"]" => {
                    if let Some(items) = self.close(b'a') {
                        self.push(Obj::Array(items));
                    }
                }
                b"<<" => self.open(b'd'),
                b">>" => {
                    if let Some(items) = self.close(b'd') {
                        if items.len() % 2 != 0 {
                            return Err(Malformed);
                        }
                        let mut dict: Vec<(Vec<u8>, Obj)> = Vec::new();
                        let mut places: std::collections::HashMap<Vec<u8>, usize> = std::collections::HashMap::new();
                        let mut pairs = items.into_iter();
                        while let (Some(key), Some(value)) = (pairs.next(), pairs.next()) {
                            let key = match key {
                                Obj::Name(name) => name,
                                other => format!("{other:?}").into_bytes(),
                            };
                            if value == Obj::Null {
                                continue; // pdfminer drops keys whose value is null
                            }
                            // a Python dict: a repeated key keeps its first place and its last value
                            match places.get(&key) {
                                Some(&at) => dict[at].1 = value,
                                None => {
                                    places.insert(key.clone(), dict.len());
                                    dict.push((key, value));
                                }
                            }
                        }
                        self.push(Obj::Dict(dict));
                    }
                }
                b"{" => self.open(b'p'),
                b"}" => {
                    if let Some(items) = self.close(b'p') {
                        self.push(Obj::Proc(items));
                    }
                }
                _ => return Ok(Built::Keyword(word)),
            },
        }
        Ok(Built::Pending)
    }

    /// Pop the last `n` objects (fewer if the stack is shorter), as `pop(n)` does.
    pub fn pop(&mut self, n: usize) -> Vec<Obj> {
        let at = self.stack.len().saturating_sub(n);
        self.stack.split_off(at)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tokens(data: &[u8]) -> Vec<Tok> {
        let mut lexer = Lexer::new(data);
        let mut out = Vec::new();
        while let Some((_, tok)) = lexer.next().unwrap() {
            out.push(tok);
        }
        out
    }

    #[test]
    fn dictionaries_keep_the_last_value_and_deep_nesting_is_refused() {
        let mut builder = Builder::default();
        let mut lexer = Lexer::new(b"<< /A 1 /B 2 /A 3 >>");
        while let Some((_, tok)) = lexer.next().unwrap() {
            builder.feed(tok).unwrap();
        }
        assert_eq!(builder.stack, vec![Obj::Dict(vec![(b"A".to_vec(), Obj::Int(3)), (b"B".to_vec(), Obj::Int(2))])]);
        let deep = "[".repeat(MAX_NESTING + 1);
        let mut builder = Builder::default();
        let mut lexer = Lexer::new(deep.as_bytes());
        let mut refused = false;
        while let Some((_, tok)) = lexer.next().unwrap() {
            refused |= builder.feed(tok).is_err();
        }
        assert!(refused);
    }

    #[test]
    fn tokens_follow_pdfminer() {
        assert_eq!(
            tokens(b"/F#311 12 Tf -.5 3. - (a\\(b\\)c\\101\\q) <48 65 6>T*'"),
            vec![
                Tok::Name(b"F11".to_vec()),
                Tok::Int(12),
                Tok::Kw(b"Tf".to_vec()),
                Tok::Real(-0.5),
                Tok::Real(3.0),
                Tok::Str(b"a(b)cA".to_vec()),
                Tok::Str(vec![0x48, 0x65, 6]),
                Tok::Kw(b"T*'".to_vec()), // pdfminer reads a keyword up to a delimiter
            ]
        );
        assert_eq!(
            tokens(b"[1 2]<<>>true%c\nET"),
            vec![
                Tok::Kw(b"[".to_vec()),
                Tok::Int(1),
                Tok::Int(2),
                Tok::Kw(b"]".to_vec()),
                Tok::Kw(b"<<".to_vec()),
                Tok::Kw(b">>".to_vec()),
                Tok::Bool(true),
                Tok::Kw(b"ET".to_vec()),
            ]
        );
    }

    #[test]
    fn an_octal_escape_above_255_stops_the_page() {
        assert!(Lexer::new(b"(\\777)").next().is_err());
    }

    #[test]
    fn inline_image_data_is_skipped() {
        let data = b"BI /W 1 /H 1 ID \x00EIx\xffEI Q";
        let mut lexer = Lexer::new(data);
        let at = data.windows(2).position(|w| w == b"ID").unwrap();
        assert!(lexer.skip_inline(at, false));
        assert_eq!(lexer.next().unwrap().unwrap().1, Tok::Kw(b"Q".to_vec()));
    }
}
