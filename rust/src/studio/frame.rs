//! One frame: every layer prepared (state at time t, outlines, matrix), drawn in bands by the worker
//! threads, run through its effects, blurred, shadowed, projected in 3D and composited; then the
//! video's grade. sqengine.c's prepare_layer, draw_prepared, the task_* passes and render_frame,
//! with the same arithmetic, so a pixel comes out the same.
//!
//! What is new: the passes that worked on a whole frame for one layer (clearing the scratch canvas,
//! blur, drop shadow, motion blur average, 3D projection, compositing) now work on the box that layer
//! can reach, and a frame whose every layer is in the same state as the frame before is not drawn again.

use std::f64::consts::PI;

use rayon::prelude::*;

use super::anim::wiggle_noise;
use super::geom::{Mat, Poly, Pt, Shape, stroke_poly, svg_parse};
use super::raster::{Canvas, Rect, Segs, clampf, fill_segs};
use super::scene::*;
use super::text::{self, Glyphs};

// ── a layer's state at a moment ─────────────────────────────────────────────

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Wipe {
    kind: TransKind,
    out: bool,
    a: f32,
}

/// Everything about a layer that changes with time: what the signature of a frame is made of.
#[derive(Clone, Debug, PartialEq)]
pub struct Sample {
    st: [f32; P_COUNT],
    wipes: Vec<Wipe>,
    fill: [f32; 4],
    has_fill: bool,
    stroke: [f32; 4],
    has_stroke: bool,
}

fn trans_amount(tr: &Trans, t: f64, start: f64, end: f64, out: bool) -> f32 {
    if tr.kind == TransKind::None || tr.dur <= 0.0 {
        return 0.0;
    }
    let mut p = if out { (end - t) / f64::from(tr.dur) } else { (t - start) / f64::from(tr.dur) };
    if p >= 1.0 {
        return 0.0;
    }
    if p < 0.0 {
        p = 0.0;
    }
    (1.0 - tr.ease.apply(p)) as f32
}

/// The layer's numbers, colours and wipes at time t; None when it is not on screen then.
pub fn sample(sc: &Scene, l: &Layer, t: f64) -> Option<Sample> {
    if t < l.start || t >= l.end || l.kind == Kind::Other {
        return None;
    }
    let mut st = [0.0f32; P_COUNT];
    for (p, slot) in st.iter_mut().enumerate() {
        *slot = match &l.num_keys[p] {
            Some(tr) => tr.num(t, l.stat[p]),
            None => l.stat[p],
        };
    }
    if l.has_wiggle && l.wfreq > 0.0 {
        let u = t * l.wfreq;
        st[P_X] += (l.wpos * wiggle_noise(l.wseed, 0, u)) as f32;
        st[P_Y] += (l.wpos * wiggle_noise(l.wseed, 1, u)) as f32;
        st[P_ROT] += (l.wrot * wiggle_noise(l.wseed, 2, u)) as f32;
        st[P_SCALE] *= (1.0 + l.wscale * wiggle_noise(l.wseed, 3, u)) as f32;
    }
    let mut wipes = Vec::new();
    for (side, tr) in [(false, &l.tin), (true, &l.tout)] {
        let a = trans_amount(tr, t, l.start, l.end, side);
        if a == 0.0 {
            continue;
        }
        let sign = if side { -1.0f32 } else { 1.0 };
        let (w, h) = (sc.w as f32, sc.h as f32);
        match tr.kind {
            TransKind::Fade => st[P_OPACITY] *= 1.0 - a,
            TransKind::SlideL => st[P_X] += sign * a * w,
            TransKind::SlideR => st[P_X] -= sign * a * w,
            TransKind::SlideU => st[P_Y] += sign * a * h,
            TransKind::SlideD => st[P_Y] -= sign * a * h,
            TransKind::Zoom => {
                st[P_SCALE] *= if side { 1.0 + 0.3 * a } else { 1.0 - 0.3 * a };
                st[P_OPACITY] *= 1.0 - a;
            }
            TransKind::Blur => {
                st[P_BLUR] += a * 0.03 * (if sc.w < sc.h { sc.w } else { sc.h }) as f32;
                st[P_OPACITY] *= 1.0 - a;
            }
            TransKind::WipeL | TransKind::WipeR | TransKind::WipeU | TransKind::WipeD | TransKind::Iris => {
                if a > 0.0 && wipes.len() < 2 {
                    wipes.push(Wipe { kind: tr.kind, out: side, a: a.min(1.0) });
                }
            }
            TransKind::None => {}
        }
    }
    let (fill, has_fill) = match &l.fill_keys {
        Some(tr) => tr.color(t, l.fill, l.has_fill),
        None => (l.fill, l.has_fill),
    };
    let (stroke, has_stroke) = match &l.stroke_keys {
        Some(tr) => tr.color(t, l.stroke, l.has_stroke),
        None => (l.stroke, l.has_stroke),
    };
    Some(Sample { st, wipes, fill, has_fill, stroke, has_stroke })
}

// ── a layer prepared for drawing ─────────────────────────────────────────────

#[derive(Clone, Copy, PartialEq)]
enum Picture {
    None,
    Image(usize),
    Video(usize),
}

pub struct Prepared {
    pub visible: bool,
    picture_kind: bool,
    fill: Segs,
    stroke: Segs,
    fillc: [f32; 4],
    strokec: [f32; 4],
    m: Mat,
    picture: Picture,
    bw: f32,
    bh: f32,
    radius: f32,
    opacity: f32,
    cover: bool,
    pub blur: f32,
    pub isolate: bool,
    pub has3d: bool,
    hinv: [f64; 9],
    hrow: [f64; 3],
    hfwd: [f64; 9],
    pvx: f32,
    pvy: f32,
    color: [f32; 6],
    wipes: Vec<Wipe>,
    box_w: f32,
    box_h: f32,
    inv: Mat,
    dscale: f32,
    bx: Rect,
    /// The device pixels drawing this layer can write.
    pub rect: Rect,
}

const IDENTITY: Mat = Mat { a: 1.0, b: 0.0, c: 0.0, d: 1.0, e: 0.0, f: 0.0 };

impl Prepared {
    fn hidden() -> Prepared {
        Prepared {
            visible: false,
            picture_kind: false,
            fill: Segs::default(),
            stroke: Segs::default(),
            fillc: [0.0; 4],
            strokec: [0.0; 4],
            m: IDENTITY,
            picture: Picture::None,
            bw: 0.0,
            bh: 0.0,
            radius: 0.0,
            opacity: 0.0,
            cover: false,
            blur: 0.0,
            isolate: false,
            has3d: false,
            hinv: [0.0; 9],
            hrow: [0.0; 3],
            hfwd: [0.0; 9],
            pvx: 0.0,
            pvy: 0.0,
            color: [0.0; 6],
            wipes: Vec::new(),
            box_w: 0.0,
            box_h: 0.0,
            inv: IDENTITY,
            dscale: 0.0,
            bx: Rect::EMPTY,
            rect: Rect::EMPTY,
        }
    }
}

fn premul(c: &[f32; 4], opacity: f32) -> [f32; 4] {
    let a = clampf(c[3], 0.0, 1.0) * clampf(opacity, 0.0, 1.0);
    [c[0] * a, c[1] * a, c[2] * a, a]
}

fn corners(m: &Mat, bw: f32, bh: f32) -> [Pt; 4] {
    [
        m.apply(-bw / 2.0, -bh / 2.0),
        m.apply(bw / 2.0, -bh / 2.0),
        m.apply(bw / 2.0, bh / 2.0),
        m.apply(-bw / 2.0, bh / 2.0),
    ]
}

