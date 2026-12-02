//! A page's content stream run the way pdfminer runs it, giving the characters, lines, rectangles
//! and curves pdfplumber works with (pdfminer/pdfinterp.py `PDFPageInterpreter`, pdfdevice.py
//! `PDFTextDevice`, converter.py `PDFLayoutAnalyzer`, layout.py `LTChar` and `LTCurve`).
//!
//! Kept as pdfminer has them, because pdfplumber's output depends on them:
//! - the device's matrix is not put back after a form XObject, so text after an unwrapped `Do` is
//!   placed with the form's matrix until the next `cm` or `Q`;
//! - `"` sets the spacing and shows the text without moving to the next line;
//! - `F` paints nothing and keeps the path; `Q` also brings back the text matrix and position.

use std::cell::{Cell, RefCell};
use std::collections::{HashMap, HashSet};
use std::rc::Rc;

use super::doc::{Doc, Refused};
use super::font::Font;
use super::lex::{Builder, Built, Lexer, Obj};

pub type Matrix = [f64; 6];
const IDENTITY: Matrix = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0];
const MAX_FORM_DEPTH: usize = 32;

pub fn mult_matrix(m1: &Matrix, m0: &Matrix) -> Matrix {
    let [a1, b1, c1, d1, e1, f1] = *m1;
    let [a0, b0, c0, d0, e0, f0] = *m0;
    [
        a0 * a1 + c0 * b1,
        b0 * a1 + d0 * b1,
        a0 * c1 + c0 * d1,
        b0 * c1 + d0 * d1,
        a0 * e1 + c0 * f1 + e0,
        b0 * e1 + d0 * f1 + f0,
    ]
}

fn translate_matrix(m: &Matrix, (x, y): (f64, f64)) -> Matrix {
    let [a, b, c, d, e, f] = *m;
    [a, b, c, d, x * a + y * c + e, x * b + y * d + f]
}

pub fn apply_matrix_pt(m: &Matrix, (x, y): (f64, f64)) -> (f64, f64) {
    let [a, b, c, d, e, f] = *m;
    (a * x + c * y + e, b * x + d * y + f)
}

fn apply_matrix_rect(m: &Matrix, (x0, y0, x1, y1): (f64, f64, f64, f64)) -> (f64, f64, f64, f64) {
    let (left1, bottom1) = apply_matrix_pt(m, (x0, y0));
    let (right1, bottom2) = apply_matrix_pt(m, (x1, y0));
    let (right2, top1) = apply_matrix_pt(m, (x1, y1));
    let (left2, top2) = apply_matrix_pt(m, (x0, y1));
    let min4 = |a: f64, b: f64, c: f64, d: f64| a.min(b).min(c).min(d);
    let max4 = |a: f64, b: f64, c: f64, d: f64| a.max(b).max(c).max(d);
    (
        min4(left1, left2, right1, right2),
        min4(bottom1, bottom2, top1, top2),
        max4(left1, left2, right1, right2),
        max4(bottom1, bottom2, top1, top2),
    )
}

/// One `LTChar`, in pdfminer's page units (y grows upwards).
#[derive(Clone, Debug)]
pub struct Char {
    pub text: String,
    pub x0: f64,
    pub y0: f64,
    pub x1: f64,
    pub y1: f64,
    pub size: f64,
    pub upright: bool,
}

/// One `LTLine`, `LTRect` or `LTCurve`.
#[derive(Clone, Debug)]
pub struct Shape {
    pub x0: f64,
    pub y0: f64,
    pub x1: f64,
    pub y1: f64,
    pub width: f64,
    pub height: f64,
    pub pts: Vec<(f64, f64)>,
}

impl Shape {
    fn new(pts: Vec<(f64, f64)>) -> Shape {
        let (mut x0, mut y0, mut x1, mut y1) = (f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY);
        for &(x, y) in &pts {
            x0 = x0.min(x);
            y0 = y0.min(y);
            x1 = x1.max(x);
            y1 = y1.max(y);
        }
        Shape { x0, y0, x1, y1, width: x1 - x0, height: y1 - y0, pts }
    }
}

