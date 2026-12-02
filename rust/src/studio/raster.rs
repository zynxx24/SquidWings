//! The anti-aliased rasterizer (signed-area accumulation as in font-rs, non-zero), and the float
//! canvases it draws on. sqengine.c's acc_line/acc_seg/fill_segs, operation for operation.
//!
//! New here: every canvas remembers the box it has drawn into (`dirty`), so clearing, blurring and
//! compositing a layer touch that box instead of the whole frame.

use super::geom::{Mat, Pt, Shape};

pub fn clampf(v: f32, lo: f32, hi: f32) -> f32 {
    if v < lo {
        lo
    } else if v > hi {
        hi
    } else {
        v
    }
}

/// A box of pixels [x0, x1) x [y0, y1); empty when either side is.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Rect {
    pub x0: i32,
    pub y0: i32,
    pub x1: i32,
    pub y1: i32,
}

impl Rect {
    pub const EMPTY: Rect = Rect { x0: 0, y0: 0, x1: 0, y1: 0 };

    pub fn is_empty(&self) -> bool {
        self.x0 >= self.x1 || self.y0 >= self.y1
    }

    pub fn union(&self, o: &Rect) -> Rect {
        if self.is_empty() {
            return *o;
        }
        if o.is_empty() {
            return *self;
        }
        Rect { x0: self.x0.min(o.x0), y0: self.y0.min(o.y0), x1: self.x1.max(o.x1), y1: self.y1.max(o.y1) }
    }

    pub fn clip(&self, w: usize, h: usize) -> Rect {
        let r = Rect { x0: self.x0.max(0), y0: self.y0.max(0), x1: self.x1.min(w as i32), y1: self.y1.min(h as i32) };
        if r.is_empty() { Rect::EMPTY } else { r }
    }

    pub fn grow(&self, by: i32) -> Rect {
        if self.is_empty() {
            return *self;
        }
        Rect { x0: self.x0 - by, y0: self.y0 - by, x1: self.x1 + by, y1: self.y1 + by }
    }

    /// The pixels a float box can touch.
    pub fn around(minx: f32, miny: f32, maxx: f32, maxy: f32, pad: i32) -> Rect {
        let to_i = |v: f32| -> i32 { v.clamp(-1e9, 1e9) as i32 };
        Rect {
            x0: to_i(minx.floor()) - pad,
            y0: to_i(miny.floor()) - pad,
            x1: to_i(maxx.ceil()) + 1 + pad,
            y1: to_i(maxy.ceil()) + 1 + pad,
        }
    }
}

/// Premultiplied RGBA floats.
pub struct Canvas {
    pub w: usize,
    pub h: usize,
    pub px: Vec<f32>,
    pub dirty: Rect,
}

impl Canvas {
    pub fn new(w: usize, h: usize) -> Canvas {
        Canvas { w, h, px: vec![0.0; w * h * 4], dirty: Rect::EMPTY }
    }

    pub fn full(&self) -> Rect {
        Rect { x0: 0, y0: 0, x1: self.w as i32, y1: self.h as i32 }
    }
}

#[derive(Clone, Copy, Debug)]
pub struct Seg {
    pub x0: f32,
    pub y0: f32,
    pub x1: f32,
    pub y1: f32,
}

#[derive(Clone, Debug, Default)]
pub struct Segs {
    pub s: Vec<Seg>,
    pub minx: f32,
    pub miny: f32,
    pub maxx: f32,
    pub maxy: f32,
}

impl Segs {
    pub fn add(&mut self, a: Pt, b: Pt) {
        if a.y == b.y {
            return;
        }
        self.s.push(Seg { x0: a.x, y0: a.y, x1: b.x, y1: b.y });
        if self.s.len() == 1 {
            self.minx = a.x.min(b.x);
            self.maxx = a.x.max(b.x);
            self.miny = a.y.min(b.y);
            self.maxy = a.y.max(b.y);
        } else {
            self.minx = self.minx.min(a.x.min(b.x));
            self.maxx = self.maxx.max(a.x.max(b.x));
            self.miny = self.miny.min(a.y.min(b.y));
            self.maxy = self.maxy.max(a.y.max(b.y));
        }
    }

    /// shape_to_segs: every polyline closed, through the matrix.
    pub fn from_shape(sh: &Shape, m: &Mat) -> Segs {
        let mut g = Segs::default();
        for pl in sh {
            let n = pl.p.len();
            if n < 2 {
                continue;
            }
            for j in 0..n {
                let (p, q) = (pl.p[j], pl.p[(j + 1) % n]);
                g.add(m.apply(p.x, p.y), m.apply(q.x, q.y));
            }
        }
        g
    }