fn bounds(c: &[Pt; 4]) -> (f32, f32, f32, f32) {
    let (mut x0, mut x1, mut y0, mut y1) = (c[0].x, c[0].x, c[0].y, c[0].y);
    for p in &c[1..] {
        x0 = x0.min(p.x);
        x1 = x1.max(p.x);
        y0 = y0.min(p.y);
        y1 = y1.max(p.y);
    }
    (x0, y0, x1, y1)
}

/// prepare_layer.
pub fn prepare(
    sc: &mut Scene,
    glyphs: &mut Glyphs,
    li: usize,
    t: f64,
    global: &Mat,
    cw: usize,
    chh: usize,
) -> Prepared {
    let mut pr = Prepared::hidden();
    let Some(smp) = sample(sc, &sc.layers[li], t) else { return pr };
    let l = &sc.layers[li];
    let st = smp.st;
    let opacity = clampf(st[P_OPACITY], 0.0, 1.0);
    if opacity <= 0.0 {
        return pr;
    }
    let rad = f64::from(st[P_ROT]) * PI / 180.0;
    let tr = Mat::new(1.0, 0.0, 0.0, 1.0, f64::from(st[P_X]), f64::from(st[P_Y]));
    let rot = Mat::new(rad.cos(), rad.sin(), -rad.sin(), rad.cos(), 0.0, 0.0);
    let scl =
        Mat::new(f64::from(st[P_SCALE] * st[P_SCALEX]), 0.0, 0.0, f64::from(st[P_SCALE] * st[P_SCALEY]), 0.0, 0.0);
    let m = global.mul(&tr.mul(&rot.mul(&scl)));
    let s = m.scale();
    if s < 1e-6 {
        return pr;
    }
    if st[P_ROTX] != 0.0 || st[P_ROTY] != 0.0 || st[P_Z] != 0.0 {
        let gs = global.scale();
        let d = (if sc.persp > 0.0 { sc.persp } else { 2000.0 }) * gs;
        let z = f64::from(st[P_Z]) * gs;
        let a = f64::from(st[P_ROTX]) * PI / 180.0;
        let b = f64::from(st[P_ROTY]) * PI / 180.0;
        let (ca, sa, cb, sb) = (a.cos(), a.sin(), b.cos(), b.sin());
        let h = [d * cb, d * sb * sa, 0.0, 0.0, d * ca, 0.0, -sb, cb * sa, d + z];
        let det = h[0] * (h[4] * h[8] - h[5] * h[7]) - h[1] * (h[3] * h[8] - h[5] * h[6])
            + h[2] * (h[3] * h[7] - h[4] * h[6]);
        if det.abs() < 1e-12 {
            return pr;
        }
        pr.hinv = [
            (h[4] * h[8] - h[5] * h[7]) / det,
            (h[2] * h[7] - h[1] * h[8]) / det,
            (h[1] * h[5] - h[2] * h[4]) / det,
            (h[5] * h[6] - h[3] * h[8]) / det,
            (h[0] * h[8] - h[2] * h[6]) / det,
            (h[2] * h[3] - h[0] * h[5]) / det,
            (h[3] * h[7] - h[4] * h[6]) / det,
            (h[1] * h[6] - h[0] * h[7]) / det,
            (h[0] * h[4] - h[1] * h[3]) / det,
        ];
        pr.hrow = [h[6], h[7], h[8]];
        pr.hfwd = h;
        let pv = global.apply(st[P_X], st[P_Y]);
        pr.pvx = pv.x;
        pr.pvy = pv.y;
        pr.has3d = true;
    }
    let tol = (0.35 / s) as f32;
    let mut bw = if st[P_W] > 0.0 { st[P_W] } else { 100.0 };
    let mut bh = if st[P_H] > 0.0 { st[P_H] } else { 100.0 };
    pr.visible = true;
    pr.blur = if st[P_BLUR] > 0.0 { (f64::from(st[P_BLUR]) * global.scale()) as f32 } else { 0.0 };
    pr.opacity = opacity;
    pr.m = m;
    pr.dscale = s as f32;
    pr.color.copy_from_slice(&st[P_BRIGHT..P_BRIGHT + 6]);
    pr.wipes = smp.wipes;
    pr.isolate = l.has_chroma
        || (l.lut.is_some() && l.lut_mix > 0.0)
        || l.has_mask
        || !pr.wipes.is_empty()
        || pr.color.iter().any(|&c| c != 0.0);
    pr.box_w = bw;
    pr.box_h = bh;
    if pr.isolate {
        match m.invert() {
            Some(inv) => pr.inv = inv,
            None => pr.isolate = false,
        }
    }
    if l.kind == Kind::Image || l.kind == Kind::Video {
        pr.picture_kind = true;
        pr.bw = bw;
        pr.bh = bh;
        pr.radius = st[P_RADIUS].max(0.0);
        pr.cover = l.cover;
        let video = l.video;
        let kind = l.kind;
        if kind == Kind::Image && l.image.is_some_and(|i| !sc.images[i].levels.is_empty()) {
            pr.picture = Picture::Image(l.image.expect("checked"));
        } else if kind == Kind::Video && video.is_some_and(|v| sc.videos[v].frame(t, sc.fps)) {
            pr.picture = Picture::Video(video.expect("checked"));
        } else if kind == Kind::Video {
            // no frame (yet): the editor shows a dark box; do the same
            let mut b = Poly::closed();
            for (x, y) in [(-bw / 2.0, -bh / 2.0), (bw / 2.0, -bh / 2.0), (bw / 2.0, bh / 2.0), (-bw / 2.0, bh / 2.0)] {
                b.add(x, y);
            }
            pr.fill = Segs::from_shape(&vec![b], &m);
            pr.fillc = premul(&[0.0, 0.0, 0.0, 0.35], opacity);
            pr.picture_kind = false;
        }
        let c = corners(&m, bw, bh);
        let (x0, y0, x1, y1) = bounds(&c);
        if pr.isolate {
            pr.bx = Rect {
                x0: x0.floor() as i32 - 2,
                y0: y0.floor() as i32 - 2,
                x1: x1.ceil() as i32 + 2,
                y1: y1.ceil() as i32 + 2,
            };
        }
        pr.rect = if pr.picture_kind { Rect::around(x0, y0, x1, y1, 0).clip(cw, chh) } else { pr.fill.rect(cw, chh) };
        return pr;
    }
    let l = &sc.layers[li];
    let mut sh = Shape::new();
    let mut len = 0.0f32;
    match l.kind {
        Kind::Rect => {
            let r = st[P_RADIUS].min((bw / 2.0).min(bh / 2.0)).max(0.0);
            let mut pl = Poly::closed();
            if r <= 0.0 {
                for (x, y) in
                    [(-bw / 2.0, -bh / 2.0), (bw / 2.0, -bh / 2.0), (bw / 2.0, bh / 2.0), (-bw / 2.0, bh / 2.0)]
                {
                    pl.add(x, y);
                }
            } else {
                let cx = [-bw / 2.0 + r, bw / 2.0 - r, bw / 2.0 - r, -bw / 2.0 + r];
                let cy = [-bh / 2.0 + r, -bh / 2.0 + r, bh / 2.0 - r, bh / 2.0 - r];
                let steps = ((PI / 2.0 * f64::from(r) / f64::from(tol)) as f32).ceil().clamp(4.0, 64.0) as i32;
                for c in 0..4 {
                    for i in 0..=steps {
                        let a = PI + f64::from(c) * PI / 2.0 + (PI / 2.0) * f64::from(i) / f64::from(steps);
                        pl.add(cx[c as usize] + r * a.cos() as f32, cy[c as usize] + r * a.sin() as f32);
                    }
                }
            }
            sh.push(pl);
            len = 2.0 * (bw + bh);
        }
        Kind::Ellipse => {
            let (a, b) = ((bw / 2.0).abs(), (bh / 2.0).abs());
            let steps = ((2.0 * PI * f64::from(a.max(b)) / f64::from(tol)) as f32).ceil().clamp(16.0, 512.0) as i32;
            let mut pl = Poly::closed();
            for i in 0..steps {
                let th = 2.0 * PI * f64::from(i) / f64::from(steps);
                pl.add(a * th.cos() as f32, b * th.sin() as f32);
            }
            sh.push(pl);
            let k = f64::from((3.0 * a + b) * (a + 3.0 * b)).sqrt();
            len = (PI * (f64::from(3.0 * (a + b)) - k)) as f32;
        }
        Kind::Polygon => {
            let r = if st[P_RADIUS] > 0.0 { st[P_RADIUS] } else { 100.0 };
            let nside = l.sides.clamp(3, 24);
            let count = if l.star { nside * 2 } else { nside };
            let mut pl = Poly::closed();
            for i in 0..count {
                let rr = if l.star && i % 2 == 1 { r * l.inner } else { r };
                let a = -PI / 2.0 + (f64::from(i) * PI * 2.0) / f64::from(count);
                pl.add(a.cos() as f32 * rr, a.sin() as f32 * rr);
            }
            len = pl.length();
            sh.push(pl);
            bw = r * 2.0;
            bh = r * 2.0;
        }
        Kind::Path => {
            if let Some(d) = &l.d {
                svg_parse(&mut sh, d, tol);
            }
            for pl in &mut sh {
                for p in &mut pl.p {
                    p.x -= bw / 2.0;
                    p.y -= bh / 2.0;
                }
                len += pl.length();
            }
        }
        Kind::Text => {
            let px = if st[P_SIZE] > 0.0 { st[P_SIZE] } else { 48.0 };
            let layout = text::shape(
                glyphs,
                &sc.fonts,
                l.font,
                l.text.as_deref(),
                l.align,
                l.line_height,
                l.width,
                px,
                st[P_DRAW],
                &mut sh,
                tol,
            );
            pr.box_w = layout.box_w;
            pr.box_h = layout.box_h;
        }
        _ => {}
    }
    if l.kind == Kind::Polygon {
        pr.box_w = bw;
        pr.box_h = bh;
    }
    if smp.has_fill && !sh.is_empty() {
        pr.fill = Segs::from_shape(&sh, &m);
        pr.fillc = premul(&smp.fill, opacity);
    }
    let stroke_on = smp.has_stroke && st[P_STROKEW] > 0.0 && (l.kind == Kind::Text || st[P_DRAW] > 0.001);
    if stroke_on && !sh.is_empty() {
        let mut out = Shape::new();
        if l.kind != Kind::Text && st[P_DRAW] < 1.0 {
            let mut budget = len * st[P_DRAW];
            for pl in &sh {
                if budget <= 0.0 {
                    break;
                }
                let (part, left) = pl.trim(budget);
                stroke_poly(&mut out, &part, st[P_STROKEW], tol);
                budget = left;
            }
        } else {
            for pl in &sh {
                stroke_poly(&mut out, pl, st[P_STROKEW], tol);
            }
        }
        pr.stroke = Segs::from_shape(&out, &m);
        pr.strokec = premul(&smp.stroke, opacity);
    }
    pr.rect = pr.fill.rect(cw, chh).union(&pr.stroke.rect(cw, chh));
    if pr.isolate {
        let mut any: Option<(f32, f32, f32, f32)> = None;
        for g in [&pr.fill, &pr.stroke] {
            if g.s.is_empty() {
                continue;
            }
            any = Some(match any {
                None => (g.minx, g.miny, g.maxx, g.maxy),
                Some((x0, y0, x1, y1)) => (x0.min(g.minx), y0.min(g.miny), x1.max(g.maxx), y1.max(g.maxy)),
            });
        }
        match any {
            None => pr.isolate = false,
            Some((x0, y0, x1, y1)) => {
                pr.bx = Rect {
                    x0: x0.floor() as i32 - 2,
                    y0: y0.floor() as i32 - 2,
                    x1: x1.ceil() as i32 + 2,
                    y1: y1.ceil() as i32 + 2,
                }
            }
        }
    }
    pr
}