/// What a page shows, in the order pdfminer adds it.
#[derive(Default)]
pub struct Layout {
    pub chars: Vec<Char>,
    pub lines: Vec<Shape>,
    pub rects: Vec<Shape>,
    pub curves: Vec<Shape>,
}

#[derive(Clone)]
struct TextState {
    font: Option<Rc<Font>>,
    fontsize: f64,
    charspace: f64,
    wordspace: f64,
    scaling: f64,
    leading: f64,
    rise: f64,
    matrix: Matrix,
    linematrix: (f64, f64),
}

impl TextState {
    fn new() -> Self {
        TextState {
            font: None,
            fontsize: 0.0,
            charspace: 0.0,
            wordspace: 0.0,
            scaling: 100.0,
            leading: 0.0,
            rise: 0.0,
            matrix: IDENTITY,
            linematrix: (0.0, 0.0),
        }
    }
}

/// The colour spaces' component counts: `SCN` and `scn` take that many operands.
#[derive(Clone, Copy)]
struct Colours {
    stroking: usize,
    filling: usize,
}

const PREDEFINED: [(&[u8], usize); 9] = [
    (b"DeviceGray", 1),
    (b"CalRGB", 3),
    (b"CalGray", 1),
    (b"Lab", 3),
    (b"DeviceRGB", 3),
    (b"DeviceCMYK", 4),
    (b"Separation", 1),
    (b"Indexed", 1),
    (b"Pattern", 1),
];

fn predefined(name: &[u8]) -> Option<usize> {
    PREDEFINED.iter().find(|(n, _)| *n == name).map(|(_, count)| *count)
}

/// Everything shared by a page and the forms it draws.
pub struct Device<'d, 'a> {
    doc: &'d Doc<'a>,
    fonts: &'d RefCell<HashMap<u32, Rc<Font>>>,
    /// The device's matrix (`PDFLayoutAnalyzer.ctm`): set by `cm`, `Q` and each form's start.
    ctm: Cell<Matrix>,
    pub layout: RefCell<Layout>,
}

#[derive(Clone, Copy)]
enum Op {
    M,
    L,
    C,
    V,
    Y,
    H,
}

struct Segment {
    op: Op,
    args: Vec<f64>,
}

impl Op {
    fn letter(self) -> char {
        match self {
            Op::M => 'm',
            Op::L => 'l',
            Op::C => 'c',
            Op::V => 'v',
            Op::Y => 'y',
            Op::H => 'h',
        }
    }
}

struct Interp<'x, 'd, 'a> {
    device: &'x Device<'d, 'a>,
    resources: Obj,
    fontmap: HashMap<Vec<u8>, Rc<Font>>,
    xobjects: Vec<(Vec<u8>, Obj)>,
    colourspaces: HashMap<Vec<u8>, usize>,
    ctm: Matrix,
    text: TextState,
    colours: Colours,
    gstack: Vec<(Matrix, TextState, Colours)>,
    path: Vec<Segment>,
    parents: HashSet<u32>,
    running: HashSet<u32>,
    depth: usize,
}

impl<'d, 'a> Device<'d, 'a> {
    pub fn new(doc: &'d Doc<'a>, fonts: &'d RefCell<HashMap<u32, Rc<Font>>>) -> Self {
        Device { doc, fonts, ctm: Cell::new(IDENTITY), layout: RefCell::default() }
    }

    /// `process_page` for a page that is not turned: the content in the page's own units.
    pub fn run_page(&self, resources: &Obj, contents: &[Obj], mediabox: [f64; 4]) -> Result<(), Refused> {
        let ctm = [1.0, 0.0, 0.0, 1.0, -mediabox[0], -mediabox[1]];
        Interp::start(self, resources.clone(), ctm, HashSet::new(), 0)?.execute(contents)
    }

    fn font(&self, reference: Option<u32>, spec: &Obj) -> Result<Rc<Font>, Refused> {
        if let Some(id) = reference
            && let Some(found) = self.fonts.borrow().get(&id)
        {
            return Ok(found.clone());
        }
        let font = Rc::new(Font::load(self.doc, spec)?);
        if let Some(id) = reference {
            self.fonts.borrow_mut().insert(id, font.clone());
        }
        Ok(font)
    }
}

fn floats(args: &[Obj]) -> Option<Vec<f64>> {
    args.iter().map(Obj::float).collect()
}

