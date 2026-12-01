//! The image operations RapidOCR takes from OpenCV, done the way OpenCV does them so the models see
//! the same pixels: bilinear resize (`cv2.resize`), perspective crop with bicubic sampling and
//! replicated borders (`cv2.warpPerspective`), turns, and black padding.

/// An 8-bit image with three channels in BGR order, row by row (what `cv2` hands RapidOCR).
#[derive(Clone)]
pub struct Bgr {
    pub width: usize,
    pub height: usize,
    pub data: Vec<u8>,
}

impl Bgr {
    pub fn new(width: usize, height: usize) -> Self {
        Self { width, height, data: vec![0; width * height * 3] }
    }

    #[inline]
    pub fn at(&self, x: usize, y: usize, c: usize) -> u8 {
        self.data[(y * self.width + x) * 3 + c]
    }

    /// `cv2.resize(img, (width, height))`: bilinear, pixel centres aligned, no antialiasing.
    pub fn resize(&self, width: usize, height: usize) -> Bgr {
        if width == self.width && height == self.height {
            return self.clone();
        }
        let xs = axis(self.width, width);
        let ys = axis(self.height, height);
        let mut out = Bgr::new(width, height);
        for (y, &(y0, y1, fy)) in ys.iter().enumerate() {
            for (x, &(x0, x1, fx)) in xs.iter().enumerate() {
                for c in 0..3 {
                    let top = self.at(x0, y0, c) as f32 * (1.0 - fx) + self.at(x1, y0, c) as f32 * fx;
                    let bottom = self.at(x0, y1, c) as f32 * (1.0 - fx) + self.at(x1, y1, c) as f32 * fx;
                    out.data[(y * width + x) * 3 + c] = clamp_u8(top * (1.0 - fy) + bottom * fy);
                }
            }
        }
        out
    }

    /// `np.rot90`: a quarter turn counter-clockwise.
    pub fn rot90(&self) -> Bgr {
        let mut out = Bgr::new(self.height, self.width);
        for y in 0..self.height {
            for x in 0..self.width {
                let (nx, ny) = (y, self.width - 1 - x);
                for c in 0..3 {
                    out.data[(ny * out.width + nx) * 3 + c] = self.at(x, y, c);
                }
            }
        }
        out
    }

    /// `cv2.rotate(img, cv2.ROTATE_180)`.
    pub fn rot180(&self) -> Bgr {
        let mut out = self.clone();
        let pixels = self.width * self.height;
        for i in 0..pixels {
            let j = pixels - 1 - i;
            out.data[i * 3..i * 3 + 3].copy_from_slice(&self.data[j * 3..j * 3 + 3]);
        }
        out
    }

    /// Black rows added above and below (`cv2.copyMakeBorder`, constant 0).
    pub fn pad_vertical(&self, rows: usize) -> Bgr {
        let mut out = Bgr::new(self.width, self.height + 2 * rows);
        let start = rows * self.width * 3;
        out.data[start..start + self.data.len()].copy_from_slice(&self.data);
        out
    }

    /// `get_rotate_crop_image`: the quadrilateral `points` straightened into a rectangle, turned a
    /// quarter when it stands much taller than wide.
    pub fn crop_quad(&self, points: &[[f32; 2]; 4]) -> Bgr {
        let dist = |a: [f32; 2], b: [f32; 2]| ((a[0] - b[0]).powi(2) + (a[1] - b[1]).powi(2)).sqrt();
        let width = dist(points[0], points[1]).max(dist(points[2], points[3])) as usize;
        let height = dist(points[0], points[3]).max(dist(points[1], points[2])) as usize;
        let (width, height) = (width.max(1), height.max(1));
        let target = [[0.0, 0.0], [width as f32, 0.0], [width as f32, height as f32], [0.0, height as f32]];
        let Some(forward) = perspective(points, &target) else { return Bgr::new(width, height) };
        let Some(back) = invert(&forward) else { return Bgr::new(width, height) };
        let mut out = Bgr::new(width, height);
        for y in 0..height {
            for x in 0..width {
                let (xf, yf) = (x as f64, y as f64);
                let w = back[6] * xf + back[7] * yf + back[8];
                let (u, v) = if w.abs() > f64::EPSILON {
                    ((back[0] * xf + back[1] * yf + back[2]) / w, (back[3] * xf + back[4] * yf + back[5]) / w)
                } else {
                    (0.0, 0.0)
                };
                let pixel = self.bicubic(u, v);
                out.data[(y * width + x) * 3..(y * width + x) * 3 + 3].copy_from_slice(&pixel);
            }
        }
        if height as f32 / width as f32 >= 1.5 { out.rot90() } else { out }
    }

    /// OpenCV's bicubic sample (a = -0.75) at a position quantised to 1/32 pixel, borders replicated.
    fn bicubic(&self, u: f64, v: f64) -> [u8; 3] {
        const TAB: f64 = 32.0;
        let (ui, vi) = ((u * TAB).round(), (v * TAB).round());
        let (x0, y0) = ((ui / TAB).floor() as i64, (vi / TAB).floor() as i64);
        let (fx, fy) = ((ui - x0 as f64 * TAB) / TAB, (vi - y0 as f64 * TAB) / TAB);
        let (wx, wy) = (cubic_weights(fx), cubic_weights(fy));
        let clamp_x = |x: i64| x.clamp(0, self.width as i64 - 1) as usize;
        let clamp_y = |y: i64| y.clamp(0, self.height as i64 - 1) as usize;
        let mut out = [0u8; 3];
        for (c, value) in out.iter_mut().enumerate() {
            let mut sum = 0.0;
            for (j, wyj) in wy.iter().enumerate() {
                let yy = clamp_y(y0 - 1 + j as i64);
                for (i, wxi) in wx.iter().enumerate() {
                    sum += wyj * wxi * self.at(clamp_x(x0 - 1 + i as i64), yy, c) as f64;
                }
            }
            *value = clamp_u8(sum as f32);
        }
        out
    }
}

