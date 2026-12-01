//! OCR in Rust (docs/RUST_MIGRATION.md phase 4): RapidOCR's pipeline (detection, direction,
//! recognition) on the same PP-OCRv6 models, run by the ONNX Runtime library Python already
//! installed. Step for step as rapidocr/main.py does it, so the text matches.

mod backend;
mod det;
mod filters;
pub mod image;
pub mod read;
mod rec;

use std::path::Path;
use std::sync::{Mutex, OnceLock};

use ort::environment::Environment;
use ort::session::Session;
use serde::Serialize;

pub use det::Quad;
use image::Bgr;
pub use rec::WordInfo;

const TEXT_SCORE: f64 = 0.5;
const MIN_SIDE_LEN: f64 = 30.0;
const MAX_SIDE_LEN: f64 = 2000.0;
const MIN_HEIGHT: f64 = 30.0;
const WIDTH_HEIGHT_RATIO: f64 = 8.0;

/// One line read: its box on the image, its text, how sure, and its words.
#[derive(Serialize, Clone, Debug)]
pub struct Line {
    pub corners: Quad,
    pub text: String,
    pub score: f64,
    pub words: WordInfo,
}

pub struct Engine {
    det: backend::Runner,
    cls: backend::Runner,
    rec: backend::Runner,
    characters: Vec<String>,
}

static ENVIRONMENT: OnceLock<Environment> = OnceLock::new();

fn environment(library: &Path) -> Result<&'static Environment, String> {
    if let Some(env) = ENVIRONMENT.get() {
        return Ok(env);
    }
    let env = ort::init_from(library)
        .map_err(|e| format!("ONNX Runtime tidak bisa dimuat: {e}"))?
        .with_name("squidwings-ocr")
        .build()
        .map_err(|e| format!("ONNX Runtime tidak bisa dimulai: {e}"))?;
    Ok(ENVIRONMENT.get_or_init(|| env))
}

fn session(env: &Environment, model: &Path) -> Result<Session, String> {
    Session::builder(env)
        .and_then(|mut b| b.commit_from_file(model))
        .map_err(|e| format!("model {} tidak bisa dimuat: {e}", model.display()))
}

/// A session on the NVIDIA GPU: ONNX Runtime's CUDA provider, which only the GPU build of the library
/// has (brain/utils/hardware.py installs it). Fails rather than quietly running on the CPU.
fn cuda_session(env: &Environment, model: &Path) -> Result<Session, String> {
    let provider = ort::ep::CUDA::default().build().error_on_failure();
    Session::builder(env)
        .map_err(|e| e.to_string())?
        .with_execution_providers([provider])
        .map_err(|e| format!("CUDA tidak bisa dipakai: {e}"))?
        .commit_from_file(model)
        .map_err(|e| format!("model {} tidak bisa dimuat di CUDA: {e}", model.display()))
}

impl Engine {
    /// The three models on the NVIDIA GPU when `cuda` asks for it and it works, else on OpenVINO when
    /// its library is given and loads (Intel and AMD processors), else on ONNX Runtime on the CPU.
    pub fn load(
        library: &Path,
        openvino: Option<&Path>,
        cuda: bool,
        streams: usize,
        det_model: &Path,
        cls_model: &Path,
        rec_model: &Path,
    ) -> Result<Self, String> {
        let env = environment(library)?;
        let rec = session(env, rec_model)?;
        let dictionary =
            rec.metadata().ok().and_then(|m| m.custom("character")).ok_or("model pengenal tanpa daftar huruf")?;
        // The blank first, the space last, as CTCLabelDecode builds it.
        let mut characters = vec!["blank".to_string()];
        characters.extend(dictionary.lines().map(str::to_string));
        characters.push(" ".to_string());
        if cuda {
            let loaded = (|| -> Result<Self, String> {
                Ok(Self {
                    det: backend::Runner::cuda(cuda_session(env, det_model)?),
                    cls: backend::Runner::cuda(cuda_session(env, cls_model)?),
                    rec: backend::Runner::cuda(cuda_session(env, rec_model)?),
                    characters: characters.clone(),
                })
            })();
            match loaded {
                Ok(engine) => return Ok(engine),
                Err(err) => eprintln!("[ocr] GPU NVIDIA tidak dipakai ({err}); CPU yang membaca"),
            }
        }
        if let Some(ov) = openvino {
            let loaded = (|| -> Result<Self, String> {
                Ok(Self {
                    det: backend::Runner::openvino(ov, det_model, streams)?,
                    cls: backend::Runner::openvino(ov, cls_model, streams)?,
                    rec: backend::Runner::openvino(ov, rec_model, streams)?,
                    characters: characters.clone(),
                })
            })();
            match loaded {
                Ok(engine) => return Ok(engine),
                Err(err) => eprintln!("[ocr] OpenVINO tidak dipakai ({err}); ONNX Runtime yang membaca"),
            }
        }
        Ok(Self {
            det: backend::Runner::ort(session(env, det_model)?),
            cls: backend::Runner::ort(session(env, cls_model)?),
            rec: backend::Runner::ort(rec),
            characters,
        })
    }

