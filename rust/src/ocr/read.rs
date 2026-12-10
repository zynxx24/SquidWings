//! Reading one image the way brain/utils/local_ocr.py does, so nearly every image with text gives its
//! text: prepared (EXIF, transparency, size), read once, turned when it lies on its side or upside
//! down, small text read twice the size, unsure readings read again from cleaned-up copies, gaps
//! between lines searched again, unsure lines read again on their own, spaces the recogniser dropped
//! put back, and the lines put in reading order (crate::reading_order).

use std::io::Cursor;
use std::time::Instant;

use image::ImageDecoder;
use serde::Serialize;

use super::filters;
use super::image::Bgr;
use super::{Engine, Line};
use crate::reading_order::{self, Span};

const MIN_CONFIDENCE: f64 = 0.3;
const GOOD_ENOUGH: f64 = 0.88;
const ROW_TOLERANCE: f64 = 0.6;
pub const MAX_SIDE: usize = 4000;
const MIN_SIDE: usize = 48;
const UPRIGHT_SHARE: f64 = 0.6;
const FLIP_SHARE: f64 = 0.6;
const PROBE_LINES: usize = 6;
const SMALL_TEXT_PX: f64 = 14.0;
const LINE_RETRY_BELOW: f64 = 0.8;
const LINE_PAD: i64 = 4;
const MAX_LINE_RETRIES: usize = 60;
const GAP_LINES: f64 = 0.9;
const GAP_INK_STD: f64 = 12.0;
const MAX_GAPS: usize = 12;
const BLANK_STD: f64 = 4.0;
const MIN_WORD_PIECE: f64 = 3.0;
const BOX_PAD: f64 = 0.3;
const SLANT_RATIO: f64 = 4.0;
const SLANT_MIN_LINES: usize = 4;
const SLANT_SPREAD: f64 = 0.06;
const SLANT_RIDGE: f64 = 0.05;
const SLANT_WORTH: f64 = 0.25;
/// Lines read again between two looks at the clock.
const LINES_PER_ROUND: usize = 12;
/// local_ocr.py `PHOTO_COLOURFUL`: a colour photo with no text found the first time is not retried,
/// and missed lines are looked for only on grey pages.
const PHOTO_COLOURFUL: f64 = 15.0;
const ICON_SIDE: usize = 320;
const ICON_RATIO: f64 = 2.0;
const ICON_CHARS: usize = 4;

/// What one image gave: its text in reading order, how sure, and how it was found.
#[derive(Serialize, Debug)]
pub struct OcrResult {
    pub text: String,
    pub confidence: f64,
    pub passes: Vec<String>,
}

#[derive(Clone, Debug)]
struct TextBox {
    corners: Vec<[f64; 2]>,
    text: String,
    score: f64,
}

#[derive(Clone, Default)]
struct Reading {
    boxes: Vec<TextBox>,
}

impl Reading {
    fn chars(&self) -> usize {
        self.boxes.iter().map(|b| b.text.trim().chars().count()).sum()
    }

    fn confidence(&self) -> f64 {
        let n = self.chars();
        if n == 0 {
            return 0.0;
        }
        self.boxes.iter().map(|b| b.text.trim().chars().count() as f64 * b.score).sum::<f64>() / n as f64
    }

    fn weight(&self) -> f64 {
        self.boxes.iter().map(|b| b.text.trim().chars().count() as f64 * b.score * b.score).sum()
    }
}

/// The pixels the engines read well: upright per EXIF, transparency on white, a workable size.
pub fn prepare(data: &[u8]) -> Result<Bgr, String> {
    Ok(sized(upright(data)?))
}

/// The picture as a person sees it: turned upright per EXIF, transparency laid on white.
pub fn upright(data: &[u8]) -> Result<image::RgbImage, String> {
    let reader = image::ImageReader::new(Cursor::new(data)).with_guessed_format().map_err(|e| e.to_string())?;
    let mut decoder = reader.into_decoder().map_err(|e| format!("gambar tidak terbaca: {e}"))?;
    let orientation = decoder.orientation().unwrap_or(image::metadata::Orientation::NoTransforms);
    let mut picture = image::DynamicImage::from_decoder(decoder).map_err(|e| format!("gambar tidak terbaca: {e}"))?;
    picture.apply_orientation(orientation);
    let rgb = if picture.color().has_alpha() {
        let rgba = picture.to_rgba8();
        let mut flat = image::RgbImage::new(rgba.width(), rgba.height());
        for (out, px) in flat.pixels_mut().zip(rgba.pixels()) {
            let a = px[3] as u32;
            for c in 0..3 {
                out[c] = ((px[c] as u32 * a + 255 * (255 - a) + 127) / 255) as u8;
            }
        }
        flat
    } else {
        picture.to_rgb8()
    };
    Ok(rgb)
}