/// For each output index along one axis: the two source indices and the weight of the second.
fn axis(src: usize, dst: usize) -> Vec<(usize, usize, f32)> {
    let scale = src as f64 / dst as f64;
    (0..dst)
        .map(|d| {
            let f = (d as f64 + 0.5) * scale - 0.5;
            let mut s = f.floor() as i64;
            let mut frac = (f - s as f64) as f32;
            if s < 0 {
                s = 0;
                frac = 0.0;
            }
            if s as usize >= src - 1 {
                return (src - 1, src - 1, 0.0);
            }
            (s as usize, s as usize + 1, frac)
        })
        .collect()
}

fn cubic_weights(x: f64) -> [f64; 4] {
    const A: f64 = -0.75;
    let w0 = ((A * (x + 1.0) - 5.0 * A) * (x + 1.0) + 8.0 * A) * (x + 1.0) - 4.0 * A;
    let w1 = ((A + 2.0) * x - (A + 3.0)) * x * x + 1.0;
    let w2 = ((A + 2.0) * (1.0 - x) - (A + 3.0)) * (1.0 - x) * (1.0 - x) + 1.0;
    [w0, w1, w2, 1.0 - w0 - w1 - w2]
}

fn clamp_u8(v: f32) -> u8 {
    v.round().clamp(0.0, 255.0) as u8
}

/// `cv2.getPerspectiveTransform`: the 3x3 matrix (row-major, last entry 1) taking `from` to `to`.
fn perspective(from: &[[f32; 2]; 4], to: &[[f32; 2]; 4]) -> Option<[f64; 9]> {
    let mut a = [[0.0f64; 9]; 8];
    for i in 0..4 {
        let (x, y) = (from[i][0] as f64, from[i][1] as f64);
        let (u, v) = (to[i][0] as f64, to[i][1] as f64);
        a[i] = [x, y, 1.0, 0.0, 0.0, 0.0, -x * u, -y * u, u];
        a[i + 4] = [0.0, 0.0, 0.0, x, y, 1.0, -x * v, -y * v, v];
    }
    for col in 0..8 {
        let pivot = (col..8).max_by(|&p, &q| a[p][col].abs().total_cmp(&a[q][col].abs()))?;
        if a[pivot][col].abs() < 1e-12 {
            return None;
        }
        a.swap(col, pivot);
        let pivot_row = a[col];
        for (row, values) in a.iter_mut().enumerate() {
            if row != col {
                let factor = values[col] / pivot_row[col];
                for (value, from) in values.iter_mut().zip(pivot_row.iter()).skip(col) {
                    *value -= factor * from;
                }
            }
        }
    }
    let h: Vec<f64> = (0..8).map(|i| a[i][8] / a[i][i]).collect();
    Some([h[0], h[1], h[2], h[3], h[4], h[5], h[6], h[7], 1.0])
}

fn invert(m: &[f64; 9]) -> Option<[f64; 9]> {
    let det =
        m[0] * (m[4] * m[8] - m[5] * m[7]) - m[1] * (m[3] * m[8] - m[5] * m[6]) + m[2] * (m[3] * m[7] - m[4] * m[6]);
    if det.abs() < 1e-12 {
        return None;
    }
    let d = 1.0 / det;
    Some([
        (m[4] * m[8] - m[5] * m[7]) * d,
        (m[2] * m[7] - m[1] * m[8]) * d,
        (m[1] * m[5] - m[2] * m[4]) * d,
        (m[5] * m[6] - m[3] * m[8]) * d,
        (m[0] * m[8] - m[2] * m[6]) * d,
        (m[2] * m[3] - m[0] * m[5]) * d,
        (m[3] * m[7] - m[4] * m[6]) * d,
        (m[1] * m[6] - m[0] * m[7]) * d,
        (m[0] * m[4] - m[1] * m[3]) * d,
    ])
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_straight_crop_copies_the_pixels() {
        let mut img = Bgr::new(8, 6);
        for (i, v) in img.data.iter_mut().enumerate() {
            *v = (i % 251) as u8;
        }
        let crop = img.crop_quad(&[[2.0, 1.0], [6.0, 1.0], [6.0, 4.0], [2.0, 4.0]]);
        assert_eq!((crop.width, crop.height), (4, 3));
        assert_eq!(crop.at(0, 0, 0), img.at(2, 1, 0));
        assert_eq!(crop.at(3, 2, 2), img.at(5, 3, 2));
    }

    #[test]
    fn resizing_to_the_same_size_or_double_keeps_values() {
        let mut img = Bgr::new(2, 1);
        img.data = vec![0, 0, 0, 200, 200, 200];
        let big = img.resize(4, 1);
        assert_eq!(big.at(0, 0, 0), 0);
        assert_eq!(big.at(3, 0, 0), 200);
        assert_eq!(big.at(1, 0, 0), 50);
    }
}
