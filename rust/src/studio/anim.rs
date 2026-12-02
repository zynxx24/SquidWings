//! Easing, keyframe tracks and the wiggle noise: sqengine.c's arithmetic, operation for operation,
//! which is also render.js's (the editor preview), so preview and export move the same way.

use std::f64::consts::PI;

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum EaseKind {
    Linear,
    In,
    Out,
    InOut,
    OutBack,
    OutElastic,
    Hold,
    InBack,
    OutBounce,
    Bezier,
    Smooth,
}

/// A named curve, or cubic-bezier(x1,y1,x2,y2) from the editor's curve editor.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Ease {
    pub kind: EaseKind,
    pub x1: f32,
    pub y1: f32,
    pub x2: f32,
    pub y2: f32,
}

impl Default for Ease {
    fn default() -> Self {
        Ease { kind: EaseKind::Linear, x1: 0.0, y1: 0.0, x2: 1.0, y2: 1.0 }
    }
}

/// `sscanf(s, "%f ,%f ,%f ,%f")` after "cubic-bezier(": four floats split by optional spaces and commas.
fn four_floats(s: &str) -> Option<[f32; 4]> {
    let mut out = [0.0f32; 4];
    let mut rest = s;
    for (i, slot) in out.iter_mut().enumerate() {
        if i > 0 {
            rest = rest.trim_start_matches(|c: char| c.is_ascii_whitespace());
            rest = rest.strip_prefix(',')?;
        }
        rest = rest.trim_start_matches(|c: char| c.is_ascii_whitespace());
        let (value, used) = super::num::strtod_prefix(rest)?;
        *slot = value as f32;
        rest = &rest[used..];
    }
    Some(out)
}

impl Ease {
    pub fn parse(s: &str) -> Ease {
        let mut e = Ease::default();
        if let Some(rest) = s.strip_prefix("cubic-bezier(") {
            if let Some([x1, y1, x2, y2]) = four_floats(rest) {
                e = Ease { kind: EaseKind::Bezier, x1, y1, x2, y2 };
            }
            return e;
        }
        e.kind = match s {
            "in" => EaseKind::In,
            "out" => EaseKind::Out,
            "inOut" => EaseKind::InOut,
            "outBack" => EaseKind::OutBack,
            "outElastic" => EaseKind::OutElastic,
            "hold" => EaseKind::Hold,
            "inBack" => EaseKind::InBack,
            "outBounce" => EaseKind::OutBounce,
            "smooth" => EaseKind::Smooth,
            _ => EaseKind::Linear,
        };
        e
    }

    pub fn apply(&self, p: f64) -> f64 {
        match self.kind {
            EaseKind::In => p * p * p,
            EaseKind::Out => 1.0 - (1.0 - p).powf(3.0),
            EaseKind::InOut | EaseKind::Smooth => {
                if p < 0.5 {
                    4.0 * p * p * p
                } else {
                    1.0 - (-2.0 * p + 2.0).powf(3.0) / 2.0
                }
            }
            EaseKind::OutBack => {
                let (c1, c3) = (1.70158, 1.70158 + 1.0);
                1.0 + c3 * (p - 1.0).powf(3.0) + c1 * (p - 1.0).powf(2.0)
            }
            EaseKind::OutElastic => {
                if p == 0.0 || p == 1.0 {
                    p
                } else {
                    2f64.powf(-10.0 * p) * ((p * 10.0 - 0.75) * (2.0 * PI / 3.0)).sin() + 1.0
                }
            }
            EaseKind::Hold => 0.0,
            EaseKind::InBack => {
                let (c1, c3) = (1.70158, 1.70158 + 1.0);
                c3 * p * p * p - c1 * p * p
            }
            EaseKind::OutBounce => {
                let (n1, d1) = (7.5625, 2.75);
                let mut p = p;
                if p < 1.0 / d1 {
                    n1 * p * p
                } else if p < 2.0 / d1 {
                    p -= 1.5 / d1;
                    n1 * p * p + 0.75
                } else if p < 2.5 / d1 {
                    p -= 2.25 / d1;
                    n1 * p * p + 0.9375
                } else {
                    p -= 2.625 / d1;
                    n1 * p * p + 0.984375
                }
            }
            EaseKind::Bezier => self.bezier(p),
            EaseKind::Linear => p,
        }
    }