impl<'x, 'd, 'a> Interp<'x, 'd, 'a> {
    /// `render_contents`: `init_resources` and `init_state`.
    fn start(
        device: &'x Device<'d, 'a>,
        resources: Obj,
        ctm: Matrix,
        parents: HashSet<u32>,
        depth: usize,
    ) -> Result<Self, Refused> {
        let doc = device.doc;
        let mut fontmap = HashMap::new();
        let mut xobjects = Vec::new();
        let mut colourspaces = HashMap::new();
        for (key, value) in resources.entries() {
            match key.as_slice() {
                b"Font" => {
                    let fonts = doc.resolve(value);
                    for (id, spec) in fonts.entries() {
                        let reference = if let Obj::Ref(r) = spec { Some(*r) } else { None };
                        let spec = doc.resolve(spec);
                        let spec = if matches!(&*spec, Obj::Dict(_)) { (*spec).clone() } else { Obj::Dict(Vec::new()) };
                        fontmap.insert(id.clone(), device.font(reference, &spec)?);
                    }
                }
                b"ColorSpace" => {
                    let spaces = doc.resolve(value);
                    for (id, spec) in spaces.entries() {
                        let spec = doc.resolve(spec);
                        let count = match &*spec {
                            Obj::Array(items) => {
                                let name = items.first().and_then(Obj::name).unwrap_or(b"");
                                match name {
                                    b"ICCBased" if items.len() >= 2 => {
                                        let stream = doc.resolve(&items[1]);
                                        let n = stream.get(b"N").ok_or("ICCBased tanpa N")?;
                                        Some(n.int().ok_or("N ICCBased bukan bilangan")? as usize)
                                    }
                                    b"DeviceN" if items.len() >= 2 => match &*doc.resolve(&items[1]) {
                                        Obj::Array(names) => Some(names.len()),
                                        _ => Some(0),
                                    },
                                    other => predefined(other),
                                }
                            }
                            other => other.name().and_then(predefined),
                        };
                        if let Some(count) = count {
                            colourspaces.insert(id.clone(), count);
                        }
                    }
                }
                b"XObject" => {
                    let found = doc.resolve(value);
                    xobjects.extend(found.entries().iter().cloned());
                }
                _ => {}
            }
        }
        device.ctm.set(ctm);
        Ok(Interp {
            device,
            resources,
            fontmap,
            xobjects,
            colourspaces,
            ctm,
            text: TextState::new(),
            colours: Colours { stroking: 1, filling: 1 },
            gstack: Vec::new(),
            path: Vec::new(),
            parents,
            running: HashSet::new(),
            depth,
        })
    }

    fn colourspace(&self, name: &[u8]) -> Option<usize> {
        self.colourspaces.get(name).copied().or_else(|| predefined(name))
    }

    /// `execute`: the streams read as one, a stream already running higher up skipped.
    fn execute(mut self, streams: &[Obj]) -> Result<(), Refused> {
        let doc = self.device.doc;
        let mut data = Vec::new();
        for stream in streams {
            let resolved = doc.resolve(stream);
            let Obj::Stream(_, id) = &*resolved else { continue };
            if self.parents.contains(id) {
                continue;
            }
            self.running.insert(*id);
            let bytes = doc.stream_data(&resolved).ok_or("isi halaman tidak bisa dibuka")?;
            data.extend_from_slice(&bytes);
            data.push(b'\n');
        }
        let mut lexer = Lexer::new(&data);
        let mut stack = Builder::default();
        loop {
            let (at, tok) = match lexer.next() {
                Ok(Some(found)) => found,
                Ok(None) => break,
                Err(_) => return Err("isi halaman tidak terbaca seperti pdfminer".into()),
            };
            let word = match stack.feed(tok).map_err(|_| "kamus ganjil di isi halaman".to_string())? {
                Built::Pending => continue,
                Built::Keyword(word) => word,
            };
            match word.as_slice() {
                b"BI" => stack.open(b'i'),
                b"ID" => {
                    let Some(items) = stack.close(b'i') else { continue };
                    if items.len() % 2 != 0 {
                        return Err("gambar inline rusak".into());
                    }
                    let filter =
                        items.chunks_exact(2).find(|pair| pair[0].name() == Some(b"F")).map(|pair| pair[1].clone());
                    let first = match &filter {
                        Some(Obj::Array(list)) => list.first().cloned(),
                        other => other.clone(),
                    };
                    let ascii85 = matches!(first.as_ref().and_then(Obj::name), Some(b"ASCII85Decode" | b"A85"));
                    if !lexer.skip_inline(at, ascii85) {
                        break;
                    }
                    stack.push(Obj::Inline);
                    if !ascii85 {
                        self.run(&mut stack, b"EI")?;
                    }
                }
                _ if stack.depth() > 0 => stack.push(Obj::Kw(word)),
                _ => self.run(&mut stack, &word)?,
            }
        }
        Ok(())
    }

