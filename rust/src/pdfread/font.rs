//! Fonts as pdfminer reads them: which character each code is, how wide it is, how far it hangs
//! below the baseline (pdfminer/pdffont.py, cmapdb.py, encodingdb.py, glyphlist.py, latin_enc.py,
//! fontmetrics.py; the tables are in `data/`, written by scripts/gen_pdf_tables.py).
//!
//! A font that needs data pdfminer loads from its own CMap folder (Chinese, Japanese and Korean
//! encodings without a ToUnicode map) is refused, and its page is left to pdfminer.

use std::collections::{HashMap, HashSet};
use std::sync::OnceLock;

use super::doc::{Doc, Refused};
use super::lex::{Builder, Built, Lexer, Obj};

const MAX_RANGE: u64 = 1 << 20; // a CMap range longer than this is not a real font
const MAX_TYPE0_DEPTH: usize = 8;

struct Tables {
    glyphs: HashMap<&'static str, String>,
    /// StandardEncoding, MacRomanEncoding, WinAnsiEncoding, PDFDocEncoding.
    encodings: [HashMap<u32, String>; 4],
    metrics: HashMap<&'static str, Metrics>,
    cmaps: HashSet<&'static str>,
}

struct Metrics {
    fontname: &'static str,
    descent: f64,
    missing_width: f64,
    widths: HashMap<char, f64>,
}

fn codepoints(text: &str) -> String {
    text.split(' ').filter_map(|hex| u32::from_str_radix(hex, 16).ok()).filter_map(char::from_u32).collect()
}

fn tables() -> &'static Tables {
    static TABLES: OnceLock<Tables> = OnceLock::new();
    TABLES.get_or_init(|| {
        let glyphs: HashMap<&'static str, String> = include_str!("data/glyphlist.txt")
            .lines()
            .filter_map(|line| line.split_once(' ').map(|(name, text)| (name, codepoints(text))))
            .collect();
        let mut encodings: [HashMap<u32, String>; 4] = Default::default();
        for line in include_str!("data/encodings.txt").lines() {
            let mut parts = line.split(' ');
            let Some(name) = parts.next() else { continue };
            let Some(text) = name2unicode_with(&glyphs, name) else { continue };
            for (table, code) in encodings.iter_mut().zip(parts) {
                if let Ok(code) = code.parse::<u32>()
                    && code != 0
                {
                    table.insert(code, text.clone());
                }
            }
        }
        let mut metrics = HashMap::new();
        let mut current: Option<(&'static str, Metrics)> = None;
        for line in include_str!("data/metrics.txt").lines() {
            if let Some(head) = line.strip_prefix("font ") {
                let parts: Vec<&'static str> = head.split('\t').collect();
                if let Some((name, done)) = current.take() {
                    metrics.insert(name, done);
                }
                let number = |i: usize| parts.get(i).and_then(|v| v.parse().ok()).unwrap_or(0.0);
                current = Some((
                    parts[0],
                    Metrics {
                        fontname: parts.get(1).copied().unwrap_or("unknown"),
                        descent: number(2),
                        missing_width: number(3),
                        widths: HashMap::new(),
                    },
                ));
            } else if let (Some((_, m)), Some((code, width))) = (current.as_mut(), line.split_once('\t'))
                && let (Some(c), Ok(w)) = (u32::from_str_radix(code, 16).ok().and_then(char::from_u32), width.parse())
            {
                m.widths.insert(c, w);
            }
        }
        if let Some((name, done)) = current {
            metrics.insert(name, done);
        }
        let cmaps = include_str!("data/cmaps.txt").lines().collect();
        Tables { glyphs, encodings, metrics, cmaps }
    })
}

/// pdfminer's `name2unicode`: an Adobe glyph name to its text, or None (pdfminer's KeyError).
pub fn name2unicode(name: &str) -> Option<String> {
    name2unicode_with(&tables().glyphs, name)
}

fn name2unicode_with(glyphs: &HashMap<&'static str, String>, name: &str) -> Option<String> {
    let name = name.split('.').next().unwrap_or("");
    let components: Vec<&str> = name.split('_').collect();
    if components.len() > 1 {
        return components.iter().map(|part| name2unicode_with(glyphs, part)).collect();
    }
    if let Some(text) = glyphs.get(name) {
        return Some(text.clone());
    }
    let hex_start = |s: &str| s.chars().next().is_some_and(|c| c.is_ascii_hexdigit());
    let valid = |v: u32| !(0xD800..0xE000).contains(&v);
    if name.starts_with("uni") {
        let digits = name.trim_matches(|c| c == 'u' || c == 'n' || c == 'i');
        if hex_start(digits) && digits.len() % 4 == 0 {
            let mut out = String::new();
            for chunk in digits.as_bytes().chunks(4) {
                let value = u32::from_str_radix(std::str::from_utf8(chunk).ok()?, 16).ok()?;
                if !valid(value) {
                    return None;
                }
                out.push(char::from_u32(value)?);
            }
            return Some(out);
        }
        return None;
    }
    if name.starts_with('u') {
        let digits = name.trim_matches('u');
        if hex_start(digits) && (4..=6).contains(&digits.len()) {
            let value = u32::from_str_radix(digits, 16).ok()?;
            return if valid(value) { char::from_u32(value).map(String::from) } else { None };
        }
    }
    None
}