    fn bezier(&self, x: f64) -> f64 {
        fn at(t: f64, p1: f64, p2: f64) -> f64 {
            let u = 1.0 - t;
            3.0 * u * u * t * p1 + 3.0 * u * t * t * p2 + t * t * t
        }
        fn slope(t: f64, p1: f64, p2: f64) -> f64 {
            let u = 1.0 - t;
            3.0 * u * u * p1 + 6.0 * u * t * (p2 - p1) + 3.0 * t * t * (1.0 - p2)
        }
        if x <= 0.0 {
            return 0.0;
        }
        if x >= 1.0 {
            return 1.0;
        }
        let (x1, x2, y1, y2) = (f64::from(self.x1), f64::from(self.x2), f64::from(self.y1), f64::from(self.y2));
        let mut t = x;
        for _ in 0..8 {
            let err = at(t, x1, x2) - x;
            if err.abs() < 1e-7 && (0.0..=1.0).contains(&t) {
                return at(t, y1, y2);
            }
            let d = slope(t, x1, x2);
            if d.abs() < 1e-6 {
                break;
            }
            t -= err / d;
        }
        let (mut lo, mut hi) = (0.0, 1.0);
        t = x;
        for _ in 0..60 {
            let v = at(t, x1, x2);
            if (v - x).abs() < 1e-7 {
                break;
            }
            if v < x {
                lo = t;
            } else {
                hi = t;
            }
            t = (lo + hi) / 2.0;
        }
        at(t, y1, y2)
    }
}

#[derive(Clone, Copy, Debug)]
pub struct Key {
    pub t: f32,
    pub v: f32,
    pub c: [f32; 4],
    pub has_color: bool,
    pub ease: Ease,
}

/// A layer property's keyframes in the order the scene lists them.
#[derive(Clone, Debug, Default)]
pub struct Track {
    pub keys: Vec<Key>,
}

impl Track {
    /// track_num: the value at time t.
    pub fn num(&self, t: f64, fallback: f32) -> f32 {
        let k = &self.keys;
        let Some(last) = k.last() else { return fallback };
        if t <= f64::from(k[0].t) {
            return k[0].v;
        }
        if t >= f64::from(last.t) {
            return last.v;
        }
        for i in 0..k.len() - 1 {
            let (a, b) = (&k[i], &k[i + 1]);
            if t >= f64::from(a.t) && t < f64::from(b.t) {
                // float arithmetic where C has two floats, double where a double joins in
                let mut span = f64::from(b.t - a.t);
                if span == 0.0 {
                    span = 1.0;
                }
                if a.ease.kind == EaseKind::Smooth {
                    let pa = if i > 0 { Some(&k[i - 1]) } else { None };
                    let nb = k.get(i + 2);
                    let m0 = match pa {
                        Some(pa) if f64::from(b.t - pa.t) > 1e-9 => f64::from((b.v - pa.v) / (b.t - pa.t)),
                        _ => 0.0,
                    };
                    let m1 = match nb {
                        Some(nb) if f64::from(nb.t - a.t) > 1e-9 => f64::from((nb.v - a.v) / (nb.t - a.t)),
                        _ => 0.0,
                    };
                    let s = (t - f64::from(a.t)) / span;
                    let (s2, s3) = (s * s, s * s * s);
                    return ((2.0 * s3 - 3.0 * s2 + 1.0) * f64::from(a.v)
                        + (s3 - 2.0 * s2 + s) * span * m0
                        + (-2.0 * s3 + 3.0 * s2) * f64::from(b.v)
                        + (s3 - s2) * span * m1) as f32;
                }
                let p = a.ease.apply((t - f64::from(a.t)) / span);
                return (f64::from(a.v) + f64::from(b.v - a.v) * p) as f32;
            }
        }
        last.v
    }