    /// One operator, with pdfminer's argument rule: it takes its count from the top of the stack,
    /// and runs only when there were that many.
    fn run(&mut self, stack: &mut Builder, word: &[u8]) -> Result<(), Refused> {
        let nargs = match word {
            b"q" | b"Q" | b"h" | b"S" | b"s" | b"f" | b"F" | b"f*" | b"B" | b"B*" | b"b" | b"b*" | b"n" | b"W"
            | b"W*" | b"BT" | b"ET" | b"BX" | b"EX" | b"EMC" | b"T*" => 0,
            b"SCN" | b"SC" => {
                stack.pop(self.colours.stroking);
                return Ok(());
            }
            b"scn" | b"sc" => {
                stack.pop(self.colours.filling);
                return Ok(());
            }
            b"w" | b"J" | b"j" | b"M" | b"ri" | b"i" | b"gs" | b"G" | b"g" | b"CS" | b"cs" | b"sh" | b"MP" | b"BMC"
            | b"Tc" | b"Tw" | b"Tz" | b"TL" | b"Tr" | b"Ts" | b"TJ" | b"Tj" | b"'" | b"EI" | b"Do" => 1,
            b"d" | b"m" | b"l" | b"DP" | b"BDC" | b"Tf" | b"Td" | b"TD" => 2,
            b"RG" | b"rg" | b"\"" => 3,
            b"v" | b"y" | b"re" | b"K" | b"k" => 4,
            b"cm" | b"c" | b"Tm" => 6,
            _ => return Ok(()), // not an operator pdfminer knows: its operands stay on the stack
        };
        let args = stack.pop(nargs);
        if args.len() != nargs {
            return Ok(());
        }
        self.operator(word, &args)
    }

