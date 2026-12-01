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

use crate::{fsearch, office, pdf, webextract};

/// Checked by Python at start: a stale binary after an update is not used.
pub const PROTOCOL: u64 = 1;

/// One request line at most this long (a 100 MB document as base64 fits).
const MAX_REQUEST_BYTES: usize = 160 << 20;

const WORKER_STACK_BYTES: usize = 256 << 20;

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

fn encoded(value: &impl serde::Serialize) -> Result<String, (String, bool)> {
    serde_json::to_string(value).map_err(|err| (err.to_string(), false))
}

/// The result, or the error and whether Python should simply do this one itself.
fn handle(request: &Request) -> Result<String, (String, bool)> {
    match request.op.as_str() {
        "hello" => encoded(&json!({"protocol": PROTOCOL, "ops": ["office", "search", "extract", "pdf"]})),
        "pdf" => {
            let library = request.args.get("library").and_then(Value::as_str).unwrap_or_default();
            let base64_data = request.args.get("data").and_then(Value::as_str).unwrap_or_default();
            let data = base64::engine::general_purpose::STANDARD
                .decode(base64_data)
                .map_err(|err| (format!("data bukan base64: {err}"), false))?;
            let pages = pdf::pages(std::path::Path::new(library), &data).map_err(|err| (err, false))?;
            #[derive(serde::Serialize)]
            struct Answer<'a> {
                pages: Vec<pdf::CompactPage<'a>>,
            }
            encoded(&Answer { pages: pages.iter().map(pdf::compact).collect() })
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
