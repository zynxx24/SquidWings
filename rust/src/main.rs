//! SquidWings in Rust (docs/RUST_MIGRATION.md).
//!
//! `squidwings worker` answers Python's heavy work over stdin and stdout (brain/utils/rust_worker.py):
//! Office documents, file search, web pages, PDF pages and OCR.
//! `squidwings office <file>` and `squidwings pdf <file>` print a document as Markdown, for a quick look
//! or a benchmark.
//! `squidwings studio video|still|audio|blocks|patch|info ...` is the Studio's render engine (rust/src/studio).
//! `squidwings candle fit|predict ...` trains and runs the M5 candle quantile model (rust/src/candle).
//! `squidwings trade fit|refit|score|predict ...` learns which trading plan to take, picked by walk-forward profit (rust/src/trade).
//! `squidwings ocr-read <onnxruntime library> <model folder> <image>` reads one image (OpenVINO when
//! `OPENVINO_C_LIB` names its C library), for a quick look or a benchmark.

mod candle;
mod doc;
mod fsearch;
mod hmm;
mod look;
mod ocr;
mod office;
mod pdfread;
mod pytext;
mod reading_order;
mod simd;
mod studio;
mod trade;
mod webextract;
mod worker;

use std::process::ExitCode;

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    match args.first().map(String::as_str) {
        Some("worker") => match worker::serve(std::io::stdin().lock(), std::io::stdout()) {
            Ok(()) => ExitCode::SUCCESS,
            Err(err) => {
                eprintln!("worker Rust berhenti: {err}");
                ExitCode::FAILURE
            }
        },
        Some("office") if args.len() == 2 => {
            let path = std::path::Path::new(&args[1]);
            let suffix =
                path.extension().map(|ext| format!(".{}", ext.to_string_lossy().to_lowercase())).unwrap_or_default();
            let converted =
                std::fs::read(path).map_err(|err| err.to_string()).and_then(|data| office::to_markdown(&data, &suffix));
            match converted {
                Ok(markdown) => {
                    println!("{markdown}");
                    ExitCode::SUCCESS
                }
                Err(err) => {
                    eprintln!("{}: {err}", path.display());
                    ExitCode::FAILURE
                }
            }
        }
        Some("ocr-read") if args.len() == 4 => {
            let models = std::path::Path::new(&args[2]);
            let openvino = std::env::var_os("OPENVINO_C_LIB").map(std::path::PathBuf::from);
            let result = ocr::engine(
                std::path::Path::new(&args[1]),
                openvino.as_deref(),
                std::env::var("SQUIDWINGS_DEVICE").is_ok_and(|d| d == "cuda"),
                1,
                &models.join("PP-OCRv6_det_small.onnx"),
                &models.join("ch_ppocr_mobile_v2.0_cls_mobile.onnx"),
                &models.join("PP-OCRv6_rec_small.onnx"),
            )
            .and_then(|engine| {
                let data = std::fs::read(&args[3]).map_err(|e| e.to_string())?;
                let started = std::time::Instant::now();
                let found = ocr::read::read(&engine, &data, started + std::time::Duration::from_secs(60))?;
                eprintln!("{} ms ({})", started.elapsed().as_millis(), engine.backend());
                Ok(found)
            });
            match result {
                Ok(found) => {
                    println!("{}", serde_json::to_string(&found).unwrap_or_default());
                    ExitCode::SUCCESS
                }
                Err(err) => {
                    eprintln!("{err}");
                    ExitCode::FAILURE
                }
            }
        }
        Some("studio") => studio::main(&args[1..]),
        Some("candle") => candle::main(&args[1..]),
        Some("trade") => trade::main(&args[1..]),
        Some("pdf") if args.len() == 2 => {
            let started = std::time::Instant::now();
            let read = std::fs::read(&args[1]).map_err(|err| err.to_string()).and_then(|data| pdfread::pages(&data));
            match read {
                Ok(pages) => {
                    for (number, blocks) in pages.iter().enumerate() {
                        match blocks {
                            Some(blocks) => println!("## Halaman {}\n\n{}\n", number + 1, blocks.join("\n\n")),
                            None => println!("## Halaman {} (dibaca Python)\n", number + 1),
                        }
                    }
                    eprintln!("{} halaman, {} ms", pages.len(), started.elapsed().as_millis());
                    ExitCode::SUCCESS
                }
                Err(err) => {
                    eprintln!("{}: {err}", args[1]);
                    ExitCode::FAILURE
                }
            }
        }
        _ => {
            eprintln!(
                "pakai: squidwings worker | squidwings office <file.xlsx|.xls|.ods|.docx|.pptx> | squidwings pdf <file.pdf>"
            );
            ExitCode::from(2)
        }
    }
}