    fn operator(&mut self, word: &[u8], args: &[Obj]) -> Result<(), Refused> {
        let ts = &mut self.text;
        match word {
            b"q" => self.gstack.push((self.ctm, self.text.clone(), self.colours)),
            b"Q" => {
                if let Some((ctm, text, colours)) = self.gstack.pop() {
                    self.ctm = ctm;
                    self.text = text;
                    self.colours = colours;
                    self.device.ctm.set(ctm);
                }
            }
            b"cm" => {
                if let Some(m) = floats(args) {
                    self.ctm = mult_matrix(&[m[0], m[1], m[2], m[3], m[4], m[5]], &self.ctm);
                    self.device.ctm.set(self.ctm);
                }
            }
            b"m" | b"l" => {
                if let Some(v) = floats(args) {
                    self.path.push(Segment { op: if word == b"m" { Op::M } else { Op::L }, args: v });
                }
            }
            b"c" => {
                if let Some(v) = floats(args) {
                    self.path.push(Segment { op: Op::C, args: v });
                }
            }
            b"v" | b"y" => {
                if let Some(v) = floats(args) {
                    self.path.push(Segment { op: if word == b"v" { Op::V } else { Op::Y }, args: v });
                }
            }
            b"h" => self.path.push(Segment { op: Op::H, args: Vec::new() }),
            b"re" => {
                if let Some(v) = floats(args) {
                    let (x, y, w, h) = (v[0], v[1], v[2], v[3]);
                    self.path.push(Segment { op: Op::M, args: vec![x, y] });
                    self.path.push(Segment { op: Op::L, args: vec![x + w, y] });
                    self.path.push(Segment { op: Op::L, args: vec![x + w, y + h] });
                    self.path.push(Segment { op: Op::L, args: vec![x, y + h] });
                    self.path.push(Segment { op: Op::H, args: Vec::new() });
                }
            }
            b"S" | b"f" | b"f*" | b"B" | b"B*" => self.paint(),
            b"s" | b"b" | b"b*" => {
                self.path.push(Segment { op: Op::H, args: Vec::new() });
                self.paint();
            }
            b"n" => self.path.clear(),
            b"CS" | b"cs" => {
                let name = args[0].name().map(<[u8]>::to_vec).unwrap_or_else(|| format!("{:?}", args[0]).into_bytes());
                if let Some(count) = self.colourspace(&name) {
                    if word == b"CS" {
                        self.colours.stroking = count;
                    } else {
                        self.colours.filling = count;
                    }
                }
            }
            b"G" | b"g" | b"RG" | b"rg" | b"K" | b"k" => {
                if floats(args).is_some() {
                    let name: &[u8] = match word {
                        b"G" | b"g" => b"DeviceGray",
                        b"RG" | b"rg" => b"DeviceRGB",
                        _ => b"DeviceCMYK",
                    };
                    let count = self.colourspace(name).unwrap_or(1);
                    if word[0].is_ascii_uppercase() {
                        self.colours.stroking = count;
                    } else {
                        self.colours.filling = count;
                    }
                }
            }
            b"BT" => {
                ts.matrix = IDENTITY;
                ts.linematrix = (0.0, 0.0);
            }
            b"Tc" => {
                if let Some(v) = args[0].float() {
                    ts.charspace = v;
                }
            }
            b"Tw" => {
                if let Some(v) = args[0].float() {
                    ts.wordspace = v;
                }
            }
            b"Tz" => {
                if let Some(v) = args[0].float() {
                    ts.scaling = v;
                }
            }
            b"TL" => {
                if let Some(v) = args[0].float() {
                    ts.leading = -v;
                }
            }
            b"Ts" => {
                if let Some(v) = args[0].float() {
                    ts.rise = v;
                }
            }
            b"Tf" => {
                let font = match args[0].name().and_then(|n| self.fontmap.get(n)) {
                    Some(font) => font.clone(),
                    None => Rc::new(Font::unknown()),
                };
                self.text.font = Some(font);
                if let Some(size) = args[1].float() {
                    self.text.fontsize = size;
                }
            }
            b"Td" | b"TD" => {
                let (tx, ty) = (args[0].float(), args[1].float());
                if let (Some(tx), Some(ty)) = (tx, ty) {
                    let [a, b, c, d, e, f] = ts.matrix;
                    ts.matrix = [a, b, c, d, tx * a + ty * c + e, tx * b + ty * d + f];
                }
                if word == b"TD"
                    && let Some(ty) = ty
                {
                    ts.leading = ty;
                }
                ts.linematrix = (0.0, 0.0);
            }
            b"Tm" => {
                if let Some(m) = floats(args) {
                    ts.matrix = [m[0], m[1], m[2], m[3], m[4], m[5]];
                    ts.linematrix = (0.0, 0.0);
                }
            }
            b"T*" => self.next_line(),
            b"TJ" => self.show(&args[0])?,
            b"Tj" => self.show(&Obj::Array(vec![args[0].clone()]))?,
            b"'" => {
                self.next_line();
                self.show(&Obj::Array(vec![args[0].clone()]))?;
            }
            b"\"" => {
                if let Some(v) = args[0].float() {
                    self.text.wordspace = v;
                }
                if let Some(v) = args[1].float() {
                    self.text.charspace = v;
                }
                self.show(&Obj::Array(vec![args[2].clone()]))?;
            }
            b"Do" => self.draw(&args[0])?,
            _ => {}
        }
        Ok(())
    }

    fn next_line(&mut self) {
        let ts = &mut self.text;
        let [a, b, c, d, e, f] = ts.matrix;
        ts.matrix = [a, b, c, d, ts.leading * c + e, ts.leading * d + f];
        ts.linematrix = (0.0, 0.0);
    }