/// A size the engines read well: at most MAX_SIDE, at least MIN_SIDE, as BGR.
pub fn sized(mut rgb: image::RgbImage) -> Bgr {
    let (w, h) = (rgb.width() as usize, rgb.height() as usize);
    if w.max(h) > MAX_SIDE {
        let scale = MAX_SIDE as f64 / w.max(h) as f64;
        rgb = image::imageops::resize(
            &rgb,
            ((w as f64 * scale) as u32).max(1),
            ((h as f64 * scale) as u32).max(1),
            image::imageops::FilterType::Lanczos3,
        );
    } else if w.min(h) < MIN_SIDE {
        let scale = MIN_SIDE as f64 / w.min(h).max(1) as f64;
        rgb = image::imageops::resize(
            &rgb,
            (w as f64 * scale) as u32,
            (h as f64 * scale) as u32,
            image::imageops::FilterType::Lanczos3,
        );
    }
    let mut out = Bgr::new(rgb.width() as usize, rgb.height() as usize);
    for (i, px) in rgb.pixels().enumerate() {
        out.data[i * 3..i * 3 + 3].copy_from_slice(&[px[2], px[1], px[0]]);
    }
    out
}

/// One line found in a single pass, with its corners on `img`: for maps that need where text sits,
/// not the best possible reading of it.
pub struct Placed {
    pub corners: Vec<[f64; 2]>,
    pub text: String,
    pub score: f64,
}

/// Every line from the whole reading (small text read at twice the size, unsure lines read again,
/// gaps searched), with corners on `img`. A page the reading had to turn has its corners on the turned
/// copy, so that one falls back to a single pass on the page as it is.
/// Also the whole text in reading order, the same the `ocr` op gives, so one reading serves both.
pub fn placed_best(engine: &Engine, img: &Bgr, deadline: Instant) -> Result<(Vec<Placed>, String), String> {
    let (reading, _, seen) = read_reading(engine, img.clone(), deadline)?;
    let text = text_of(&reading);
    if seen.width != img.width || seen.height != img.height || seen.data != img.data {
        return Ok((placed(engine, img)?, text));
    }
    let lines = reading
        .boxes
        .into_iter()
        .map(|b| Placed { corners: b.corners, text: b.text.trim().to_string(), score: b.score })
        .collect();
    Ok((lines, text))
}

/// A line on the picture as it is: its box in the picture's own pixels.
pub struct Boxed {
    pub x0: f64,
    pub y0: f64,
    pub x1: f64,
    pub y1: f64,
    pub text: String,
    pub score: f64,
}

/// Lines shorter than this (px) are enlarged twice before they are read again.
const SHARPEN_BELOW_PX: f64 = 64.0;
const SHARPEN_MAX_LINES: usize = 40;
/// Lines read at least this sure are left alone, unless they hold SHARPEN_SHORT letters or fewer.
const SHARPEN_SURE: f64 = 0.95;
const SHARPEN_SHORT: usize = 3;
/// A box from the second reading stands for the line when they overlap this much (intersection over union).
const SHARPEN_OVERLAP: f64 = 0.3;
const SHARPEN_MAX_SIDE: u32 = 2000;
const SHARPEN_PAD: u32 = 16;

/// Unsure lines (below SHARPEN_SURE) and very short ones (a page number, "05") read again on their own:
/// cut out with a little room, enlarged when small, and read alone, so a neighbour no longer bends the
/// box and small glyphs get the pixels they need ("05" read as "0", "01 / 06" as "01 1 06" in a 1080p
/// render). The box that overlaps the line most replaces it only when it is surer and keeps at least
/// four fifths of the letters.
pub fn sharpened(engine: &Engine, picture: &image::RgbImage, lines: Vec<Boxed>, deadline: Instant) -> Vec<Boxed> {
    let mut tried = 0;
    lines
        .into_iter()
        .map(|line| {
            let short = line.text.chars().filter(|c| !c.is_whitespace()).count() <= SHARPEN_SHORT;
            if !(short || line.score < SHARPEN_SURE) || tried >= SHARPEN_MAX_LINES || Instant::now() >= deadline {
                return line;
            }
            tried += 1;
            reread(engine, picture, &line).unwrap_or(line)
        })
        .collect()
}

