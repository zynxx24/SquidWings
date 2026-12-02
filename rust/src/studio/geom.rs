//! Shapes as polylines: curves flattened, SVG paths parsed, strokes turned into filled polygons, the
//! `draw` dash trimmed. sqengine.c's geometry with its float and double steps kept as they were.

use std::f64::consts::PI;

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct Pt {
    pub x: f32,
    pub y: f32,
}

#[derive(Clone, Debug, Default)]
pub struct Poly {
    pub p: Vec<Pt>,
    pub closed: bool,
}

impl Poly {
    pub fn closed() -> Poly {
        Poly { p: Vec::new(), closed: true }
    }

    /// poly_add: a point, unless it repeats the last one.
    pub fn add(&mut self, x: f32, y: f32) {
        if let Some(last) = self.p.last()
            && (last.x - x).abs() < 1e-6
            && (last.y - y).abs() < 1e-6
        {
            return;
        }
        self.p.push(Pt { x, y });
    }

    pub fn length(&self) -> f32 {
        let mut len = 0.0f32;
        for i in 1..self.p.len() {
            len += (self.p[i].x - self.p[i - 1].x).hypot(self.p[i].y - self.p[i - 1].y);
        }
        let n = self.p.len();
        if self.closed && n > 1 {
            len += (self.p[0].x - self.p[n - 1].x).hypot(self.p[0].y - self.p[n - 1].y);
        }
        len
    }

    /// poly_trim: the first `budget` units as an open polyline, and what is left of the budget.
    pub fn trim(&self, mut budget: f32) -> (Poly, f32) {
        let mut out = Poly::default();
        let n = self.p.len();
        if n == 0 {
            return (out, budget);
        }
        out.add(self.p[0].x, self.p[0].y);
        let segs = if self.closed { n } else { n - 1 };
        let mut i = 0;
        while i < segs && budget > 0.0 {
            let (a, b) = (self.p[i], self.p[(i + 1) % n]);
            let l = (b.x - a.x).hypot(b.y - a.y);
            if l <= budget {
                out.add(b.x, b.y);
                budget -= l;
            } else {
                let t = budget / l;
                out.add(a.x + (b.x - a.x) * t, a.y + (b.y - a.y) * t);
                budget = 0.0;
            }
            i += 1;
        }
        (out, budget)
    }
}

pub type Shape = Vec<Poly>;

/// x' = a x + c y + e ; y' = b x + d y + f
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Mat {
    pub a: f64,
    pub b: f64,
    pub c: f64,
    pub d: f64,
    pub e: f64,
    pub f: f64,
}

impl Mat {
    pub fn new(a: f64, b: f64, c: f64, d: f64, e: f64, f: f64) -> Mat {
        Mat { a, b, c, d, e, f }
    }

    pub fn apply(&self, x: f32, y: f32) -> Pt {
        let (x, y) = (f64::from(x), f64::from(y));
        Pt { x: (self.a * x + self.c * y + self.e) as f32, y: (self.b * x + self.d * y + self.f) as f32 }
    }

    /// self then n applied first: self * n.
    pub fn mul(&self, n: &Mat) -> Mat {
        let m = self;
        Mat {
            a: m.a * n.a + m.c * n.b,
            b: m.b * n.a + m.d * n.b,
            c: m.a * n.c + m.c * n.d,
            d: m.b * n.c + m.d * n.d,
            e: m.a * n.e + m.c * n.f + m.e,
            f: m.b * n.e + m.d * n.f + m.f,
        }
    }

    pub fn invert(&self) -> Option<Mat> {
        let m = self;
        let det = m.a * m.d - m.b * m.c;
        if det.abs() < 1e-12 {
            return None;
        }
        let id = 1.0 / det;
        let (a, b, c, d) = (m.d * id, -m.b * id, -m.c * id, m.a * id);
        Some(Mat { a, b, c, d, e: -(a * m.e + c * m.f), f: -(b * m.e + d * m.f) })
    }

