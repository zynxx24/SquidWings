//! SquidWings in Rust (docs/RUST_MIGRATION.md).
//!
//! `squidwings worker` answers Python's heavy work over stdin and stdout (brain/utils/rust_worker.py):
//! Office documents, file search and web pages.
//! `squidwings office <file>` prints a document as Markdown, for a quick look or a benchmark.

mod fsearch;
mod office;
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
        _ => {
            eprintln!("pakai: squidwings worker | squidwings office <file.xlsx|.xls|.ods|.docx|.pptx>");
            ExitCode::from(2)
        }
    }
}