fn reread(engine: &Engine, picture: &image::RgbImage, line: &Boxed) -> Option<Boxed> {
    let (w, h) = (picture.width() as f64, picture.height() as f64);
    let tall = (line.y1 - line.y0).max(1.0);
    let (mx, my) = ((tall * 0.6).max(8.0), (tall * 0.3).max(4.0));
    let (cx0, cy0) = ((line.x0 - mx).max(0.0).floor(), (line.y0 - my).max(0.0).floor());
    let (cx1, cy1) = ((line.x1 + mx).min(w).ceil(), (line.y1 + my).min(h).ceil());
    if cx1 - cx0 < 2.0 || cy1 - cy0 < 2.0 {
        return None;
    }
    let crop =
        image::imageops::crop_imm(picture, cx0 as u32, cy0 as u32, (cx1 - cx0) as u32, (cy1 - cy0) as u32).to_image();
    let wanted: f64 = if tall < SHARPEN_BELOW_PX { 2.0 } else { 1.0 };
    let scale = wanted.min(SHARPEN_MAX_SIDE as f64 / crop.width().max(crop.height()) as f64).max(0.25);
    let crop = if (scale - 1.0).abs() > 1e-9 {
        image::imageops::resize(
            &crop,
            ((crop.width() as f64 * scale).round() as u32).max(1),
            ((crop.height() as f64 * scale).round() as u32).max(1),
            image::imageops::FilterType::Lanczos3,
        )
    } else {
        crop
    };
    let ground = *crop.get_pixel(0, 0);
    let mut padded =
        image::RgbImage::from_pixel(crop.width() + 2 * SHARPEN_PAD, crop.height() + 2 * SHARPEN_PAD, ground);
    image::imageops::replace(&mut padded, &crop, SHARPEN_PAD as i64, SHARPEN_PAD as i64);
    let padded_w = padded.width() as f64;
    let bgr = sized(padded);
    let fit = bgr.width as f64 / padded_w;
    let back = |v: f64, origin: f64| origin + (v / fit - SHARPEN_PAD as f64) / scale;
    let overlap = |b: &Boxed| {
        let ix = (b.x1.min(line.x1) - b.x0.max(line.x0)).max(0.0);
        let iy = (b.y1.min(line.y1) - b.y0.max(line.y0)).max(0.0);
        let union = (b.x1 - b.x0) * (b.y1 - b.y0) + (line.x1 - line.x0) * (line.y1 - line.y0) - ix * iy;
        ix * iy / union.max(1.0)
    };
    let best = kept(run(engine, &bgr, true, true).ok()?)
        .into_iter()
        .map(|b| {
            let xs = b.corners.iter().map(|p| back(p[0], cx0));
            let ys = b.corners.iter().map(|p| back(p[1], cy0));
            Boxed {
                x0: xs.clone().fold(f64::MAX, f64::min),
                x1: xs.fold(f64::MIN, f64::max),
                y0: ys.clone().fold(f64::MAX, f64::min),
                y1: ys.fold(f64::MIN, f64::max),
                text: b.text.trim().to_string(),
                score: b.score,
            }
        })
        .filter(|b| overlap(b) >= SHARPEN_OVERLAP)
        .max_by(|a, b| overlap(a).total_cmp(&overlap(b)))?;
    let letters = |t: &str| t.chars().filter(|c| !c.is_whitespace()).count() as f64;
    let (new, old) = (letters(&best.text), letters(&line.text));
    (new * best.score * best.score > old * line.score * line.score && new * 5.0 >= old * 4.0).then_some(best)
}

pub fn placed(engine: &Engine, img: &Bgr) -> Result<Vec<Placed>, String> {
    Ok(kept(run(engine, img, true, true)?)
        .into_iter()
        .map(|b| Placed { corners: b.corners, text: b.text.trim().to_string(), score: b.score })
        .collect())
}

/// All the text in one image file, in reading order.
pub fn read(engine: &Engine, data: &[u8], deadline: Instant) -> Result<OcrResult, String> {
    read_prepared(engine, prepare(data)?, deadline)
}

/// All the text in pixels already prepared (upright, flattened, sized) by local_ocr.py `_prepare`:
/// Python decodes the file, so a JPEG gives the same pixels as in the Python reading (libjpeg's
/// rounding differs from the Rust decoder's by a level or two, enough to change a hard reading).
pub fn read_prepared(engine: &Engine, image: Bgr, deadline: Instant) -> Result<OcrResult, String> {
    let (reading, passes, _) = read_reading(engine, image, deadline)?;
    Ok(OcrResult { text: text_of(&reading), confidence: (reading.confidence() * 1000.0).round() / 1000.0, passes })
}

fn run(engine: &Engine, img: &Bgr, det: bool, cls: bool) -> Result<Vec<TextBox>, String> {
    Ok(engine.run(img, det, cls)?.into_iter().map(boxed).collect())
}

