//! A picture described in words and numbers, for a model that cannot see it: which colours it holds
//! and where, what each third of the frame looks like, where the eye goes, which parts are empty, and
//! every line of text with its box, its colour, the colour behind it and whether it can be read.
//!
//! It measures pixels; it does not recognise objects. A face, a cat or a logo is a coloured shape
//! here, and the summary says so, so the model never claims more than it was told.

mod colour;

use image::RgbImage;
use serde::Serialize;

/// The map is measured on a copy this long on its longest side: enough for thirds and a sketch.
const SMALL_SIDE: u32 = 160;
const PALETTE: usize = 6;
/// Palette colours closer than this (CIE76) are one colour to a viewer.
const SAME_COLOUR: f64 = 10.0;
const MIN_SHARE: f64 = 0.015;
/// A colour "sits" in a third when it covers this much of it.
const ZONE_SHARE: f64 = 0.3;
/// Mean change in lightness between neighbouring pixels of the small copy: below QUIET a third is
/// plain (sky, wall, a flat background), above BUSY it is full of detail.
const QUIET: f64 = 2.5;
const BUSY: f64 = 7.0;
/// Text this close to an edge (share of the side) is at risk of being cut on a phone or a TV.
const EDGE: f64 = 0.03;
/// Text at least this tall (share of the picture's height) counts as large under WCAG.
const LARGE_TEXT: f64 = 0.03;
const MAX_SAMPLES: usize = 6000;
/// Share of a box's height pulled in from each side before sampling its colours.
const BOX_INSET: f64 = 0.08;
/// Share of the ink pixels, furthest from the paper, that give the ink its colour.
const INK_CORE: f64 = 0.4;
const MIN_SCORE: f64 = 0.5;
/// A colour holding this share of the picture is ground, not subject: 1 / (1 + share * RARE_SCALE).
const RARE_SCALE: f64 = 50.0;
const PLAIN_SHARE: f64 = 0.9;
/// Lines of text written out in the summary; the rest stay in `text`.
const SUMMARY_LINES: usize = 30;
const SHORT_SCORE: f64 = 0.85;

const ROWS: [&str; 3] = ["atas", "tengah", "bawah"];
const COLS: [&str; 3] = ["kiri", "tengah", "kanan"];

/// One line of text and its box in the picture's own pixels.
pub struct Text {
    pub text: String,
    pub score: f64,
    pub x0: f64,
    pub y0: f64,
    pub x1: f64,
    pub y1: f64,
}

#[derive(Serialize)]
pub struct Swatch {
    pub key: char,
    pub hex: String,
    pub name: String,
    /// Share of the picture, 0..1.
    pub share: f64,
    /// Thirds where it covers at least ZONE_SHARE.
    pub zones: Vec<String>,
    /// Where its pixels are on average, in percent of width and height.
    pub center: [u32; 2],
    #[serde(skip)]
    lab: [f64; 3],
}

#[derive(Serialize)]
pub struct Zone {
    pub name: String,
    pub colour: char,
    pub hex: String,
    pub light: u32,
    pub detail: &'static str,
    pub text: bool,
}

#[derive(Serialize)]
pub struct Focus {
    /// Box in percent: x0, y0, x1, y1.
    pub box_pct: [u32; 4],
    pub zone: String,
    pub hex: String,
    pub name: String,
}

#[derive(Serialize)]
pub struct Line {
    pub text: String,
    pub score: f64,
    /// Box in pixels: x, y, width, height.
    pub box_px: [u32; 4],
    /// Box in percent: x0, y0, x1, y1.
    pub box_pct: [u32; 4],
    pub zone: String,
    /// Height as a share of the picture's height, in percent.
    pub size_pct: f64,
    pub colour: String,
    pub colour_name: String,
    pub background: String,
    pub background_name: String,
    pub contrast: f64,
    pub readable: bool,
    pub near_edge: bool,
}

#[derive(Serialize)]
pub struct Map {
    pub width: u32,
    pub height: u32,
    pub shape: String,
    /// Mean lightness, 0 black .. 100 white.
    pub light: u32,
    /// Spread of lightness: under 12 flat, over 22 punchy.
    pub contrast: u32,
    /// Mean colourfulness (Lab chroma).
    pub saturation: u32,
    /// Mean Lab b: above 0 warm (yellow), below cool (blue).
    pub warmth: i32,
    /// Share of pixels crushed to black and blown to white, in percent.
    pub clipped: [f64; 2],
    pub palette: Vec<Swatch>,
    pub zones: Vec<Zone>,
    pub focus: Option<Focus>,
    pub empty: Vec<String>,
    pub text_read: bool,
    pub text: Vec<Line>,
    pub sketch: Vec<String>,
    pub summary: String,
}

struct Pixels {
    width: usize,
    height: usize,
    rgb: Vec<[f64; 3]>,
    lab: Vec<[f64; 3]>,
    /// How rare each pixel's colour is in the picture, 0..1: a sun on a big sky is rare, the sky is not.
    rare: Vec<f64>,
}

