//! Text detection: RapidOCR's `DetPreProcess`, `DBPostProcess` and `sorted_boxes`
//! (rapidocr/ch_ppocr_det), step for step.

use super::image::Bgr;

pub const LIMIT_SIDE_LEN: f64 = 736.0;
const THRESH: f32 = 0.3;
const BOX_THRESH: f32 = 0.5;
const MAX_CANDIDATES: usize = 1000;
const UNCLIP_RATIO: f64 = 1.6;
const MIN_SIZE: f64 = 3.0;
const SORT_Y_THRESHOLD: f32 = 10.0;

pub type Quad = [[f32; 2]; 4];

/// Python's `round`: halves go to the even neighbour.
pub fn round_even(x: f64) -> f64 {
    let r = x.round();
    if (x - x.trunc()).abs() == 0.5 { 2.0 * (x / 2.0).round() } else { r }
}

/// The input tensor (1, 3, H, W) and its size: the shorter side brought up to 736, both sides to a
/// multiple of 32. None when the image is too small to resize.
pub fn preprocess(img: &Bgr) -> Option<(Vec<f32>, usize, usize)> {
    let (h, w) = (img.height as f64, img.width as f64);
    let ratio = if h.min(w) < LIMIT_SIDE_LEN { LIMIT_SIDE_LEN / if h < w { h } else { w } } else { 1.0 };
    let rh = (round_even((h * ratio).trunc() / 32.0) * 32.0) as usize;
    let rw = (round_even((w * ratio).trunc() / 32.0) * 32.0) as usize;
    if rh == 0 || rw == 0 {
        return None;
    }
    let resized = img.resize(rw, rh);
    Some((det_normalized_chw(&resized), rw, rh))
}

/// `DetPreProcess.normalize`: the pixel as float32 times float32(1/255), then minus the float64 mean
/// and over the float64 std, so the subtraction rounds as numpy does before the cast back to float32.
fn det_normalized_chw(img: &Bgr) -> Vec<f32> {
    let scale = (1.0f64 / 255.0) as f32;
    let lut: Vec<f32> = (0..=255u8).map(|v| (((v as f32 * scale) as f64 - 0.5) / 0.5) as f32).collect();
    let plane = img.width * img.height;
    let mut out = vec![0.0f32; plane * 3];
    for i in 0..plane {
        for c in 0..3 {
            out[c * plane + i] = lut[img.data[i * 3 + c] as usize];
        }
    }
    out
}

/// (value / 255 - 0.5) / 0.5, channels first, in the image's own (BGR) order.
pub fn normalized_chw(img: &Bgr) -> Vec<f32> {
    let plane = img.width * img.height;
    let mut out = vec![0.0f32; plane * 3];
    for i in 0..plane {
        for c in 0..3 {
            out[c * plane + i] = (img.data[i * 3 + c] as f32 / 255.0 - 0.5) / 0.5;
        }
    }
    out
}