fn boxed(line: Line) -> TextBox {
    TextBox {
        corners: line.corners.iter().map(|p| [p[0] as f64, p[1] as f64]).collect(),
        text: spaced(&line.text, &line.words.words),
        score: line.score,
    }
}

fn kept(boxes: Vec<TextBox>) -> Vec<TextBox> {
    boxes.into_iter().filter(|b| b.score >= MIN_CONFIDENCE && !b.text.trim().is_empty()).collect()
}

/// local_ocr.py `_colourful`: Hasler and Suesstrunk's colourfulness from every fourth pixel each way.
fn colourful(img: &Bgr) -> f64 {
    let (mut rg, mut yb) = (Vec::new(), Vec::new());
    for y in (0..img.height).step_by(4) {
        for x in (0..img.width).step_by(4) {
            let i = (y * img.width + x) * 3;
            let (b, g, r) = (img.data[i] as f64, img.data[i + 1] as f64, img.data[i + 2] as f64);
            rg.push(r - g);
            yb.push(0.5 * (r + g) - b);
        }
    }
    let stats = |v: &[f64]| {
        let n = v.len().max(1) as f64;
        let mean = v.iter().sum::<f64>() / n;
        (mean, (v.iter().map(|x| (x - mean).powi(2)).sum::<f64>() / n).sqrt())
    };
    let ((m1, s1), (m2, s2)) = (stats(&rg), stats(&yb));
    s1.hypot(s2) + 0.3 * m1.hypot(m2)
}

fn icon_like(img: &Bgr) -> bool {
    let (long, short) = (img.width.max(img.height), img.width.min(img.height));
    long <= ICON_SIDE && long as f64 <= ICON_RATIO * short.max(1) as f64
}

fn upright_share(boxes: &[TextBox]) -> f64 {
    let long: Vec<&TextBox> = boxes.iter().filter(|b| b.text.trim().chars().count() >= 3).collect();
    if long.is_empty() {
        return 0.0;
    }
    let upright = long
        .iter()
        .filter(|b| {
            let (xs, ys) = extent(&b.corners);
            ys.1 - ys.0 > 1.5 * (xs.1 - xs.0)
        })
        .count();
    upright as f64 / long.len() as f64
}

fn extent(corners: &[[f64; 2]]) -> ((f64, f64), (f64, f64)) {
    let xs = corners.iter().map(|p| p[0]).fold((f64::MAX, f64::MIN), |a, v| (a.0.min(v), a.1.max(v)));
    let ys = corners.iter().map(|p| p[1]).fold((f64::MAX, f64::MIN), |a, v| (a.0.min(v), a.1.max(v)));
    (xs, ys)
}

fn crop_box(img: &Bgr, corners: &[[f64; 2]], pad: i64) -> Bgr {
    let ((x0, x1), (y0, y1)) = extent(corners);
    let x0 = (x0 as i64 - pad).max(0) as usize;
    let x1 = ((x1.ceil() as i64 + pad).min(img.width as i64)).max(0) as usize;
    let y0 = (y0 as i64 - pad).max(0) as usize;
    let y1 = ((y1.ceil() as i64 + pad).min(img.height as i64)).max(0) as usize;
    filters::crop(img, x0.min(x1), y0.min(y1), x1, y1)
}

fn upside_down(engine: &Engine, img: &Bgr, boxes: &[TextBox]) -> Result<bool, String> {
    let mut lines: Vec<&TextBox> = boxes.iter().filter(|b| b.text.trim().chars().count() >= 4).collect();
    lines.sort_by_key(|b| std::cmp::Reverse(b.text.chars().count()));
    lines.truncate(PROBE_LINES);
    if lines.len() < 2 {
        return Ok(false);
    }
    let both_ways: Vec<Bgr> = lines
        .iter()
        .map(|line| crop_box(img, &line.corners, 0))
        .filter(|crop| crop.width.min(crop.height) >= 4)
        .flat_map(|crop| [filters::rotate(&crop, 2), crop])
        .collect();
    let read = engine.run_each(&both_ways)?;
    let flipped = read.chunks(2).filter(|pair| pair[0].score > pair[1].score + 0.05).count();
    Ok(flipped as f64 / lines.len() as f64 >= FLIP_SHARE)
}

fn variants(img: &Bgr) -> Vec<(&'static str, Bgr)> {
    let grey = filters::grey(img);
    let mut out = vec![("kontras", filters::clahe(&grey, 3.0, 8).to_bgr())];
    if grey.mean() < 110.0 {
        out.push(("dibalik", grey.invert().to_bgr()));
    }
    if img.width.max(img.height) * 2 <= MAX_SIDE {
        out.push(("2x", filters::twice(img)));
    }
    out.push(("tajam", filters::sharpen(&grey).to_bgr()));
    out
}

