//! The clean-up copies brain/utils/local_ocr.py makes with OpenCV for a second look at an image:
//! grey, CLAHE, Gaussian blur and sharpening, bicubic enlargement, Otsu's threshold, borders. Done the
//! way OpenCV does them (same formulas, same borders), so a second look sees what it saw in Python.

use super::image::Bgr;

/// One channel, 8 bits, row by row.
#[derive(Clone)]
pub struct Gray {
    pub width: usize,
    pub height: usize,
    pub data: Vec<u8>,
}

impl Gray {
    pub fn mean(&self) -> f64 {
        self.data.iter().map(|&v| v as f64).sum::<f64>() / self.data.len().max(1) as f64
    }

    pub fn std(&self) -> f64 {
        std_of(&self.data)
    }

    pub fn invert(&self) -> Gray {
        Gray { width: self.width, height: self.height, data: self.data.iter().map(|v| 255 - v).collect() }
    }

    pub fn to_bgr(&self) -> Bgr {
        let mut out = Bgr::new(self.width, self.height);
        for (i, &v) in self.data.iter().enumerate() {
            out.data[i * 3..i * 3 + 3].copy_from_slice(&[v, v, v]);
        }
        out
    }

    #[inline]
    fn at(&self, x: usize, y: usize) -> u8 {
        self.data[y * self.width + x]
    }
}

pub fn std_of(values: &[u8]) -> f64 {
    let n = values.len().max(1) as f64;
    let mean = values.iter().map(|&v| v as f64).sum::<f64>() / n;
    (values.iter().map(|&v| (v as f64 - mean).powi(2)).sum::<f64>() / n).sqrt()
}

/// `cv2.COLOR_BGR2GRAY`, in OpenCV's fixed point.
pub fn grey(img: &Bgr) -> Gray {
    let data = img
        .data
        .chunks_exact(3)
        .map(|p| ((p[0] as u32 * 1868 + p[1] as u32 * 9617 + p[2] as u32 * 4899 + 8192) >> 14) as u8)
        .collect();
    Gray { width: img.width, height: img.height, data }
}

/// `cv2.createCLAHE(clipLimit, (tiles, tiles)).apply`.
pub fn clahe(img: &Gray, clip_limit: f64, tiles: usize) -> Gray {
    let (w, h) = (img.width, img.height);
    // An image that does not split evenly is extended (reflect 101) to a multiple of the grid.
    let ext_w = if w % tiles == 0 { w } else { w + tiles - w % tiles };
    let ext_h = if h % tiles == 0 { h } else { h + tiles - h % tiles };
    let (tw, th) = (ext_w / tiles, ext_h / tiles);
    let total = tw * th;
    let clip = ((clip_limit * total as f64 / 256.0) as i64).max(1) as usize;
    let lut_scale = 255.0 / total as f64;
    let mut luts = vec![[0u8; 256]; tiles * tiles];
    for ty in 0..tiles {
        for tx in 0..tiles {
            let mut hist = [0usize; 256];
            for y in ty * th..(ty + 1) * th {
                for x in tx * tw..(tx + 1) * tw {
                    hist[img.at(reflect101(x as i64, w), reflect101(y as i64, h)) as usize] += 1;
                }
            }
            let mut clipped = 0;
            for v in hist.iter_mut() {
                if *v > clip {
                    clipped += *v - clip;
                    *v = clip;
                }
            }
            let batch = clipped / 256;
            let mut residual = clipped - batch * 256;
            for v in hist.iter_mut() {
                *v += batch;
            }
            if let Some(step) = 256usize.checked_div(residual) {
                let step = step.max(1);
                let mut i = 0;
                while i < 256 && residual > 0 {
                    hist[i] += 1;
                    i += step;
                    residual -= 1;
                }
            }
            let mut sum = 0usize;
            let lut = &mut luts[ty * tiles + tx];
            for (i, v) in hist.iter().enumerate() {
                sum += v;
                lut[i] = (sum as f64 * lut_scale).round().clamp(0.0, 255.0) as u8;
            }
        }
    }
    let (inv_tw, inv_th) = (1.0 / tw as f64, 1.0 / th as f64);
    let mut out = img.clone();
    for y in 0..h {
        let tyf = y as f64 * inv_th - 0.5;
        let ty1 = tyf.floor() as i64;
        let ya = tyf - ty1 as f64;
        let (ty1, ty2) = (ty1.max(0) as usize, ((ty1 + 1) as usize).min(tiles - 1));
        for x in 0..w {
            let txf = x as f64 * inv_tw - 0.5;
            let tx1 = txf.floor() as i64;
            let xa = txf - tx1 as f64;
            let (tx1, tx2) = (tx1.max(0) as usize, ((tx1 + 1) as usize).min(tiles - 1));
            let v = img.at(x, y) as usize;
            let lut = |ty: usize, tx: usize| luts[ty * tiles + tx][v] as f64;
            let res = (lut(ty1, tx1) * (1.0 - xa) + lut(ty1, tx2) * xa) * (1.0 - ya)
                + (lut(ty2, tx1) * (1.0 - xa) + lut(ty2, tx2) * xa) * ya;
            out.data[y * w + x] = res.round().clamp(0.0, 255.0) as u8;
        }
    }
    out
}