// ── drawing a prepared layer, one band of rows at a time ─────────────────────

/// A picture level borrowed: an image mipmap or a video frame.
#[derive(Clone, Copy)]
struct View<'a> {
    w: usize,
    h: usize,
    px: &'a [u8],
}

fn sample_level(lv: &View<'_>, u: f32, v: f32) -> [f32; 4] {
    let (u, v) = (u - 0.5, v - 0.5);
    let (xi, yi) = (u.floor() as i32, v.floor() as i32);
    let (fx, fy) = (u - xi as f32, v - yi as f32);
    let mut acc = [0.0f32; 4];
    for j in 0..2 {
        for i in 0..2 {
            let x = (xi + i).max(0).min(lv.w as i32 - 1) as usize;
            let y = (yi + j).max(0).min(lv.h as i32 - 1) as usize;
            let p = &lv.px[(y * lv.w + x) * 4..(y * lv.w + x) * 4 + 4];
            let wgt = (if i == 1 { fx } else { 1.0 - fx }) * (if j == 1 { fy } else { 1.0 - fy });
            let a = f32::from(p[3]) / 255.0;
            acc[0] += f32::from(p[0]) / 255.0 * a * wgt;
            acc[1] += f32::from(p[1]) / 255.0 * a * wgt;
            acc[2] += f32::from(p[2]) / 255.0 * a * wgt;
            acc[3] += a * wgt;
        }
    }
    acc
}

fn sd_round_rect(px: f32, py: f32, hw: f32, hh: f32, r: f32) -> f32 {
    let r = r.min(hw.min(hh));
    let (qx, qy) = (px.abs() - hw + r, py.abs() - hh + r);
    qx.max(0.0).hypot(qy.max(0.0)) + qx.max(qy).min(0.0) - r
}