fn median_height(boxes: &[TextBox]) -> f64 {
    let mut heights: Vec<f64> = boxes
        .iter()
        .filter(|b| b.corners.len() == 4)
        .map(|b| {
            let c = &b.corners;
            let h = (c[3][1] - c[0][1]).abs().min((c[2][1] - c[1][1]).abs());
            if h != 0.0 { h } else { extent(c).1.1 - extent(c).1.0 }
        })
        .collect();
    heights.sort_by(f64::total_cmp);
    heights.get(heights.len() / 2).copied().unwrap_or(0.0)
}

fn halved(mut boxes: Vec<TextBox>) -> Vec<TextBox> {
    for b in &mut boxes {
        for p in &mut b.corners {
            p[0] /= 2.0;
            p[1] /= 2.0;
        }
    }
    boxes
}

fn line_variants(crop: &Bgr) -> Vec<Bgr> {
    let big = if crop.height < 64 { filters::twice(crop) } else { crop.clone() };
    let grey = filters::grey(&big);
    let clahe = filters::clahe(&grey, 2.5, 4);
    let mut otsu = filters::otsu(&clahe);
    if otsu.mean() < 127.0 {
        otsu = otsu.invert();
    }
    vec![big, clahe.to_bgr(), otsu.to_bgr()]
}

fn refine_lines(engine: &Engine, img: &Bgr, reading: &mut Reading, deadline: Instant) -> Result<usize, String> {
    let mut unsure: Vec<usize> =
        (0..reading.boxes.len()).filter(|&i| reading.boxes[i].score < LINE_RETRY_BELOW).collect();
    unsure.sort_by(|&a, &b| reading.boxes[a].score.total_cmp(&reading.boxes[b].score));
    let mut improved = 0;
    unsure.truncate(MAX_LINE_RETRIES);
    for round in unsure.chunks(LINES_PER_ROUND) {
        if Instant::now() > deadline {
            break;
        }
        let mut owners = Vec::new();
        let mut copies = Vec::new();
        for &i in round {
            let crop = crop_box(img, &reading.boxes[i].corners, LINE_PAD);
            if crop.width.min(crop.height) < 6 {
                continue;
            }
            for variant in line_variants(&crop) {
                owners.push(i);
                copies.push(variant);
            }
        }
        let read: Vec<TextBox> = engine.run_each(&copies)?.into_iter().map(boxed).collect();
        for &i in round {
            let score = reading.boxes[i].score;
            let mut best: Option<&TextBox> = None;
            for (_, found) in owners.iter().zip(&read).filter(|(owner, _)| **owner == i) {
                if !found.text.trim().is_empty() && found.score > best.map_or(score, |b| b.score) {
                    best = Some(found);
                }
            }
            if let Some(found) = best.filter(|b| b.score >= score + 0.05) {
                reading.boxes[i].text = found.text.clone();
                reading.boxes[i].score = found.score;
                improved += 1;
            }
        }
    }
    Ok(improved)
}

fn fill_gaps(engine: &Engine, img: &Bgr, reading: &mut Reading, deadline: Instant) -> Result<usize, String> {
    let mut spans: Vec<(f64, f64, f64, f64)> = reading
        .boxes
        .iter()
        .map(|b| {
            let ((x0, x1), (y0, y1)) = extent(&b.corners);
            (y0, y1, x0, x1)
        })
        .collect();
    spans.sort_by(|a, b| {
        a.0.total_cmp(&b.0).then(a.1.total_cmp(&b.1)).then(a.2.total_cmp(&b.2)).then(a.3.total_cmp(&b.3))
    });
    if spans.len() < 2 {
        return Ok(0);
    }
    let height = Some(median_height(&reading.boxes)).filter(|h| *h != 0.0).unwrap_or(1.0);
    let left = (spans.iter().map(|s| s.2).fold(f64::MAX, f64::min) as i64 - 8).max(0) as usize;
    let right = ((spans.iter().map(|s| s.3).fold(f64::MIN, f64::max) as i64 + 8).min(img.width as i64)).max(0) as usize;
    let mut added = Vec::new();
    let mut gaps = 0;
    let mut bottom = spans[0].1;
    for &(top, low, _, _) in &spans[1..] {
        if top - bottom >= GAP_LINES * height + 0.5 * height && gaps < MAX_GAPS && Instant::now() < deadline {
            gaps += 1;
            let y0 = (bottom as i64 + 1).max(0) as usize;
            let y1 = ((top as i64 - 1).min(img.height as i64)).max(0) as usize;
            if y1 > y0 && right > left {
                let band = filters::crop(img, left, y0, right, y1);
                let grey = filters::grey(&band);
                if grey.std() >= GAP_INK_STD {
                    let big = filters::twice(&filters::sharpen(&grey).to_bgr());
                    let pad = filters::pad_replicate(&big, 16);
                    for mut found in kept(run(engine, &pad, true, true)?) {
                        for p in &mut found.corners {
                            *p = [(p[0] - 16.0) / 2.0 + left as f64, (p[1] - 16.0) / 2.0 + y0 as f64];
                        }
                        added.push(found);
                    }
                }
            }
        }
        bottom = bottom.max(low);
    }
    let count = added.len();
    reading.boxes.extend(added);
    Ok(count)
}