    pub fn scale(&self) -> f64 {
        (self.a * self.d - self.b * self.c).abs().sqrt()
    }
}

/// flat_quad: about one segment per `tol` units of control-polygon length.
pub fn flat_quad(pl: &mut Poly, x0: f32, y0: f32, cx: f32, cy: f32, x1: f32, y1: f32, tol: f32) {
    let len = (cx - x0).hypot(cy - y0) + (x1 - cx).hypot(y1 - cy);
    let steps = ((len / tol).ceil() as i32).clamp(2, 256);
    for i in 1..=steps {
        let t = i as f32 / steps as f32;
        let u = 1.0 - t;
        pl.add(u * u * x0 + 2.0 * u * t * cx + t * t * x1, u * u * y0 + 2.0 * u * t * cy + t * t * y1);
    }
}

#[allow(clippy::too_many_arguments)]
pub fn flat_cubic(pl: &mut Poly, x0: f32, y0: f32, c1x: f32, c1y: f32, c2x: f32, c2y: f32, x1: f32, y1: f32, tol: f32) {
    let len = (c1x - x0).hypot(c1y - y0) + (c2x - c1x).hypot(c2y - c1y) + (x1 - c2x).hypot(y1 - c2y);
    let steps = ((len / tol).ceil() as i32).clamp(2, 256);
    for i in 1..=steps {
        let t = i as f32 / steps as f32;
        let u = 1.0 - t;
        let (a, b, c, d) = (u * u * u, 3.0 * u * u * t, 3.0 * u * t * t, t * t * t);
        pl.add(a * x0 + b * c1x + c * c2x + d * x1, a * y0 + b * c1y + c * c2y + d * y1);
    }
}

/// flat_arc: an SVG arc (endpoint form) appended to the polyline.
#[allow(clippy::too_many_arguments)]
fn flat_arc(
    pl: &mut Poly,
    x0: f32,
    y0: f32,
    rx: f32,
    ry: f32,
    phi_deg: f32,
    large: bool,
    sweep: bool,
    x1: f32,
    y1: f32,
    tol: f32,
) {
    if rx == 0.0 || ry == 0.0 {
        pl.add(x1, y1);
        return;
    }
    let (mut rx, mut ry) = (rx.abs(), ry.abs());
    let phi = f64::from(phi_deg) * PI / 180.0;
    let (cp, sp) = (phi.cos(), phi.sin());
    let dx = f64::from(x0 - x1) / 2.0;
    let dy = f64::from(y0 - y1) / 2.0;
    let x1p = cp * dx + sp * dy;
    let y1p = -sp * dx + cp * dy;
    let (rxd, ryd) = (f64::from(rx), f64::from(ry));
    let lam = (x1p * x1p) / (rxd * rxd) + (y1p * y1p) / (ryd * ryd);
    if lam > 1.0 {
        rx *= lam.sqrt() as f32;
        ry *= lam.sqrt() as f32;
    }
    let (rx2, ry2) = (rx * rx, ry * ry);
    let num = f64::from(rx2 * ry * ry) - f64::from(rx2) * y1p * y1p - f64::from(ry2) * x1p * x1p;
    let den = f64::from(rx2) * y1p * y1p + f64::from(ry2) * x1p * x1p;
    let mut co = if den == 0.0 { 0.0 } else { (num / den).max(0.0).sqrt() };
    if large == sweep {
        co = -co;
    }
    let (rxd, ryd) = (f64::from(rx), f64::from(ry));
    let cxp = co * rxd * y1p / ryd;
    let cyp = -co * ryd * x1p / rxd;
    let cx = cp * cxp - sp * cyp + f64::from(x0 + x1) / 2.0;
    let cy = sp * cxp + cp * cyp + f64::from(y0 + y1) / 2.0;
    let th1 = ((y1p - cyp) / ryd).atan2((x1p - cxp) / rxd);
    let th2 = ((-y1p - cyp) / ryd).atan2((-x1p - cxp) / rxd);
    let mut dth = th2 - th1;
    if sweep && dth < 0.0 {
        dth += 2.0 * PI;
    }
    if !sweep && dth > 0.0 {
        dth -= 2.0 * PI;
    }
    let arclen = dth.abs() * f64::from(rx.max(ry));
    let steps = ((arclen / f64::from(tol)).ceil() as i32).clamp(4, 512);
    for i in 1..=steps {
        let th = th1 + dth * f64::from(i) / f64::from(steps);
        let (ex, ey) = (rxd * th.cos(), ryd * th.sin());
        pl.add((cp * ex - sp * ey + cx) as f32, (sp * ex + cp * ey + cy) as f32);
    }
}