/// draw_picture for rows [ry0, ry1).
#[allow(clippy::too_many_arguments)]
fn draw_picture(band: &mut [f32], cw: usize, ry0: i32, ry1: i32, pr: &Prepared, levels: &[View<'_>]) {
    let Some(base) = levels.first() else { return };
    if pr.opacity <= 0.0 || base.px.is_empty() {
        return;
    }
    let (bw, bh) = (pr.bw, pr.bh);
    let k = if pr.cover {
        (bw / base.w as f32).max(bh / base.h as f32)
    } else {
        (bw / base.w as f32).min(bh / base.h as f32)
    };
    let (dw, dh) = (base.w as f32 * k, base.h as f32 * k);
    let s = pr.m.scale() as f32;
    let px_per_texel = k * s;
    let mut lvl = 0;
    while lvl + 1 < levels.len() && px_per_texel * (1u32 << (lvl + 1)) as f32 <= 1.0 {
        lvl += 1;
    }
    let lv = &levels[lvl];
    let Some(inv) = pr.m.invert() else { return };
    let (minx, miny, maxx, maxy) = bounds(&corners(&pr.m, bw, bh));
    let x0 = (minx.floor() as i32).max(0);
    let x1 = (maxx.ceil() as i32).min(cw as i32);
    let y0 = (miny.floor() as i32).max(ry0);
    let y1 = (maxy.ceil() as i32).min(ry1);
    let (hw, hh) = (bw.min(dw) / 2.0, bh.min(dh) / 2.0);
    let rr = if pr.radius > 0.0 { pr.radius } else { 0.0 };
    let corner = if pr.cover { rr } else { rr.min(hw.min(hh)) };
    for y in y0..y1 {
        for x in x0..x1 {
            let l = inv.apply(x as f32 + 0.5, y as f32 + 0.5);
            let d = sd_round_rect(l.x, l.y, hw, hh, corner);
            let cov = clampf(0.5 - d * s, 0.0, 1.0);
            if cov <= 0.0 {
                continue;
            }
            let u = (l.x + dw / 2.0) / dw * lv.w as f32;
            let v = (l.y + dh / 2.0) / dh * lv.h as f32;
            let p = sample_level(lv, u, v);
            let a = cov * pr.opacity;
            let inv_a = 1.0 - p[3] * a;
            let at = (((y - ry0) as usize) * cw + x as usize) * 4;
            let dst = &mut band[at..at + 4];
            dst[0] = p[0] * a + dst[0] * inv_a;
            dst[1] = p[1] * a + dst[1] * inv_a;
            dst[2] = p[2] * a + dst[2] * inv_a;
            dst[3] = p[3] * a + dst[3] * inv_a;
        }
    }
}

/// draw_prepared for one band. Text strokes go under the fill, like strokeText then fillText.
fn draw_band(
    band: &mut [f32],
    cw: usize,
    ry0: i32,
    ry1: i32,
    sc: &Scene,
    l: &Layer,
    pr: &Prepared,
    acc: &mut Vec<f32>,
) {
    if !pr.visible {
        return;
    }
    if pr.picture_kind {
        let levels: Vec<View<'_>> = match pr.picture {
            Picture::Image(i) => sc.images[i].levels.iter().map(|l| View { w: l.w, h: l.h, px: &l.px }).collect(),
            Picture::Video(v) => {
                let vid = &sc.videos[v];
                vec![View { w: vid.w, h: vid.h, px: &vid.buf }]
            }
            Picture::None => Vec::new(),
        };
        draw_picture(band, cw, ry0, ry1, pr, &levels);
        return;
    }
    if l.kind == Kind::Text {
        fill_segs(band, cw, ry0, ry1, &pr.stroke, &pr.strokec, acc);
        fill_segs(band, cw, ry0, ry1, &pr.fill, &pr.fillc, acc);
    } else {
        fill_segs(band, cw, ry0, ry1, &pr.fill, &pr.fillc, acc);
        fill_segs(band, cw, ry0, ry1, &pr.stroke, &pr.strokec, acc);
    }
}

// ── effects: the same arithmetic as render.js (effectPixel), so preview and export agree ──

/// color_ops: c = {brightness, contrast, saturation, hue, temperature, fade}.
pub fn color_ops(c: &[f32], rgb: &mut [f32; 3]) {
    let [mut r, mut g, mut b] = *rgb;
    if c[4] != 0.0 {
        r += c[4] * 0.1;
        b -= c[4] * 0.1;
    }
    if c[0] != 0.0 {
        let k = 1.0 + c[0];
        r *= k;
        g *= k;
        b *= k;
    }
    if c[1] != 0.0 {
        let k = 1.0 + c[1];
        r = (r - 0.5) * k + 0.5;
        g = (g - 0.5) * k + 0.5;
        b = (b - 0.5) * k + 0.5;
    }
    if c[2] != 0.0 {
        let l = 0.2126 * r + 0.7152 * g + 0.0722 * b;
        let k = 1.0 + c[2];
        r = l + (r - l) * k;
        g = l + (g - l) * k;
        b = l + (b - l) * k;
    }
    if c[3] != 0.0 {
        let a = c[3] * std::f32::consts::PI / 180.0;
        let (co, si) = (a.cos(), a.sin());
        let nr = r * (0.213 + co * 0.787 - si * 0.213)
            + g * (0.715 - co * 0.715 - si * 0.715)
            + b * (0.072 - co * 0.072 + si * 0.928);
        let ng = r * (0.213 - co * 0.213 + si * 0.143)
            + g * (0.715 + co * 0.285 + si * 0.140)
            + b * (0.072 - co * 0.072 - si * 0.283);
        let nb = r * (0.213 - co * 0.213 - si * 0.787)
            + g * (0.715 - co * 0.715 + si * 0.715)
            + b * (0.072 + co * 0.928 + si * 0.072);
        r = nr;
        g = ng;
        b = nb;
    }
    if c[5] != 0.0 {
        let k = 0.22 * c[5];
        r = r * (1.0 - k) + k;
        g = g * (1.0 - k) + k;
        b = b * (1.0 - k) + k;
    }
    *rgb = [clampf(r, 0.0, 1.0), clampf(g, 0.0, 1.0), clampf(b, 0.0, 1.0)];
}

fn effect_pixel(sc: &Scene, l: &Layer, pr: &Prepared, rgb: &mut [f32; 3], alpha: &mut f32) {
    let [mut r, mut g, mut b] = *rgb;
    if l.has_chroma {
        let y = 0.299 * r + 0.587 * g + 0.114 * b;
        let (mut cb, mut cr) = ((b - y) * 0.564, (r - y) * 0.713);
        let d = (cb - l.kcb).hypot(cr - l.kcr);
        let soft = (l.ksoft * 0.5).max(1e-4);
        *alpha *= clampf((d - l.ksim * 0.5) / soft, 0.0, 1.0);
        let klen = l.kcb.hypot(l.kcr);
        if l.kspill > 0.0 && klen > 1e-6 {
            let proj = (cb * l.kcb + cr * l.kcr) / klen;
            if proj > 0.0 {
                cb -= l.kspill * proj * l.kcb / klen;
                cr -= l.kspill * proj * l.kcr / klen;
                r = y + cr / 0.713;
                b = y + cb / 0.564;
                g = (y - 0.299 * r - 0.114 * b) / 0.587;
            }
        }
    }
    if let Some(lut) = l.lut.and_then(|i| sc.luts[i].as_ref())
        && l.lut_mix > 0.0
    {
        let out = lut.sample(&[clampf(r, 0.0, 1.0), clampf(g, 0.0, 1.0), clampf(b, 0.0, 1.0)]);
        r += (out[0] - r) * l.lut_mix;
        g += (out[1] - g) * l.lut_mix;
        b += (out[2] - b) * l.lut_mix;
    }
    *rgb = [r, g, b];
    color_ops(&pr.color, rgb);
}

