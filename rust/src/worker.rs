//! One JSON object per line on stdin, one answer per line on stdout, the same protocol as the Go
//! worker (go/internal/worker). Requests run on a pool of threads; each answer carries its id.
//!
//! ```text
//! -> {"id": 1, "op": "office", "args": {"data": "<base64>", "suffix": ".xlsx"}}
//! <- {"id": 1, "ok": true, "result": {"markdown": "..."}}
//! <- {"id": 1, "ok": false, "error": "...", "unsupported": true}
//! ```

use std::io::{BufRead, Write};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::mpsc;
use std::sync::{Arc, Mutex};
use std::thread;

use base64::Engine as _;
use serde::Deserialize;
use serde_json::{Value, json};

use crate::{doc, fsearch, office, webextract};

/// Checked by Python at start: a stale binary after an update is not used.
pub const PROTOCOL: u64 = 2;

/// One request line at most this long (a 100 MB document as base64 fits).
const MAX_REQUEST_BYTES: usize = 160 << 20;

const WORKER_STACK_BYTES: usize = 256 << 20;

/// Images read at once by the OCR when there are this many or more (OpenVINO only).
const OCR_PARALLEL: usize = 3;
/// Prepared pixels from which an image is read alone on every core instead of side by side.
const OCR_ALONE_PX: usize = 1_000_000;
/// Seconds the picture map gives its full text reading before it keeps what it has.
const LOOK_IMAGE_S: f64 = 20.0;

#[derive(Deserialize)]
struct Request {
    id: i64,
    op: String,
    #[serde(default)]
    args: Value,
}

/// Reads requests until stdin closes (Python exited), so the worker never outlives its parent.
pub fn serve(input: impl BufRead, output: impl Write + Send + 'static) -> std::io::Result<()> {
    let out = Arc::new(Mutex::new(output));
    let (jobs, queue) = mpsc::channel::<Vec<u8>>();
    let queue = Arc::new(Mutex::new(queue));
    let threads = thread::available_parallelism().map_or(4, |n| n.get());
    let pool = (0..threads)
        .map(|_| {
            let queue = Arc::clone(&queue);
            let out = Arc::clone(&out);
            // A big stack: parsing walks documents recursively. Only the pages touched use memory.
            thread::Builder::new().stack_size(WORKER_STACK_BYTES).spawn(move || {
                loop {
                    let line = match queue.lock() {
                        Ok(receiver) => receiver.recv(),
                        Err(_) => return,
                    };
                    let Ok(line) = line else { return };
                    let mut text = answer(&line);
                    text.push('\n');
                    if let Ok(mut out) = out.lock() {
                        let _ = out.write_all(text.as_bytes());
                        let _ = out.flush();
                    }
                }
            })
        })
        .collect::<std::io::Result<Vec<_>>>()?;

    let mut result = Ok(());
    for line in input.split(b'\n') {
        match line {
            Ok(line) if line.len() > MAX_REQUEST_BYTES => {
                let error = format!("permintaan lebih dari {} MB", MAX_REQUEST_BYTES >> 20);
                write_line(&out, &json!({"id": -1, "ok": false, "error": error}));
            }
            Ok(line) if line.iter().all(u8::is_ascii_whitespace) => {}
            Ok(line) => {
                if jobs.send(line).is_err() {
                    break;
                }
            }
            Err(err) => {
                result = Err(err);
                break;
            }
        }
    }
    drop(jobs);
    for worker in pool {
        let _ = worker.join();
    }
    result
}

fn write_line(out: &Mutex<impl Write>, value: &Value) {
    if let Ok(mut out) = out.lock() {
        let _ = writeln!(out, "{value}");
        let _ = out.flush();
    }
}