fn reflect101(i: i64, n: usize) -> usize {
    let n = n as i64;
    if n == 1 {
        return 0;
    }
    let mut i = i;
    while i < 0 || i >= n {
        i = if i < 0 { -i } else { 2 * n - 2 - i };
    }
    i as usize
}

/// `cv2.GaussianBlur(img, (0, 0), sigma)` for 8-bit images (kernel 2*round(3*sigma)+1, reflect 101).
pub fn gaussian(img: &Gray, sigma: f64) -> Gray {
    let size = (((sigma * 3.0 * 2.0 + 1.0).round() as usize) | 1).max(1);
    let half = (size / 2) as i64;
    let mut kernel: Vec<f64> =
        (0..size).map(|i| (-((i as f64 - half as f64).powi(2)) / (2.0 * sigma * sigma)).exp()).collect();
    let total: f64 = kernel.iter().sum();
    kernel.iter_mut().for_each(|k| *k /= total);
    let (w, h) = (img.width, img.height);
    let mut rows = vec![0f64; w * h];
    for y in 0..h {
        for x in 0..w {
            rows[y * w + x] = kernel
                .iter()
                .enumerate()
                .map(|(k, c)| c * img.at(reflect101(x as i64 + k as i64 - half, w), y) as f64)
                .sum();
        }
    }
    let mut out = img.clone();
    for y in 0..h {
        for x in 0..w {
            let v: f64 = kernel
                .iter()
                .enumerate()
                .map(|(k, c)| c * rows[reflect101(y as i64 + k as i64 - half, h) * w + x])
                .sum();
            out.data[y * w + x] = v.round().clamp(0.0, 255.0) as u8;
        }
    }
    out
}

/// `cv2.addWeighted(grey, 1.8, blur, -0.8, 0)`: an unsharp mask.
pub fn sharpen(img: &Gray) -> Gray {
    let blur = gaussian(img, 1.2);
    let data = img
        .data
        .iter()
        .zip(&blur.data)
        .map(|(&a, &b)| (1.8 * a as f64 - 0.8 * b as f64).round().clamp(0.0, 255.0) as u8)
        .collect();
    Gray { width: img.width, height: img.height, data }
}

/// `cv2.resize(img, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)`.
pub fn twice(img: &Bgr) -> Bgr {
    let (w, h) = (img.width * 2, img.height * 2);
    let taps = |dst: usize, src_len: usize| -> ([usize; 4], [f64; 4]) {
        let f = (dst as f64 + 0.5) * 0.5 - 0.5;
        let s = f.floor();
        let weights = cubic(f - s);
        let idx = [-1i64, 0, 1, 2].map(|d| (s as i64 + d).clamp(0, src_len as i64 - 1) as usize);
        (idx, weights)
    };
    let xs: Vec<_> = (0..w).map(|x| taps(x, img.width)).collect();
    let ys: Vec<_> = (0..h).map(|y| taps(y, img.height)).collect();
    let mut out = Bgr::new(w, h);
    for (y, (yi, yw)) in ys.iter().enumerate() {
        for (x, (xi, xw)) in xs.iter().enumerate() {
            for c in 0..3 {
                let mut sum = 0.0;
                for j in 0..4 {
                    let mut row = 0.0;
                    for i in 0..4 {
                        row += xw[i] * img.at(xi[i], yi[j], c) as f64;
                    }
                    sum += yw[j] * row;
                }
                out.data[(y * w + x) * 3 + c] = sum.round().clamp(0.0, 255.0) as u8;
            }
        }
    }
    out
}

