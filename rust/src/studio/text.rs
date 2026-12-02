//! Text as glyph outlines, laid out like render.js (textBaseline middle): sqengine.c's text_width,
//! text_lines and text_shape. Glyph lookups, outlines and kerning pairs are cached per font, so a
//! title on screen for ten seconds is read from the font once instead of three hundred times.

use std::collections::HashMap;

use super::geom::{Poly, Shape, flat_quad};
use super::scene::Font;
use super::ttf::{VType, Vertex};

struct Glyph {
    advance: i32,
    shape: Vec<Vertex>,
    index: i32,
}

#[derive(Default)]
pub struct Glyphs {
    glyphs: HashMap<(usize, char), Glyph>,
    kerns: HashMap<(usize, char, char), i32>,
}

impl Glyphs {
    fn glyph<'a>(&'a mut self, fonts: &[Font], font: usize, cp: char) -> &'a Glyph {
        self.glyphs.entry((font, cp)).or_insert_with(|| {
            let f = fonts[font].ttf.as_ref().expect("a readable font");
            let index = f.glyph(cp as i32);
            Glyph { advance: f.advance(index), shape: f.shape(index), index }
        })
    }

    fn kern(&mut self, fonts: &[Font], font: usize, a: char, b: char) -> i32 {
        let f = fonts[font].ttf.as_ref().expect("a readable font");
        if !f.has_kerning() {
            return 0;
        }
        if let Some(&k) = self.kerns.get(&(font, a, b)) {
            return k;
        }
        let (ga, gb) = (self.glyph(fonts, font, a).index, self.glyph(fonts, font, b).index);
        let k = f.kern(ga, gb);
        self.kerns.insert((font, a, b), k);
        k
    }

    fn width(&mut self, fonts: &[Font], font: usize, scale: f32, s: &str) -> f32 {
        let mut w = 0.0f32;
        let mut prev: Option<char> = None;
        for cp in s.chars() {
            if let Some(p) = prev {
                w += self.kern(fonts, font, p, cp) as f32 * scale;
            }
            w += self.glyph(fonts, font, cp).advance as f32 * scale;
            prev = Some(cp);
        }
        w
    }
}

struct Line<'a> {
    s: &'a str,
    w: f32,
}

fn is_blank(b: u8) -> bool {
    b == b' ' || b == b'\t'
}

/// text_lines: greedy word wrap at `width` (0 = only at newlines).
fn lines<'a>(g: &mut Glyphs, fonts: &[Font], font: usize, scale: f32, text: &'a str, width: f32) -> Vec<Line<'a>> {
    let mut out = Vec::new();
    for para in text.split('\n') {
        if width <= 0.0 {
            out.push(Line { s: para, w: g.width(fonts, font, scale, para) });
            continue;
        }
        let b = para.as_bytes();
        let (mut p, pend) = (0usize, b.len());
        let mut line: Option<(usize, usize)> = None;
        while p < pend {
            while p < pend && is_blank(b[p]) {
                p += 1;
            }
            if p >= pend {
                break;
            }
            let ws = p;
            while p < pend && !is_blank(b[p]) {
                p += 1;
            }
            let we = p;
            match line {
                None => line = Some((ws, we)),
                Some((ls, le)) => {
                    if g.width(fonts, font, scale, &para[ls..we]) > width {
                        out.push(Line { s: &para[ls..le], w: g.width(fonts, font, scale, &para[ls..le]) });
                        line = Some((ws, we));
                    } else {
                        line = Some((ls, we));
                    }
                }
            }
        }
        let s = match line {
            Some((ls, le)) => &para[ls..le],
            None => &para[..0],
        };
        out.push(Line { s, w: g.width(fonts, font, scale, s) });
    }
    out
}

pub struct TextLayout {
    pub box_w: f32,
    pub box_h: f32,
}

/// text_shape: the glyph outlines in layer space; `draw` below 1 types the text in.
#[allow(clippy::too_many_arguments)]
pub fn shape(
    g: &mut Glyphs,
    fonts: &[Font],
    font: Option<usize>,
    text: Option<&str>,
    align: u8,
    line_height: f32,
    width: f32,
    px: f32,
    draw: f32,
    out: &mut Shape,
    tol: f32,
) -> TextLayout {
    let lh = px * if line_height > 0.0 { line_height } else { 1.15 };
    let (Some(fi), Some(text)) = (font.filter(|&i| fonts[i].ttf.is_some()), text) else {
        return TextLayout { box_w: if width > 0.0 { width } else { px * 4.0 }, box_h: lh };
    };
    let f = fonts[fi].ttf.as_ref().expect("checked above");
    let scale = f.scale_for_em(px);
    let found = lines(g, fonts, fi, scale, text, width);
    let n = found.len();
    let mut block = width;
    if block <= 0.0 {
        block = 0.0;
        for l in &found {
            block = block.max(l.w);
        }
    }
    let layout = TextLayout { box_w: if width > 0.0 { width } else { block.max(10.0) }, box_h: n as f32 * lh };
    let (asc, desc, _) = f.v_metrics();
    let mid = (asc + desc) as f32 * scale / 2.0;
    let total: i64 = found.iter().map(|l| l.s.chars().count() as i64).sum();
    let mut budget: i64 = if draw < 1.0 { (total as f32 * draw).round() as i64 } else { -1 };
    for (i, line) in found.iter().enumerate() {
        let y = -((n - 1) as f32 * lh) / 2.0 + i as f32 * lh + mid;
        let mut x = match align {
            0 => -block / 2.0,
            2 => block / 2.0 - line.w,
            _ => -line.w / 2.0,
        };
        let mut prev: Option<char> = None;
        for cp in line.s.chars() {
            if budget == 0 {
                break;
            }
            if budget > 0 {
                budget -= 1;
            }
            if let Some(p) = prev {
                x += g.kern(fonts, fi, p, cp) as f32 * scale;
            }
            let glyph = g.glyph(fonts, fi, cp);
            let mut cur: Option<usize> = None;
            let (mut lx, mut ly) = (0.0f32, 0.0f32);
            for v in &glyph.shape {
                let vx = x + f32::from(v.x) * scale;
                let vy = y - f32::from(v.y) * scale;
                match v.kind {
                    VType::Move => {
                        let mut pl = Poly::closed();
                        pl.add(vx, vy);
                        out.push(pl);
                        cur = Some(out.len() - 1);
                    }
                    VType::Line => {
                        if let Some(c) = cur {
                            out[c].add(vx, vy);
                        }
                    }
                    VType::Curve => {
                        if let Some(c) = cur {
                            let (cx, cy) = (x + f32::from(v.cx) * scale, y - f32::from(v.cy) * scale);
                            flat_quad(&mut out[c], lx, ly, cx, cy, vx, vy, tol);
                        }
                    }
                }
                lx = vx;
                ly = vy;
            }
            x += glyph.advance as f32 * scale;
            prev = Some(cp);
        }
        if budget == 0 {
            break;
        }
    }
    layout
}