fn read_reading(engine: &Engine, mut img: Bgr, deadline: Instant) -> Result<(Reading, Vec<String>, Bgr), String> {
    let mut passes = vec!["asli".to_string()];
    let mut best = Reading { boxes: kept(run(engine, &img, true, true)?) };
    if icon_like(&img) && best.chars() < ICON_CHARS {
        return Ok((Reading::default(), passes, img)); // an icon: no text, only a stray glyph or two
    }
    if !best.boxes.is_empty() && upright_share(&best.boxes) >= UPRIGHT_SHARE {
        for quarters in [1usize, 3] {
            let turned_img = filters::rotate(&img, quarters);
            let turned = Reading { boxes: kept(run(engine, &turned_img, true, true)?) };
            passes.push(format!("putar {}", quarters * 90));
            if turned.weight() > best.weight() {
                best = turned;
                img = turned_img;
            }
        }
    } else if !best.boxes.is_empty() && Instant::now() < deadline && upside_down(engine, &img, &best.boxes)? {
        img = filters::rotate(&img, 2);
        let turned = Reading { boxes: kept(run(engine, &img, true, true)?) };
        passes.push("putar 180".into());
        if turned.chars() > 0 {
            best = turned;
        }
    }
    let photo = colourful(&img) > PHOTO_COLOURFUL;
    let blank = best.chars() == 0 && (filters::std_of(&img.data) < BLANK_STD || photo);
    let mut tried_twice = false;
    let small = median_height(&best.boxes);
    if best.chars() > 0
        && 0.0 < small
        && small < SMALL_TEXT_PX
        && img.width.max(img.height) * 2 <= MAX_SIDE
        && Instant::now() < deadline
    {
        let trial = Reading { boxes: halved(kept(run(engine, &filters::twice(&img), true, true)?)) };
        passes.push("2x (teks kecil)".into());
        tried_twice = true;
        if trial.weight() > best.weight() {
            best = trial;
        }
    }
    if (best.confidence() < GOOD_ENOUGH || best.chars() == 0) && !blank {
        for (name, variant) in variants(&img) {
            if name == "2x" && tried_twice {
                continue;
            }
            if Instant::now() > deadline {
                passes.push("waktu habis".into());
                break;
            }
            let mut found = kept(run(engine, &variant, true, true)?);
            passes.push(name.into());
            if name == "2x" {
                found = halved(found);
            }
            let trial = Reading { boxes: found };
            if trial.weight() > best.weight() {
                best = trial;
            }
            if best.confidence() >= GOOD_ENOUGH && best.chars() > 0 {
                break;
            }
        }
    }
    if !best.boxes.is_empty() && !photo && Instant::now() < deadline {
        let found = fill_gaps(engine, &img, &mut best, deadline)?;
        if found > 0 {
            passes.push(format!("celah ({found})"));
        }
    }
    if !best.boxes.is_empty() && Instant::now() < deadline {
        let fixed = refine_lines(engine, &img, &mut best, deadline)?;
        if fixed > 0 {
            passes.push(format!("baris ulang ({fixed})"));
        }
    }
    Ok((best, passes, img))
}

fn cjk(c: char) -> bool {
    ('\u{2e80}'..='\u{9fff}').contains(&c)
        || ('\u{ac00}'..='\u{d7af}').contains(&c)
        || ('\u{f900}'..='\u{faff}').contains(&c)
        || ('\u{ff00}'..='\u{ffef}').contains(&c)
}

/// The line with the spaces the recogniser dropped put back, from its word pieces (`_spaced`).
fn spaced(text: &str, pieces: &[String]) -> String {
    let joined: String = text.split_whitespace().collect();
    if pieces.len() < 2 || pieces.concat() != joined {
        return text.to_string();
    }
    let average = pieces.iter().map(|p| p.chars().count()).sum::<usize>() as f64 / pieces.len() as f64;
    if average < MIN_WORD_PIECE {
        return text.to_string();
    }
    let mut out = pieces[0].clone();
    let mut rest: String = text.trim_start().chars().skip(pieces[0].chars().count()).collect();
    for piece in &pieces[1..] {
        let had_space = rest.chars().next().is_some_and(char::is_whitespace);
        rest = rest.trim_start().chars().skip(piece.chars().count()).collect();
        let last = out.chars().last().unwrap_or(' ');
        let first = piece.chars().next().unwrap_or(' ');
        if had_space || (!cjk(last) && !cjk(first)) {
            out.push(' ');
        }
        out.push_str(piece);
    }
    out
}