fn cubic(x: f64) -> [f64; 4] {
    const A: f64 = -0.75;
    let w0 = ((A * (x + 1.0) - 5.0 * A) * (x + 1.0) + 8.0 * A) * (x + 1.0) - 4.0 * A;
    let w1 = ((A + 2.0) * x - (A + 3.0)) * x * x + 1.0;
    let w2 = ((A + 2.0) * (1.0 - x) - (A + 3.0)) * (1.0 - x) * (1.0 - x) + 1.0;
    [w0, w1, w2, 1.0 - w0 - w1 - w2]
}

/// `cv2.threshold(img, 0, 255, THRESH_BINARY + THRESH_OTSU)`.
pub fn otsu(img: &Gray) -> Gray {
    let mut hist = [0f64; 256];
    for &v in &img.data {
        hist[v as usize] += 1.0;
    }
    let total = img.data.len() as f64;
    let mu: f64 = hist.iter().enumerate().map(|(i, &c)| i as f64 * c).sum::<f64>() / total;
    let (mut q1, mut mu1, mut best, mut threshold) = (0.0, 0.0, 0.0, 0u8);
    for (i, &count) in hist.iter().enumerate() {
        let p = count / total;
        let q2 = 1.0 - q1 - p;
        let next_q1 = q1 + p;
        let next_mu1 = if next_q1 > 0.0 { (mu1 * q1 + i as f64 * p) / next_q1 } else { 0.0 };
        q1 = next_q1;
        mu1 = next_mu1;
        if q1 < f64::EPSILON || q2 < f64::EPSILON {
            continue;
        }
        let mu2 = (mu - q1 * mu1) / q2;
        let between = q1 * q2 * (mu1 - mu2).powi(2);
        if between > best {
            best = between;
            threshold = i as u8;
        }
    }
    Gray {
        width: img.width,
        height: img.height,
        data: img.data.iter().map(|&v| if v > threshold { 255 } else { 0 }).collect(),
    }
}

/// `cv2.copyMakeBorder(img, n, n, n, n, cv2.BORDER_REPLICATE)`.
pub fn pad_replicate(img: &Bgr, n: usize) -> Bgr {
    let (w, h) = (img.width + 2 * n, img.height + 2 * n);
    let mut out = Bgr::new(w, h);
    for y in 0..h {
        let sy = (y as i64 - n as i64).clamp(0, img.height as i64 - 1) as usize;
        for x in 0..w {
            let sx = (x as i64 - n as i64).clamp(0, img.width as i64 - 1) as usize;
            for c in 0..3 {
                out.data[(y * w + x) * 3 + c] = img.at(sx, sy, c);
            }
        }
    }
    out
}

/// `image[y0:y1, x0:x1]`.
pub fn crop(img: &Bgr, x0: usize, y0: usize, x1: usize, y1: usize) -> Bgr {
    let (w, h) = (x1.saturating_sub(x0), y1.saturating_sub(y0));
    let mut out = Bgr::new(w, h);
    for y in 0..h {
        let src = ((y0 + y) * img.width + x0) * 3;
        out.data[y * w * 3..(y + 1) * w * 3].copy_from_slice(&img.data[src..src + w * 3]);
    }
    out
}

/// `np.rot90(image, k)`: k quarter turns counter-clockwise.
pub fn rotate(img: &Bgr, quarters: usize) -> Bgr {
    let mut out = img.clone();
    for _ in 0..quarters % 4 {
        out = out.rot90();
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn otsu_splits_two_levels() {
        let img = Gray { width: 4, height: 1, data: vec![10, 12, 200, 210] };
        assert_eq!(otsu(&img).data, vec![0, 0, 255, 255]);
    }

    #[test]
    fn grey_matches_opencv_weights() {
        let mut img = Bgr::new(1, 1);
        img.data = vec![255, 0, 0]; // blue
        assert_eq!(grey(&img).data[0], 29);
    }

    #[test]
    fn clahe_keeps_a_flat_image_flat() {
        let img = Gray { width: 16, height: 16, data: vec![100; 256] };
        let out = clahe(&img, 3.0, 8);
        assert!(out.data.iter().all(|&v| v == out.data[0]));
    }
}