/// `bytes.decode("UTF-16BE", "ignore")`.
fn utf16be(bytes: &[u8]) -> String {
    let units = bytes.chunks_exact(2).map(|pair| u16::from_be_bytes([pair[0], pair[1]]));
    char::decode_utf16(units).filter_map(Result::ok).collect()
}

/// `nunpack`: big-endian unsigned.
fn nunpack(bytes: &[u8]) -> u64 {
    bytes.iter().fold(0u64, |acc, &b| acc.wrapping_shl(8) | u64::from(b))
}

/// `struct.pack(">L", value)[-length:]` (all four bytes when length is 0).
fn packed(value: u64, length: usize) -> Result<Vec<u8>, Refused> {
    let value = u32::try_from(value).map_err(|_| "ToUnicode di luar 32 bit".to_string())?;
    let bytes = value.to_be_bytes();
    Ok(if length == 0 { bytes.to_vec() } else { bytes[4 - length.min(4)..].to_vec() })
}

/// A ToUnicode map (`FileUnicodeMap`): code to text.
#[derive(Default)]
struct UnicodeMap {
    map: HashMap<u32, String>,
}

impl UnicodeMap {
    fn add(&mut self, cid: u64, code: &Obj) -> Result<(), Refused> {
        let text = match code {
            Obj::Name(name) => {
                name2unicode(&String::from_utf8_lossy(name)).ok_or("nama glyph tak dikenal di ToUnicode")?
            }
            Obj::Str(bytes) => utf16be(bytes),
            Obj::Int(v) => char::from_u32(u32::try_from(*v).map_err(|_| "kode di luar Unicode")?)
                .ok_or("kode di luar Unicode")?
                .to_string(),
            _ => return Err("isi ToUnicode yang tidak dikenal".into()),
        };
        let Ok(cid) = u32::try_from(cid) else { return Ok(()) };
        if text == "\u{a0}" && self.map.get(&cid).is_some_and(|t| t == " ") {
            return Ok(());
        }
        self.map.insert(cid, text);
        Ok(())
    }

    /// `CMapParser(FileUnicodeMap(), data).run()`.
    fn parse(data: &[u8]) -> Result<UnicodeMap, Refused> {
        let mut out = UnicodeMap::default();
        let mut lexer = Lexer::new(data);
        let mut builder = Builder::default();
        let mut in_cmap = true;
        while let Some((_, tok)) = lexer.next().map_err(|_| "ToUnicode rusak".to_string())? {
            let Built::Keyword(word) = builder.feed(tok).map_err(|_| "ToUnicode rusak".to_string())? else { continue };
            match word.as_slice() {
                b"begincmap" => {
                    in_cmap = true;
                    builder.stack.clear();
                    continue;
                }
                b"endcmap" => {
                    in_cmap = false;
                    continue;
                }
                _ if !in_cmap => continue,
                b"def" => {
                    if builder.pop(2).len() < 2 {
                        return Err("def tanpa nilai di ToUnicode".into());
                    }
                }
                b"usecmap" => {
                    builder.pop(1);
                }
                b"begincodespacerange"
                | b"endcodespacerange"
                | b"begincidrange"
                | b"begincidchar"
                | b"beginbfrange"
                | b"beginbfchar"
                | b"beginnotdefrange"
                | b"endnotdefrange" => builder.stack.clear(),
                b"endcidrange" => {
                    let objs = std::mem::take(&mut builder.stack);
                    for triple in objs.chunks_exact(3) {
                        let (Obj::Str(start), Obj::Str(end), Some(cid)) = (&triple[0], &triple[1], triple[2].int())
                        else {
                            continue;
                        };
                        if start.len() != end.len()
                            || start[..start.len().saturating_sub(4)] != end[..end.len().saturating_sub(4)]
                        {
                            continue;
                        }
                        let prefix = &start[..start.len().saturating_sub(4)];
                        let (svar, evar) =
                            (&start[start.len().saturating_sub(4)..], &end[end.len().saturating_sub(4)..]);
                        let (first, last) = (nunpack(svar), nunpack(evar));
                        if last >= first && last - first > MAX_RANGE {
                            return Err("rentang ToUnicode terlalu panjang".into());
                        }
                        for i in 0..(last + 1).saturating_sub(first) {
                            let mut code = prefix.to_vec();
                            code.extend(packed(first + i, svar.len())?);
                            out.add((cid as u64).wrapping_add(i), &Obj::Str(code))?;
                        }
                    }
                }
                b"endcidchar" => {
                    let objs = std::mem::take(&mut builder.stack);
                    for pair in objs.chunks_exact(2) {
                        if let (Some(cid), Obj::Str(_)) = (pair[0].int(), &pair[1]) {
                            out.add(cid as u64, &pair[1])?;
                        }
                    }
                }
                b"endbfrange" => {
                    let objs = std::mem::take(&mut builder.stack);
                    for triple in objs.chunks_exact(3) {
                        let (Obj::Str(start), Obj::Str(end)) = (&triple[0], &triple[1]) else { continue };
                        if start.len() != end.len() {
                            continue;
                        }
                        let (first, last) = (nunpack(start), nunpack(end));
                        if last >= first && last - first > MAX_RANGE {
                            return Err("rentang ToUnicode terlalu panjang".into());
                        }
                        match &triple[2] {
                            Obj::Array(codes) => {
                                for (i, code) in
                                    codes.iter().enumerate().take((last + 1).saturating_sub(first) as usize)
                                {
                                    out.add(first + i as u64, code)?;
                                }
                            }
                            Obj::Str(code) => {
                                let split = code.len().saturating_sub(4);
                                let (prefix, var) = (&code[..split], &code[split..]);
                                let base = nunpack(var);
                                for i in 0..(last + 1).saturating_sub(first) {
                                    let mut text = prefix.to_vec();
                                    text.extend(packed(base + i, var.len())?);
                                    out.add(first + i, &Obj::Str(text))?;
                                }
                            }
                            _ => return Err("bfrange tanpa kode".into()),
                        }
                    }
                }
                b"endbfchar" => {
                    let objs = std::mem::take(&mut builder.stack);
                    for pair in objs.chunks_exact(2) {
                        if let (Obj::Str(cid), Obj::Str(_)) = (&pair[0], &pair[1]) {
                            out.add(nunpack(cid), &pair[1])?;
                        }
                    }
                }
                _ => builder.push(Obj::Kw(word)),
            }
        }
        Ok(out)
    }
}