fn is_sep(c: u8) -> bool {
    matches!(c, b' ' | b',' | b'\t' | b'\n' | b'\r')
}

struct Reader<'a> {
    s: &'a str,
    at: usize,
}

impl Reader<'_> {
    fn skip(&mut self) {
        let b = self.s.as_bytes();
        while self.at < b.len() && is_sep(b[self.at]) {
            self.at += 1;
        }
    }

    fn number(&mut self) -> Option<f32> {
        self.skip();
        let b = self.s.as_bytes();
        let c = *b.get(self.at)?;
        if !(c.is_ascii_digit() || c == b'-' || c == b'+' || c == b'.') {
            return None;
        }
        let (v, used) = super::num::strtof_prefix(&self.s[self.at..])?;
        self.at += used;
        Some(v)
    }

    fn flag(&mut self) -> Option<bool> {
        self.skip();
        match self.s.as_bytes().get(self.at)? {
            b'0' => {
                self.at += 1;
                Some(false)
            }
            b'1' => {
                self.at += 1;
                Some(true)
            }
            _ => None,
        }
    }

    fn numbers<const N: usize>(&mut self) -> Option<[f32; N]> {
        let mut out = [0.0; N];
        for slot in &mut out {
            *slot = self.number()?;
        }
        Some(out)
    }
}