/// Boxes as rows (`_lines`): side by side, like table cells, they share a row.
fn lines_text(mut boxes: Vec<(f64, f64, f64, String)>) -> String {
    boxes.sort_by(|a, b| a.0.total_cmp(&b.0).then(a.1.total_cmp(&b.1)).then(a.2.total_cmp(&b.2)).then(a.3.cmp(&b.3)));
    let mut rows: Vec<Vec<(f64, f64, f64, String)>> = Vec::new();
    for b in boxes {
        match rows.last_mut() {
            Some(row) if (b.0 - row[0].0).abs() <= ROW_TOLERANCE * b.2 => row.push(b),
            _ => rows.push(vec![b]),
        }
    }
    rows.into_iter()
        .map(|mut row| {
            row.sort_by(|a, b| a.1.total_cmp(&b.1));
            row.into_iter().map(|b| b.3).collect::<Vec<_>>().join("  ")
        })
        .collect::<Vec<_>>()
        .join("  \n")
}

/// The boxes moved up or down so that the cells of one row sit level, on a page photographed at an
/// angle (`_straightened`): the slope of a line at (x, y) is `a + b*x + c*y`, fitted to the long lines.
fn straightened(boxes: &[TextBox]) -> Vec<TextBox> {
    struct Slope {
        x: f64,
        y: f64,
        slope: f64,
        width: f64,
    }
    let same = || boxes.to_vec();
    let mut lines = Vec::new();
    let mut heights = Vec::new();
    for b in boxes {
        let &[p, q, r, s] = b.corners.as_slice() else { return same() };
        let (width, rise) = ((q[0] - p[0] + r[0] - s[0]) / 2.0, (q[1] - p[1] + r[1] - s[1]) / 2.0);
        let height = (p[0] - s[0]).hypot(p[1] - s[1]).min((q[0] - r[0]).hypot(q[1] - r[1]));
        heights.push(height);
        if height > 0.0 && width >= SLANT_RATIO * height {
            let (x, y) = ((p[0] + q[0] + r[0] + s[0]) / 4.0, (p[1] + q[1] + r[1] + s[1]) / 4.0);
            lines.push(Slope { x, y, slope: rise / width, width });
        }
    }
    if lines.len() < SLANT_MIN_LINES {
        return same();
    }
    let mut slopes: Vec<f64> = lines.iter().map(|l| l.slope).collect();
    slopes.sort_by(f64::total_cmp);
    let middle = slopes[slopes.len() / 2];
    lines.retain(|l| (l.slope - middle).abs() <= SLANT_SPREAD);
    let total: f64 = lines.iter().map(|l| l.width).sum();
    let mean = |f: fn(&Slope) -> f64| lines.iter().map(|l| f(l) * l.width).sum::<f64>() / total;
    let (x0, y0, a) = (mean(|l| l.x), mean(|l| l.y), mean(|l| l.slope));
    let reach = lines.iter().map(|l| (l.x - x0).abs().max((l.y - y0).abs())).fold(0.0, f64::max);
    let size = if reach > 0.0 { reach } else { 1.0 };
    let (mut xx, mut yy) = (total * SLANT_RIDGE, total * SLANT_RIDGE);
    let (mut xy, mut xs, mut ys) = (0.0, 0.0, 0.0);
    for l in &lines {
        let (u, v) = ((l.x - x0) / size, (l.y - y0) / size);
        xx += l.width * u * u;
        yy += l.width * v * v;
        xy += l.width * u * v;
        xs += l.width * u * l.slope;
        ys += l.width * v * l.slope;
    }
    let det = xx * yy - xy * xy;
    let (b, c) = ((xs * yy - ys * xy) / det, (ys * xx - xs * xy) / det);
    let shifts: Vec<f64> = boxes
        .iter()
        .map(|t| {
            let u = (t.corners.iter().map(|p| p[0]).sum::<f64>() / 4.0 - x0) / size;
            let v = (t.corners.iter().map(|p| p[1]).sum::<f64>() / 4.0 - y0) / size;
            size * u * (a + b * u / 2.0 + c * v)
        })
        .collect();
    heights.sort_by(f64::total_cmp);
    if shifts.iter().fold(0.0, |m: f64, s| m.max(s.abs())) < SLANT_WORTH * heights[heights.len() / 2] {
        return same();
    }
    let mut out = same();
    for (t, shift) in out.iter_mut().zip(shifts) {
        t.corners.iter_mut().for_each(|p| p[1] -= shift);
    }
    out
}