/// The codes a CID font's bytes are cut into.
#[derive(Clone, Copy)]
enum CMap {
    TwoBytes,
    OneByte,
    /// A CMap pdfminer does not know: no character is shown.
    Nothing,
}

enum CidUnicode {
    None,
    Identity,
    Map(UnicodeMap),
}

enum Kind {
    Simple { cid2unicode: HashMap<u32, String>, tounicode: Option<UnicodeMap> },
    Cid { cmap: CMap, vertical: bool, unicode: CidUnicode, disps: HashMap<i64, (Option<f64>, f64)>, default_vy: f64 },
}

enum Widths {
    /// Widths by code, `None` for a value `safe_float` cannot read.
    Codes(HashMap<i64, Option<f64>>),
    /// A standard font's widths, by the character the code stands for.
    Text(&'static HashMap<char, f64>),
}

pub struct Font {
    pub fontname: String,
    descent: f64,
    hscale: f64,
    vscale: f64,
    widths: Widths,
    default_width: f64,
    kind: Kind,
}

/// A width table key: Python looks up `widths[3]` and finds a key of `3.0` too.
fn int_key(value: f64) -> Option<i64> {
    (value.fract() == 0.0 && value.abs() < 9e15).then_some(value as i64)
}

fn text_of(name: &[u8]) -> String {
    String::from_utf8(name.to_vec()).unwrap_or_else(|_| format!("{name:?}"))
}

impl Font {
    pub fn is_vertical(&self) -> bool {
        matches!(self.kind, Kind::Cid { vertical: true, .. })
    }

    pub fn is_multibyte(&self) -> bool {
        matches!(self.kind, Kind::Cid { .. })
    }

    pub fn decode(&self, bytes: &[u8]) -> Vec<u32> {
        match &self.kind {
            Kind::Simple { .. } | Kind::Cid { cmap: CMap::OneByte, .. } => {
                bytes.iter().map(|&b| u32::from(b)).collect()
            }
            Kind::Cid { cmap: CMap::TwoBytes, .. } => {
                bytes.chunks_exact(2).map(|p| u32::from(u16::from_be_bytes([p[0], p[1]]))).collect()
            }
            Kind::Cid { cmap: CMap::Nothing, .. } => Vec::new(),
        }
    }

    /// The text of a code, or None where pdfminer writes `(cid:N)`.
    pub fn to_unichr(&self, cid: u32) -> Option<String> {
        match &self.kind {
            Kind::Simple { cid2unicode, tounicode } => {
                tounicode.as_ref().and_then(|m| m.map.get(&cid)).or_else(|| cid2unicode.get(&cid)).cloned()
            }
            Kind::Cid { unicode, .. } => match unicode {
                CidUnicode::None => None,
                CidUnicode::Identity => char::from_u32(cid).map(String::from),
                CidUnicode::Map(map) => map.map.get(&cid).cloned(),
            },
        }
    }

    pub fn char_width(&self, cid: u32, text: Option<&str>) -> f64 {
        match &self.widths {
            Widths::Codes(map) => {
                if let Some(Some(width)) = map.get(&i64::from(cid)) {
                    return width * self.hscale;
                }
            }
            Widths::Text(map) => {
                let mut chars = text.unwrap_or("").chars();
                if let (Some(c), None) = (chars.next(), chars.next())
                    && let Some(width) = map.get(&c)
                {
                    return width * self.hscale;
                }
            }
        }
        self.default_width * self.hscale
    }

    /// `char_disp` of a vertical font: (vx, vy).
    pub fn char_disp(&self, cid: u32) -> (Option<f64>, f64) {
        match &self.kind {
            Kind::Cid { disps, default_vy, .. } => disps.get(&i64::from(cid)).copied().unwrap_or((None, *default_vy)),
            Kind::Simple { .. } => (None, 0.0),
        }
    }

    pub fn get_descent(&self) -> f64 {
        self.descent * self.vscale
    }