/// svg_parse: an SVG path's "d" as polylines; an unknown command or a short argument list stops it.
pub fn svg_parse(sh: &mut Shape, d: &str, tol: f32) {
    let mut r = Reader { s: d, at: 0 };
    let (mut cx, mut cy, mut sx, mut sy, mut lcx, mut lcy) = (0f32, 0f32, 0f32, 0f32, 0f32, 0f32);
    let (mut cmd, mut prev) = (0u8, 0u8);
    let mut cur: Option<usize> = None;
    let bytes = d.as_bytes();
    loop {
        r.skip();
        if r.at >= bytes.len() {
            break;
        }
        if bytes[r.at].is_ascii_alphabetic() {
            cmd = bytes[r.at];
            r.at += 1;
        } else if cmd == 0 {
            break;
        }
        let rel = cmd.is_ascii_lowercase();
        let big = cmd.to_ascii_uppercase();
        let (ox, oy) = (cx, cy);
        let at = |rel: bool, v: f32, o: f32| if rel { o + v } else { v };
        if big == b'Z' {
            if let Some(i) = cur {
                sh[i].closed = true;
            }
            cx = sx;
            cy = sy;
            cur = None;
            prev = b'Z';
            cmd = 0;
            continue;
        }
        if big == b'M' {
            let Some([a0, a1]) = r.numbers::<2>() else { break };
            cx = at(rel, a0, ox);
            cy = at(rel, a1, oy);
            sx = cx;
            sy = cy;
            let mut pl = Poly::default();
            pl.add(cx, cy);
            sh.push(pl);
            cur = Some(sh.len() - 1);
            cmd = if rel { b'l' } else { b'L' };
            prev = b'M';
            continue;
        }
        let i = match cur {
            Some(i) => i,
            None => {
                sh.push(Poly::default());
                let i = sh.len() - 1;
                sh[i].add(cx, cy);
                sx = cx;
                sy = cy;
                cur = Some(i);
                i
            }
        };
        let pl = &mut sh[i];
        match big {
            b'L' => {
                let Some([a0, a1]) = r.numbers::<2>() else { break };
                cx = at(rel, a0, ox);
                cy = at(rel, a1, oy);
                pl.add(cx, cy);
            }
            b'H' => {
                let Some([a0]) = r.numbers::<1>() else { break };
                cx = at(rel, a0, ox);
                pl.add(cx, cy);
            }
            b'V' => {
                let Some([a0]) = r.numbers::<1>() else { break };
                cy = at(rel, a0, oy);
                pl.add(cx, cy);
            }
            b'C' | b'S' => {
                let (c1x, c1y, rest) = if big == b'C' {
                    let Some([a0, a1, a2, a3, a4, a5]) = r.numbers::<6>() else { break };
                    (at(rel, a0, ox), at(rel, a1, oy), [a2, a3, a4, a5])
                } else {
                    let Some(rest) = r.numbers::<4>() else { break };
                    let p = prev.to_ascii_uppercase();
                    if p == b'C' || p == b'S' { (2.0 * cx - lcx, 2.0 * cy - lcy, rest) } else { (cx, cy, rest) }
                };
                let (c2x, c2y) = (at(rel, rest[0], ox), at(rel, rest[1], oy));
                let (ex, ey) = (at(rel, rest[2], ox), at(rel, rest[3], oy));
                flat_cubic(pl, cx, cy, c1x, c1y, c2x, c2y, ex, ey, tol);
                lcx = c2x;
                lcy = c2y;
                cx = ex;
                cy = ey;
            }
            b'Q' | b'T' => {
                let (qx, qy, end) = if big == b'Q' {
                    let Some([a0, a1, a2, a3]) = r.numbers::<4>() else { break };
                    (at(rel, a0, ox), at(rel, a1, oy), [a2, a3])
                } else {
                    let Some(end) = r.numbers::<2>() else { break };
                    let p = prev.to_ascii_uppercase();
                    if p == b'Q' || p == b'T' { (2.0 * cx - lcx, 2.0 * cy - lcy, end) } else { (cx, cy, end) }
                };
                let (ex, ey) = (at(rel, end[0], ox), at(rel, end[1], oy));
                flat_quad(pl, cx, cy, qx, qy, ex, ey, tol);
                lcx = qx;
                lcy = qy;
                cx = ex;
                cy = ey;
            }
            b'A' => {
                let Some([rx, ry, rot]) = r.numbers::<3>() else { break };
                let Some(large) = r.flag() else { break };
                let Some(sweep) = r.flag() else { break };
                let Some([a3, a4]) = r.numbers::<2>() else { break };
                let (ex, ey) = (at(rel, a3, ox), at(rel, a4, oy));
                flat_arc(pl, cx, cy, rx, ry, rot, large, sweep, ex, ey, tol);
                cx = ex;
                cy = ey;
            }
            _ => break,
        }
        prev = cmd;
    }
}

fn signed_area(p: &[Pt]) -> f32 {
    let n = p.len();
    let mut a = 0.0f64;
    for i in 0..n {
        let (u, v) = (p[i], p[(i + 1) % n]);
        a += f64::from(u.x) * f64::from(v.y) - f64::from(v.x) * f64::from(u.y);
    }
    (a / 2.0) as f32
}

/// add_oriented: a closed polygon wound the same way as every other.
fn add_oriented(out: &mut Shape, p: &[Pt]) {
    let mut pl = Poly::closed();
    let reverse = signed_area(p) < 0.0;
    let n = p.len();
    for i in 0..n {
        let q = p[if reverse { n - 1 - i } else { i }];
        pl.add(q.x, q.y);
    }
    out.push(pl);
}

