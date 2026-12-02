//! The scene file renderer.py writes (tab-separated lines, strings %XX-escaped) read into layers,
//! fonts, pictures, video clips, LUTs and audio clips: sqengine.c's load_scene.

use std::collections::HashMap;

use super::anim::{Ease, Key, Track};
use super::num::{atof, atoi, atou32};
use super::raster::clampf;
use super::ttf;
use super::video::Video;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    Text,
    Rect,
    Ellipse,
    Polygon,
    Path,
    Image,
    Video,
    Other,
}

pub const P_X: usize = 0;
pub const P_Y: usize = 1;
pub const P_SCALE: usize = 2;
pub const P_SCALEX: usize = 3;
pub const P_SCALEY: usize = 4;
pub const P_ROT: usize = 5;
pub const P_OPACITY: usize = 6;
pub const P_BLUR: usize = 7;
pub const P_DRAW: usize = 8;
pub const P_W: usize = 9;
pub const P_H: usize = 10;
pub const P_RADIUS: usize = 11;
pub const P_SIZE: usize = 12;
pub const P_STROKEW: usize = 13;
pub const P_BRIGHT: usize = 14;
// 15..=18: contrast, saturation, hue, temperature (read as a run with P_BRIGHT..=P_FADE)
pub const P_FADE: usize = 19;
pub const P_ROTX: usize = 20;
pub const P_ROTY: usize = 21;
pub const P_Z: usize = 22;
pub const P_COUNT: usize = 23;

const PROP_NAMES: [&str; P_COUNT] = [
    "x",
    "y",
    "scale",
    "scaleX",
    "scaleY",
    "rotation",
    "opacity",
    "blur",
    "draw",
    "w",
    "h",
    "radius",
    "size",
    "strokeWidth",
    "brightness",
    "contrast",
    "saturation",
    "hue",
    "temperature",
    "fade",
    "rotateX",
    "rotateY",
    "z",
];
const PROP_DEFAULTS: [f32; P_COUNT] =
    [0., 0., 1., 1., 1., 0., 1., 0., 1., 0., 0., 0., 0., 0., 0., 0., 0., 0., 0., 0., 0., 0., 0.];