    /// The font a `Tf` naming no font in the resources gets: `get_font(None, {})`.
    pub fn unknown() -> Font {
        let widths = Widths::Codes((0..256).map(|i| (i, Some(0.0))).collect());
        Font {
            fontname: "unknown".into(),
            descent: 0.0,
            hscale: 0.001,
            vscale: 0.001,
            widths,
            default_width: 0.0,
            kind: Kind::Simple { cid2unicode: tables().encodings[0].clone(), tounicode: None },
        }
    }

    /// `PDFResourceManager.get_font`.
    pub fn load(doc: &Doc<'_>, spec: &Obj) -> Result<Font, Refused> {
        Self::load_nested(doc, spec, 0)
    }

    fn load_nested(doc: &Doc<'_>, spec: &Obj, depth: usize) -> Result<Font, Refused> {
        let subtype = match spec.get(b"Subtype") {
            Some(value) => text_of(doc.resolve(value).name().unwrap_or(b"")),
            None => "Type1".into(),
        };
        match subtype.as_str() {
            "Type3" => Self::type3(doc, spec),
            "CIDFontType0" | "CIDFontType2" => Self::cid(doc, spec),
            // a Type0 inside a Type0 recurses in pdfminer until Python stops it; Python judges that page
            "Type0" if depth >= MAX_TYPE0_DEPTH => Err("font Type0 bersarang".into()),
            "Type0" => {
                let descendants = doc.get(spec, b"DescendantFonts").ok_or("Type0 tanpa DescendantFonts")?;
                let Obj::Array(items) = &*descendants else { return Err("DescendantFonts bukan daftar".into()) };
                let first = items.first().ok_or("DescendantFonts kosong")?;
                let Obj::Dict(entries) = &*doc.resolve(first) else { return Err("font turunan bukan kamus".into()) };
                let mut sub = entries.clone();
                for key in [b"Encoding".as_slice(), b"ToUnicode"] {
                    if let Some(value) = spec.get(key) {
                        let value = (*doc.resolve(value)).clone();
                        match sub.iter_mut().find(|(k, _)| k == key) {
                            Some(slot) => slot.1 = value,
                            None => sub.push((key.to_vec(), value)),
                        }
                    }
                }
                Self::load_nested(doc, &Obj::Dict(sub), depth + 1)
            }
            _ => Self::type1(doc, spec, &subtype),
        }
    }

    /// `PDFFont.__init__` from a descriptor: name, descent (forced negative).
    fn base(doc: &Doc<'_>, descriptor: &Obj, widths: Widths, default_width: f64, kind: Kind) -> Font {
        let fontname = match descriptor.get(b"FontName").map(|v| doc.resolve(v)) {
            Some(value) => match &*value {
                Obj::Name(name) => text_of(name),
                Obj::Str(bytes) => String::from_utf8_lossy(bytes).into_owned(),
                _ => "unknown".into(),
            },
            None => "unknown".into(),
        };
        let descent = descriptor.get(b"Descent").and_then(|v| doc.resolve(v).number()).unwrap_or(0.0);
        Font {
            fontname,
            descent: if descent > 0.0 { -descent } else { descent },
            hscale: 0.001,
            vscale: 0.001,
            widths,
            default_width,
            kind,
        }
    }

    /// `PDFSimpleFont.__init__`: the encoding with its Differences, and the ToUnicode map.
    fn simple_kind(doc: &Doc<'_>, spec: &Obj, subtype: &str) -> Result<Kind, Refused> {
        let default = if subtype == "TrueType" { "WinAnsiEncoding" } else { "StandardEncoding" };
        let pick = |name: &str| -> HashMap<u32, String> {
            let index = match name {
                "MacRomanEncoding" => 1,
                "WinAnsiEncoding" => 2,
                "PDFDocEncoding" => 3,
                _ => 0,
            };
            tables().encodings[index].clone()
        };
        let mut cid2unicode = pick(default);
        if let Some(value) = spec.get(b"Encoding") {
            let encoding = doc.resolve(value);
            match &*encoding {
                Obj::Dict(_) => {
                    let base = encoding
                        .get(b"BaseEncoding")
                        .map_or(default.to_string(), |v| text_of(v.name().unwrap_or(b"?")));
                    cid2unicode = pick(&base);
                    if let Some(diff) = encoding.get(b"Differences") {
                        let diff = doc.resolve(diff);
                        if let Obj::Array(items) = &*diff {
                            let mut cid: i64 = 0;
                            for item in items {
                                if let Some(code) = item.int() {
                                    cid = code;
                                } else if let Obj::Name(name) = item {
                                    if let Some(text) = name2unicode(&text_of(name))
                                        && let Ok(code) = u32::try_from(cid)
                                    {
                                        cid2unicode.insert(code, text);
                                    }
                                    cid += 1;
                                }
                            }
                        }
                    }
                }
                Obj::Name(name) => cid2unicode = pick(&text_of(name)),
                _ => cid2unicode = pick("?"),
            }
        }
        let tounicode = match spec.get(b"ToUnicode") {
            Some(value) => {
                let stream = doc.resolve(value);
                match &*stream {
                    Obj::Stream(..) => {
                        Some(UnicodeMap::parse(&doc.stream_data(&stream).ok_or("ToUnicode tidak terbaca")?)?)
                    }
                    _ => Some(UnicodeMap::default()),
                }
            }
            None => None,
        };
        Ok(Kind::Simple { cid2unicode, tounicode })
    }