fn add_circle(out: &mut Shape, cx: f32, cy: f32, r: f32, tol: f32) {
    let n = ((2.0 * std::f32::consts::PI * r / tol).ceil() as i32).clamp(8, 128);
    let pts: Vec<Pt> = (0..n)
        .map(|i| {
            let a = 2.0 * PI * f64::from(i) / f64::from(n);
            Pt { x: cx + r * a.cos() as f32, y: cy + r * a.sin() as f32 }
        })
        .collect();
    add_oriented(out, &pts);
}

/// stroke_poly: a round-joined, round-capped stroke as filled polygons.
pub fn stroke_poly(out: &mut Shape, pl: &Poly, width: f32, tol: f32) {
    let hw = width / 2.0;
    let n = pl.p.len();
    if hw <= 0.0 || n == 0 {
        return;
    }
    if n == 1 {
        add_circle(out, pl.p[0].x, pl.p[0].y, hw, tol);
        return;
    }
    let segs = if pl.closed { n } else { n - 1 };
    for i in 0..segs {
        let (a, b) = (pl.p[i], pl.p[(i + 1) % n]);
        let (dx, dy) = (b.x - a.x, b.y - a.y);
        let l = dx.hypot(dy);
        if l < 1e-6 {
            continue;
        }
        let (nx, ny) = (-dy / l * hw, dx / l * hw);
        let q = [
            Pt { x: a.x + nx, y: a.y + ny },
            Pt { x: b.x + nx, y: b.y + ny },
            Pt { x: b.x - nx, y: b.y - ny },
            Pt { x: a.x - nx, y: a.y - ny },
        ];
        add_oriented(out, &q);
    }
    for i in 0..n {
        let open_end = !pl.closed && (i == 0 || i == n - 1);
        if !open_end {
            let (p0, p1, p2) = (pl.p[(i + n - 1) % n], pl.p[i], pl.p[(i + 1) % n]);
            let (ax, ay, bx, by) = (p1.x - p0.x, p1.y - p0.y, p2.x - p1.x, p2.y - p1.y);
            let (la, lb) = (ax.hypot(ay), bx.hypot(by));
            if la < 1e-6 || lb < 1e-6 {
                continue;
            }
            let cosang = (ax * bx + ay * by) / (la * lb);
            if cosang > 0.985 && hw < 12.0 {
                continue;
            }
        }
        add_circle(out, pl.p[i].x, pl.p[i].y, hw, tol);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_square_path_closes() {
        let mut sh = Shape::new();
        svg_parse(&mut sh, "M0 0 H10 V10 h-10 z", 0.5);
        assert_eq!(sh.len(), 1);
        assert!(sh[0].closed);
        assert_eq!(sh[0].p.len(), 4);
        assert_eq!(sh[0].length(), 40.0);
    }

    #[test]
    fn junk_in_a_path_stops_it_quietly() {
        let mut sh = Shape::new();
        svg_parse(&mut sh, "M0 0 L5 5 X 1 2", 0.5);
        assert_eq!(sh[0].p.len(), 2);
        let mut sh = Shape::new();
        svg_parse(&mut sh, "12 34", 0.5);
        assert!(sh.is_empty());
        svg_parse(&mut sh, "M0 0 A 5 5 0 1 1 10 0", 0.5);
        assert!(sh[0].p.len() > 4);
    }

    #[test]
    fn trim_takes_the_first_units() {
        let pl = Poly { p: vec![Pt { x: 0.0, y: 0.0 }, Pt { x: 10.0, y: 0.0 }], closed: false };
        let (part, left) = pl.trim(4.0);
        assert_eq!(part.p, vec![Pt { x: 0.0, y: 0.0 }, Pt { x: 4.0, y: 0.0 }]);
        assert_eq!(left, 0.0);
    }

    #[test]
    fn matrices_invert() {
        let m = Mat::new(2.0, 0.0, 0.0, 3.0, 5.0, 7.0);
        let inv = m.invert().unwrap();
        let p = inv.apply(9.0, 13.0);
        assert_eq!((p.x, p.y), (2.0, 2.0));
        assert!(Mat::new(0.0, 0.0, 0.0, 0.0, 1.0, 1.0).invert().is_none());
    }
}