    /// `do_Do`: a form is run with its own resources and state; an image adds no text.
    fn draw(&mut self, name: &Obj) -> Result<(), Refused> {
        let doc = self.device.doc;
        let Some(name) = name.name() else { return Ok(()) };
        let Some((_, reference)) = self.xobjects.iter().find(|(k, _)| k == name) else { return Ok(()) };
        let reference = reference.clone();
        let xobj = doc.resolve(&reference);
        let Obj::Stream(_, id) = &*xobj else { return Ok(()) };
        if xobj.get(b"Subtype").and_then(Obj::name) != Some(b"Form") || xobj.get(b"BBox").is_none() {
            return Ok(());
        }
        if self.depth >= MAX_FORM_DEPTH {
            return Err("form XObject terlalu dalam".into());
        }
        let matrix = match xobj.get(b"Matrix").map(|m| doc.resolve(m)) {
            None => IDENTITY,
            Some(m) => match &*m {
                Obj::Array(items) if items.len() == 6 => {
                    let v: Vec<f64> =
                        items.iter().map(Obj::number).collect::<Option<_>>().ok_or("Matrix form rusak")?;
                    [v[0], v[1], v[2], v[3], v[4], v[5]]
                }
                Obj::Array(_) => return Err("Matrix form rusak".into()),
                _ => IDENTITY, // list_value of something else is [], then unpacking it fails... rarely seen
            },
        };
        // `dict_value(xobjres) if xobjres else self.resources.copy()`: an empty direct dictionary
        // means the page's resources; a reference is followed even to an empty one.
        let resources = match xobj.get(b"Resources") {
            None => self.resources.clone(),
            Some(Obj::Dict(entries)) if entries.is_empty() => self.resources.clone(),
            Some(value) => {
                let found = doc.resolve(value);
                if matches!(&*found, Obj::Dict(_)) { (*found).clone() } else { Obj::Dict(Vec::new()) }
            }
        };
        let mut parents = self.parents.clone();
        parents.extend(self.running.iter().copied());
        let ctm = mult_matrix(&matrix, &self.ctm);
        let stream = Obj::Ref(*id);
        Interp::start(self.device, resources, ctm, parents, self.depth + 1)?.execute(std::slice::from_ref(&stream))
    }

    /// `render_string`.
    fn show(&mut self, seq: &Obj) -> Result<(), Refused> {
        let Some(font) = self.text.font.clone() else { return Ok(()) };
        let items: Vec<Obj> = match seq {
            Obj::Array(items) => items.clone(),
            Obj::Str(bytes) => bytes.iter().map(|&b| Obj::Int(i64::from(b))).collect(),
            Obj::Dict(_) => Vec::new(),
            _ => return Err("TJ tanpa daftar".into()),
        };
        let ts = &self.text;
        let ctm = self.device.ctm.get();
        let matrix = mult_matrix(&ts.matrix, &ctm);
        let fontsize = ts.fontsize;
        let scaling = ts.scaling * 0.01;
        let charspace = ts.charspace * scaling;
        let wordspace = if font.is_multibyte() { 0.0 } else { ts.wordspace * scaling };
        let rise = ts.rise;
        let dxscale = 0.001 * fontsize * scaling;
        let vertical = font.is_vertical();
        let (mut x, mut y) = ts.linematrix;
        let mut needcharspace = false;
        let mut layout = self.device.layout.borrow_mut();
        for item in &items {
            if let Some(number) = item.number() {
                if vertical {
                    y -= number * dxscale;
                } else {
                    x -= number * dxscale;
                }
                needcharspace = true;
            } else if let Obj::Str(bytes) = item {
                for cid in font.decode(bytes) {
                    if needcharspace {
                        if vertical {
                            y += charspace;
                        } else {
                            x += charspace;
                        }
                    }
                    let place = translate_matrix(&matrix, (x, y));
                    let (ch, adv) = render_char(&place, &font, fontsize, scaling, rise, cid);
                    layout.chars.push(ch);
                    if vertical {
                        y += adv;
                    } else {
                        x += adv;
                    }
                    if cid == 32 && wordspace != 0.0 {
                        if vertical {
                            y += wordspace;
                        } else {
                            x += wordspace;
                        }
                    }
                    needcharspace = true;
                }
            }
        }
        self.text.linematrix = (x, y);
        Ok(())
    }