/// The boxes found in the probability map `pred` (size `width` x `height`), in the coordinates of
/// an image `dest_w` x `dest_h`, sorted in reading order.
pub fn postprocess(pred: &[f32], width: usize, height: usize, dest_w: usize, dest_h: usize) -> Vec<Quad> {
    // Threshold, then a 2x2 dilation: each pixel takes the maximum of itself, left, up and up-left.
    let mut mask = image::GrayImage::new(width as u32, height as u32);
    for y in 0..height {
        for x in 0..width {
            let on = |xx: usize, yy: usize| pred[yy * width + xx] > THRESH;
            let hit =
                on(x, y) || (x > 0 && on(x - 1, y)) || (y > 0 && on(x, y - 1)) || (x > 0 && y > 0 && on(x - 1, y - 1));
            if hit {
                mask.put_pixel(x as u32, y as u32, image::Luma([255]));
            }
        }
    }
    let contours = imageproc::contours::find_contours::<i32>(&mask);
    let mut boxes = Vec::new();
    for contour in contours.iter().take(MAX_CANDIDATES) {
        let points: Vec<[f64; 2]> = contour.points.iter().map(|p| [p.x as f64, p.y as f64]).collect();
        let Some((quad, side)) = mini_box(&points) else { continue };
        if side < MIN_SIZE {
            continue;
        }
        if box_score_fast(pred, width, height, &quad) < BOX_THRESH {
            continue;
        }
        let Some((grown, side)) = mini_box(&unclip(&quad)) else { continue };
        if side < MIN_SIZE + 2.0 {
            continue;
        }
        // cv2.boxPoints gives float32 corners, so numpy scales them in float32.
        let scale = |v: f64, from: usize, to: usize| {
            round_even((v as f32 / from as f32 * to as f32) as f64).clamp(0.0, to as f64)
        };
        let scaled: [[f64; 2]; 4] = grown.map(|[x, y]| [scale(x, width, dest_w), scale(y, height, dest_h)]);
        boxes.push(scaled.map(|[x, y]| [x as i64 as f32, y as i64 as f32]));
    }
    let mut kept = Vec::new();
    for quad in boxes {
        let mut quad = clockwise(&quad);
        for p in quad.iter_mut() {
            p[0] = (p[0].max(0.0).min(dest_w as f32 - 1.0)) as i64 as f32;
            p[1] = (p[1].max(0.0).min(dest_h as f32 - 1.0)) as i64 as f32;
        }
        let side = |a: [f32; 2], b: [f32; 2]| ((a[0] - b[0]).powi(2) + (a[1] - b[1]).powi(2)).sqrt() as i64;
        if side(quad[0], quad[1]) <= 3 || side(quad[0], quad[3]) <= 3 {
            continue;
        }
        kept.push(quad);
    }
    sorted(kept)
}

/// `get_mini_boxes`: the minimum-area rectangle around the points, corners ordered top-left,
/// top-right, bottom-right, bottom-left, and its shorter side.
fn mini_box(points: &[[f64; 2]]) -> Option<([[f64; 2]; 4], f64)> {
    let (corners, w, h) = min_area_rect(points)?;
    let mut pts = corners;
    pts.sort_by(|a, b| a[0].total_cmp(&b[0]));
    let (i1, i4) = if pts[1][1] > pts[0][1] { (0, 1) } else { (1, 0) };
    let (i2, i3) = if pts[3][1] > pts[2][1] { (2, 3) } else { (3, 2) };
    Some(([pts[i1], pts[i2], pts[i3], pts[i4]], w.min(h)))
}

/// The smallest rectangle around the points (`cv2.minAreaRect` + `cv2.boxPoints`): its corners and
/// its two side lengths. Rotating calipers over the convex hull.
pub fn min_area_rect(points: &[[f64; 2]]) -> Option<([[f64; 2]; 4], f64, f64)> {
    let hull = convex_hull(points);
    match hull.len() {
        0 => return None,
        1 => return Some(([hull[0]; 4], 0.0, 0.0)),
        _ => {}
    }
    let mut best: Option<(f64, [[f64; 2]; 4], f64, f64)> = None;
    for i in 0..hull.len() {
        let (a, b) = (hull[i], hull[(i + 1) % hull.len()]);
        let len = ((b[0] - a[0]).powi(2) + (b[1] - a[1]).powi(2)).sqrt();
        if len == 0.0 {
            continue;
        }
        let u = [(b[0] - a[0]) / len, (b[1] - a[1]) / len];
        let n = [-u[1], u[0]];
        let (mut min_u, mut max_u, mut min_n, mut max_n) = (f64::MAX, f64::MIN, f64::MAX, f64::MIN);
        for p in &hull {
            let pu = p[0] * u[0] + p[1] * u[1];
            let pn = p[0] * n[0] + p[1] * n[1];
            min_u = min_u.min(pu);
            max_u = max_u.max(pu);
            min_n = min_n.min(pn);
            max_n = max_n.max(pn);
        }
        let area = (max_u - min_u) * (max_n - min_n);
        if best.as_ref().is_none_or(|b| area < b.0 - 1e-9) {
            let at = |su: f64, sn: f64| [su * u[0] + sn * n[0], su * u[1] + sn * n[1]];
            let corners = [at(min_u, min_n), at(max_u, min_n), at(max_u, max_n), at(min_u, max_n)];
            best = Some((area, corners, max_u - min_u, max_n - min_n));
        }
    }
    best.map(|(_, corners, w, h)| (corners, w, h))
}