    fn widths_list(doc: &Doc<'_>, spec: &Obj) -> Widths {
        let first = spec.get(b"FirstChar").and_then(|v| doc.resolve(v).int()).unwrap_or(0);
        let mut map = HashMap::new();
        match spec.get(b"Widths").map(|v| doc.resolve(v)) {
            Some(list) => {
                if let Obj::Array(items) = &*list {
                    for (i, w) in items.iter().enumerate() {
                        map.insert(i as i64 + first, doc.resolve(w).float());
                    }
                }
            }
            None => {
                for i in 0..256 {
                    map.insert(i + first, Some(0.0));
                }
            }
        }
        Widths::Codes(map)
    }

    /// `PDFType1Font` (and `PDFTrueTypeFont`, which is the same).
    fn type1(doc: &Doc<'_>, spec: &Obj, subtype: &str) -> Result<Font, Refused> {
        let basefont =
            spec.get(b"BaseFont").map_or("unknown".to_string(), |v| text_of(doc.resolve(v).name().unwrap_or(b"?")));
        let kind = Self::simple_kind(doc, spec, subtype)?;
        if let Some(metrics) = tables().metrics.get(basefont.as_str()) {
            let mut font = Font {
                fontname: metrics.fontname.to_string(),
                descent: if metrics.descent > 0.0 { -metrics.descent } else { metrics.descent },
                hscale: 0.001,
                vscale: 0.001,
                widths: Widths::Text(&metrics.widths),
                default_width: metrics.missing_width,
                kind,
            };
            font.fontname = metrics.fontname.to_string();
            return Ok(font);
        }
        let descriptor = spec
            .get(b"FontDescriptor")
            .map(|v| (*doc.resolve(v)).clone())
            .filter(|d| matches!(d, Obj::Dict(_)))
            .unwrap_or(Obj::Dict(Vec::new()));
        let missing = descriptor.get(b"MissingWidth").and_then(|v| doc.resolve(v).number()).unwrap_or(0.0);
        let widths = Self::widths_list(doc, spec);
        let mut font = Self::base(doc, &descriptor, widths, missing, kind);
        if spec.get(b"Encoding").is_none()
            && let Some(file) = descriptor.get(b"FontFile")
        {
            let file = doc.resolve(file);
            // int_value: a Length1 that is not an integer counts as 0, and the encoding comes out empty.
            let length =
                file.get(b"Length1").map(|v| doc.resolve(v).int().unwrap_or(0)).ok_or("FontFile tanpa Length1")?;
            let data = doc.stream_data(&file).ok_or("FontFile tidak terbaca")?;
            let header = &data[..(length.max(0) as usize).min(data.len())];
            if let Kind::Simple { cid2unicode, .. } = &mut font.kind {
                *cid2unicode = type1_encoding(header)?;
            }
        }
        Ok(font)
    }

    /// `PDFType3Font`: widths and descent in the font's own matrix.
    fn type3(doc: &Doc<'_>, spec: &Obj) -> Result<Font, Refused> {
        let descriptor = match spec.get(b"FontDescriptor") {
            Some(value) => (*doc.resolve(value)).clone(),
            None => {
                let bbox = spec.get(b"FontBBox").ok_or("Type3 tanpa FontBBox")?.clone();
                Obj::Dict(vec![(b"FontBBox".to_vec(), bbox)])
            }
        };
        let kind = Self::simple_kind(doc, spec, "Type3")?;
        let widths = Self::widths_list(doc, spec);
        let missing = descriptor.get(b"MissingWidth").and_then(|v| doc.resolve(v).number()).unwrap_or(0.0);
        let mut font = Self::base(doc, &descriptor, widths, missing, kind);
        let matrix = match spec.get(b"FontMatrix").map(|v| doc.resolve(v)) {
            Some(m) => match &*m {
                Obj::Array(items) if items.len() == 6 => items.iter().map(Obj::number).collect::<Option<Vec<f64>>>(),
                _ => None,
            },
            None => None,
        }
        .ok_or("Type3 tanpa FontMatrix")?;
        let bbox = parse_bbox(doc, &descriptor);
        font.descent = bbox[1];
        font.hscale = matrix[0] + matrix[2];
        font.vscale = matrix[1] + matrix[3];
        Ok(font)
    }