    /// The pixels fill_segs may write, on a w x h canvas.
    pub fn rect(&self, w: usize, h: usize) -> Rect {
        if self.s.is_empty() {
            return Rect::EMPTY;
        }
        Rect::around(self.minx, self.miny, self.maxx, self.maxy, 0).clip(w, h)
    }
}

/// acc_line: one line into the accumulation buffer (w+2 wide, h rows), x already inside [0, w].
fn acc_line(acc: &mut [f32], w: usize, h: usize, x0: f32, y0: f32, x1: f32, y1: f32) {
    if y0 == y1 {
        return;
    }
    let (mut x0, mut y0, mut x1, mut y1, mut dir) = (x0, y0, x1, y1, 1.0f32);
    if y0 > y1 {
        std::mem::swap(&mut x0, &mut x1);
        std::mem::swap(&mut y0, &mut y1);
        dir = -1.0;
    }
    let dxdy = (x1 - x0) / (y1 - y0);
    let mut x = x0;
    let mut ys = y0.floor() as i32;
    if y0 < 0.0 {
        x -= y0 * dxdy;
        ys = 0;
    }
    let ye = (y1.ceil() as i32).min(h as i32);
    let stride = w + 2;
    let wi = w as i32;
    for y in ys.max(0)..ye {
        let dy = ((y + 1) as f32).min(y1) - (y as f32).max(y0);
        let xnext = x + dxdy * dy;
        let d = dy * dir;
        let (xa, xb) = if x < xnext { (x, xnext) } else { (xnext, x) };
        let xaf = xa.floor();
        let mut xai = xaf as i32;
        let xbc = xb.ceil();
        let mut xbi = xbc as i32;
        let row = &mut acc[y as usize * stride..(y as usize + 1) * stride];
        if xai < 0 {
            xai = 0;
        }
        if xbi > wi + 1 {
            xbi = wi + 1;
        }
        let (ia, ib) = (xai as usize, xbi as usize);
        if xbi <= xai + 1 {
            let xmf = 0.5 * (x + xnext) - xaf;
            row[ia] += d - d * xmf;
            row[ia + 1] += d * xmf;
        } else {
            let s = 1.0 / (xb - xa);
            let x0f = xa - xaf;
            let a0 = 0.5 * s * (1.0 - x0f) * (1.0 - x0f);
            let x1f = xb - xbc + 1.0;
            let am = 0.5 * s * x1f * x1f;
            row[ia] += d * a0;
            if xbi == xai + 2 {
                row[ia + 1] += d * (1.0 - a0 - am);
            } else {
                let a1 = s * (1.5 - x0f);
                row[ia + 1] += d * (a1 - a0);
                for cell in &mut row[ia + 2..ib - 1] {
                    *cell += d * s;
                }
                let a2 = a1 + (xbi - xai - 3) as f32 * s;
                row[ib - 1] += d * (1.0 - a2 - am);
            }
            if xbi <= wi + 1 {
                row[ib] += d * am;
            }
        }
        x = xnext;
    }
}

/// acc_seg: a segment clipped to x in [0, w]; parts outside become vertical runs on the edge.
fn acc_seg(acc: &mut [f32], w: usize, h: usize, x0: f32, y0: f32, x1: f32, y1: f32) {
    let wf = w as f32;
    let mut ts = [0.0f32, 0.0, 0.0, 1.0];
    let mut nt = 1;
    if x0 != x1 {
        let t0 = (0.0 - x0) / (x1 - x0);
        let tw = (wf - x0) / (x1 - x0);
        if t0 > 0.0 && t0 < 1.0 {
            ts[nt] = t0;
            nt += 1;
        }
        if tw > 0.0 && tw < 1.0 {
            ts[nt] = tw;
            nt += 1;
        }
    }
    ts[nt] = 1.0;
    nt += 1;
    for i in 0..nt {
        for j in i + 1..nt {
            if ts[j] < ts[i] {
                ts.swap(i, j);
            }
        }
    }
    for i in 0..nt - 1 {
        let (ta, tb) = (ts[i], ts[i + 1]);
        if tb - ta <= 0.0 {
            continue;
        }
        let (mut ax, ay) = (x0 + (x1 - x0) * ta, y0 + (y1 - y0) * ta);
        let (mut bx, by) = (x0 + (x1 - x0) * tb, y0 + (y1 - y0) * tb);
        let mx = (ax + bx) / 2.0;
        if mx < 0.0 {
            ax = 0.0;
            bx = 0.0;
        } else if mx > wf {
            ax = wf;
            bx = wf;
        }
        ax = clampf(ax, 0.0, wf);
        bx = clampf(bx, 0.0, wf);
        acc_line(acc, w, h, ax, ay, bx, by);
    }
}