fn convex_hull(points: &[[f64; 2]]) -> Vec<[f64; 2]> {
    let mut pts: Vec<[f64; 2]> = points.to_vec();
    pts.sort_by(|a, b| a[0].total_cmp(&b[0]).then(a[1].total_cmp(&b[1])));
    pts.dedup();
    if pts.len() < 3 {
        return pts;
    }
    let cross = |o: [f64; 2], a: [f64; 2], b: [f64; 2]| (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
    let mut lower: Vec<[f64; 2]> = Vec::new();
    for &p in &pts {
        while lower.len() >= 2 && cross(lower[lower.len() - 2], lower[lower.len() - 1], p) <= 0.0 {
            lower.pop();
        }
        lower.push(p);
    }
    let mut upper: Vec<[f64; 2]> = Vec::new();
    for &p in pts.iter().rev() {
        while upper.len() >= 2 && cross(upper[upper.len() - 2], upper[upper.len() - 1], p) <= 0.0 {
            upper.pop();
        }
        upper.push(p);
    }
    lower.pop();
    upper.pop();
    lower.extend(upper);
    lower
}

/// `box_score_fast`: the mean probability inside the box (its corners cut to whole pixels), over the
/// pixels `cv2.fillPoly` paints.
fn box_score_fast(pred: &[f32], width: usize, height: usize, quad: &[[f64; 2]; 4]) -> f32 {
    let clamp = |v: f64, hi: usize| (v as i64).clamp(0, hi as i64 - 1);
    let xmin = clamp(quad.iter().map(|p| p[0]).fold(f64::MAX, f64::min).floor(), width);
    let xmax = clamp(quad.iter().map(|p| p[0]).fold(f64::MIN, f64::max).ceil(), width);
    let ymin = clamp(quad.iter().map(|p| p[1]).fold(f64::MAX, f64::min).floor(), height);
    let ymax = clamp(quad.iter().map(|p| p[1]).fold(f64::MIN, f64::max).ceil(), height);
    let poly: Vec<[i64; 2]> = quad.iter().map(|p| [(p[0] - xmin as f64) as i64, (p[1] - ymin as f64) as i64]).collect();
    let (mw, mh) = ((xmax - xmin + 1) as usize, (ymax - ymin + 1) as usize);
    let mask = fill_poly(&poly, mw, mh);
    let (mut sum, mut count) = (0.0f64, 0usize);
    for y in 0..mh {
        for x in 0..mw {
            if mask[y * mw + x] {
                sum += pred[(y + ymin as usize) * width + x + xmin as usize] as f64;
                count += 1;
            }
        }
    }
    if count == 0 { 0.0 } else { (sum / count as f64) as f32 }
}

const XY_SHIFT: u32 = 16;

/// `cv2.fillPoly(mask, [poly], 1)` with 8-connected edges: OpenCV's `CollectPolyEdges` draws each
/// edge as a line, then `FillEdgeCollection` fills every scanline between the edges, in 16.16 fixed
/// point as OpenCV does.
pub fn fill_poly(poly: &[[i64; 2]], width: usize, height: usize) -> Vec<bool> {
    let mut mask = vec![false; width * height];
    let n = poly.len();
    // (top y, bottom y exclusive, x at the top in 16.16, step per row)
    let mut edges: Vec<(i64, i64, i64, i64)> = Vec::new();
    for i in 0..n {
        let (p0, p1) = (poly[(i + n - 1) % n], poly[i]);
        line8(&mut mask, width, height, p0, p1);
        if p0[1] == p1[1] {
            continue;
        }
        let (x0, x1) = (p0[0] << XY_SHIFT, p1[0] << XY_SHIFT);
        let dx = (x1 - x0) / (p1[1] - p0[1]);
        edges.push(if p0[1] < p1[1] { (p0[1], p1[1], x0, dx) } else { (p1[1], p0[1], x1, dx) });
    }
    if edges.len() < 2 {
        return mask;
    }
    let y_min = edges.iter().map(|e| e.0).min().unwrap_or(0);
    let y_max = edges.iter().map(|e| e.1).max().unwrap_or(0).min(height as i64);
    for y in y_min.max(0)..y_max {
        let mut xs: Vec<i64> = edges.iter().filter(|e| e.0 <= y && y < e.1).map(|e| e.2 + (y - e.0) * e.3).collect();
        xs.sort_unstable();
        for pair in xs.chunks_exact(2) {
            // The left edge rounds to the nearest pixel, the right one is cut (OpenCV's own rounding).
            let (x1, x2) = ((pair[0] + 0x7fff) >> XY_SHIFT, (pair[1] >> XY_SHIFT).min(width as i64 - 1));
            if x1 < width as i64 && x2 >= 0 {
                for x in x1.max(0)..=x2 {
                    mask[y as usize * width + x as usize] = true;
                }
            }
        }
    }
    mask
}

/// OpenCV's `LineIterator` with 8-connectivity, drawn left to right.
fn line8(mask: &mut [bool], width: usize, height: usize, a: [i64; 2], b: [i64; 2]) {
    let (start, end) = if b[0] < a[0] { (b, a) } else { (a, b) };
    let (mut dx, mut dy) = (end[0] - start[0], end[1] - start[1]);
    let mut minor = [0i64, if dy < 0 { -1 } else { 1 }];
    let mut main = [1i64, 0];
    dy = dy.abs();
    if dy > dx {
        std::mem::swap(&mut dx, &mut dy);
        std::mem::swap(&mut main, &mut minor);
    }
    let mut err = dx - 2 * dy;
    let (mut x, mut y) = (start[0], start[1]);
    for _ in 0..=dx {
        if (0..width as i64).contains(&x) && (0..height as i64).contains(&y) {
            mask[y as usize * width + x as usize] = true;
        }
        let step_minor = err < 0;
        err += -2 * dy + if step_minor { 2 * dx } else { 0 };
        x += main[0] + if step_minor { minor[0] } else { 0 };
        y += main[1] + if step_minor { minor[1] } else { 0 };
    }
}

/// `unclip`: the box grown outward by area * 1.6 / perimeter with round joins, as pyclipper's
/// `PyclipperOffset` (Clipper 6.4.2, arc tolerance 0.25) does it: corners cut to whole pixels, every
/// edge and arc point rounded half away from zero. The arc points matter: rounded, they can reach past
/// the grown edges and move the rectangle drawn around the outline by a pixel.
fn unclip(quad: &[[f64; 2]; 4]) -> Vec<[f64; 2]> {
    let area = polygon_area(quad).abs();
    let perimeter: f64 = (0..4).map(|i| distance(quad[i], quad[(i + 1) % 4])).sum();
    if perimeter == 0.0 {
        return quad.to_vec();
    }
    let delta = area * UNCLIP_RATIO / perimeter;
    let mut path: Vec<[i64; 2]> = Vec::with_capacity(4);
    for p in quad {
        let point = [p[0] as i64, p[1] as i64];
        if path.last() != Some(&point) {
            path.push(point);
        }
    }
    while path.len() > 1 && path.first() == path.last() {
        path.pop();
    }
    if path.len() < 3 {
        return path.iter().map(|p| [p[0] as f64, p[1] as f64]).collect();
    }
    if clipper_area(&path) < 0.0 {
        path.reverse();
    }
    clipper_offset_round(&path, delta).into_iter().map(|p| [p[0] as f64, p[1] as f64]).collect()
}

fn polygon_area(points: &[[f64; 2]]) -> f64 {
    let n = points.len();
    (0..n).map(|i| points[i][0] * points[(i + 1) % n][1] - points[(i + 1) % n][0] * points[i][1]).sum::<f64>() / 2.0
}

fn distance(a: [f64; 2], b: [f64; 2]) -> f64 {
    ((b[0] - a[0]).powi(2) + (b[1] - a[1]).powi(2)).sqrt()
}

/// Clipper's `Area`: positive for the orientation `ClipperOffset` keeps.
fn clipper_area(path: &[[i64; 2]]) -> f64 {
    let mut a = 0.0;
    let mut j = path.len() - 1;
    for i in 0..path.len() {
        a += (path[j][0] as f64 + path[i][0] as f64) * (path[j][1] as f64 - path[i][1] as f64);
        j = i;
    }
    -a * 0.5
}

/// Clipper's `Round`: halves away from zero.
fn clipper_round(v: f64) -> i64 {
    if v < 0.0 { (v - 0.5) as i64 } else { (v + 0.5) as i64 }
}

/// `ClipperOffset::DoOffset` for one closed polygon with `jtRound` joins (`OffsetPoint`, `DoRound`).
fn clipper_offset_round(path: &[[i64; 2]], delta: f64) -> Vec<[i64; 2]> {
    const ARC_TOLERANCE: f64 = 0.25;
    let y = if ARC_TOLERANCE > delta.abs() * ARC_TOLERANCE { delta.abs() * ARC_TOLERANCE } else { ARC_TOLERANCE };
    let mut steps = std::f64::consts::PI / (1.0 - y / delta.abs()).acos();
    if steps > delta.abs() * std::f64::consts::PI {
        steps = delta.abs() * std::f64::consts::PI;
    }
    let two_pi = 2.0 * std::f64::consts::PI;
    let (mut sin, cos) = ((two_pi / steps).sin(), (two_pi / steps).cos());
    let steps_per_rad = steps / two_pi;
    if delta < 0.0 {
        sin = -sin;
    }
    let n = path.len();
    let normals: Vec<[f64; 2]> = (0..n)
        .map(|j| {
            let (a, b) = (path[j], path[(j + 1) % n]);
            let (dx, dy) = ((b[0] - a[0]) as f64, (b[1] - a[1]) as f64);
            if dx == 0.0 && dy == 0.0 {
                return [0.0, 0.0];
            }
            let f = 1.0 / (dx * dx + dy * dy).sqrt();
            [dy * f, -dx * f]
        })
        .collect();
    let at = |j: usize, normal: [f64; 2]| {
        [clipper_round(path[j][0] as f64 + normal[0] * delta), clipper_round(path[j][1] as f64 + normal[1] * delta)]
    };
    let mut out = Vec::new();
    let mut k = n - 1;
    for j in 0..n {
        let (nk, nj) = (normals[k], normals[j]);
        let mut sin_a = nk[0] * nj[1] - nj[0] * nk[1];
        let cos_a = nk[0] * nj[0] + nj[1] * nk[1];
        if (sin_a * delta).abs() < 1.0 {
            if cos_a > 0.0 {
                out.push(at(j, nk));
                continue;
            }
        } else {
            sin_a = sin_a.clamp(-1.0, 1.0);
        }
        if sin_a * delta < 0.0 {
            out.push(at(j, nk));
            out.push(path[j]);
            out.push(at(j, nj));
        } else {
            let angle = sin_a.atan2(nk[0] * nj[0] + nk[1] * nj[1]);
            let count = clipper_round(steps_per_rad * angle.abs()).max(1);
            let (mut x, mut yy) = (nk[0], nk[1]);
            for _ in 0..count {
                out.push(at(j, [x, yy]));
                let x2 = x;
                x = x * cos - sin * yy;
                yy = x2 * sin + yy * cos;
            }
            out.push(at(j, nj));
        }
        k = j;
    }
    out
}

/// `order_points_clockwise`: top-left, top-right, bottom-right, bottom-left.
fn clockwise(quad: &Quad) -> Quad {
    let mut by_x = *quad;
    by_x.sort_by(|a, b| a[0].total_cmp(&b[0]));
    let (mut left, mut right) = ([by_x[0], by_x[1]], [by_x[2], by_x[3]]);
    left.sort_by(|a, b| a[1].total_cmp(&b[1]));
    right.sort_by(|a, b| a[1].total_cmp(&b[1]));
    [left[0], right[0], right[1], left[1]]
}

/// `sorted_boxes`: by the top-left corner's y; boxes within 10 px of the previous one share a line,
/// and a line reads left to right.
fn sorted(mut boxes: Vec<Quad>) -> Vec<Quad> {
    boxes.sort_by(|a, b| a[0][1].total_cmp(&b[0][1]));
    let mut line = 0usize;
    let mut keyed: Vec<(usize, f32, usize, Quad)> = Vec::with_capacity(boxes.len());
    for (i, quad) in boxes.iter().enumerate() {
        if i > 0 && quad[0][1] - boxes[i - 1][0][1] >= SORT_Y_THRESHOLD {
            line += 1;
        }
        keyed.push((line, quad[0][0], i, *quad));
    }
    keyed.sort_by(|a, b| a.0.cmp(&b.0).then(a.1.total_cmp(&b.1)).then(a.2.cmp(&b.2)));
    keyed.into_iter().map(|k| k.3).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn python_rounding() {
        assert_eq!(round_even(2.5), 2.0);
        assert_eq!(round_even(3.5), 4.0);
        assert_eq!(round_even(-0.5), -0.0);
        assert_eq!(round_even(1.4), 1.0);
    }

    #[test]
    fn the_smallest_rectangle_of_a_tilted_square() {
        let pts = [[0.0, 2.0], [2.0, 0.0], [4.0, 2.0], [2.0, 4.0]];
        let (_, w, h) = min_area_rect(&pts).unwrap();
        assert!((w - 8f64.sqrt()).abs() < 1e-9 && (h - 8f64.sqrt()).abs() < 1e-9);
    }

    #[test]
    fn unclip_grows_a_box_on_every_side() {
        let quad = [[10.0, 10.0], [50.0, 10.0], [50.0, 20.0], [10.0, 20.0]];
        let (grown, side) = mini_box(&unclip(&quad)).unwrap();
        // area 400, perimeter 100: 6.4 px on each side
        assert!((side - 22.8).abs() < 1.0, "{side}");
        assert!(grown[0][0] < 5.0 && grown[2][0] > 55.0);
    }

    fn fixture() -> serde_json::Value {
        serde_json::from_str(include_str!("../../tests/data/ocr_geometry.json")).unwrap()
    }

    #[test]
    fn unclip_gives_the_points_pyclipper_gives() {
        let data = fixture();
        let cases = data["unclip"].as_array().unwrap();
        let mut wrong = 0;
        for case in cases {
            let quad: Vec<[f64; 2]> = serde_json::from_value(case["box"].clone()).unwrap();
            let expected: Vec<[i64; 2]> = serde_json::from_value(case["points"].clone()).unwrap();
            // Clipper's union afterwards drops points on a straight run: the hull is what counts.
            let hull = |points: Vec<[f64; 2]>| {
                let mut h: Vec<[i64; 2]> = convex_hull(&points).iter().map(|p| [p[0] as i64, p[1] as i64]).collect();
                h.sort_unstable();
                h
            };
            let got = hull(unclip(&[quad[0], quad[1], quad[2], quad[3]]));
            let want = hull(expected.iter().map(|p| [p[0] as f64, p[1] as f64]).collect());
            if got != want {
                if wrong == 0 {
                    eprintln!("box {quad:?}\n got {got:?}\nwant {want:?}");
                }
                wrong += 1;
            }
        }
        assert_eq!(wrong, 0, "{wrong} of {} boxes grow differently from pyclipper", cases.len());
    }

    #[test]
    fn fill_poly_paints_the_pixels_opencv_paints() {
        let data = fixture();
        let cases = data["fill"].as_array().unwrap();
        let mut wrong = 0;
        for case in cases {
            let poly: Vec<[i64; 2]> = serde_json::from_value(case["poly"].clone()).unwrap();
            let (w, h) = (case["width"].as_u64().unwrap() as usize, case["height"].as_u64().unwrap() as usize);
            let got: String = fill_poly(&poly, w, h).iter().map(|&on| if on { '1' } else { '0' }).collect();
            let mut want = String::new();
            for (i, run) in case["runs"].as_array().unwrap().iter().enumerate() {
                want.push_str(&(if i % 2 == 0 { "0" } else { "1" }).repeat(run.as_u64().unwrap() as usize));
            }
            if got != want {
                if wrong == 0 {
                    eprintln!("poly {poly:?} {w}x{h}");
                    for y in 0..h {
                        eprintln!("{}  {}", &got[y * w..(y + 1) * w], &want[y * w..(y + 1) * w]);
                    }
                }
                wrong += 1;
            }
        }
        assert_eq!(wrong, 0, "{wrong} of {} masks differ from cv2.fillPoly", cases.len());
    }
}
