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
use std::sync::atomic::{AtomicUsize, Ordering};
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
    /// The recogniser again, split over the cores, for a page with many lines (`Many`).
    many: Option<Many>,
    characters: Vec<String>,
}

/// Recognition is about 80% of the time of a full page: some 25 batches one after the other, each too
/// small to keep every core busy. Here batches run side by side. Each batch holds what it held before,
/// so the text is the same; a picture with few lines stays on `rec`, which is faster for one batch.
struct Many {
    rec: backend::Runner,
    pool: rayon::ThreadPool,
}

const MANY_BATCHES: usize = 4;
/// Two: as fast as six on a 12-thread laptop, with a third of the threads to juggle.
const MANY_STREAMS: usize = 2;

impl Many {
    fn load(library: &Path, model: &Path) -> Result<Self, String> {
        let streams = MANY_STREAMS.min(backend::threads());
        let pool = rayon::ThreadPoolBuilder::new().num_threads(streams).build().map_err(|e| e.to_string())?;
        Ok(Self { rec: backend::Runner::openvino(library, model, streams)?, pool })
    }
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
                    many: None,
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
                    // Several pictures at once already use every core.
                    many: if streams == 1 { Some(Many::load(ov, rec_model)?) } else { None },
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
            many: None,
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

    /// Each picture read as one line, without detection or direction, as `run(img, false, false)` does.
    pub fn run_each(&self, images: &[Bgr]) -> Result<Vec<Line>, String> {
        let work: Vec<Bgr> = images.iter().map(|img| within_bounds(img).0).collect();
        let batches: Vec<Vec<&Bgr>> = work.iter().map(|img| vec![img]).collect();
        let read = self.batches(&batches)?.into_iter().flatten();
        Ok(images
            .iter()
            .zip(read)
            .map(|(img, r)| {
                let (w, h) = (img.width as f32, img.height as f32);
                let corners = [[0.0, 0.0], [w, 0.0], [w, h], [0.0, h]];
                Line { corners, text: r.text, score: r.score, words: r.words }
            })
            .collect())
    }

    fn recognize(&self, crops: &[Bgr]) -> Result<Vec<rec::Recognized>, String> {
        let order = rec::by_ratio(crops);
        let batches: Vec<Vec<&Bgr>> =
            order.chunks(rec::REC_BATCH).map(|batch| batch.iter().map(|&i| &crops[i]).collect()).collect();
        let mut out: Vec<Option<rec::Recognized>> = vec![None; crops.len()];
        for (&i, read) in order.iter().zip(self.batches(&batches)?.into_iter().flatten()) {
            out[i] = Some(read);
        }
        Ok(out.into_iter().map(|r| r.expect("every crop is read")).collect())
    }

    /// The batches in order, side by side when there are enough of them and the engine can. The widest go
    /// first: one left for last would hold the page up alone, on a slow core at that.
    fn batches(&self, batches: &[Vec<&Bgr>]) -> Result<Vec<Vec<rec::Recognized>>, String> {
        let Some(many) = self.many.as_ref().filter(|_| batches.len() >= MANY_BATCHES) else {
            return batches.iter().map(|batch| self.batch(&self.rec, batch)).collect();
        };
        let widest = |batch: &[&Bgr]| batch.iter().map(|c| c.width as f64 / c.height as f64).fold(0.0, f64::max);
        let mut order: Vec<usize> = (0..batches.len()).collect();
        order.sort_by(|&a, &b| widest(&batches[b]).total_cmp(&widest(&batches[a])));
        let next = AtomicUsize::new(0);
        let done = many.pool.broadcast(|_| {
            let mut mine = Vec::new();
            while let Some(&i) = order.get(next.fetch_add(1, Ordering::Relaxed)) {
                mine.push((i, self.batch(&many.rec, &batches[i])));
            }
            mine
        });
        let mut read: Vec<_> = done.into_iter().flatten().collect();
        read.sort_by_key(|(i, _)| *i);
        read.into_iter().map(|(_, lines)| lines).collect()
    }

    fn batch(&self, runner: &backend::Runner, crops: &[&Bgr]) -> Result<Vec<rec::Recognized>, String> {
        let ratios: Vec<f64> = crops.iter().map(|c| c.width as f64 / c.height as f64).collect();
        let max_ratio = ratios.iter().fold(rec::REC_WIDTH as f64 / rec::REC_HEIGHT as f64, |a, &b| a.max(b));
        let width = (rec::REC_HEIGHT as f64 * max_ratio) as usize;
        let mut input = Vec::with_capacity(crops.len() * 3 * rec::REC_HEIGHT * width);
        for crop in crops {
            input.extend(rec::resize_pad(crop, rec::REC_HEIGHT, width));
        }
        let (shape, probs) = runner
            .run(input, [crops.len(), 3, rec::REC_HEIGHT, width])
            .map_err(|e| format!("pengenalan gagal: {e}"))?;
        let (steps, classes) = (shape[1], shape[2]);
        let lines = probs.chunks(steps * classes).zip(&ratios);
        Ok(lines
            .map(|(line, ratio)| {
                rec::ctc_decode(line, steps, classes, &self.characters, steps as f64 * ratio / max_ratio)
            })
            .collect())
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