impl Pixels {
    fn of(image: &RgbImage) -> Self {
        let (w, h) = (image.width().max(1), image.height().max(1));
        let scale = (SMALL_SIDE as f64 / w.max(h) as f64).min(1.0);
        let (sw, sh) = (((w as f64 * scale).round() as u32).max(1), ((h as f64 * scale).round() as u32).max(1));
        let small = if (sw, sh) == (w, h) { image.clone() } else { image::imageops::thumbnail(image, sw, sh) };
        let rgb: Vec<[f64; 3]> = small.pixels().map(|p| [p[0] as f64, p[1] as f64, p[2] as f64]).collect();
        let lab = rgb.iter().map(|&c| colour::lab(c)).collect();
        let mut counts = vec![0usize; 4096];
        for c in &rgb {
            counts[bin(c)] += 1;
        }
        let total = rgb.len().max(1) as f64;
        let rare = rgb.iter().map(|c| 1.0 / (1.0 + counts[bin(c)] as f64 / total * RARE_SCALE)).collect();
        Self { width: sw as usize, height: sh as usize, rgb, lab, rare }
    }

    /// Mean change in lightness to the right and below, per pixel.
    fn detail(&self) -> Vec<f64> {
        let (w, h) = (self.width, self.height);
        (0..w * h)
            .map(|i| {
                let (x, y) = (i % w, i / w);
                let l = self.lab[i][0];
                let right = if x + 1 < w { (self.lab[i + 1][0] - l).abs() } else { 0.0 };
                let down = if y + 1 < h { (self.lab[i + w][0] - l).abs() } else { 0.0 };
                (right + down) / 2.0
            })
            .collect()
    }

    fn zone_of(&self, i: usize) -> usize {
        let (x, y) = (i % self.width, i / self.width);
        (y * 3 / self.height).min(2) * 3 + (x * 3 / self.width).min(2)
    }
}

/// The 4096-bin histogram slot of a colour: 4 bits per channel.
fn bin(rgb: &[f64; 3]) -> usize {
    ((rgb[0] as usize) >> 4) << 8 | ((rgb[1] as usize) >> 4) << 4 | (rgb[2] as usize) >> 4
}

fn zone_name(index: usize) -> String {
    let (row, col) = (ROWS[index / 3], COLS[index % 3]);
    match (row, col) {
        ("tengah", "tengah") => "tengah".to_string(),
        (_, "tengah") => format!("tengah {row}"),
        _ => format!("{col} {row}"),
    }
}

/// The zone holding a point given in shares of width and height.
fn zone_at(x: f64, y: f64) -> usize {
    let third = |v: f64| ((v * 3.0).floor() as usize).min(2);
    third(y.clamp(0.0, 1.0)) * 3 + third(x.clamp(0.0, 1.0))
}

fn shape(w: u32, h: u32) -> String {
    const RATIOS: [(u32, u32); 10] =
        [(16, 9), (9, 16), (1, 1), (4, 3), (3, 4), (4, 5), (5, 4), (3, 2), (2, 3), (21, 9)];
    let ratio = w as f64 / h.max(1) as f64;
    let kind = if ratio > 1.05 {
        "lanskap"
    } else if ratio < 0.95 {
        "potret"
    } else {
        "persegi"
    };
    match RATIOS.iter().find(|(a, b)| (ratio / (*a as f64 / *b as f64) - 1.0).abs() < 0.03) {
        Some((a, b)) => format!("{kind} {a}:{b}"),
        None => format!("{kind} {ratio:.2}:1"),
    }
}