/// fill_segs for one band: rows [ry0, ry1) of a canvas `cw` wide, held in `band` (which starts at row
/// ry0). `acc` is scratch, grown as needed.
pub fn fill_segs(band: &mut [f32], cw: usize, ry0: i32, ry1: i32, g: &Segs, col: &[f32; 4], acc: &mut Vec<f32>) {
    if g.s.is_empty() || col[3] <= 0.0 {
        return;
    }
    let mut x0 = g.minx.floor().clamp(-1e9, 1e9) as i32;
    let mut x1 = g.maxx.ceil().clamp(-1e9, 1e9) as i32 + 1;
    let mut y0 = g.miny.floor().clamp(-1e9, 1e9) as i32;
    let mut y1 = g.maxy.ceil().clamp(-1e9, 1e9) as i32 + 1;
    x0 = x0.max(0);
    x1 = x1.min(cw as i32);
    y0 = y0.max(ry0);
    y1 = y1.min(ry1);
    if x0 >= x1 || y0 >= y1 {
        return;
    }
    let (w, h) = ((x1 - x0) as usize, (y1 - y0) as usize);
    let need = (w + 2) * h;
    acc.clear();
    acc.resize(need, 0.0);
    let (fx0, fy0) = (x0 as f32, y0 as f32);
    for s in &g.s {
        if s.y0.max(s.y1) <= fy0 || s.y0.min(s.y1) >= y1 as f32 {
            continue;
        }
        acc_seg(acc, w, h, s.x0 - fx0, s.y0 - fy0, s.x1 - fx0, s.y1 - fy0);
    }
    for y in 0..h {
        let row = &acc[y * (w + 2)..y * (w + 2) + w];
        let start = (((y as i32 + y0 - ry0) as usize) * cw + x0 as usize) * 4;
        let dst = &mut band[start..start + w * 4];
        let mut sum = 0.0f32;
        for (x, cell) in row.iter().enumerate() {
            sum += cell;
            let mut cov = sum.abs();
            if cov > 1.0 {
                cov = 1.0;
            }
            if cov <= 1e-4 {
                continue;
            }
            let a = col[3] * cov;
            let inv = 1.0 - a;
            let p = &mut dst[x * 4..x * 4 + 4];
            p[0] = col[0] * cov + p[0] * inv;
            p[1] = col[1] * cov + p[1] * inv;
            p[2] = col[2] * cov + p[2] * inv;
            p[3] = a + p[3] * inv;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::studio::geom::Poly;

    #[test]
    fn a_square_fills_its_pixels_exactly() {
        let mut sq = Poly::closed();
        for (x, y) in [(2.0, 2.0), (6.0, 2.0), (6.0, 6.0), (2.0, 6.0)] {
            sq.add(x, y);
        }
        let g = Segs::from_shape(&vec![sq], &Mat::new(1.0, 0.0, 0.0, 1.0, 0.0, 0.0));
        let mut cv = Canvas::new(8, 8);
        let mut acc = Vec::new();
        fill_segs(&mut cv.px, 8, 0, 8, &g, &[1.0, 0.0, 0.0, 1.0], &mut acc);
        let alpha = |x: usize, y: usize| cv.px[(y * 8 + x) * 4 + 3];
        assert_eq!(alpha(3, 3), 1.0);
        assert_eq!(alpha(1, 3), 0.0);
        assert_eq!(alpha(6, 3), 0.0);
        let area: f32 = (0..64).map(|i| cv.px[i * 4 + 3]).sum();
        assert!((area - 16.0).abs() < 1e-4);
        assert_eq!(g.rect(8, 8), Rect { x0: 2, y0: 2, x1: 7, y1: 7 });
    }

    #[test]
    fn a_band_draws_only_its_rows_and_matches_the_whole() {
        let mut tri = Poly::closed();
        for (x, y) in [(0.5, 0.3), (7.7, 3.1), (2.2, 7.9)] {
            tri.add(x, y);
        }
        let g = Segs::from_shape(&vec![tri], &Mat::new(1.0, 0.0, 0.0, 1.0, 0.0, 0.0));
        let mut whole = Canvas::new(8, 8);
        let mut acc = Vec::new();
        fill_segs(&mut whole.px, 8, 0, 8, &g, &[1.0, 1.0, 1.0, 1.0], &mut acc);
        let mut banded = Canvas::new(8, 8);
        for (i, band) in banded.px.chunks_mut(3 * 8 * 4).enumerate() {
            let y0 = i as i32 * 3;
            fill_segs(band, 8, y0, (y0 + 3).min(8), &g, &[1.0, 1.0, 1.0, 1.0], &mut acc);
        }
        for (a, b) in whole.px.iter().zip(&banded.px) {
            assert!((a - b).abs() < 1e-5);
        }
    }
}