/// coverage: how much of the layer stays at layer-space (x, y): its mask times its wipes.
fn coverage(l: &Layer, pr: &Prepared, x: f32, y: f32) -> f32 {
    let s = if pr.dscale > 1e-6 { pr.dscale } else { 1.0 };
    let mut cov = 1.0f32;
    if l.has_mask {
        let [mx, my, mw, mh, mr, feather] = l.mask;
        let (hw, hh) = (mw.abs() / 2.0, mh.abs() / 2.0);
        let (px, py) = (x - mx, y - my);
        let d = if l.mask_ellipse {
            ((px / hw.max(1e-3)).hypot(py / hh.max(1e-3)) - 1.0) * hw.min(hh)
        } else {
            sd_round_rect(px, py, hw, hh, mr.max(0.0))
        };
        let m = clampf(0.5 - d / (feather.max(0.0) + 1.0 / s), 0.0, 1.0);
        cov *= if l.mask_invert { 1.0 - m } else { m };
    }
    for wipe in &pr.wipes {
        let (a, w, h, out) = (wipe.a, pr.box_w, pr.box_h, wipe.out);
        let d = match wipe.kind {
            TransKind::WipeR => {
                if out {
                    (-w / 2.0 + a * w) - x
                } else {
                    x - (-w / 2.0 + (1.0 - a) * w)
                }
            }
            TransKind::WipeL => {
                if out {
                    x - (w / 2.0 - a * w)
                } else {
                    (w / 2.0 - (1.0 - a) * w) - x
                }
            }
            TransKind::WipeD => {
                if out {
                    (-h / 2.0 + a * h) - y
                } else {
                    y - (-h / 2.0 + (1.0 - a) * h)
                }
            }
            TransKind::WipeU => {
                if out {
                    y - (h / 2.0 - a * h)
                } else {
                    (h / 2.0 - (1.0 - a) * h) - y
                }
            }
            _ => x.hypot(y) - (1.0 - a) * w.hypot(h) / 2.0,
        };
        cov *= clampf(0.5 - d * s, 0.0, 1.0);
    }
    cov
}

// ── the engine: canvases, bands, passes ──────────────────────────────────────

pub struct Engine {
    pub w: usize,
    pub h: usize,
    band_h: usize,
    pool: rayon::ThreadPool,
    pub cv: Canvas,
    scratch: Option<Canvas>,
    accum: Option<Canvas>,
    shade: Option<Canvas>,
    warp: Option<Canvas>,
    glyphs: Glyphs,
    /// The layers' state in the last frame drawn, to know when the next one is the same.
    last: Option<Vec<u32>>,
}

/// Does any layer need the second canvas (blur, or effects drawn on the layer alone)?
pub fn needs_scratch(sc: &Scene) -> bool {
    sc.layers.iter().any(|l| {
        l.stat[P_BLUR] > 0.0
            || l.keyed(P_BLUR)
            || l.has_chroma
            || l.lut.is_some()
            || l.has_mask
            || (P_BRIGHT..=P_FADE).any(|p| l.stat[p] != 0.0 || l.keyed(p))
            || l.tin.kind.needs_scratch()
            || l.tout.kind.needs_scratch()
            || l.has_shadow
            || l.mb_samples > 1
            || l.is_3d()
    })
}

pub fn needs_mblur(sc: &Scene) -> bool {
    sc.layers.iter().any(|l| l.mb_samples > 1 && l.kind != Kind::Video)
}

pub fn needs_shadow(sc: &Scene) -> bool {
    sc.layers.iter().any(|l| l.has_shadow)
}

pub fn needs_3d(sc: &Scene) -> bool {
    sc.layers.iter().any(Layer::is_3d)
}

/// setup: buffers for a w x h output, threads lowered to fit the memory cap.
pub fn setup(sc: &Scene, w: usize, h: usize, threads: usize, mem_mb: f64, extra_bytes: f64) -> Result<Engine, String> {
    let frame = (w * h * 4 * 4) as f64;
    let canvases = 1
        + usize::from(needs_scratch(sc))
        + usize::from(needs_mblur(sc))
        + usize::from(needs_shadow(sc))
        + usize::from(needs_3d(sc));
    let videos: f64 = sc.videos.iter().map(|v| v.bytes() as f64).sum();
    let fixed = frame * canvases as f64 + sc.image_bytes() + videos + extra_bytes;
    let mut threads = threads.max(1);
    let mut per_thread;
    loop {
        let bands = threads * 2;
        let band_h = h.div_ceil(bands);
        let cap = ((w + 2) * (band_h + 2)).max(w.max(h));
        per_thread = (cap * 4) as f64;
        let total = fixed + per_thread * threads as f64;
        if mem_mb <= 0.0 || total <= mem_mb * 1024.0 * 1024.0 {
            break;
        }
        if threads == 1 {
            return Err(format!(
                "needs about {:.0} MB, more than --mem {mem_mb:.0} MB allows (raise STUDIO_MEM_MB, or lower the size)",
                total / (1024.0 * 1024.0)
            ));
        }
        threads -= 1;
    }
    eprintln!(
        "sqengine: {w}x{h}, {threads} thread(s), about {:.0} MB",
        (fixed + per_thread * threads as f64) / (1024.0 * 1024.0)
    );
    let pool = rayon::ThreadPoolBuilder::new().num_threads(threads).build().map_err(|e| e.to_string())?;
    let make = |on: bool| on.then(|| Canvas::new(w, h));
    Ok(Engine {
        w,
        h,
        band_h: h.div_ceil(threads * 2).max(1),
        pool,
        cv: Canvas::new(w, h),
        scratch: make(needs_scratch(sc)),
        accum: make(needs_mblur(sc)),
        shade: make(needs_shadow(sc)),
        warp: make(needs_3d(sc)),
        glyphs: Glyphs::default(),
        last: None,
    })
}

/// Rows [y0, y1) of a canvas, in parallel, each with its row slice.
fn rows_mut(c: &mut Canvas, r: Rect, f: impl Fn(usize, &mut [f32]) + Sync + Send) {
    if r.is_empty() {
        return;
    }
    let w = c.w;
    c.px.par_chunks_mut(w * 4)
        .enumerate()
        .skip(r.y0 as usize)
        .take((r.y1 - r.y0) as usize)
        .with_min_len(4)
        .for_each(|(y, row)| f(y, row));
}

/// task_zero over what the canvas has drawn since it was last cleared.
fn zero(c: &mut Canvas) {
    let r = c.dirty;
    let (x0, x1) = (r.x0.max(0) as usize * 4, r.x1.max(0) as usize * 4);
    rows_mut(c, r, |_, row| row[x0..x1].fill(0.0));
    c.dirty = Rect::EMPTY;
}

/// task_composite: dst = src over dst, on the box src has drawn into.
fn composite(dst: &mut Canvas, src: &Canvas) {
    let r = src.dirty.clip(dst.w, dst.h);
    let w = dst.w;
    let (x0, x1) = (r.x0.max(0) as usize, r.x1.max(0) as usize);
    rows_mut(dst, r, |y, d| {
        let s = &src.px[y * w * 4..(y + 1) * w * 4];
        for x in x0..x1 {
            let (s, d) = (&s[x * 4..x * 4 + 4], &mut d[x * 4..x * 4 + 4]);
            let inv = 1.0 - s[3];
            d[0] = s[0] + d[0] * inv;
            d[1] = s[1] + d[1] * inv;
            d[2] = s[2] + d[2] * inv;
            d[3] = s[3] + d[3] * inv;
        }
    });
    dst.dirty = dst.dirty.union(&r);
}

/// blur_radii: three box sizes for a gaussian of this sigma (Kovesi).
fn blur_radii(sigma: f32) -> [usize; 3] {
    let wideal = f64::from(12.0 * sigma * sigma / 3.0 + 1.0).sqrt();
    let mut wl = wideal.floor() as i32;
    if wl % 2 == 0 {
        wl -= 1;
    }
    let wu = wl + 2;
    let mideal =
        f64::from(12.0 * sigma * sigma - (3 * wl * wl) as f32 - (12 * wl) as f32 - 9.0) / (-4.0 * f64::from(wl) - 4.0);
    let m = mideal.round() as i32;
    let mut r = [0usize; 3];
    for (i, slot) in r.iter_mut().enumerate() {
        *slot = (((if (i as i32) < m { wl } else { wu }) - 1) / 2).max(0) as usize;
    }
    r
}