/// k-means over a 4096-bin histogram, seeded from the most common bin and then the bins that are
/// both common and far from every seed: deterministic, and a few milliseconds on any picture.
fn palette(px: &Pixels) -> Vec<([f64; 3], [f64; 3], f64)> {
    let mut bins: Vec<([f64; 3], [f64; 3], f64)> = vec![([0.0; 3], [0.0; 3], 0.0); 4096];
    for (rgb, lab) in px.rgb.iter().zip(&px.lab) {
        let bin = &mut bins[bin(rgb)];
        for c in 0..3 {
            bin.0[c] += rgb[c];
            bin.1[c] += lab[c];
        }
        bin.2 += 1.0;
    }
    let bins: Vec<([f64; 3], [f64; 3], f64)> = bins
        .into_iter()
        .filter(|b| b.2 > 0.0)
        .map(|(rgb, lab, n)| (rgb.map(|v| v / n), lab.map(|v| v / n), n))
        .collect();
    let Some(first) = bins.iter().max_by(|a, b| a.2.total_cmp(&b.2)) else {
        return Vec::new();
    };
    let mut centres = vec![first.1];
    while centres.len() < PALETTE.min(bins.len()) {
        let far = bins.iter().max_by(|a, b| {
            let score = |bin: &([f64; 3], [f64; 3], f64)| {
                bin.2 * centres.iter().map(|c| colour::delta(*c, bin.1)).fold(f64::MAX, f64::min).powi(2)
            };
            score(a).total_cmp(&score(b))
        });
        match far {
            Some(bin) if centres.iter().all(|c| colour::delta(*c, bin.1) > 1.0) => centres.push(bin.1),
            _ => break,
        }
    }
    let mut groups = vec![([0.0; 3], [0.0; 3], 0.0); centres.len()];
    for _ in 0..15 {
        groups = vec![([0.0; 3], [0.0; 3], 0.0); centres.len()];
        for (rgb, lab, n) in &bins {
            let k = nearest(&centres, *lab);
            for c in 0..3 {
                groups[k].0[c] += rgb[c] * n;
                groups[k].1[c] += lab[c] * n;
            }
            groups[k].2 += n;
        }
        for (centre, group) in centres.iter_mut().zip(&groups) {
            if group.2 > 0.0 {
                *centre = group.1.map(|v| v / group.2);
            }
        }
    }
    let total = px.rgb.len().max(1) as f64;
    let mut found: Vec<([f64; 3], [f64; 3], f64)> = groups
        .into_iter()
        .filter(|g| g.2 > 0.0)
        .map(|(rgb, lab, n)| (rgb.map(|v| v / n), lab.map(|v| v / n), n / total))
        .collect();
    found.sort_by(|a, b| b.2.total_cmp(&a.2));
    let mut merged: Vec<([f64; 3], [f64; 3], f64)> = Vec::new();
    for colour in found {
        match merged.iter_mut().find(|m| colour::delta(m.1, colour.1) < SAME_COLOUR) {
            Some(m) => {
                let n = m.2 + colour.2;
                for c in 0..3 {
                    m.0[c] = (m.0[c] * m.2 + colour.0[c] * colour.2) / n;
                    m.1[c] = (m.1[c] * m.2 + colour.1[c] * colour.2) / n;
                }
                m.2 = n;
            }
            None => merged.push(colour),
        }
    }
    merged.retain(|m| m.2 >= MIN_SHARE);
    merged.sort_by(|a, b| b.2.total_cmp(&a.2));
    merged
}

fn nearest(centres: &[[f64; 3]], lab: [f64; 3]) -> usize {
    (0..centres.len())
        .min_by(|&a, &b| colour::delta(centres[a], lab).total_cmp(&colour::delta(centres[b], lab)))
        .unwrap_or(0)
}

/// The weighted value below which `share` of the weight lies.
fn percentile(points: &mut [(f64, f64)], share: f64) -> f64 {
    points.sort_by(|a, b| a.0.total_cmp(&b.0));
    let total: f64 = points.iter().map(|p| p.1).sum();
    let mut seen = 0.0;
    for &(value, weight) in points.iter() {
        seen += weight;
        if seen >= total * share {
            return value;
        }
    }
    points.last().map_or(0.0, |p| p.0)
}

fn pct(v: f64) -> u32 {
    (v * 100.0).round().clamp(0.0, 100.0) as u32
}