/// The answer line. A result is serialized once, straight into the line (100,000 search hits went
/// through a JSON tree first and cost a sixth of the time).
fn answer(line: &[u8]) -> String {
    let request: Request = match serde_json::from_slice(line) {
        Ok(request) => request,
        Err(err) => {
            return json!({"id": -1, "ok": false, "error": format!("permintaan bukan JSON: {err}")}).to_string();
        }
    };
    let id = request.id;
    match catch_unwind(AssertUnwindSafe(|| handle(&request))) {
        Ok(Ok(result)) => format!(r#"{{"id":{id},"ok":true,"result":{result}}}"#),
        Ok(Err((error, unsupported))) => {
            json!({"id": id, "ok": false, "error": error, "unsupported": unsupported}).to_string()
        }
        Err(_) => json!({"id": id, "ok": false, "error": format!("worker Rust gagal di {}", request.op)}).to_string(),
    }
}

/// Read images with the OCR engine named by its model files. Each image gets `image_s` seconds, all
/// of them `total_s`; an image past the total, or one that fails, answers `null`.
fn ocr_images(args: &Value) -> Result<String, (String, bool)> {
    use rayon::prelude::*;

    let path = |key: &str| std::path::PathBuf::from(args.get(key).and_then(Value::as_str).unwrap_or_default());
    let openvino = args.get("openvino").and_then(Value::as_str).filter(|p| !p.is_empty()).map(std::path::PathBuf::from);
    let images = args.get("images").and_then(Value::as_array).cloned().unwrap_or_default();
    let cuda = args.get("cuda").and_then(Value::as_bool).unwrap_or(false);
    let engine = |streams: usize| {
        crate::ocr::engine(
            &path("library"),
            openvino.as_deref(),
            cuda,
            streams,
            &path("det"),
            &path("cls"),
            &path("rec"),
        )
        .map_err(|e| (e, false))
    };
    // A big picture is read alone on every core: side by side it gets a third of them and holds the
    // whole batch up (a 1600x1600 slide photo: 8.2 s alone, 13.8 s next to two icons, 2026-12-02).
    // The rest go three at a time when OpenVINO runs them: 1.6 times faster in all.
    let heavy: Vec<usize> = (0..images.len()).filter(|&i| pixels(&images[i]) >= OCR_ALONE_PX).collect();
    let light: Vec<usize> = (0..images.len()).filter(|i| !heavy.contains(i)).collect();
    let side_by_side = if openvino.is_some() && light.len() >= OCR_PARALLEL { OCR_PARALLEL } else { 1 };
    let alone = engine(1)?;
    let together = if side_by_side > 1 { engine(side_by_side)? } else { alone.clone() };
    let workers = if together.parallel() { side_by_side } else { 1 };
    let seconds = |key: &str, default: f64| args.get(key).and_then(Value::as_f64).unwrap_or(default).max(1.0);
    let (per_image, total) = (seconds("image_s", 60.0), seconds("total_s", 300.0));
    let until = std::time::Instant::now() + std::time::Duration::from_secs_f64(total);
    // An image is a file (base64), or prepared pixels {"width", "height", "bgr": base64}.
    let read_one = |engine: &crate::ocr::Engine, image: &Value| {
        let now = std::time::Instant::now();
        if now >= until {
            return None;
        }
        let deadline = (now + std::time::Duration::from_secs_f64(per_image)).min(until);
        let decode = |s: &str| base64::engine::general_purpose::STANDARD.decode(s).ok();
        if let Some(file) = image.as_str() {
            return crate::ocr::read::read(engine, &decode(file)?, deadline).ok();
        }
        let size = |key: &str| image.get(key).and_then(Value::as_u64).map(|v| v as usize);
        let (width, height) = (size("width")?, size("height")?);
        let data = decode(image.get("bgr")?.as_str()?)?;
        if width == 0 || height == 0 || data.len() != width * height * 3 {
            return None;
        }
        crate::ocr::read::read_prepared(engine, crate::ocr::image::Bgr { width, height, data }, deadline).ok()
    };
    let mut results: Vec<Option<crate::ocr::read::OcrResult>> = (0..images.len()).map(|_| None).collect();
    let found: Vec<_> = match rayon::ThreadPoolBuilder::new().num_threads(workers).build() {
        Ok(pool) => pool.install(|| light.par_iter().map(|&i| read_one(&together, &images[i])).collect()),
        Err(_) => light.iter().map(|&i| read_one(&together, &images[i])).collect(),
    };
    for (&i, result) in light.iter().zip(found) {
        results[i] = result;
    }
    for &i in &heavy {
        results[i] = read_one(&alone, &images[i]);
    }
    let engine = together;
    encoded(&json!({"results": results, "backend": engine.backend(), "side_by_side": workers}))
}

/// `{"data": base64 file, "ocr": {library, openvino, cuda, det, cls, rec}?, "image_s"?}`: the picture's
/// map (crate::look). Without `ocr`, or when its engine does not load, the text is not looked for and
/// the map says so.
fn look_image(args: &Value) -> Result<String, (String, bool)> {
    let data = args
        .get("data")
        .and_then(Value::as_str)
        .and_then(|s| base64::engine::general_purpose::STANDARD.decode(s).ok())
        .ok_or(("gambar tidak dikirim".to_string(), false))?;
    let picture = crate::ocr::read::upright(&data).map_err(|err| (err, false))?;
    let mut note = String::new();
    let mut reading = String::new();
    let found = match args.get("ocr").filter(|o| o.is_object()) {
        None => None,
        Some(ocr) => {
            let path = |key: &str| std::path::PathBuf::from(ocr.get(key).and_then(Value::as_str).unwrap_or_default());
            let openvino =
                ocr.get("openvino").and_then(Value::as_str).filter(|p| !p.is_empty()).map(std::path::PathBuf::from);
            let cuda = ocr.get("cuda").and_then(Value::as_bool).unwrap_or(false);
            let engine = crate::ocr::engine(
                &path("library"),
                openvino.as_deref(),
                cuda,
                1,
                &path("det"),
                &path("cls"),
                &path("rec"),
            );
            match engine {
                Ok(engine) => {
                    let prepared = crate::ocr::read::sized(picture.clone());
                    let (sx, sy) = (
                        picture.width() as f64 / prepared.width.max(1) as f64,
                        picture.height() as f64 / prepared.height.max(1) as f64,
                    );
                    let seconds = args.get("image_s").and_then(Value::as_f64).unwrap_or(LOOK_IMAGE_S).max(1.0);
                    let deadline = std::time::Instant::now() + std::time::Duration::from_secs_f64(seconds);
                    match crate::ocr::read::placed_best(&engine, &prepared, deadline) {
                        Ok((lines, text)) => {
                            reading = text;
                            let boxed = lines
                                .into_iter()
                                .map(|line| {
                                    let xs = line.corners.iter().map(|p| p[0] * sx);
                                    let ys = line.corners.iter().map(|p| p[1] * sy);
                                    crate::ocr::read::Boxed {
                                        text: line.text,
                                        score: line.score,
                                        x0: xs.clone().fold(f64::MAX, f64::min),
                                        x1: xs.fold(f64::MIN, f64::max),
                                        y0: ys.clone().fold(f64::MAX, f64::min),
                                        y1: ys.fold(f64::MIN, f64::max),
                                    }
                                })
                                .collect();
                            Some(
                                crate::ocr::read::sharpened(&engine, &picture, boxed, deadline)
                                    .into_iter()
                                    .map(|b| crate::look::Text {
                                        text: b.text,
                                        score: b.score,
                                        x0: b.x0,
                                        y0: b.y0,
                                        x1: b.x1,
                                        y1: b.y1,
                                    })
                                    .collect(),
                            )
                        }
                        Err(err) => {
                            note = format!("OCR gagal: {err}");
                            None
                        }
                    }
                }
                Err(err) => {
                    note = format!("OCR tidak termuat: {err}");
                    None
                }
            }
        }
    };
    let read = found.is_some();
    let map = crate::look::map(&picture, found.unwrap_or_default(), read);
    let mut value = serde_json::to_value(&map).map_err(|err| (err.to_string(), false))?;
    if !note.is_empty() {
        value["ocr_note"] = Value::String(note);
    }
    if read {
        value["reading"] = Value::String(reading);
    }
    encoded(&value)
}

/// Width times height of prepared pixels; 0 for a file, which is only sized once decoded.
fn pixels(image: &Value) -> usize {
    let size = |key: &str| image.get(key).and_then(Value::as_u64).unwrap_or(0) as usize;
    size("width") * size("height")
}

/// The last model read, kept while its file is unchanged: a forecast then costs a few milliseconds.
static CANDLE_MODEL: Mutex<Option<(std::path::PathBuf, std::time::SystemTime, Arc<crate::candle::Model>)>> =
    Mutex::new(None);

fn candle_model(path: &std::path::Path) -> Result<Arc<crate::candle::Model>, String> {
    let modified =
        std::fs::metadata(path).and_then(|m| m.modified()).map_err(|e| format!("{}: {e}", path.display()))?;
    let mut cached = CANDLE_MODEL.lock().map_err(|_| "model candle terkunci".to_string())?;
    if let Some((p, m, model)) = cached.as_ref()
        && p == path
        && *m == modified
    {
        return Ok(Arc::clone(model));
    }
    let model = Arc::new(crate::candle::load(path)?);
    *cached = Some((path.to_path_buf(), modified, Arc::clone(&model)));
    Ok(model)
}

/// `{"model": path, "bars": [[t, o, h, l, c, v], ...], "out": path?}`: the newest bar's 10/50/90% guesses per
/// target, and with `out`, every bar's as little-endian f32 [bars][targets][3] in that file (the GPT's base).
fn candle_predict(args: &Value) -> Result<String, (String, bool)> {
    let path = args.get("model").and_then(Value::as_str).ok_or(("model tidak disebut".to_string(), false))?;
    let rows: Vec<[f64; 6]> = serde_json::from_value(args.get("bars").cloned().unwrap_or_default())
        .map_err(|err| (format!("bar candle salah: {err}"), false))?;
    let model = candle_model(std::path::Path::new(path)).map_err(|err| (err, false))?;
    let bars = crate::candle::features::Bars::from_rows(&rows);
    let out = args.get("out").and_then(Value::as_str);
    let found = crate::candle::forecast(&model, &bars, out.is_some()).map_err(|err| (err, false))?;
    if let Some(out) = out {
        crate::candle::write_guesses(&found.all, std::path::Path::new(out)).map_err(|err| (err, false))?;
    }
    let last = found.all.last().cloned().unwrap_or_default();
    encoded(&json!({"quantiles": last, "close": found.close, "unit": found.unit, "time": found.time,
                    "bars": bars.len(), "horizon": model.horizon}))
}

fn encoded(value: &impl serde::Serialize) -> Result<String, (String, bool)> {
    serde_json::to_string(value).map_err(|err| (err.to_string(), false))
}

/// The result, or the error and whether Python should simply do this one itself.
fn handle(request: &Request) -> Result<String, (String, bool)> {
    match request.op.as_str() {
        "hello" => encoded(
            &json!({"protocol": PROTOCOL, "ops": ["office", "search", "extract", "pdf_text", "ocr", "look", "hmm_fit", "hmm_filter", "candle_predict",
                                                 "doc_outline", "doc_search", "doc_read", "doc_extract", "doc_table"]}),
        ),
        "ocr" => ocr_images(&request.args),
        "look" => look_image(&request.args),
        "hmm_fit" => {
            let data: Vec<Vec<f64>> = serde_json::from_value(request.args.get("data").cloned().unwrap_or_default())
                .map_err(|err| (format!("data HMM salah: {err}"), false))?;
            let k = request.args.get("states").and_then(Value::as_u64).unwrap_or(3) as usize;
            let iters = request.args.get("iters").and_then(Value::as_u64).unwrap_or(25) as usize;
            encoded(&crate::hmm::Model::fit(&data, k, iters).map_err(|err| (err, false))?)
        }
        "candle_predict" => candle_predict(&request.args),
        "hmm_filter" => {
            let model: crate::hmm::Model =
                serde_json::from_value(request.args.get("model").cloned().unwrap_or_default())
                    .map_err(|err| (format!("model HMM salah: {err}"), false))?;
            let data: Vec<Vec<f64>> = serde_json::from_value(request.args.get("data").cloned().unwrap_or_default())
                .map_err(|err| (format!("data HMM salah: {err}"), false))?;
            encoded(&json!({"posterior": model.filter(&data)}))
        }
        "pdf_text" => {
            let base64_data = request.args.get("data").and_then(Value::as_str).unwrap_or_default();
            let data = base64::engine::general_purpose::STANDARD
                .decode(base64_data)
                .map_err(|err| (format!("data bukan base64: {err}"), false))?;
            // A document Rust does not read the way pdfminer does is Python's: a fallback, not an error.
            let pages = crate::pdfread::pages(&data).map_err(|err| (err, true))?;
            encoded(&json!({"pages": pages}))
        }
        "search" => {
            let args: fsearch::Request = serde_json::from_value(request.args.clone())
                .map_err(|err| (format!("argumen search salah: {err}"), false))?;
            let Some(re) = fsearch::compile(&args.pattern, args.regex, args.case_sensitive) else {
                return Err(("pola ini hanya dibaca sama oleh mesin regex Python".into(), true));
            };
            encoded(&fsearch::search(&args, &re))
        }
        "extract" => {
            let html = request.args.get("html").and_then(Value::as_str).unwrap_or_default();
            encoded(&webextract::extract(html))
        }
        "office" => {
            let suffix = request.args.get("suffix").and_then(Value::as_str).unwrap_or_default();
            if !office::SUFFIXES.contains(&suffix) {
                return Err((format!("jenis file {suffix} belum dibaca Rust"), true));
            }
            let base64_data = request.args.get("data").and_then(Value::as_str).unwrap_or_default();
            let data = base64::engine::general_purpose::STANDARD
                .decode(base64_data)
                .map_err(|err| (format!("data bukan base64: {err}"), false))?;
            let markdown = office::to_markdown(&data, suffix).map_err(|err| (err, false))?;
            encoded(&json!({"markdown": markdown}))
        }
        op if doc::OPS_NAMES.contains(&op) => encoded(&doc::handle(op, &request.args).map_err(|err| (err, false))?),
        other => Err((format!("op tidak dikenal: {other}"), true)),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn run(input: &str) -> Vec<Value> {
        #[derive(Clone, Default)]
        struct Shared(Arc<Mutex<Vec<u8>>>);
        impl Write for Shared {
            fn write(&mut self, buf: &[u8]) -> std::io::Result<usize> {
                self.0.lock().unwrap().extend_from_slice(buf);
                Ok(buf.len())
            }
            fn flush(&mut self) -> std::io::Result<()> {
                Ok(())
            }
        }
        let sink = Shared::default();
        serve(input.as_bytes(), sink.clone()).unwrap();
        let bytes = sink.0.lock().unwrap().clone();
        String::from_utf8(bytes).unwrap().lines().map(|line| serde_json::from_str(line).unwrap()).collect()
    }

    #[test]
    fn hello_reports_the_protocol() {
        let answers = run("{\"id\": 7, \"op\": \"hello\"}\n");
        assert_eq!(answers[0]["id"], 7);
        assert_eq!(answers[0]["result"]["protocol"], PROTOCOL);
    }

    #[test]
    fn bad_requests_get_errors_not_a_crash() {
        let answers = run(
            "not json\n{\"id\": 2, \"op\": \"nope\"}\n{\"id\": 3, \"op\": \"office\", \"args\": {\"suffix\": \".docx\", \"data\": \"!!\"}}\n",
        );
        assert_eq!(answers.len(), 3);
        for answer in &answers {
            assert_eq!(answer["ok"], false);
        }
        let unknown = answers.iter().find(|a| a["id"] == 2).unwrap();
        assert_eq!(unknown["unsupported"], true);
    }
}