fn prop(name: &str) -> Option<usize> {
    PROP_NAMES.iter().position(|p| *p == name)
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum TransKind {
    None,
    Fade,
    SlideL,
    SlideR,
    SlideU,
    SlideD,
    Zoom,
    Blur,
    WipeL,
    WipeR,
    WipeU,
    WipeD,
    Iris,
}

impl TransKind {
    fn parse(s: &str) -> TransKind {
        match s {
            "fade" => TransKind::Fade,
            "slide-left" => TransKind::SlideL,
            "slide-right" => TransKind::SlideR,
            "slide-up" => TransKind::SlideU,
            "slide-down" => TransKind::SlideD,
            "zoom" => TransKind::Zoom,
            "blur" => TransKind::Blur,
            "wipe-left" => TransKind::WipeL,
            "wipe-right" => TransKind::WipeR,
            "wipe-up" => TransKind::WipeU,
            "wipe-down" => TransKind::WipeD,
            "iris" => TransKind::Iris,
            _ => TransKind::None,
        }
    }

    /// `type >= T_BLUR` in the C: blur, the wipes and the iris need the layer alone.
    pub fn needs_scratch(&self) -> bool {
        matches!(self, Self::Blur | Self::WipeL | Self::WipeR | Self::WipeU | Self::WipeD | Self::Iris)
    }
}

#[derive(Clone, Copy, Debug)]
pub struct Trans {
    pub kind: TransKind,
    pub dur: f32,
    pub ease: Ease,
}

impl Default for Trans {
    fn default() -> Self {
        Trans { kind: TransKind::None, dur: 0.0, ease: Ease::default() }
    }
}

/// A 3D colour lookup table from a .cube file (r fastest), sampled trilinearly.
pub struct Lut {
    pub n: usize,
    pub d: Vec<f32>,
    pub dmin: [f32; 3],
    pub dmax: [f32; 3],
}

impl Lut {
    /// lut_load: None when the file is missing, 1D only, or short.
    fn load(path: &str) -> Option<Lut> {
        let text = std::fs::read(path).ok()?;
        let mut lut = Lut { n: 0, d: Vec::new(), dmin: [0.0; 3], dmax: [1.0; 3] };
        let (mut count, mut total) = (0usize, 0usize);
        let mut have_table = false;
        for raw in text.split(|&b| b == b'\n') {
            let line = String::from_utf8_lossy(raw);
            let s = line.trim_start();
            if s.is_empty() || s.starts_with('#') {
                continue;
            }
            if let Some(rest) = s.strip_prefix("LUT_3D_SIZE") {
                let n = atoi(rest);
                if !(2..=256).contains(&n) || have_table {
                    break;
                }
                lut.n = n as usize;
                total = lut.n * lut.n * lut.n;
                lut.d = vec![0.0; 3 * total];
                have_table = true;
                continue;
            }
            if let Some(rest) = s.strip_prefix("DOMAIN_MIN") {
                read_three(rest, &mut lut.dmin);
                continue;
            }
            if let Some(rest) = s.strip_prefix("DOMAIN_MAX") {
                read_three(rest, &mut lut.dmax);
                continue;
            }
            if s.as_bytes()[0].is_ascii_alphabetic() || !have_table || count >= total {
                continue;
            }
            let mut v = [0.0f32; 3];
            if read_three(s, &mut v) == 3 {
                lut.d[count * 3..count * 3 + 3].copy_from_slice(&v);
                count += 1;
            }
        }
        (have_table && count == total).then_some(lut)
    }

    pub fn sample(&self, input: &[f32; 3]) -> [f32; 3] {
        let n = self.n;
        let mut i0 = [0usize; 3];
        let mut fr = [0.0f32; 3];
        for k in 0..3 {
            let span = self.dmax[k] - self.dmin[k];
            let c = if span > 0.0 { (input[k] - self.dmin[k]) / span } else { input[k] };
            let c = clampf(c, 0.0, 1.0) * (n - 1) as f32;
            let i = (c.floor() as i32).min(n as i32 - 2).max(0);
            i0[k] = i as usize;
            fr[k] = c - i as f32;
        }
        let mut out = [0.0f32; 3];
        for corner in 0..8 {
            let (dr, dg, db) = (corner & 1, (corner >> 1) & 1, (corner >> 2) & 1);
            let w = (if dr == 1 { fr[0] } else { 1.0 - fr[0] })
                * (if dg == 1 { fr[1] } else { 1.0 - fr[1] })
                * (if db == 1 { fr[2] } else { 1.0 - fr[2] });
            if w == 0.0 {
                continue;
            }
            let at = 3 * ((i0[0] + dr) + (i0[1] + dg) * n + (i0[2] + db) * n * n);
            let p = &self.d[at..at + 3];
            out[0] += p[0] * w;
            out[1] += p[1] * w;
            out[2] += p[2] * w;
        }
        out
    }
}

/// `sscanf(s, "%f %f %f")` into `out`: how many it read (the rest keep their value).
fn read_three(s: &str, out: &mut [f32; 3]) -> usize {
    let mut rest = s;
    for (i, slot) in out.iter_mut().enumerate() {
        rest = rest.trim_start();
        match super::num::strtod_prefix(rest) {
            Some((v, used)) => {
                *slot = v as f32;
                rest = &rest[used..];
            }
            None => return i,
        }
    }
    3
}

/// One level of a picture: RGBA8, straight alpha.
pub struct Level {
    pub w: usize,
    pub h: usize,
    pub px: Vec<u8>,
}

/// A picture with its mipmaps (each half the one before, box filtered).
pub struct Image {
    pub levels: Vec<Level>,
}

impl Image {
    fn load(path: &str) -> Option<Image> {
        let picture = image::open(path).ok()?.to_rgba8();
        let (w, h) = (picture.width() as usize, picture.height() as usize);
        let mut levels = vec![Level { w, h, px: picture.into_raw() }];
        build_mips(&mut levels);
        Some(Image { levels })
    }

    pub fn bytes(&self) -> f64 {
        self.levels.iter().map(|l| (l.w * l.h * 4) as f64).sum()
    }
}

fn build_mips(levels: &mut Vec<Level>) {
    while levels.len() < 16 {
        let a = levels.last().expect("one level");
        if a.w <= 1 && a.h <= 1 {
            break;
        }
        let w = if a.w > 1 { a.w / 2 } else { 1 };
        let h = if a.h > 1 { a.h / 2 } else { 1 };
        let mut px = vec![0u8; w * h * 4];
        for y in 0..h {
            let (y0, y1) = ((y * 2).min(a.h - 1), (y * 2 + 1).min(a.h - 1));
            for x in 0..w {
                let (x0, x1) = ((x * 2).min(a.w - 1), (x * 2 + 1).min(a.w - 1));
                for c in 0..4 {
                    let sum = u32::from(a.px[(y0 * a.w + x0) * 4 + c])
                        + u32::from(a.px[(y0 * a.w + x1) * 4 + c])
                        + u32::from(a.px[(y1 * a.w + x0) * 4 + c])
                        + u32::from(a.px[(y1 * a.w + x1) * 4 + c]);
                    px[(y * w + x) * 4 + c] = ((sum + 2) / 4) as u8;
                }
            }
        }
        levels.push(Level { w, h, px });
        if w < 64 && h < 64 {
            break;
        }
    }
}

pub struct Font {
    pub ttf: Option<ttf::Font>,
}

pub struct Layer {
    pub kind: Kind,
    pub start: f64,
    pub end: f64,
    pub stat: [f32; P_COUNT],
    pub num_keys: [Option<Track>; P_COUNT],
    pub fill: [f32; 4],
    pub stroke: [f32; 4],
    pub has_fill: bool,
    pub has_stroke: bool,
    pub fill_keys: Option<Track>,
    pub stroke_keys: Option<Track>,
    pub text: Option<String>,
    pub font: Option<usize>,
    pub align: u8,
    pub line_height: f32,
    pub width: f32,
    pub sides: i32,
    pub star: bool,
    pub inner: f32,
    pub d: Option<String>,
    pub image: Option<usize>,
    pub video: Option<usize>,
    pub cover: bool,
    pub tin: Trans,
    pub tout: Trans,
    pub has_chroma: bool,
    pub kcb: f32,
    pub kcr: f32,
    pub ksim: f32,
    pub ksoft: f32,
    pub kspill: f32,
    pub lut: Option<usize>,
    pub lut_mix: f32,
    pub has_mask: bool,
    pub mask_ellipse: bool,
    pub mask_invert: bool,
    pub mask: [f32; 6],
    pub has_wiggle: bool,
    pub wfreq: f64,
    pub wpos: f64,
    pub wrot: f64,
    pub wscale: f64,
    pub wseed: u32,
    pub has_shadow: bool,
    pub sh_rgb: [f32; 3],
    pub sh_opacity: f32,
    pub sh_dist: f32,
    pub sh_angle: f32,
    pub sh_blur: f32,
    pub mb_samples: i32,
    pub mb_shutter: f32,
}

impl Layer {
    fn new(kind: Kind, start: f64, end: f64) -> Layer {
        Layer {
            kind,
            start,
            end,
            stat: PROP_DEFAULTS,
            num_keys: Default::default(),
            fill: [0.0; 4],
            stroke: [0.0; 4],
            has_fill: false,
            has_stroke: false,
            fill_keys: None,
            stroke_keys: None,
            text: None,
            font: None,
            align: 1,
            line_height: 1.15,
            width: 0.0,
            sides: 5,
            star: false,
            inner: 0.5,
            d: None,
            image: None,
            video: None,
            cover: false,
            tin: Trans::default(),
            tout: Trans::default(),
            has_chroma: false,
            kcb: 0.0,
            kcr: 0.0,
            ksim: 0.0,
            ksoft: 0.0,
            kspill: 0.0,
            lut: None,
            lut_mix: 0.0,
            has_mask: false,
            mask_ellipse: false,
            mask_invert: false,
            mask: [0.0; 6],
            has_wiggle: false,
            wfreq: 0.0,
            wpos: 0.0,
            wrot: 0.0,
            wscale: 0.0,
            wseed: 0,
            has_shadow: false,
            sh_rgb: [0.0; 3],
            sh_opacity: 0.0,
            sh_dist: 0.0,
            sh_angle: 0.0,
            sh_blur: 0.0,
            mb_samples: 0,
            mb_shutter: 0.0,
        }
    }

    pub fn keyed(&self, p: usize) -> bool {
        self.num_keys[p].is_some()
    }

    /// Turned or moved in depth at any moment.
    pub fn is_3d(&self) -> bool {
        [P_ROTX, P_ROTY, P_Z].iter().any(|&p| self.stat[p] != 0.0 || self.keyed(p))
    }
}

pub struct AClip {
    pub cmd: String,
    pub start: f64,
    pub length: f64,
    pub volume: f64,
    pub fade_in: f64,
    pub fade_out: f64,
    pub keys: Track,
}

#[derive(Default)]
pub struct Scene {
    pub w: i32,
    pub h: i32,
    pub out_w: i32,
    pub out_h: i32,
    pub fps: f64,
    pub duration: f64,
    pub bg: [f32; 4],
    pub fonts: Vec<Font>,
    pub images: Vec<Image>,
    pub videos: Vec<Video>,
    pub luts: Vec<Option<Lut>>,
    pub layers: Vec<Layer>,
    pub audio_out: Option<String>,
    pub audio_rate: i32,
    pub has_grade: bool,
    pub grade: [f32; 7],
    pub persp: f64,
    pub clips: Vec<AClip>,
}

/// %XX decoding: the scene escapes %, tab, CR and LF in strings.
pub fn pct_decode(s: &str) -> String {
    String::from_utf8_lossy(&pct_decode_bytes(s)).into_owned()
}

/// %XX decoding to bytes (strtol on the two characters, as the C did).
pub fn pct_decode_bytes(s: &str) -> Vec<u8> {
    let b = s.as_bytes();
    let mut out = Vec::with_capacity(b.len());
    let mut i = 0;
    while i < b.len() {
        if b[i] == b'%' && i + 2 < b.len() {
            let hex = std::str::from_utf8(&b[i + 1..i + 3]).unwrap_or("");
            out.push(i64::from_str_radix(hex.trim_start_matches(['+', '-']), 16).unwrap_or(0) as u8);
            i += 3;
        } else {
            out.push(b[i]);
            i += 1;
        }
    }
    out
}

fn parse_color(f: &[&str], at: usize) -> ([f32; 4], bool) {
    if f.len() <= at || f[at] == "none" {
        return ([0.0; 4], false);
    }
    let mut out = [0.0f32; 4];
    for (c, slot) in out.iter_mut().enumerate() {
        *slot = if f.len() > at + c { atof(f[at + c]) as f32 } else { 1.0 };
    }
    (out, true)
}

impl Scene {
    pub fn load(path: &str) -> Result<Scene, String> {
        let data = std::fs::read(path).map_err(|_| format!("cannot open scene {path}"))?;
        let text = String::from_utf8_lossy(&data);
        let mut s = Scene::default();
        let mut font_ids: HashMap<String, usize> = HashMap::new();
        let mut image_ids: HashMap<String, usize> = HashMap::new();
        let mut video_ids: HashMap<String, usize> = HashMap::new();
        let mut lut_ids: HashMap<String, usize> = HashMap::new();
        let mut cur: Option<usize> = None;
        let mut clip: Option<usize> = None;
        let mut seen_header = false;
        for raw in text.split('\n') {
            let line = raw.strip_suffix('\r').unwrap_or(raw);
            let f: Vec<&str> = line.splitn(16, '\t').collect();
            let k = f[0];
            let n = f.len();
            if k.is_empty() {
                continue;
            }
            if k == "SQSCENE" {
                seen_header = true;
                continue;
            }
            if !seen_header {
                return Err("not a scene file (no SQSCENE header)".into());
            }
            match (k, cur) {
                ("canvas", _) if n >= 5 => {
                    s.w = atoi(f[1]);
                    s.h = atoi(f[2]);
                    s.fps = atof(f[3]);
                    s.duration = atof(f[4]);
                }
                ("output", _) if n >= 3 => {
                    s.out_w = atoi(f[1]);
                    s.out_h = atoi(f[2]);
                }
                ("perspective", _) if n >= 2 => s.persp = atof(f[1]),
                ("background", _) if n >= 5 => {
                    for c in 0..4 {
                        s.bg[c] = atof(f[1 + c]) as f32;
                    }
                }
                ("font", None) if n >= 3 => {
                    let p = pct_decode(f[2]);
                    let font = std::fs::read(&p).ok().and_then(ttf::Font::new);
                    if font.is_none() {
                        eprintln!("sqengine: font {} could not be read ({p})", f[1]);
                    }
                    font_ids.entry(f[1].to_string()).or_insert(s.fonts.len());
                    s.fonts.push(Font { ttf: font });
                }
                ("image", _) if n >= 3 => {
                    let p = pct_decode(f[2]);
                    match Image::load(&p) {
                        Some(im) => {
                            image_ids.entry(f[1].to_string()).or_insert(s.images.len());
                            s.images.push(im);
                        }
                        None => {
                            eprintln!("sqengine: image {} could not be read ({p})", f[1]);
                            image_ids.entry(f[1].to_string()).or_insert(s.images.len());
                            s.images.push(Image { levels: Vec::new() });
                        }
                    }
                }
                ("video", _) if n >= 6 => {
                    video_ids.entry(f[1].to_string()).or_insert(s.videos.len());
                    s.videos.push(Video::new(
                        f[1],
                        atoi(f[2]).max(0) as usize,
                        atoi(f[3]).max(0) as usize,
                        atof(f[4]),
                        pct_decode(f[5]),
                    ));
                }
                ("layer", _) if n >= 4 => {
                    let kind = match f[1] {
                        "text" => Kind::Text,
                        "rect" => Kind::Rect,
                        "ellipse" => Kind::Ellipse,
                        "polygon" => Kind::Polygon,
                        "path" => Kind::Path,
                        "image" => Kind::Image,
                        "video" => Kind::Video,
                        _ => Kind::Other,
                    };
                    let end = if f[3] == "inf" { 1e18 } else { atof(f[3]) };
                    s.layers.push(Layer::new(kind, atof(f[2]), end));
                    cur = Some(s.layers.len() - 1);
                }
                ("endlayer", _) => cur = None,
                ("num", Some(i)) if n >= 3 => {
                    let l = &mut s.layers[i];
                    if let Some(p) = prop(f[1]) {
                        l.stat[p] = atof(f[2]) as f32;
                    }
                }
                ("col", Some(i)) if n >= 3 => {
                    let l = &mut s.layers[i];
                    if f[1] == "fill" {
                        (l.fill, l.has_fill) = parse_color(&f, 2);
                    } else if f[1] == "stroke" {
                        (l.stroke, l.has_stroke) = parse_color(&f, 2);
                    }
                }
                ("key", Some(i)) if n >= 5 => {
                    let l = &mut s.layers[i];
                    if let Some(p) = prop(f[1]) {
                        let key = Key {
                            t: atof(f[2]) as f32,
                            v: atof(f[3]) as f32,
                            c: [0.0; 4],
                            has_color: false,
                            ease: Ease::parse(f[4]),
                        };
                        l.num_keys[p].get_or_insert_with(Track::default).keys.push(key);
                    }
                }
                ("ckey", Some(i)) if n >= 5 => {
                    let l = &mut s.layers[i];
                    let track = match f[1] {
                        "fill" => &mut l.fill_keys,
                        "stroke" => &mut l.stroke_keys,
                        _ => continue,
                    };
                    let (c, has_color) = parse_color(&f, 4);
                    let key = Key { t: atof(f[2]) as f32, v: 0.0, c, has_color, ease: Ease::parse(f[3]) };
                    track.get_or_insert_with(Track::default).keys.push(key);
                }
                ("text", Some(i)) if n >= 2 => {
                    let l = &mut s.layers[i];
                    l.text = Some(pct_decode(f[1]))
                }
                ("font", Some(i)) if n >= 2 => s.layers[i].font = font_ids.get(f[1]).copied(),
                ("align", Some(i)) if n >= 2 => {
                    let l = &mut s.layers[i];
                    l.align = match f[1] {
                        "left" => 0,
                        "right" => 2,
                        _ => 1,
                    }
                }
                ("lineh", Some(i)) if n >= 2 => {
                    let l = &mut s.layers[i];
                    l.line_height = atof(f[1]) as f32
                }
                ("width", Some(i)) if n >= 2 => s.layers[i].width = atof(f[1]) as f32,
                ("poly", Some(i)) if n >= 4 => {
                    let l = &mut s.layers[i];
                    l.sides = atoi(f[1]);
                    l.star = atoi(f[2]) != 0;
                    l.inner = atof(f[3]) as f32;
                }
                ("d", Some(i)) if n >= 2 => {
                    let l = &mut s.layers[i];
                    l.d = Some(pct_decode(f[1]))
                }
                ("asset", Some(i)) if n >= 2 => {
                    let l = &mut s.layers[i];
                    l.image = image_ids.get(f[1]).copied();
                    l.video = video_ids.get(f[1]).copied();
                }
                ("fit", Some(i)) if n >= 2 => {
                    let l = &mut s.layers[i];
                    l.cover = f[1] == "cover"
                }
                ("grade", None) if n >= 8 => {
                    for c in 0..7 {
                        s.grade[c] = atof(f[1 + c]) as f32;
                    }
                    if s.grade.iter().any(|&g| g != 0.0) {
                        s.has_grade = true;
                    }
                }
                ("lutfile", _) if n >= 3 => {
                    let p = pct_decode(f[2]);
                    let lut = Lut::load(&p);
                    if lut.is_none() {
                        eprintln!("sqengine: LUT {} could not be read ({p}; a 3D .cube is needed)", f[1]);
                    }
                    lut_ids.entry(f[1].to_string()).or_insert(s.luts.len());
                    s.luts.push(lut);
                }
                ("lut", Some(i)) if n >= 3 => {
                    let l = &mut s.layers[i];
                    l.lut = lut_ids.get(f[1]).copied().filter(|&i| s.luts[i].is_some());
                    l.lut_mix = clampf(atof(f[2]) as f32, 0.0, 1.0);
                }
                ("trans", Some(i)) if n >= 5 => {
                    let l = &mut s.layers[i];
                    let tr = if f[1] == "out" { &mut l.tout } else { &mut l.tin };
                    *tr = Trans { kind: TransKind::parse(f[2]), dur: atof(f[3]) as f32, ease: Ease::parse(f[4]) };
                }
                ("chroma", Some(i)) if n >= 7 => {
                    let l = &mut s.layers[i];
                    let (r, g, b) = (atof(f[1]) as f32, atof(f[2]) as f32, atof(f[3]) as f32);
                    let y = 0.299 * r + 0.587 * g + 0.114 * b;
                    l.has_chroma = true;
                    l.kcb = (b - y) * 0.564;
                    l.kcr = (r - y) * 0.713;
                    l.ksim = atof(f[4]) as f32;
                    l.ksoft = atof(f[5]) as f32;
                    l.kspill = atof(f[6]) as f32;
                }
                ("mask", Some(i)) if n >= 9 => {
                    let l = &mut s.layers[i];
                    l.has_mask = true;
                    l.mask_ellipse = f[1] == "ellipse";
                    for c in 0..6 {
                        l.mask[c] = atof(f[2 + c]) as f32;
                    }
                    l.mask_invert = atoi(f[8]) != 0;
                }
                ("wiggle", Some(i)) if n >= 6 => {
                    let l = &mut s.layers[i];
                    l.has_wiggle = true;
                    l.wfreq = atof(f[1]);
                    l.wpos = atof(f[2]);
                    l.wrot = atof(f[3]);
                    l.wscale = atof(f[4]);
                    l.wseed = atou32(f[5]);
                }
                ("shadow", Some(i)) if n >= 8 => {
                    let l = &mut s.layers[i];
                    l.has_shadow = true;
                    for c in 0..3 {
                        l.sh_rgb[c] = atof(f[1 + c]) as f32;
                    }
                    l.sh_opacity = clampf(atof(f[4]) as f32, 0.0, 1.0);
                    l.sh_dist = atof(f[5]) as f32;
                    l.sh_angle = atof(f[6]) as f32;
                    l.sh_blur = (atof(f[7]) as f32).max(0.0);
                    if l.sh_opacity <= 0.0 {
                        l.has_shadow = false;
                    }
                }
                ("mblur", Some(i)) if n >= 3 => {
                    let l = &mut s.layers[i];
                    l.mb_samples = atoi(f[1]);
                    l.mb_shutter = atof(f[2]) as f32;
                    if l.mb_samples < 2 || l.mb_shutter <= 0.0 {
                        l.mb_samples = 0;
                    }
                    l.mb_samples = l.mb_samples.min(32);
                }
                ("audio", _) if n >= 4 => {
                    s.audio_out = Some(pct_decode(f[1]));
                    s.audio_rate = atoi(f[2]);
                    if s.duration <= 0.0 {
                        s.duration = atof(f[3]);
                    }
                }
                ("aclip", _) if n >= 7 => {
                    s.clips.push(AClip {
                        cmd: pct_decode(f[1]),
                        start: atof(f[2]),
                        length: atof(f[3]),
                        volume: atof(f[4]),
                        fade_in: atof(f[5]),
                        fade_out: atof(f[6]),
                        keys: Track::default(),
                    });
                    clip = Some(s.clips.len() - 1);
                }
                ("akey", _) if n >= 4 => {
                    if let Some(c) = clip {
                        let key = Key {
                            t: atof(f[1]) as f32,
                            v: atof(f[2]) as f32,
                            c: [0.0; 4],
                            has_color: false,
                            ease: Ease::parse(f[3]),
                        };
                        s.clips[c].keys.keys.push(key);
                    }
                }
                _ => {}
            }
        }
        if (s.w <= 0 || s.h <= 0 || s.fps <= 0.0) && s.audio_out.is_none() {
            return Err("scene has no canvas line".into());
        }
        Ok(s)
    }

    pub fn image_bytes(&self) -> f64 {
        self.images.iter().map(Image::bytes).sum()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn escapes_decode() {
        assert_eq!(pct_decode("a%09b%0Ac%25"), "a\tb\nc%");
        assert_eq!(pct_decode("50%"), "50%");
    }

    #[test]
    fn a_scene_reads_its_layers() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("s.txt");
        std::fs::write(
            &path,
            "SQSCENE\t1\ncanvas\t320\t180\t30\t2\nlayer\trect\t0\tinf\nnum\tw\t50\nkey\tx\t0\t10\tout\n\
             col\tfill\t1\t0\t0\t1\ntrans\tin\twipe-left\t0.5\tout\nendlayer\n",
        )
        .unwrap();
        let s = Scene::load(path.to_str().unwrap()).unwrap();
        assert_eq!((s.w, s.h, s.fps, s.duration), (320, 180, 30.0, 2.0));
        let l = &s.layers[0];
        assert_eq!(l.kind, Kind::Rect);
        assert_eq!(l.end, 1e18);
        assert_eq!(l.stat[P_W], 50.0);
        assert!(l.has_fill && l.keyed(P_X));
        assert_eq!(l.tin.kind, TransKind::WipeL);
        std::fs::write(&path, "canvas\t1\t1\t1\t1\n").unwrap();
        assert!(Scene::load(path.to_str().unwrap()).is_err());
    }
}