/// The ink and the paper of one text box: two groups of lightness, the smaller one is the ink.
fn ink_and_paper(image: &RgbImage, line: &Text) -> ([f64; 3], [f64; 3]) {
    let (w, h) = (image.width() as f64, image.height() as f64);
    // OCR boxes are padded: pulled in a little, they stop catching the shadow or border next door.
    let pad = (line.y1 - line.y0) * BOX_INSET;
    let (bx0, by0, bx1, by1) = (line.x0 + pad, line.y0 + pad, line.x1 - pad, line.y1 - pad);
    let (bx0, by0, bx1, by1) =
        if bx1 > bx0 && by1 > by0 { (bx0, by0, bx1, by1) } else { (line.x0, line.y0, line.x1, line.y1) };
    let (x0, y0) = (bx0.clamp(0.0, w - 1.0) as u32, by0.clamp(0.0, h - 1.0) as u32);
    let (x1, y1) = (bx1.clamp(x0 as f64 + 1.0, w) as u32, by1.clamp(y0 as f64 + 1.0, h) as u32);
    let area = ((x1 - x0) as usize * (y1 - y0) as usize).max(1);
    let step = ((area as f64 / MAX_SAMPLES as f64).sqrt().ceil() as u32).max(1);
    let mut samples: Vec<([f64; 3], f64)> = Vec::new();
    // Lightness around the box's edge: the paper shows there even when bold letters fill the middle.
    let mut ring: Vec<f64> = Vec::new();
    for y in (y0..y1).step_by(step as usize) {
        for x in (x0..x1).step_by(step as usize) {
            let p = image.get_pixel(x, y);
            let rgb = [p[0] as f64, p[1] as f64, p[2] as f64];
            let l = colour::lab(rgb)[0];
            samples.push((rgb, l));
            if x < x0 + step || x + step >= x1 || y < y0 + step || y + step >= y1 {
                ring.push(l);
            }
        }
    }
    let (mut low, mut high) = samples.iter().fold((f64::MAX, f64::MIN), |(lo, hi), s| (lo.min(s.1), hi.max(s.1)));
    let mut groups = [([0.0; 3], 0.0), ([0.0; 3], 0.0)];
    for _ in 0..8 {
        groups = [([0.0; 3], 0.0), ([0.0; 3], 0.0)];
        let (mut sum_low, mut sum_high) = (0.0, 0.0);
        for (rgb, l) in &samples {
            let k = usize::from((l - low).abs() > (l - high).abs());
            for (sum, v) in groups[k].0.iter_mut().zip(rgb) {
                *sum += v;
            }
            groups[k].1 += 1.0;
            if k == 0 { sum_low += l } else { sum_high += l }
        }
        if groups[0].1 > 0.0 {
            low = sum_low / groups[0].1;
        }
        if groups[1].1 > 0.0 {
            high = sum_high / groups[1].1;
        }
    }
    let mean = |g: &([f64; 3], f64)| g.0.map(|v| v / g.1.max(1.0));
    let (a, b) = (mean(&groups[0]), mean(&groups[1]));
    if groups[1].1 == 0.0 {
        return (a, a);
    }
    let light_ring = ring.iter().filter(|l| (*l - low).abs() > (*l - high).abs()).count();
    let ink_is_dark = match (2 * light_ring).cmp(&ring.len()) {
        std::cmp::Ordering::Greater => true,
        std::cmp::Ordering::Less => false,
        std::cmp::Ordering::Equal => groups[0].1 <= groups[1].1,
    };
    let paper = if ink_is_dark { b } else { a };
    // The ink's own colour, from the heart of the strokes: the edge pixels blend into the paper and
    // would make every line look less readable than it is.
    let paper_l = colour::lab(paper)[0];
    let mut ink: Vec<&([f64; 3], f64)> =
        samples.iter().filter(|(_, l)| ((l - low).abs() > (l - high).abs()) != ink_is_dark).collect();
    ink.sort_by(|p, q| (q.1 - paper_l).abs().total_cmp(&(p.1 - paper_l).abs()));
    let core = &ink[..((ink.len() as f64 * INK_CORE).ceil() as usize).clamp(1, ink.len().max(1)).min(ink.len())];
    if core.is_empty() {
        return (if ink_is_dark { a } else { b }, paper);
    }
    let mut sum = [0.0; 3];
    for (rgb, _) in core {
        for (total, v) in sum.iter_mut().zip(rgb) {
            *total += v;
        }
    }
    (sum.map(|v| v / core.len() as f64), paper)
}

/// A line worth naming: sure enough, and a one- or two-letter reading only when very sure (a round
/// sun or a ring reads as "O" at about 0.7).
fn trusted(t: &Text) -> bool {
    let chars = t.text.trim().chars().count();
    chars > 0 && t.score >= MIN_SCORE && (chars > 2 || t.score >= SHORT_SCORE)
}

fn lines(image: &RgbImage, found: Vec<Text>) -> Vec<Line> {
    let (w, h) = (image.width() as f64, image.height().max(1) as f64);
    let mut found: Vec<Text> = found.into_iter().filter(|t| trusted(t) && t.x1 > t.x0 && t.y1 > t.y0).collect();
    // Reading order: rows top to bottom (a line belongs to a row when it overlaps it by half its
    // height), left to right inside a row.
    found.sort_by(|a, b| a.y0.total_cmp(&b.y0));
    let mut rows: Vec<Vec<Text>> = Vec::new();
    for t in found {
        let mid = (t.y0 + t.y1) / 2.0;
        match rows.last_mut() {
            Some(row) if row.iter().any(|r| mid > r.y0 && mid < r.y1) => row.push(t),
            _ => rows.push(vec![t]),
        }
    }
    rows.into_iter()
        .flat_map(|mut row| {
            row.sort_by(|a, b| a.x0.total_cmp(&b.x0));
            row
        })
        .map(|t| {
            let (ink, paper) = ink_and_paper(image, &t);
            let ratio = colour::contrast(ink, paper);
            let size = (t.y1 - t.y0) / h;
            let near_edge = t.x0 < w * EDGE || t.y0 < h * EDGE || t.x1 > w * (1.0 - EDGE) || t.y1 > h * (1.0 - EDGE);
            Line {
                text: t.text.trim().to_string(),
                score: (t.score * 100.0).round() / 100.0,
                box_px: [t.x0 as u32, t.y0 as u32, (t.x1 - t.x0) as u32, (t.y1 - t.y0) as u32],
                box_pct: [pct(t.x0 / w), pct(t.y0 / h), pct(t.x1 / w), pct(t.y1 / h)],
                zone: zone_name(zone_at((t.x0 + t.x1) / 2.0 / w, (t.y0 + t.y1) / 2.0 / h)),
                size_pct: (size * 1000.0).round() / 10.0,
                colour: colour::hex(ink),
                colour_name: colour::name(colour::lab(ink)),
                background: colour::hex(paper),
                background_name: colour::name(colour::lab(paper)),
                contrast: (ratio * 10.0).round() / 10.0,
                readable: ratio >= if size >= LARGE_TEXT { 3.0 } else { 4.5 },
                near_edge,
            }
        })
        .collect()
}