/// box_line: one box blur along a line of n pixels `stride` floats apart.
fn box_line(line: &mut [f32], n: usize, stride: usize, r: usize, tmp: &mut Vec<f32>) {
    if r < 1 || n < 2 {
        return;
    }
    tmp.resize(n, 0.0);
    let w = (2 * r + 1) as f64;
    let last = n as isize - 1;
    for c in 0..4 {
        let mut sum = 0.0f64;
        for i in -(r as isize)..=(r as isize) {
            let k = i.clamp(0, last) as usize;
            sum += f64::from(line[k * stride + c]);
        }
        for (i, slot) in tmp.iter_mut().enumerate().take(n) {
            *slot = (sum / w) as f32;
            let add = (i + r + 1).min(n - 1);
            let sub = i.saturating_sub(r);
            sum += f64::from(line[add * stride + c] - line[sub * stride + c]);
        }
        for (i, v) in tmp.iter().enumerate().take(n) {
            line[i * stride + c] = *v;
        }
    }
}

#[derive(Clone, Copy)]
struct SendPtr(*mut f32);
unsafe impl Send for SendPtr {}
unsafe impl Sync for SendPtr {}

/// run_blur on the box the canvas has drawn into, grown by how far the blur reaches.
fn blur(pool: &rayon::ThreadPool, c: &mut Canvas, sigma: f32) {
    let radii = blur_radii(sigma);
    let reach: usize = radii.iter().sum();
    if c.dirty.is_empty() || reach == 0 {
        return;
    }
    let (w, h) = (c.w, c.h);
    let mut r = c.dirty.grow(reach as i32).clip(w, h);
    // A line shorter than two pixels is left alone by box_line; the whole canvas behaves like the C.
    if r.x1 - r.x0 < 2 {
        r.x0 = 0;
        r.x1 = w as i32;
    }
    if r.y1 - r.y0 < 2 {
        r.y0 = 0;
        r.y1 = h as i32;
    }
    let (x0, x1, y0, y1) = (r.x0 as usize, r.x1 as usize, r.y0 as usize, r.y1 as usize);
    let src_rows = c.dirty;
    pool.install(|| {
        // rows: only those with something in them change
        let row_box = Rect { x0: r.x0, x1: r.x1, y0: src_rows.y0, y1: src_rows.y1 };
        rows_mut_init(c, row_box, |row, tmp| {
            for &k in &radii {
                box_line(&mut row[x0 * 4..x1 * 4], x1 - x0, 4, k, tmp);
            }
        });
        // columns: every column of the box, over the rows the blur reaches
        let ptr = SendPtr(c.px.as_mut_ptr());
        let n = y1 - y0;
        (x0..x1).into_par_iter().with_min_len(8).for_each_init(
            || (Vec::new(), Vec::new()),
            |(col, tmp): &mut (Vec<f32>, Vec<f32>), x| {
                let p = ptr;
                col.resize(n * 4, 0.0);
                // SAFETY: each task owns column x of rows y0..y1; no other task touches it.
                unsafe {
                    for (i, y) in (y0..y1).enumerate() {
                        let at = (y * w + x) * 4;
                        col[i * 4..i * 4 + 4].copy_from_slice(std::slice::from_raw_parts(p.0.add(at), 4));
                    }
                }
                for &k in &radii {
                    box_line(col, n, 4, k, tmp);
                }
                unsafe {
                    for (i, y) in (y0..y1).enumerate() {
                        let at = (y * w + x) * 4;
                        std::slice::from_raw_parts_mut(p.0.add(at), 4).copy_from_slice(&col[i * 4..i * 4 + 4]);
                    }
                }
            },
        );
    });
    c.dirty = c.dirty.union(&r);
}

fn rows_mut_init(c: &mut Canvas, r: Rect, f: impl Fn(&mut [f32], &mut Vec<f32>) + Sync + Send) {
    if r.is_empty() {
        return;
    }
    let w = c.w;
    c.px.par_chunks_mut(w * 4)
        .skip(r.y0 as usize)
        .take((r.y1 - r.y0) as usize)
        .with_min_len(2)
        .for_each_init(Vec::new, |tmp, row| f(row, tmp));
}

impl Engine {
    /// The scale from the video's own size to this engine's.
    fn global(&self, sc: &Scene) -> Mat {
        Mat::new(self.w as f64 / f64::from(sc.w), 0.0, 0.0, self.h as f64 / f64::from(sc.h), 0.0, 0.0)
    }

    /// What every layer looks like at t (and across its shutter): equal signatures, equal frames.
    pub fn signature(&self, sc: &Scene, t: f64) -> Vec<u32> {
        let mut sig = Vec::new();
        for l in &sc.layers {
            let samples = if l.mb_samples > 1 && l.kind != Kind::Video { l.mb_samples } else { 0 };
            let times: Vec<f64> = if samples > 0 {
                let span = f64::from(l.mb_shutter) / 360.0 / sc.fps;
                (0..samples).map(|k| t + ((f64::from(k) + 0.5) / f64::from(samples) - 0.5) * span).collect()
            } else {
                vec![t]
            };
            for tk in times {
                match sample(sc, l, tk) {
                    None => sig.push(u32::MAX),
                    Some(s) => {
                        sig.extend(s.st.iter().map(|v| v.to_bits()));
                        for w in &s.wipes {
                            sig.extend([w.kind as u32, u32::from(w.out), w.a.to_bits()]);
                        }
                        sig.push(s.wipes.len() as u32);
                        sig.extend(s.fill.iter().chain(&s.stroke).map(|v| v.to_bits()));
                        sig.extend([u32::from(s.has_fill), u32::from(s.has_stroke)]);
                        if let Some(v) = l.video {
                            let want = sc.videos[v].wanted(tk, sc.fps);
                            sig.extend([want as u32, (want >> 32) as u32]);
                        }
                    }
                }
            }
        }
        sig
    }

    /// Draw the frame at t into `cv`. False when it is the same as the last one drawn (cv unchanged).
    pub fn render(&mut self, sc: &mut Scene, t: f64) -> bool {
        let sig = self.signature(sc, t);
        if self.last.as_ref() == Some(&sig) {
            return false;
        }
        self.last = Some(sig);
        self.render_frame(sc, t);
        true
    }

    fn clear(&mut self, sc: &Scene) {
        let bg = sc.bg;
        let a = clampf(bg[3], 0.0, 1.0);
        let px = [bg[0] * a, bg[1] * a, bg[2] * a, a];
        let full = self.cv.full();
        self.pool.install(|| {
            rows_mut(&mut self.cv, full, |_, row| {
                for p in row.chunks_exact_mut(4) {
                    p.copy_from_slice(&px);
                }
            })
        });
        self.cv.dirty = full;
    }

    /// task_layer: the layer drawn band by band into the frame or the scratch canvas.
    fn draw(pool: &rayon::ThreadPool, band_h: usize, target: &mut Canvas, sc: &Scene, li: usize, pr: &Prepared) {
        if pr.rect.is_empty() {
            return;
        }
        let w = target.w;
        let h = target.h as i32;
        let l = &sc.layers[li];
        let r = pr.rect;
        pool.install(|| {
            target.px.par_chunks_mut(band_h * w * 4).enumerate().for_each_init(Vec::new, |acc, (band, rows)| {
                let y0 = (band * band_h) as i32;
                let y1 = (y0 + band_h as i32).min(h);
                if y1 <= r.y0 || y0 >= r.y1 {
                    return;
                }
                draw_band(rows, w, y0, y1, sc, l, pr, acc);
            })
        });
        target.dirty = target.dirty.union(&r);
    }