/// Lines in reading order, a column at a time (`_text`).
fn text_of(reading: &Reading) -> String {
    let spans: Vec<Span> = straightened(&reading.boxes)
        .iter()
        .map(|b| {
            let c = &b.corners;
            let dist = |a: [f64; 2], b: [f64; 2]| ((a[0] - b[0]).powi(2) + (a[1] - b[1]).powi(2)).sqrt();
            let mut height = if c.len() == 4 { dist(c[0], c[3]).min(dist(c[1], c[2])) } else { 0.0 };
            let ((x0, x1), (y0, y1)) = extent(c);
            if c.len() != 4 || height <= 0.0 {
                height = y1 - y0;
            }
            let middle = c.iter().map(|p| p[1]).sum::<f64>() / c.len().max(1) as f64;
            let pad = (BOX_PAD * height).min((x1 - x0) / 4.0);
            Span {
                x0: x0 + pad,
                top: middle - height / 2.0,
                x1: x1 - pad,
                bottom: middle + height / 2.0,
                text: b.text.clone(),
            }
        })
        .collect();
    let (found, _) = reading_order::blocks(&reading_order::join_drop_caps(&spans));
    let text = found
        .iter()
        .map(|block| lines_text(block.iter().map(|s| (s.top, s.x0, s.height(), s.text.clone())).collect()))
        .collect::<Vec<_>>()
        .join("\n\n");
    reading_order::join_spaced_letters(&text)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn colourfulness_matches_local_ocr() {
        let mut data = Vec::new();
        for _ in 0..16 {
            for x in 0..16 {
                data.extend_from_slice(if x < 8 { &[0, 0, 255] } else { &[255, 0, 0] });
            }
        }
        let image = Bgr { width: 16, height: 16, data };
        assert!((colourful(&image) - 272.61869388051275).abs() < 1e-9); // tests/test_local_ocr.py
        assert_eq!(colourful(&Bgr { width: 16, height: 16, data: vec![120; 16 * 16 * 3] }), 0.0);
    }

    #[test]
    fn spaces_dropped_on_a_justified_line_come_back() {
        let pieces = ["tahun".to_string(), "enampuluhan".to_string()];
        assert_eq!(spaced("tahunenampuluhan", &pieces), "tahun enampuluhan");
        let letters = ["P".to_string(), "R".to_string()];
        assert_eq!(spaced("PR", &letters), "PR", "letter-spaced pieces are not words");
    }

    #[test]
    fn rows_of_a_tilted_page_stay_together() {
        // Two columns 900 pixels apart on a page turned 2 degrees: the right end of a row sits 31 pixels
        // lower, more than the 24 pixels between two rows.
        let slope = 0.035;
        let cell = |x: f64, row: f64, text: String| {
            let (w, h) = (200.0, 20.0);
            let y = 100.0 + row * 24.0 + slope * x;
            let corners = vec![[x, y], [x + w, y + slope * w], [x + w, y + slope * w + h], [x, y + h]];
            TextBox { corners, text, score: 0.99 }
        };
        let mut boxes = Vec::new();
        for row in 0..6 {
            boxes.push(cell(50.0, row as f64, format!("label{row}")));
            boxes.push(cell(950.0, row as f64, format!("{row}00")));
        }
        let wanted: Vec<String> = (0..6).map(|row| format!("label{row}  {row}00")).collect();
        assert_eq!(text_of(&Reading { boxes }), wanted.join("  \n"));
    }

    #[test]
    fn a_straight_page_is_left_as_it_is() {
        let boxes: Vec<TextBox> = (0..6)
            .map(|row| {
                let y = 40.0 * row as f64;
                let corners = vec![[0.0, y], [300.0, y + 1.0], [300.0, y + 21.0], [0.0, y + 20.0]];
                TextBox { corners, text: "baris".into(), score: 0.9 }
            })
            .collect();
        let after = straightened(&boxes);
        assert!(boxes.iter().zip(&after).all(|(a, b)| a.corners == b.corners));
    }

    #[test]
    fn cells_side_by_side_share_a_row() {
        let text = lines_text(vec![
            (10.0, 200.0, 12.0, "b".into()),
            (11.0, 10.0, 12.0, "a".into()),
            (40.0, 10.0, 12.0, "c".into()),
        ]);
        assert_eq!(text, "a  b  \nc");
    }
}