    /// `PDFCIDFont`.
    fn cid(doc: &Doc<'_>, spec: &Obj) -> Result<Font, Refused> {
        let info = spec.get(b"CIDSystemInfo").map(|v| (*doc.resolve(v)).clone()).unwrap_or(Obj::Dict(Vec::new()));
        let part = |key: &[u8]| -> Result<String, Refused> {
            match info.get(key).map(|v| doc.resolve(v)) {
                None => Ok("unknown".into()),
                Some(value) => match &*value {
                    Obj::Str(bytes) => Ok(bytes.iter().map(|&b| char::from(b)).collect()),
                    _ => Err("CIDSystemInfo bukan teks".into()),
                },
            }
        };
        let (registry, ordering) = (part(b"Registry")?, part(b"Ordering")?);
        let cidcoding = format!("{}-{}", crate::pytext::strip(&registry), crate::pytext::strip(&ordering));

        let encoding = spec.get(b"Encoding").map(|v| doc.resolve(v));
        let mut cmap_name = match encoding.as_deref() {
            Some(Obj::Name(name)) => text_of(name),
            Some(other) => match other.get(b"CMapName") {
                Some(Obj::Name(name)) => text_of(name),
                _ => "unknown".into(),
            },
            None => "unknown".into(),
        };
        if cmap_name == "DLIdent-H" {
            cmap_name = "Identity-H".into();
        } else if cmap_name == "DLIdent-V" {
            cmap_name = "Identity-V".into();
        }
        let (cmap, vertical) = match cmap_name.as_str() {
            "Identity-H" => (CMap::TwoBytes, false),
            "Identity-V" => (CMap::TwoBytes, true),
            "OneByteIdentityH" => (CMap::OneByte, false),
            "OneByteIdentityV" => (CMap::OneByte, true),
            name if tables().cmaps.contains(name) => return Err(format!("CMap bawaan pdfminer {name}")),
            _ => (CMap::Nothing, false),
        };

        let descriptor = spec
            .get(b"FontDescriptor")
            .map(|v| (*doc.resolve(v)).clone())
            .filter(|d| matches!(d, Obj::Dict(_)))
            .unwrap_or(Obj::Dict(Vec::new()));
        let unicode = match spec.get(b"ToUnicode").map(|v| doc.resolve(v)) {
            Some(value) => match &*value {
                Obj::Stream(..) => {
                    CidUnicode::Map(UnicodeMap::parse(&doc.stream_data(&value).ok_or("ToUnicode tidak terbaca")?)?)
                }
                other => {
                    let name = other.name().map(text_of).unwrap_or_default();
                    let encoding_name = match encoding.as_deref() {
                        Some(Obj::Name(n)) => text_of(n),
                        Some(_) => String::new(),
                        None => return Err("ToUnicode berupa nama tanpa Encoding".into()),
                    };
                    if ordering.contains("Identity") || name.contains("Identity") || encoding_name.contains("Identity")
                    {
                        CidUnicode::Identity
                    } else {
                        CidUnicode::None
                    }
                }
            },
            None if cidcoding == "Adobe-Identity" || cidcoding == "Adobe-UCS" => match descriptor.get(b"FontFile2") {
                Some(file) => {
                    let file = doc.resolve(file);
                    let data = doc.stream_data(&file).ok_or("FontFile2 tidak terbaca")?;
                    match truetype_unicode(&data)? {
                        Some(map) => CidUnicode::Map(map),
                        None => CidUnicode::None,
                    }
                }
                None => CidUnicode::None,
            },
            None => {
                if tables().cmaps.contains(format!("to-unicode-{cidcoding}").as_str()) {
                    return Err(format!("peta Unicode bawaan pdfminer {cidcoding}"));
                }
                CidUnicode::None
            }
        };

        let (widths, default_width, disps, default_vy) = if vertical {
            let mut widths = HashMap::new();
            let mut disps = HashMap::new();
            if let Some(Obj::Array(items)) = spec.get(b"W2").map(|v| doc.resolve(v)).as_deref() {
                let mut run: Vec<f64> = Vec::new();
                for item in items {
                    match item {
                        Obj::Array(list) => {
                            if let Some(&first) = run.last() {
                                for (i, triple) in list.chunks_exact(3).enumerate() {
                                    let cid = int_key(first).ok_or("W2 bukan bilangan bulat")? + i as i64;
                                    widths.insert(cid, doc.resolve(&triple[0]).float());
                                    disps.insert(cid, (triple[1].number(), triple[2].number().ok_or("W2 rusak")?));
                                }
                                run.clear();
                            }
                        }
                        other => {
                            if let Some(v) = other.number() {
                                run.push(v);
                                if run.len() == 5 {
                                    let (a, b) = (
                                        int_key(run[0]).ok_or("W2 bukan bilangan bulat")?,
                                        int_key(run[1]).ok_or("W2 bukan bilangan bulat")?,
                                    );
                                    for cid in a..=b.min(a + MAX_RANGE as i64) {
                                        widths.insert(cid, Some(run[2]));
                                        disps.insert(cid, (Some(run[3]), run[4]));
                                    }
                                    run.clear();
                                }
                            }
                        }
                    }
                }
            }
            let (vy, w) = match spec.get(b"DW2").map(|v| doc.resolve(v)).as_deref() {
                Some(Obj::Array(pair)) if pair.len() == 2 => {
                    (pair[0].number().ok_or("DW2 rusak")?, pair[1].number().ok_or("DW2 rusak")?)
                }
                Some(_) => return Err("DW2 rusak".into()),
                None => (880.0, -1000.0),
            };
            (widths, w, disps, vy)
        } else {
            let mut widths = HashMap::new();
            if let Some(Obj::Array(items)) = spec.get(b"W").map(|v| doc.resolve(v)).as_deref() {
                let mut run: Vec<Obj> = Vec::new();
                for item in items {
                    let item = (*doc.resolve(item)).clone();
                    match &item {
                        Obj::Array(list) => {
                            if let Some(first) = run.last().and_then(Obj::number) {
                                if let Some(first) = int_key(first) {
                                    for (i, w) in list.iter().enumerate() {
                                        widths.insert(first + i as i64, doc.resolve(w).float());
                                    }
                                }
                                run.clear();
                            }
                        }
                        other if other.number().is_some() => {
                            run.push(other.clone());
                            if run.len() == 3 {
                                if let (Some(a), Some(b)) = (run[0].int(), run[1].int()) {
                                    if b - a > MAX_RANGE as i64 {
                                        return Err("rentang W terlalu panjang".into());
                                    }
                                    for cid in a..=b {
                                        widths.insert(cid, run[2].float());
                                    }
                                }
                                run.clear();
                            }
                        }
                        _ => {}
                    }
                }
            }
            let default = match spec.get(b"DW") {
                Some(value) => doc.resolve(value).number().ok_or("DW bukan angka")?,
                None => 1000.0,
            };
            (widths, default, HashMap::new(), 0.0)
        };
        Ok(Self::base(
            doc,
            &descriptor,
            Widths::Codes(widths),
            default_width,
            Kind::Cid { cmap, vertical, unicode, disps, default_vy },
        ))
    }
}

/// `_parse_bbox`: four numbers, else zeros.
fn parse_bbox(doc: &Doc<'_>, descriptor: &Obj) -> [f64; 4] {
    let Some(value) = descriptor.get(b"FontBBox") else { return [0.0; 4] };
    let value = doc.resolve(value);
    let Obj::Array(items) = &*value else { return [0.0; 4] };
    let numbers: Option<Vec<f64>> = items.iter().take(4).map(|v| doc.resolve(v).float()).collect();
    match numbers {
        Some(n) if n.len() == 4 => [n[0], n[1], n[2], n[3]],
        _ => [0.0; 4],
    }
}

/// `Type1FontHeaderParser.get_encoding`: the `dup <code> /<name> put` lines of a Type 1 font.
fn type1_encoding(header: &[u8]) -> Result<HashMap<u32, String>, Refused> {
    let mut out = HashMap::new();
    let mut lexer = Lexer::new(header);
    let mut builder = Builder::default();
    loop {
        let tok = match lexer.next() {
            Ok(Some((_, tok))) => tok,
            Ok(None) => break,
            Err(_) => return Err("header Type1 rusak".into()),
        };
        let Built::Keyword(word) = builder.feed(tok).map_err(|_| "header Type1 rusak".to_string())? else { continue };
        if word == b"put" {
            let pair = builder.pop(2);
            if let [key, Obj::Name(name)] = pair.as_slice()
                && let Some(code) = key.int()
                && let Some(text) = name2unicode(&text_of(name))
                && let Ok(code) = u32::try_from(code)
            {
                out.insert(code, text);
            }
        }
    }
    Ok(out)
}

/// `TrueTypeFont.create_unicode_map`: glyph to character from the font's own cmap table, or None
/// when it has none (pdfminer's CMapNotFound). Python's dict keeps the first place of a character
/// and its last glyph, and the last character written for a glyph wins.
fn truetype_unicode(data: &[u8]) -> Result<Option<UnicodeMap>, Refused> {
    let short = || "font TrueType terpotong".to_string();
    let u16_at = |at: usize| data.get(at..at + 2).map(|b| u16::from_be_bytes([b[0], b[1]])).ok_or_else(short);
    let i16_at = |at: usize| u16_at(at).map(|v| v as i16);
    let u32_at =
        |at: usize| data.get(at..at + 4).map(|b| u32::from_be_bytes([b[0], b[1], b[2], b[3]])).ok_or_else(short);

    let mut tables: HashMap<[u8; 4], u32> = HashMap::new();
    if let Ok(count) = u16_at(4) {
        for i in 0..count as usize {
            let at = 12 + i * 16;
            let (Some(tag), Ok(offset)) = (data.get(at..at + 4), u32_at(at + 8)) else { break };
            tables.insert([tag[0], tag[1], tag[2], tag[3]], offset);
        }
    }
    let Some(&base) = tables.get(b"cmap") else { return Ok(None) };
    let base = base as usize;
    let count = u16_at(base + 2)? as usize;
    let mut order: Vec<i64> = Vec::new();
    let mut char2gid: HashMap<i64, i64> = HashMap::new();
    let mut put = |code: i64, gid: i64| {
        if char2gid.insert(code, gid).is_none() {
            order.push(code);
        }
    };
    for i in 0..count {
        let at = base + 4 + i * 8;
        let (platform, encoding, offset) = (u16_at(at)?, u16_at(at + 2)?, u32_at(at + 4)? as usize);
        if !(platform == 0 || (platform == 3 && (encoding == 1 || encoding == 10))) {
            continue;
        }
        let st = base + offset;
        match u16_at(st)? {
            0 => {
                for code in 0..256 {
                    put(code as i64, i64::from(*data.get(st + 6 + code).ok_or_else(short)?));
                }
            }
            2 => {
                let keys: Vec<u16> = (0..256).map(|k| u16_at(st + 6 + k * 2)).collect::<Result<_, _>>()?;
                let mut firstbytes = vec![0usize; 8192];
                for (i, &k) in keys.iter().enumerate() {
                    firstbytes[k as usize / 8] = i;
                }
                let nhdrs = keys.iter().copied().max().unwrap_or(0) as usize / 8 + 1;
                let headers = st + 6 + 512;
                for (h, &firstbyte) in firstbytes.iter().enumerate().take(nhdrs) {
                    let at = headers + h * 8;
                    let (firstcode, entcount, delta, offset) =
                        (u16_at(at)?, u16_at(at + 2)?, i16_at(at + 4)?, u16_at(at + 6)?);
                    let pos = at + 6 + offset as usize;
                    let first = i64::from(firstcode) + ((firstbyte as i64) << 8);
                    for c in 0..entcount as usize {
                        let mut gid = i64::from(u16_at(pos + c * 2)?);
                        if gid != 0 {
                            gid += i64::from(delta);
                        }
                        put(first + c as i64, gid);
                    }
                }
            }
            4 => {
                let segcount = u16_at(st + 6)? as usize / 2;
                let ends = st + 14;
                let starts = ends + segcount * 2 + 2;
                let deltas = starts + segcount * 2;
                let ranges = deltas + segcount * 2;
                for s in 0..segcount {
                    let (ec, sc, idd, idr) = (
                        u16_at(ends + s * 2)?,
                        u16_at(starts + s * 2)?,
                        i16_at(deltas + s * 2)?,
                        u16_at(ranges + s * 2)?,
                    );
                    for (n, c) in (sc..=ec).enumerate() {
                        let value = if idr != 0 {
                            // pdfminer reads from the start of the range offsets, not from this segment's
                            u16_at(ranges + idr as usize + n * 2)?
                        } else {
                            c
                        };
                        put(i64::from(c), (i64::from(value) + i64::from(idd)) & 0xFFFF);
                    }
                }
            }
            6 => {
                let (firstcode, entcount) = (u16_at(st + 6)?, u16_at(st + 8)?);
                for i in 0..entcount as usize {
                    put(i64::from(firstcode) + i as i64, i64::from(u16_at(st + 10 + i * 2)?));
                }
            }
            10 => {
                let (startcode, numchars) = (u32_at(st + 12)?, u32_at(st + 16)? as usize);
                for i in 0..numchars.min(MAX_RANGE as usize) {
                    put(i64::from(startcode) + i as i64, i64::from(u16_at(st + 20 + i * 2)?));
                }
            }
            12 => {
                let groups = u32_at(st + 12)? as usize;
                for g in 0..groups {
                    let at = st + 16 + g * 12;
                    let (sc, ec, mut gid) = (u32_at(at)?, u32_at(at + 4)?, i64::from(u32_at(at + 8)?));
                    if ec >= sc && u64::from(ec - sc) > MAX_RANGE {
                        return Err("cmap TrueType terlalu panjang".into());
                    }
                    for code in sc..=ec {
                        put(i64::from(code), gid);
                        gid += 1;
                    }
                }
            }
            other => return Err(format!("cmap TrueType format {other}")),
        }
    }
    if order.is_empty() {
        return Ok(None);
    }
    let mut map = UnicodeMap::default();
    for code in order {
        let gid = char2gid[&code];
        let text = u32::try_from(code).ok().and_then(char::from_u32).ok_or("karakter cmap di luar Unicode")?;
        let Ok(gid) = u32::try_from(gid) else { continue };
        if text == '\u{a0}' && map.map.get(&gid).is_some_and(|t| t == " ") {
            continue;
        }
        map.map.insert(gid, text.to_string());
    }
    Ok(Some(map))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn glyph_names_follow_pdfminer() {
        assert_eq!(name2unicode("A").as_deref(), Some("A"));
        assert_eq!(name2unicode("uni00E9").as_deref(), Some("é"));
        assert_eq!(name2unicode("u1F600").as_deref(), Some("😀"));
        assert_eq!(name2unicode("f_i").as_deref(), Some("fi"));
        assert_eq!(name2unicode("a.sc").as_deref(), Some("a"));
        assert_eq!(name2unicode("uniD800"), None);
        assert_eq!(name2unicode("g123"), None);
    }

    #[test]
    fn standard_encodings_and_metrics_load() {
        assert_eq!(tables().encodings[2].get(&0x93).map(String::as_str), Some("\u{201c}"));
        assert_eq!(tables().metrics["Helvetica"].widths[&' '], 278.0);
        assert_eq!(tables().metrics["Arial"].fontname, "Helvetica");
        assert!(tables().cmaps.contains("UniJIS-UCS2-H"));
    }

    #[test]
    fn tounicode_ranges_and_chars() {
        let cmap = b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap
            1 begincodespacerange <00> <FF> endcodespacerange
            2 beginbfchar <03> <0020> <24> <00410042> endbfchar
            1 beginbfrange <41> <43> <0061> endbfrange
            1 beginbfrange <50> <51> [<0078> <0079>] endbfrange
            endcmap CMapName currentdict /CMap defineresource pop end end";
        let map = UnicodeMap::parse(cmap).unwrap().map;
        assert_eq!(map[&3], " ");
        assert_eq!(map[&0x24], "AB");
        assert_eq!(map[&0x42], "b");
        assert_eq!(map[&0x51], "y");
    }
}