    /// task_effects: colour, key, LUT, mask and wipes on the layer in the scratch canvas.
    fn effects(pool: &rayon::ThreadPool, c: &mut Canvas, sc: &Scene, li: usize, pr: &Prepared) {
        let l = &sc.layers[li];
        let r = pr.bx.clip(c.w, c.h);
        let masked = l.has_mask || !pr.wipes.is_empty();
        let (x0, x1) = (r.x0.max(0) as usize, r.x1.max(0) as usize);
        pool.install(|| {
            rows_mut(c, r, |y, row| {
                for x in x0..x1 {
                    let p = &mut row[x * 4..x * 4 + 4];
                    let mut a = p[3];
                    if a <= 1e-6 {
                        continue;
                    }
                    let mut rgb = [p[0] / a, p[1] / a, p[2] / a];
                    effect_pixel(sc, l, pr, &mut rgb, &mut a);
                    if masked {
                        let q = pr.inv.apply(x as f32 + 0.5, y as f32 + 0.5);
                        a *= coverage(l, pr, q.x, q.y);
                    }
                    p[0] = rgb[0] * a;
                    p[1] = rgb[1] * a;
                    p[2] = rgb[2] * a;
                    p[3] = a;
                }
            })
        });
    }

    /// task_warp: 3D, every device pixel looks up where it falls on the flat layer.
    fn warp(pool: &rayon::ThreadPool, src: &Canvas, dst: &mut Canvas, pr: &Prepared) {
        zero_in(pool, dst);
        if src.dirty.is_empty() {
            return;
        }
        let (w, h) = (src.w, src.h);
        let v = pr.hinv;
        let hr = pr.hrow;
        let (pvx, pvy) = (f64::from(pr.pvx), f64::from(pr.pvy));
        // Where the drawn box lands: its corners projected forward (all in front), else everywhere.
        let s = src.dirty;
        let mut quad = Vec::new();
        for (fx, fy) in [(s.x0 - 1, s.y0 - 1), (s.x1, s.y0 - 1), (s.x1, s.y1), (s.x0 - 1, s.y1)] {
            let (qx, qy) = (f64::from(fx) - pvx + 0.5, f64::from(fy) - pvy + 0.5);
            let wz = hr[0] * qx + hr[1] * qy + hr[2];
            if wz <= 0.0 {
                quad.clear();
                break;
            }
            let hfw = pr.hfwd;
            let (dx, dy) = ((hfw[0] * qx + hfw[1] * qy + hfw[2]) / wz, (hfw[3] * qx + hfw[4] * qy + hfw[5]) / wz);
            quad.push((dx + pvx - 0.5, dy + pvy - 0.5));
        }
        let r = if quad.len() == 4 {
            let minx = quad.iter().map(|p| p.0).fold(f64::INFINITY, f64::min);
            let maxx = quad.iter().map(|p| p.0).fold(f64::NEG_INFINITY, f64::max);
            let miny = quad.iter().map(|p| p.1).fold(f64::INFINITY, f64::min);
            let maxy = quad.iter().map(|p| p.1).fold(f64::NEG_INFINITY, f64::max);
            let c = |v: f64| v.clamp(-1e9, 1e9) as i32;
            Rect { x0: c(minx.floor()) - 2, y0: c(miny.floor()) - 2, x1: c(maxx.ceil()) + 3, y1: c(maxy.ceil()) + 3 }
                .clip(w, h)
        } else {
            dst.full()
        };
        let (x0, x1) = (r.x0.max(0) as usize, r.x1.max(0) as usize);
        pool.install(|| {
            rows_mut(dst, r, |y, d| {
                let ry = y as f64 + 0.5 - pvy;
                for x in x0..x1 {
                    let rx = x as f64 + 0.5 - pvx;
                    let a = v[0] * rx + v[1] * ry + v[2];
                    let b = v[3] * rx + v[4] * ry + v[5];
                    let c = v[6] * rx + v[7] * ry + v[8];
                    let o = &mut d[x * 4..x * 4 + 4];
                    o.fill(0.0);
                    if c.abs() < 1e-12 {
                        continue;
                    }
                    let (qx, qy) = (a / c, b / c);
                    if hr[0] * qx + hr[1] * qy + hr[2] <= 0.0 {
                        continue;
                    }
                    let (fx, fy) = (pvx + qx - 0.5, pvy + qy - 0.5);
                    if fx < -1.0 || fy < -1.0 || fx > w as f64 || fy > h as f64 {
                        continue;
                    }
                    let (ix, iy) = (fx.floor() as i64, fy.floor() as i64);
                    let (tx, ty) = ((fx - ix as f64) as f32, (fy - iy as f64) as f32);
                    for k in 0..4 {
                        let (xx, yy) = (ix + (k & 1), iy + (k >> 1));
                        if xx < 0 || yy < 0 || xx >= w as i64 || yy >= h as i64 {
                            continue;
                        }
                        let wgt = (if k & 1 == 1 { tx } else { 1.0 - tx }) * (if k >> 1 == 1 { ty } else { 1.0 - ty });
                        let at = (yy as usize * w + xx as usize) * 4;
                        let sp = &src.px[at..at + 4];
                        o[0] += sp[0] * wgt;
                        o[1] += sp[1] * wgt;
                        o[2] += sp[2] * wgt;
                        o[3] += sp[3] * wgt;
                    }
                }
            })
        });
        dst.dirty = r;
    }

    /// render_alone: one layer on the scratch canvas, drawn, its effects applied, blurred, turned.
    fn render_alone(&mut self, sc: &Scene, li: usize, pr: &Prepared) {
        let pool = &self.pool;
        let scratch = self.scratch.as_mut().expect("a scratch canvas for layers drawn alone");
        zero_in(pool, scratch);
        Self::draw(pool, self.band_h, scratch, sc, li, pr);
        if pr.isolate {
            Self::effects(pool, scratch, sc, li, pr);
        }
        if pr.blur > 0.0 {
            blur(pool, scratch, pr.blur);
        }
        if pr.has3d
            && let Some(warp) = self.warp.as_mut()
        {
            Self::warp(pool, scratch, warp, pr);
            std::mem::swap(&mut self.scratch, &mut self.warp);
        }
    }