    /// track_color: the colour at time t, and whether there is one.
    pub fn color(&self, t: f64, fallback: [f32; 4], fallback_has: bool) -> ([f32; 4], bool) {
        let k = &self.keys;
        let Some(last) = k.last() else { return (fallback, fallback_has) };
        if t <= f64::from(k[0].t) {
            return (k[0].c, k[0].has_color);
        }
        if t >= f64::from(last.t) {
            return (last.c, last.has_color);
        }
        for i in 0..k.len() - 1 {
            let (a, b) = (&k[i], &k[i + 1]);
            if t >= f64::from(a.t) && t < f64::from(b.t) {
                let mut span = f64::from(b.t - a.t);
                if span == 0.0 {
                    span = 1.0;
                }
                let p = a.ease.apply((t - f64::from(a.t)) / span);
                if !a.has_color || !b.has_color {
                    let pick = if p < 0.5 { a } else { b };
                    return (pick.c, pick.has_color);
                }
                let out = std::array::from_fn(|c| (f64::from(a.c[c]) + f64::from(b.c[c] - a.c[c]) * p) as f32);
                return (out, true);
            }
        }
        (last.c, last.has_color)
    }
}

/// wiggle_hash: the engine's 32-bit integer hash, a value in -1..1.
pub fn wiggle_hash(seed: u32, channel: u32, i: u32) -> f64 {
    let mut h = seed.wrapping_mul(0x9E37_79B1) ^ channel.wrapping_mul(0x85EB_CA77) ^ i.wrapping_mul(0xC2B2_AE3D);
    h ^= h >> 15;
    h = h.wrapping_mul(0x2C1B_3C6D);
    h ^= h >> 12;
    h = h.wrapping_mul(0x297A_2D39);
    h ^= h >> 15;
    f64::from(h) / 4294967295.0 * 2.0 - 1.0
}

/// wiggle_noise: through a new random target every 1/freq seconds, smoothstepped.
pub fn wiggle_noise(seed: u32, channel: u32, u: f64) -> f64 {
    let u = if u < 0.0 { 0.0 } else { u };
    let fl = u.floor();
    let f = u - fl;
    let i = fl as u32;
    let a = wiggle_hash(seed, channel, i);
    let b = wiggle_hash(seed, channel, i.wrapping_add(1));
    let w = f * f * (3.0 - 2.0 * f);
    a + (b - a) * w
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn eases_end_where_they_should() {
        for name in ["in", "out", "inOut", "outBack", "outElastic", "inBack", "outBounce", "smooth", "linear"] {
            let e = Ease::parse(name);
            assert!((e.apply(1.0) - 1.0).abs() < 1e-9, "{name}");
            assert!(e.apply(0.0).abs() < 1e-9, "{name}");
        }
        let b = Ease::parse("cubic-bezier(0.25, 0.1, 0.25, 1)");
        assert_eq!(b.kind, EaseKind::Bezier);
        assert!((b.apply(0.5) - 0.8024).abs() < 1e-3);
        assert_eq!(Ease::parse("cubic-bezier(1,2)").kind, EaseKind::Linear);
    }

    #[test]
    fn tracks_hold_their_ends_and_interpolate_between() {
        let key = |t, v| Key { t, v, c: [0.0; 4], has_color: false, ease: Ease::default() };
        let tr = Track { keys: vec![key(1.0, 10.0), key(2.0, 20.0)] };
        assert_eq!(tr.num(0.0, 5.0), 10.0);
        assert_eq!(tr.num(1.5, 5.0), 15.0);
        assert_eq!(tr.num(9.0, 5.0), 20.0);
        assert_eq!(Track::default().num(1.0, 5.0), 5.0);
    }

    #[test]
    fn wiggle_is_repeatable_and_bounded() {
        for i in 0..100 {
            let v = wiggle_noise(7, 1, f64::from(i) * 0.37);
            assert!((-1.0..=1.0).contains(&v));
            assert_eq!(v, wiggle_noise(7, 1, f64::from(i) * 0.37));
        }
    }
}