/// The map of one picture. `text_read` says whether text was looked for at all, so an empty `found`
/// can be told apart from "not checked".
pub fn map(image: &RgbImage, found: Vec<Text>, text_read: bool) -> Map {
    let (width, height) = (image.width(), image.height());
    let px = Pixels::of(image);
    let n = px.lab.len().max(1) as f64;
    let mean = |f: &dyn Fn(&[f64; 3]) -> f64| px.lab.iter().map(f).sum::<f64>() / n;
    let light = mean(&|l| l[0]);
    let spread = (mean(&|l| (l[0] - light).powi(2))).sqrt();
    let saturation = mean(&|l| colour::chroma(*l));
    let warmth = mean(&|l| l[2]);
    let crushed = px.lab.iter().filter(|l| l[0] < 3.0).count() as f64 / n;
    let blown = px.lab.iter().filter(|l| l[0] > 97.0).count() as f64 / n;

    let found_palette = palette(&px);
    let centres: Vec<[f64; 3]> = found_palette.iter().map(|p| p.1).collect();
    let owner: Vec<usize> = px.lab.iter().map(|&l| nearest(&centres, l)).collect();
    let detail = px.detail();
    let text = lines(image, found);

    let keys: Vec<char> = ('A'..='Z').take(found_palette.len()).collect();
    let mut zone_counts = vec![vec![0usize; found_palette.len().max(1)]; 9];
    let mut zone_pixels = [0usize; 9];
    let (mut zone_light, mut zone_detail) = ([0.0f64; 9], [0.0f64; 9]);
    let mut where_sum = vec![(0.0f64, 0.0f64); found_palette.len()];
    for i in 0..px.lab.len() {
        let z = px.zone_of(i);
        zone_pixels[z] += 1;
        zone_light[z] += px.lab[i][0];
        zone_detail[z] += detail[i];
        if !found_palette.is_empty() {
            zone_counts[z][owner[i]] += 1;
            where_sum[owner[i]].0 += (i % px.width) as f64 / px.width as f64;
            where_sum[owner[i]].1 += (i / px.width) as f64 / px.height as f64;
        }
    }
    let palette: Vec<Swatch> = found_palette
        .iter()
        .enumerate()
        .map(|(k, (rgb, lab, share))| {
            let count = owner.iter().filter(|&&o| o == k).count().max(1) as f64;
            Swatch {
                key: keys[k],
                hex: colour::hex(*rgb),
                name: colour::name(*lab),
                share: (share * 1000.0).round() / 1000.0,
                zones: (0..9)
                    .filter(|&z| zone_counts[z][k] as f64 >= zone_pixels[z].max(1) as f64 * ZONE_SHARE)
                    .map(zone_name)
                    .collect(),
                center: [pct(where_sum[k].0 / count), pct(where_sum[k].1 / count)],
                lab: *lab,
            }
        })
        .collect();
    let text_zones: Vec<String> = text.iter().map(|t| t.zone.clone()).collect();
    let zones: Vec<Zone> = (0..9)
        .map(|z| {
            let count = zone_pixels[z].max(1) as f64;
            let main = (0..palette.len()).max_by_key(|&k| zone_counts[z][k]).unwrap_or(0);
            let busy = zone_detail[z] / count;
            Zone {
                name: zone_name(z),
                colour: palette.get(main).map_or('-', |p| p.key),
                hex: palette.get(main).map_or_else(String::new, |p| p.hex.clone()),
                light: (zone_light[z] / count).round() as u32,
                detail: if busy < QUIET {
                    "sepi"
                } else if busy < BUSY {
                    "sedang"
                } else {
                    "ramai"
                },
                text: text_zones.contains(&zone_name(z)),
            }
        })
        .collect();
    let zone_main: [usize; 9] =
        std::array::from_fn(|z| (0..palette.len()).max_by_key(|&k| zone_counts[z][k]).unwrap_or(0));
    let focus = focus(&px, &detail, &palette, &zone_main);
    let focus_zone = focus.as_ref().map(|f| f.zone.clone());
    // Plain: one colour covers nearly all of the third, so text or a subject can go there.
    let plain: Vec<bool> = (0..9)
        .map(|z| {
            zone_counts[z].get(zone_main[z]).copied().unwrap_or(0) as f64 >= zone_pixels[z].max(1) as f64 * PLAIN_SHARE
        })
        .collect();
    let empty: Vec<String> = zones
        .iter()
        .zip(&plain)
        .filter(|(z, plain)| **plain && z.detail != "ramai" && !z.text && focus_zone.as_ref() != Some(&z.name))
        .map(|(z, _)| z)
        .map(|z| z.name.clone())
        .collect();
    let sketch = sketch(&px, &owner, &keys, &text, width, height);
    let mut map = Map {
        width,
        height,
        shape: shape(width, height),
        light: light.round() as u32,
        contrast: spread.round() as u32,
        saturation: saturation.round() as u32,
        warmth: warmth.round() as i32,
        clipped: [(crushed * 1000.0).round() / 10.0, (blown * 1000.0).round() / 10.0],
        palette,
        zones,
        focus,
        empty,
        text_read,
        text,
        sketch,
        summary: String::new(),
    };
    map.summary = summary(&map);
    map
}