    /// `paint_path`: one subpath per `m`; a closed four-sided axis-aligned path is a rectangle.
    fn paint(&mut self) {
        let path = std::mem::take(&mut self.path);
        let ctm = self.device.ctm.get();
        paint_path(&path, &ctm, &mut self.device.layout.borrow_mut());
    }
}

fn paint_path(path: &[Segment], ctm: &Matrix, layout: &mut Layout) {
    let shape: String = path.iter().map(|s| s.op.letter()).collect();
    if !shape.starts_with('m') {
        return;
    }
    if shape.matches('m').count() > 1 {
        // re.finditer(r"m[^m]+", shape)
        let bytes = shape.as_bytes();
        let mut i = 0;
        while i < bytes.len() {
            if bytes[i] == b'm' {
                let end = bytes[i + 1..].iter().position(|&c| c == b'm').map_or(bytes.len(), |p| i + 1 + p);
                if end > i + 1 {
                    paint_path(&path[i..end], ctm, layout);
                }
                i = end;
            } else {
                i += 1;
            }
        }
        return;
    }
    let point = |s: &Segment| -> (f64, f64) {
        let args = if matches!(s.op, Op::H) { &path[0].args } else { &s.args };
        (args[args.len() - 2], args[args.len() - 1])
    };
    let mut pts: Vec<(f64, f64)> = path.iter().map(|s| apply_matrix_pt(ctm, point(s))).collect();
    let mut shape = shape;
    if shape.len() > 3 && shape.ends_with("lh") && pts[pts.len() - 2] == pts[0] {
        shape.truncate(shape.len() - 2);
        shape.push('h');
        pts.pop();
    }
    match shape.as_str() {
        "mlh" | "ml" => layout.lines.push(Shape::new(vec![pts[0], pts[1]])),
        "mlllh" | "mllll" => {
            let [(x0, y0), (x1, y1), (x2, y2), (x3, y3), _] = [pts[0], pts[1], pts[2], pts[3], pts[4]];
            let closed = pts[0] == pts[4];
            let square =
                (x0 == x1 && y1 == y2 && x2 == x3 && y3 == y0) || (y0 == y1 && x1 == x2 && y2 == y3 && x3 == x0);
            if closed && square {
                let (bx0, by0, bx1, by1) = (pts[0].0, pts[0].1, pts[2].0, pts[2].1);
                layout.rects.push(Shape::new(vec![(bx0, by0), (bx1, by0), (bx1, by1), (bx0, by1)]));
            } else {
                layout.curves.push(Shape::new(pts));
            }
        }
        _ => layout.curves.push(Shape::new(pts)),
    }
}

/// `PDFLayoutAnalyzer.render_char` and `LTChar`: the box of one character, and how far it moves on.
fn render_char(matrix: &Matrix, font: &Font, fontsize: f64, scaling: f64, rise: f64, cid: u32) -> (Char, f64) {
    let text = font.to_unichr(cid);
    let textwidth = font.char_width(cid, text.as_deref());
    let text = text.unwrap_or_else(|| format!("(cid:{cid})"));
    let adv = textwidth * fontsize * scaling;
    let vertical = font.is_vertical();
    let bbox = if vertical {
        let (vx, vy) = font.char_disp(cid);
        let vx = match vx {
            None => fontsize * 0.5,
            Some(vx) => vx * fontsize * 0.001,
        };
        let vy = (1000.0 - vy) * fontsize * 0.001;
        (-vx, vy + rise + adv, -vx + fontsize, vy + rise)
    } else {
        let descent = font.get_descent() * fontsize;
        (0.0, descent + rise, adv, descent + rise + fontsize)
    };
    let [a, b, c, d, _, _] = *matrix;
    let upright = a * d * scaling > 0.0 && b * c <= 0.0;
    let (mut x0, mut y0, mut x1, mut y1) = apply_matrix_rect(matrix, bbox);
    if x1 < x0 {
        std::mem::swap(&mut x0, &mut x1);
    }
    if y1 < y0 {
        std::mem::swap(&mut y0, &mut y1);
    }
    let size = if vertical { x1 - x0 } else { y1 - y0 };
    (Char { text, x0, y0, x1, y1, size, upright }, adv)
}