    pub fn backend(&self) -> &'static str {
        self.det.name()
    }

    /// True when several images can be read at once without waiting on each other.
    pub fn parallel(&self) -> bool {
        self.det.parallel()
    }

    /// `RapidOCR(img, use_det, use_cls)`: lines on `img` (BGR), boxes in its own coordinates.
    pub fn run(&self, img: &Bgr, use_det: bool, use_cls: bool) -> Result<Vec<Line>, String> {
        let (work, ratio_w, ratio_h) = within_bounds(img);
        let (mut crops, boxes, pad_top) = if use_det {
            let pad = vertical_padding(&work);
            let padded = if pad > 0 { work.pad_vertical(pad) } else { work.clone() };
            let boxes = self.detect(&padded)?;
            if boxes.is_empty() {
                return Ok(Vec::new());
            }
            (boxes.iter().map(|b| padded.crop_quad(b)).collect::<Vec<_>>(), Some(boxes), pad)
        } else {
            (vec![work.clone()], None, 0)
        };
        if use_cls {
            self.classify(&mut crops)?;
        }
        let read = self.recognize(&crops)?;
        let Some(boxes) = boxes else {
            let full =
                [[0.0, 0.0], [img.width as f32, 0.0], [img.width as f32, img.height as f32], [0.0, img.height as f32]];
            return Ok(read
                .into_iter()
                .map(|r| Line { corners: full, text: r.text, score: r.score, words: r.words })
                .collect());
        };
        let (w, h) = (img.width as f32, img.height as f32);
        let mut lines = Vec::new();
        for (quad, r) in boxes.iter().zip(read) {
            if r.text.trim().is_empty() || r.score < TEXT_SCORE {
                continue;
            }
            let corners = quad.map(|[x, y]| {
                let x = (x * ratio_w as f32).clamp(0.0, w);
                let y = ((y - pad_top as f32) * ratio_h as f32).clamp(0.0, h);
                [x, y]
            });
            lines.push(Line { corners, text: r.text, score: r.score, words: r.words });
        }
        Ok(lines)
    }

    fn detect(&self, img: &Bgr) -> Result<Vec<Quad>, String> {
        let Some((input, w, h)) = det::preprocess(img) else { return Ok(Vec::new()) };
        let (shape, pred) = self.det.run(input, [1, 3, h, w]).map_err(|e| format!("deteksi gagal: {e}"))?;
        let (ph, pw) = (shape[shape.len() - 2], shape[shape.len() - 1]);
        Ok(det::postprocess(&pred[..ph * pw], pw, ph, img.width, img.height))
    }

    fn classify(&self, crops: &mut [Bgr]) -> Result<(), String> {
        let order = rec::by_ratio(crops);
        let (ch, cw) = rec::CLS_SHAPE;
        for batch in order.chunks(rec::CLS_BATCH) {
            let mut input = Vec::with_capacity(batch.len() * 3 * ch * cw);
            for &i in batch {
                input.extend(rec::resize_pad(&crops[i], ch, cw));
            }
            let (_, probs) = self.cls.run(input, [batch.len(), 3, ch, cw]).map_err(|e| format!("arah gagal: {e}"))?;
            for (k, &i) in batch.iter().enumerate() {
                let (p0, p180) = (probs[k * 2], probs[k * 2 + 1]);
                if p180 > p0 && p180 > rec::CLS_THRESH {
                    crops[i] = crops[i].rot180();
                }
            }
        }
        Ok(())
    }

    fn recognize(&self, crops: &[Bgr]) -> Result<Vec<rec::Recognized>, String> {
        let order = rec::by_ratio(crops);
        let mut out: Vec<Option<rec::Recognized>> = vec![None; crops.len()];
        for batch in order.chunks(rec::REC_BATCH) {
            let ratios: Vec<f64> = batch.iter().map(|&i| crops[i].width as f64 / crops[i].height as f64).collect();
            let max_ratio = ratios.iter().fold(rec::REC_WIDTH as f64 / rec::REC_HEIGHT as f64, |a, &b| a.max(b));
            let width = (rec::REC_HEIGHT as f64 * max_ratio) as usize;
            let mut input = Vec::with_capacity(batch.len() * 3 * rec::REC_HEIGHT * width);
            for &i in batch {
                input.extend(rec::resize_pad(&crops[i], rec::REC_HEIGHT, width));
            }
            let (shape, probs) = self
                .rec
                .run(input, [batch.len(), 3, rec::REC_HEIGHT, width])
                .map_err(|e| format!("pengenalan gagal: {e}"))?;
            let (steps, classes) = (shape[1], shape[2]);
            for (k, &i) in batch.iter().enumerate() {
                let line = &probs[k * steps * classes..(k + 1) * steps * classes];
                let line_len = steps as f64 * ratios[k] / max_ratio;
                out[i] = Some(rec::ctc_decode(line, steps, classes, &self.characters, line_len));
            }
        }
        Ok(out.into_iter().map(|r| r.expect("every crop is read")).collect())
    }
}