/// Where the eye goes: the pixels most unlike what surrounds them (the main colour of their third),
/// weighted by detail and by how rare their colour is (a horizon is a big edge, not a subject); the
/// box holding the middle 70% of that weight.
fn focus(px: &Pixels, detail: &[f64], palette: &[Swatch], zone_main: &[usize; 9]) -> Option<Focus> {
    if palette.is_empty() {
        return None;
    }
    let (w, h) = (px.width, px.height);
    let weights: Vec<f64> = (0..px.lab.len())
        .map(|i| {
            let ground = palette[zone_main[px.zone_of(i)]].lab;
            (colour::delta(px.lab[i], ground) - SAME_COLOUR).max(0.0) * (1.0 + detail[i] / BUSY) * px.rare[i]
        })
        .collect();
    let total: f64 = weights.iter().sum();
    if total / (px.lab.len().max(1) as f64) < 1.0 {
        return None;
    }
    let mut xs: Vec<(f64, f64)> = weights.iter().enumerate().map(|(i, &wt)| ((i % w) as f64 / w as f64, wt)).collect();
    let mut ys: Vec<(f64, f64)> = weights.iter().enumerate().map(|(i, &wt)| ((i / w) as f64 / h as f64, wt)).collect();
    let (x0, x1) = (percentile(&mut xs, 0.15), percentile(&mut xs, 0.85));
    let (y0, y1) = (percentile(&mut ys, 0.15), percentile(&mut ys, 0.85));
    let (cx, cy) = (
        weights.iter().enumerate().map(|(i, wt)| (i % w) as f64 / w as f64 * wt).sum::<f64>() / total,
        weights.iter().enumerate().map(|(i, wt)| (i / w) as f64 / h as f64 * wt).sum::<f64>() / total,
    );
    // Its colour: the histogram slot carrying the most weight, as the pixels in it really are (a
    // white title is white, not the nearest palette colour).
    let mut carried: std::collections::HashMap<usize, (f64, [f64; 3], f64)> = std::collections::HashMap::new();
    for (i, wt) in weights.iter().enumerate() {
        let slot = carried.entry(bin(&px.rgb[i])).or_insert((0.0, [0.0; 3], 0.0));
        slot.0 += wt;
        for c in 0..3 {
            slot.1[c] += px.rgb[i][c];
        }
        slot.2 += 1.0;
    }
    let (_, sum, count) = carried.into_values().max_by(|a, b| a.0.total_cmp(&b.0))?;
    let seen = sum.map(|v| v / count.max(1.0));
    Some(Focus {
        box_pct: [pct(x0), pct(y0), pct(x1 + 1.0 / w as f64), pct(y1 + 1.0 / h as f64)],
        zone: zone_name(zone_at(cx, cy)),
        hex: colour::hex(seen),
        name: colour::name(colour::lab(seen)),
    })
}

/// A character drawing: one palette letter per cell, '#' where text sits. Cells are twice as tall as
/// wide, like letters in a monospace font, so the drawing keeps the picture's shape.
fn sketch(px: &Pixels, owner: &[usize], keys: &[char], text: &[Line], width: u32, height: u32) -> Vec<String> {
    if keys.is_empty() {
        return Vec::new();
    }
    let cols = if width >= height { 32 } else { 18 };
    let rows = ((cols as f64 * height as f64 / width.max(1) as f64 / 2.0).round() as usize).clamp(4, 24);
    (0..rows)
        .map(|r| {
            (0..cols)
                .map(|c| {
                    let (cx, cy) = ((c as f64 + 0.5) / cols as f64, (r as f64 + 0.5) / rows as f64);
                    let in_text = text.iter().any(|t| {
                        let [x0, y0, x1, y1] = t.box_pct.map(|v| v as f64 / 100.0);
                        cx >= x0 && cx <= x1 && cy >= y0 && cy <= y1
                    });
                    if in_text {
                        return '#';
                    }
                    let (xa, xb) = (c * px.width / cols, ((c + 1) * px.width / cols).max(c * px.width / cols + 1));
                    let (ya, yb) = (r * px.height / rows, ((r + 1) * px.height / rows).max(r * px.height / rows + 1));
                    let mut counts = vec![0usize; keys.len()];
                    for y in ya..yb.min(px.height) {
                        for x in xa..xb.min(px.width) {
                            counts[owner[y * px.width + x]] += 1;
                        }
                    }
                    let main = (0..keys.len()).max_by_key(|&k| counts[k]).unwrap_or(0);
                    keys[main]
                })
                .collect()
        })
        .collect()
}