    fn render_frame(&mut self, sc: &mut Scene, t: f64) {
        self.clear(sc);
        let global = self.global(sc);
        let gs = global.scale();
        for li in 0..sc.layers.len() {
            let (samples, shutter, has_shadow) = {
                let l = &sc.layers[li];
                (if l.mb_samples > 1 && l.kind != Kind::Video { l.mb_samples } else { 0 }, l.mb_shutter, l.has_shadow)
            };
            let src_is_accum;
            if samples > 0 {
                let span = f64::from(shutter) / 360.0 / sc.fps;
                let mut any = false;
                let accum = self.accum.as_mut().expect("a canvas for motion blur");
                zero_in(&self.pool, accum);
                let weight = 1.0f32 / samples as f32;
                for k in 0..samples {
                    let tk = t + ((f64::from(k) + 0.5) / f64::from(samples) - 0.5) * span;
                    let pr = prepare(sc, &mut self.glyphs, li, tk, &global, self.w, self.h);
                    if pr.visible {
                        self.render_alone(sc, li, &pr);
                        let (scratch, accum) =
                            (self.scratch.as_ref().expect("scratch"), self.accum.as_mut().expect("accum"));
                        accum_add(&self.pool, accum, scratch, weight);
                        any = true;
                    }
                }
                if !any {
                    continue;
                }
                src_is_accum = true;
            } else {
                let pr = prepare(sc, &mut self.glyphs, li, t, &global, self.w, self.h);
                if !pr.visible {
                    continue;
                }
                let alone = pr.blur > 0.0 || pr.isolate || has_shadow || pr.has3d;
                if !alone {
                    Self::draw(&self.pool, self.band_h, &mut self.cv, sc, li, &pr);
                    continue;
                }
                self.render_alone(sc, li, &pr);
                src_is_accum = false;
            }
            let src =
                if src_is_accum { self.accum.as_ref() } else { self.scratch.as_ref() }.expect("the layer's canvas");
            if has_shadow {
                let l = &sc.layers[li];
                let rad = f64::from(l.sh_angle) * PI / 180.0;
                let dx = (f64::from(l.sh_dist) * rad.cos() * gs) as f32;
                let dy = (f64::from(l.sh_dist) * rad.sin() * gs) as f32;
                let col =
                    [l.sh_rgb[0] * l.sh_opacity, l.sh_rgb[1] * l.sh_opacity, l.sh_rgb[2] * l.sh_opacity, l.sh_opacity];
                let shade = self.shade.as_mut().expect("a canvas for shadows");
                shadow(&self.pool, src, shade, dx, dy, col);
                if l.sh_blur > 0.0 {
                    blur(&self.pool, shade, (f64::from(l.sh_blur) * gs) as f32);
                }
                self.pool.install(|| composite(&mut self.cv, shade));
            }
            let src =
                if src_is_accum { self.accum.as_ref() } else { self.scratch.as_ref() }.expect("the layer's canvas");
            self.pool.install(|| composite(&mut self.cv, src));
        }
        if sc.has_grade {
            let gr = sc.grade;
            let (w, h) = (self.cv.w, self.cv.h);
            let full = self.cv.full();
            self.pool.install(|| {
                rows_mut(&mut self.cv, full, |y, row| {
                    let v = ((y as f32 + 0.5) / h as f32 - 0.5) * 2.0;
                    for x in 0..w {
                        let p = &mut row[x * 4..x * 4 + 4];
                        let a = p[3];
                        if a <= 1e-6 {
                            continue;
                        }
                        let mut rgb = [p[0] / a, p[1] / a, p[2] / a];
                        color_ops(&gr, &mut rgb);
                        if gr[6] > 0.0 {
                            let u = ((x as f32 + 0.5) / w as f32 - 0.5) * 2.0;
                            let r = ((u * u + v * v) / 2.0).sqrt();
                            let k = clampf((r - 0.35) / 0.65, 0.0, 1.0);
                            let dark = 1.0 - gr[6] * 0.8 * k * k * (3.0 - 2.0 * k);
                            rgb = [rgb[0] * dark, rgb[1] * dark, rgb[2] * dark];
                        }
                        p[0] = rgb[0] * a;
                        p[1] = rgb[1] * a;
                        p[2] = rgb[2] * a;
                    }
                })
            });
        }
    }

    /// to_rgba8: un-premultiplied bytes of the frame, in parallel.
    pub fn to_rgba8(&self, out: &mut [u8]) {
        let w = self.cv.w;
        let px = &self.cv.px;
        self.pool.install(|| {
            out.par_chunks_mut(w * 4).enumerate().for_each(|(y, row)| {
                let src = &px[y * w * 4..(y + 1) * w * 4];
                for (o, p) in row.chunks_exact_mut(4).zip(src.chunks_exact(4)) {
                    let a = p[3];
                    let k = if a > 1e-6 && a < 0.999 { 1.0 / a } else { 1.0 };
                    for c in 0..3 {
                        o[c] = (clampf(p[c] * k, 0.0, 1.0) * 255.0 + 0.5) as u8;
                    }
                    o[3] = (clampf(a, 0.0, 1.0) * 255.0 + 0.5) as u8;
                }
            })
        });
    }
}

fn zero_in(pool: &rayon::ThreadPool, c: &mut Canvas) {
    pool.install(|| zero(c));
}

/// task_accum: accum += src * weight (premultiplied, so the sum is the average).
fn accum_add(pool: &rayon::ThreadPool, accum: &mut Canvas, src: &Canvas, weight: f32) {
    let r = src.dirty;
    let w = accum.w;
    let (x0, x1) = (r.x0.max(0) as usize * 4, r.x1.max(0) as usize * 4);
    pool.install(|| {
        rows_mut(accum, r, |y, row| {
            let s = &src.px[y * w * 4..(y + 1) * w * 4];
            for i in x0..x1 {
                row[i] += s[i] * weight;
            }
        })
    });
    accum.dirty = accum.dirty.union(&r);
}

/// task_shadow: the layer's alpha moved by (dx, dy), bilinear, in the shadow colour.
fn shadow(pool: &rayon::ThreadPool, src: &Canvas, shade: &mut Canvas, dx: f32, dy: f32, col: [f32; 4]) {
    zero_in(pool, shade);
    let s = src.dirty;
    if s.is_empty() {
        return;
    }
    let (w, h) = (src.w, src.h);
    let r = Rect::around(s.x0 as f32 + dx, s.y0 as f32 + dy, s.x1 as f32 + dx, s.y1 as f32 + dy, 2).clip(w, h);
    let (x0, x1) = (r.x0.max(0) as usize, r.x1.max(0) as usize);
    pool.install(|| {
        rows_mut(shade, r, |y, d| {
            for x in x0..x1 {
                let (sx, sy) = (x as f32 - dx, y as f32 - dy);
                let (ix, iy) = (sx.floor() as i32, sy.floor() as i32);
                let (fx, fy) = (sx - ix as f32, sy - iy as f32);
                let mut a = 0.0f32;
                for k in 0..4 {
                    let (xx, yy) = (ix + (k & 1), iy + (k >> 1));
                    if xx < 0 || yy < 0 || xx >= w as i32 || yy >= h as i32 {
                        continue;
                    }
                    let wgt = (if k & 1 == 1 { fx } else { 1.0 - fx }) * (if k >> 1 == 1 { fy } else { 1.0 - fy });
                    a += src.px[(yy as usize * w + xx as usize) * 4 + 3] * wgt;
                }
                let o = &mut d[x * 4..x * 4 + 4];
                o[0] = col[0] * a;
                o[1] = col[1] * a;
                o[2] = col[2] * a;
                o[3] = col[3] * a;
            }
        })
    });
    shade.dirty = r;
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn blur_radii_follow_the_gaussian() {
        assert_eq!(blur_radii(0.1), [0, 0, 0]);
        let r = blur_radii(10.0);
        assert!(r.iter().all(|&k| (8..=10).contains(&k)), "{r:?}");
    }

    #[test]
    fn box_line_keeps_the_sum() {
        let mut line = vec![0.0f32; 40 * 4];
        line[20 * 4 + 3] = 1.0;
        let mut tmp = Vec::new();
        box_line(&mut line, 40, 4, 3, &mut tmp);
        let total: f32 = (0..40).map(|i| line[i * 4 + 3]).sum();
        assert!((total - 1.0).abs() < 1e-5);
        assert_eq!(line[16 * 4 + 3], 0.0);
        assert!(line[17 * 4 + 3] > 0.0);
    }

    #[test]
    fn color_ops_leave_a_neutral_colour_alone() {
        let mut rgb = [0.25, 0.5, 0.75];
        color_ops(&[0.0; 6], &mut rgb);
        assert_eq!(rgb, [0.25, 0.5, 0.75]);
    }
}