/// `resize_image_within_bounds`: a side over 2000 brought down, a side under 30 brought up (both to
/// multiples of 32). Returns the image and how to scale its coordinates back.
fn within_bounds(img: &Bgr) -> (Bgr, f64, f64) {
    let mut work = img.clone();
    let (mut rw, mut rh) = (1.0, 1.0);
    for (limit, shrink) in [(MAX_SIDE_LEN, true), (MIN_SIDE_LEN, false)] {
        let (h, w) = (work.height as f64, work.width as f64);
        let side = if shrink { h.max(w) } else { h.min(w) };
        if (shrink && side > limit) || (!shrink && side < limit) {
            let pick = if shrink {
                if h > w { h } else { w }
            } else if h < w {
                h
            } else {
                w
            };
            let ratio = limit / pick;
            let nh = (det::round_even((h * ratio).trunc() / 32.0) * 32.0) as usize;
            let nw = (det::round_even((w * ratio).trunc() / 32.0) * 32.0) as usize;
            if nh > 0 && nw > 0 {
                // As in Python: the second step's ratio replaces the first one.
                rh = h / nh as f64;
                rw = w / nw as f64;
                work = work.resize(nw, nh);
            }
        }
    }
    (work, rw, rh)
}

/// `apply_vertical_padding`: a very flat or very low image gets black rows above and below.
fn vertical_padding(img: &Bgr) -> usize {
    let (h, w) = (img.height as f64, img.width as f64);
    if h <= MIN_HEIGHT || w / h > WIDTH_HEIGHT_RATIO {
        let new_h = (w / WIDTH_HEIGHT_RATIO).trunc().max(MIN_HEIGHT) * 2.0;
        return ((new_h - h).abs() / 2.0) as usize;
    }
    0
}

/// Engines already loaded, by their model files: loading takes a second, reading an image less.
static ENGINES: OnceLock<Mutex<std::collections::HashMap<String, std::sync::Arc<Engine>>>> = OnceLock::new();

pub fn engine(
    library: &Path,
    openvino: Option<&Path>,
    cuda: bool,
    streams: usize,
    det_model: &Path,
    cls_model: &Path,
    rec_model: &Path,
) -> Result<std::sync::Arc<Engine>, String> {
    let key = format!(
        "{}|{cuda}|{streams}|{}|{}|{}",
        openvino.map(|p| p.display().to_string()).unwrap_or_default(),
        det_model.display(),
        cls_model.display(),
        rec_model.display()
    );
    let cache = ENGINES.get_or_init(|| Mutex::new(std::collections::HashMap::new()));
    if let Some(found) = cache.lock().map_err(|_| "cache terkunci")?.get(&key) {
        return Ok(found.clone());
    }
    let loaded = std::sync::Arc::new(Engine::load(library, openvino, cuda, streams, det_model, cls_model, rec_model)?);
    cache.lock().map_err(|_| "cache terkunci")?.insert(key, loaded.clone());
    Ok(loaded)
}