fn summary(map: &Map) -> String {
    let mut out = Vec::new();
    let light = match map.light {
        l if l < 30 => "gelap",
        l if l < 55 => "sedang",
        _ => "terang",
    };
    let punch = match map.contrast {
        c if c < 12 => "datar",
        c if c < 22 => "sedang",
        _ => "tinggi",
    };
    let colourful = match map.saturation {
        s if s < 10 => "nyaris tanpa warna",
        s if s < 25 => "kalem",
        s if s < 45 => "cukup berwarna",
        _ => "jenuh",
    };
    let warmth = match map.warmth {
        t if t > 8 => "hangat",
        t if t < -5 => "dingin",
        _ => "netral",
    };
    out.push(format!(
        "Gambar {}x{} ({}). Terang {}/100 ({light}), kontras {punch}, warna {colourful}, nuansa {warmth}.",
        map.width, map.height, map.shape, map.light
    ));
    if map.clipped[0] >= 2.0 || map.clipped[1] >= 2.0 {
        out.push(format!(
            "Terpotong: {}% hitam pekat, {}% putih pecah (detail hilang di sana).",
            map.clipped[0], map.clipped[1]
        ));
    }
    let swatches: Vec<String> = map
        .palette
        .iter()
        .map(|p| {
            let at = if p.zones.is_empty() { String::new() } else { format!(" di {}", p.zones.join(", ")) };
            format!("{} {} {} {}%{at}", p.key, p.name, p.hex, (p.share * 100.0).round())
        })
        .collect();
    out.push(format!("Palet: {}.", swatches.join("; ")));
    match &map.focus {
        Some(f) => out.push(format!(
            "Titik perhatian: bagian yang paling beda dari latar ada di {} (x {}-{}%, y {}-{}%), warnanya {} {}.",
            f.zone, f.box_pct[0], f.box_pct[2], f.box_pct[1], f.box_pct[3], f.name, f.hex
        )),
        None => out.push("Titik perhatian: tidak ada, gambarnya hampir rata.".to_string()),
    }
    if !map.empty.is_empty() {
        out.push(format!("Ruang kosong (polos, tanpa teks): {}.", map.empty.join(", ")));
    }
    let busy: Vec<&str> = map.zones.iter().filter(|z| z.detail == "ramai").map(|z| z.name.as_str()).collect();
    if !busy.is_empty() {
        out.push(format!("Bagian ramai detail: {}.", busy.join(", ")));
    }
    if !map.text_read {
        out.push("Teks: tidak dibaca (OCR tidak tersedia), jadi isi tulisan belum diketahui.".to_string());
    } else if map.text.is_empty() {
        out.push("Teks: tidak ada tulisan yang terbaca.".to_string());
    } else {
        out.push(format!("Teks ({} baris, urutan baca):", map.text.len()));
        for (i, t) in map.text.iter().enumerate().take(SUMMARY_LINES) {
            let verdict = if t.readable { "terbaca" } else { "KURANG KONTRAS" };
            let edge = if t.near_edge { ", terlalu dekat tepi" } else { "" };
            out.push(format!(
                "{}. \"{}\" di {} (x {}-{}%, y {}-{}%), tinggi {}% gambar, {} {} di atas {} {}, kontras {}:1 {verdict}{edge}.",
                i + 1,
                t.text,
                t.zone,
                t.box_pct[0],
                t.box_pct[2],
                t.box_pct[1],
                t.box_pct[3],
                t.size_pct,
                t.colour_name,
                t.colour,
                t.background_name,
                t.background,
                t.contrast
            ));
        }
    }
    if map.text.len() > SUMMARY_LINES {
        out.push(format!("... {} baris lagi ada di `text`.", map.text.len() - SUMMARY_LINES));
    }
    if !map.sketch.is_empty() {
        let keys: Vec<String> = map.palette.iter().map(|p| format!("{} {}", p.key, p.name)).collect();
        out.push(format!("Sketsa ({}, # teks):", keys.join(", ")));
        out.extend(map.sketch.iter().cloned());
    }
    out.push(
        "Ini hasil ukur piksel, bukan penglihatan: benda, wajah, dan logo hanya terbaca sebagai bentuk berwarna."
            .to_string(),
    );
    out.join("\n")
}

#[cfg(test)]
mod tests {
    use super::*;

