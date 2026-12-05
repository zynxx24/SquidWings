//! Frames as the encoder takes them: 4:2:0 YUV (planar for x264 and NVENC, NV12 for VAAPI and QSV).
//!
//! ffmpeg turned the engine's RGBA into YUV on one core, about 7 ms a 1080p frame: 6.5 s of a 30-second
//! export whose frames took 0.9 s to draw. Here each pair of rows converts on its own core and the pipe
//! carries 3.1 MB a frame instead of 8.3 MB. The maths is swscale's default for RGB to YUV, BT.601 in the
//! limited range, so the video's colours stay what they were; chroma is the mean of each 2x2 block.

use rayon::prelude::*;

#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
pub enum Pix {
    #[default]
    Rgba,
    Yuv420p,
    Nv12,
}

impl Pix {
    pub fn parse(name: &str) -> Option<Pix> {
        match name {
            "rgba" => Some(Pix::Rgba),
            "yuv420p" => Some(Pix::Yuv420p),
            "nv12" => Some(Pix::Nv12),
            _ => None,
        }
    }

    /// Bytes of one w x h frame.
    pub fn bytes(self, w: usize, h: usize) -> usize {
        match self {
            Pix::Rgba => w * h * 4,
            Pix::Yuv420p | Pix::Nv12 => w * h + 2 * (w / 2) * (h / 2),
        }
    }
}

fn luma(r: i32, g: i32, b: i32) -> u8 {
    (((66 * r + 129 * g + 25 * b + 128) >> 8) + 16) as u8
}

fn chroma(r: i32, g: i32, b: i32) -> (u8, u8) {
    let u = ((-38 * r - 74 * g + 112 * b + 128) >> 8) + 128;
    let v = ((112 * r - 94 * g - 18 * b + 128) >> 8) + 128;
    (u as u8, v as u8)
}

/// One pair of rows: their luma, and one row of chroma handed to `put(column, u, v)`.
fn rows(src: &[u8], w: usize, luma_out: &mut [u8], mut put: impl FnMut(usize, u8, u8)) {
    let (top, bottom) = src.split_at(w * 4);
    for (i, px) in src.chunks_exact(4).enumerate() {
        luma_out[i] = luma(i32::from(px[0]), i32::from(px[1]), i32::from(px[2]));
    }
    for x in 0..w / 2 {
        let mut sum = [0i32; 3];
        for row in [top, bottom] {
            for px in row[x * 8..x * 8 + 8].chunks_exact(4) {
                for c in 0..3 {
                    sum[c] += i32::from(px[c]);
                }
            }
        }
        let (u, v) = chroma((sum[0] + 2) >> 2, (sum[1] + 2) >> 2, (sum[2] + 2) >> 2);
        put(x, u, v);
    }
}

/// `rgba` (w x h, straight alpha, alpha ignored as ffmpeg ignores it) into `out` as `pix`.
/// Width and height must be even.
pub fn convert(rgba: &[u8], w: usize, h: usize, pix: Pix, out: &mut [u8]) {
    debug_assert!(w.is_multiple_of(2) && h.is_multiple_of(2) && out.len() == pix.bytes(w, h));
    if pix == Pix::Rgba {
        out.copy_from_slice(rgba);
        return;
    }
    let (lumas, rest) = out.split_at_mut(w * h);
    let pairs = lumas.par_chunks_mut(2 * w).zip(rgba.par_chunks(8 * w));
    match pix {
        Pix::Rgba => {}
        Pix::Yuv420p => {
            let (us, vs) = rest.split_at_mut((w / 2) * (h / 2));
            pairs.zip(us.par_chunks_mut(w / 2)).zip(vs.par_chunks_mut(w / 2)).for_each(|(((y, src), u), v)| {
                rows(src, w, y, |x, cu, cv| {
                    u[x] = cu;
                    v[x] = cv;
                });
            });
        }
        Pix::Nv12 => {
            pairs.zip(rest.par_chunks_mut(w)).for_each(|((y, src), uv)| {
                rows(src, w, y, |x, cu, cv| {
                    uv[2 * x] = cu;
                    uv[2 * x + 1] = cv;
                });
            });
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn solid(w: usize, h: usize, rgb: [u8; 3]) -> Vec<u8> {
        (0..w * h).flat_map(|_| [rgb[0], rgb[1], rgb[2], 255]).collect()
    }

    #[test]
    fn colours_land_where_bt601_limited_puts_them() {
        for (rgb, want) in [
            ([255, 255, 255], (235, 128, 128)),
            ([0, 0, 0], (16, 128, 128)),
            ([255, 0, 0], (82, 90, 240)),
            ([0, 255, 0], (144, 54, 34)),
            ([0, 0, 255], (41, 240, 110)),
        ] {
            let frame = solid(4, 2, rgb);
            let mut out = vec![0; Pix::Yuv420p.bytes(4, 2)];
            convert(&frame, 4, 2, Pix::Yuv420p, &mut out);
            assert_eq!(
                out,
                [want.0, want.0, want.0, want.0, want.0, want.0, want.0, want.0, want.1, want.1, want.2, want.2],
                "{rgb:?}"
            );
        }
    }

    #[test]
    fn planes_and_interleaving_hold_each_block() {
        // Left half red, right half blue: each 2x2 block keeps its own colour.
        let (w, h) = (4, 4);
        let frame: Vec<u8> =
            (0..w * h).flat_map(|i| if i % w < 2 { [255, 0, 0, 255] } else { [0, 0, 255, 255] }).collect();
        let mut planar = vec![0; Pix::Yuv420p.bytes(w, h)];
        convert(&frame, w, h, Pix::Yuv420p, &mut planar);
        assert_eq!(&planar[16..20], [90, 240, 90, 240], "u plane: red, blue for both rows of blocks");
        assert_eq!(&planar[20..24], [240, 110, 240, 110], "v plane");
        let mut nv12 = vec![0; Pix::Nv12.bytes(w, h)];
        convert(&frame, w, h, Pix::Nv12, &mut nv12);
        assert_eq!(&nv12[..16], &planar[..16]);
        assert_eq!(&nv12[16..], [90, 240, 240, 110, 90, 240, 240, 110]);
        assert_eq!(Pix::parse("nv12"), Some(Pix::Nv12));
        assert_eq!(Pix::parse("bgr"), None);
    }
}