    fn picture(w: u32, h: u32, paint: impl Fn(u32, u32) -> [u8; 3]) -> RgbImage {
        RgbImage::from_fn(w, h, |x, y| image::Rgb(paint(x, y)))
    }

    #[test]
    fn halves_give_two_colours_in_the_right_thirds() {
        let image = picture(300, 200, |x, _| if x < 150 { [220, 30, 30] } else { [30, 60, 200] });
        let map = map(&image, Vec::new(), false);
        assert_eq!(map.shape, "lanskap 3:2");
        assert_eq!(map.palette.len(), 2);
        let red = map.palette.iter().find(|p| p.name == "merah").expect("red");
        let blue = map.palette.iter().find(|p| p.name == "biru").expect("blue");
        assert!((red.share - 0.5).abs() < 0.02 && (blue.share - 0.5).abs() < 0.02);
        assert!(red.zones.contains(&"kiri atas".to_string()) && !red.zones.contains(&"kanan atas".to_string()));
        assert!(blue.zones.contains(&"kanan bawah".to_string()));
        assert!(map.summary.contains("Teks: tidak dibaca"));
        assert_eq!(map.sketch[0].chars().next(), Some(red.key));
        assert_eq!(map.sketch[0].chars().last(), Some(blue.key));
    }

    #[test]
    fn a_square_on_plain_ground_is_the_focus_and_the_rest_is_empty() {
        let image = picture(400, 400, |x, y| {
            if (250..350).contains(&x) && (250..350).contains(&y) { [240, 200, 40] } else { [245, 245, 245] }
        });
        let map = map(&image, Vec::new(), true);
        let focus = map.focus.as_ref().expect("focus");
        assert_eq!(focus.zone, "kanan bawah");
        assert_eq!(focus.name, "kuning");
        assert!(map.empty.contains(&"kiri atas".to_string()));
        assert!(!map.empty.contains(&"kanan bawah".to_string()));
        assert!(map.summary.contains("tidak ada tulisan"));
    }

    #[test]
    fn text_gets_its_place_colours_and_contrast() {
        // A white bar with dark "letters" (stripes) near the top, and a pale grey caption at the bottom.
        let image = picture(1080, 1920, |x, y| {
            let title = (300..780).contains(&x) && (100..220).contains(&y) && (x / 20) % 2 == 0;
            let caption = (100..980).contains(&x) && (1840..1900).contains(&y) && (x / 10) % 3 == 0;
            if title {
                [20, 20, 20]
            } else if caption {
                [205, 205, 205]
            } else {
                [255, 255, 255]
            }
        });
        let found = vec![
            Text { text: "teks kecil".into(), score: 0.9, x0: 100.0, y0: 1840.0, x1: 980.0, y1: 1900.0 },
            Text { text: "JUDUL".into(), score: 0.97, x0: 300.0, y0: 100.0, x1: 780.0, y1: 220.0 },
            Text { text: "O".into(), score: 0.68, x0: 600.0, y0: 600.0, x1: 900.0, y1: 900.0 },
        ];
        let map = map(&image, found, true);
        assert_eq!(map.text.len(), 2, "an unsure one-letter reading is dropped");
        assert_eq!(map.text[0].text, "JUDUL");
        assert_eq!(map.text[0].zone, "tengah atas");
        assert!(map.text[0].readable && map.text[0].contrast > 15.0);
        assert_eq!(map.text[0].colour_name, "hitam");
        assert_eq!(map.text[0].background_name, "putih");
        assert_eq!(map.text[1].zone, "tengah bawah");
        assert!(!map.text[1].readable, "pale grey on white is not readable: {}", map.text[1].contrast);
        assert!(map.text[1].near_edge);
        assert!(map.summary.contains("KURANG KONTRAS") && map.summary.contains("terlalu dekat tepi"));
        assert!(map.sketch.iter().any(|row| row.contains('#')));
    }

    #[test]
    fn bold_letters_filling_the_box_are_still_the_ink() {
        // Dark strokes cover about 70% of the box; the light paper shows around its edge.
        let image = picture(600, 300, |x, y| {
            let inside = (110..490).contains(&x) && (110..190).contains(&y);
            if inside && (x / 10) % 10 < 7 { [30, 25, 20] } else { [245, 240, 235] }
        });
        let found = vec![Text { text: "TEBAL".into(), score: 0.99, x0: 100.0, y0: 100.0, x1: 500.0, y1: 200.0 }];
        let map = map(&image, found, true);
        assert_eq!(map.text[0].colour_name, "hitam", "{}", map.text[0].colour);
        assert_eq!(map.text[0].background_name, "putih");
    }

    #[test]
    fn a_plain_picture_has_no_focus() {
        let image = picture(64, 64, |_, _| [90, 90, 90]);
        let map = map(&image, Vec::new(), true);
        assert!(map.focus.is_none());
        assert_eq!(map.palette.len(), 1);
        assert_eq!(map.empty.len(), 9);
    }
}
