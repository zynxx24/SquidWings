---
name: build-rust
description: Build, fix and speed up Rust programs - cargo, borrow checker errors, error handling, lean crates, tests, clippy, release builds, PyO3.
tasks: code, activity
triggers: rust, cargo, crate, rustc, rustup, clippy, borrow checker, lifetime, ownership, cargo.toml, tokio, serde, pyo3, maturin, wasm, wasm-pack, unsafe rust, async rust, bahasa rust, program rust
companion: fix-bug, add-feature
tools: terminal_run, run_checks, code_outline, find_symbol
---
# Building with Rust

**Look first.** In an existing project, read `Cargo.toml` (edition, workspace members, features) and `rustc --version` before writing code; edition 2024 needs Rust 1.85 or newer. New project: `cargo new name` (program) or `cargo new --lib name`.

**Work loop.** After every edit run `cargo check` (fast, builds nothing). Before saying it is done: `cargo fmt`, `cargo clippy --all-targets -- -D warnings`, `cargo test`. `run_checks` runs test, clippy and check for you. Fix the **first** error only, then check again: later errors often come from the first one. `rustc --explain E0502` explains any error code offline.

**Errors you will see, and the fix that is usually right:**

| Error | What it means | Usual fix |
|---|---|---|
| E0382 use of moved value | the value went into a function or loop | pass `&x`; loop over `&items`; `.clone()` only when it is cheap |
| E0499, E0502 borrow conflict | a `&mut` borrow overlaps another borrow | finish reading first: `let n = v.len(); v.push(n);`; keep borrows in a smaller block |
| E0106 missing lifetime | a function returns a reference | return an owned value (`String`, `Vec<T>`) unless the reference comes from an argument |
| E0308 mismatched types | `&str` vs `String`, `i32` vs `usize`, `Option<T>` vs `T` | `.to_string()`, `&s`, `usize::try_from(n)?`, `?` or `match` on the Option |
| E0277 trait not satisfied | a type lacks `Display`, `Clone`, `Send`, ... | `#[derive(Debug, Clone, PartialEq)]`; across threads use `Arc<Mutex<T>>`, not `Rc<RefCell<T>>` |
| E0599 no method found | the trait is not imported, or the type is not what you think | `use std::io::Write;` (or the trait the message names); read the type in the message |
| E0425, E0433, E0432 unresolved name | missing `mod`, `use`, or crate | `mod x;` in the parent, `use crate::x::Y;`, `cargo add name` |
| E0716 temporary dropped while borrowed | a reference to a value that dies at the end of the line | put the value in a `let` first |

Do not silence the borrow checker with `.clone()` everywhere, `Rc<RefCell<..>>` in single-owner code, or `unsafe`. Change who owns the data instead.

**Errors in your own code.** A program: `anyhow::Result` with `?` and `.context("reading config.toml")`. A library: an error enum (`thiserror`). No `.unwrap()` on input, files, network, or parsing; `.expect("why this cannot fail")` only for real invariants. Never drop an error with `let _ =` or `.ok()` unless losing it is truly fine, and then say why in a comment.

**Crates: few and lean.** Std first. Add crates with `cargo add name` so the version is current. Good defaults: `serde` + `serde_json`, `anyhow` / `thiserror`, `clap` (derive), `regex`. `tokio` only for real async I/O, with the features you use (`rt-multi-thread`, `macros`), not `full`. `reqwest` with `default-features = false` and `rustls-tls`, `json`. Each crate costs build time and disk.

**Speed.** Measure in release mode (`cargo build --release`): debug builds are 10 to 50 times slower, so never judge speed there. Then: `Vec::with_capacity`, `&str` and `&[T]` parameters, no clones inside loops, iterators over index loops, `HashMap` with the key type you search by. Measure again before claiming it is faster.

**Tests.** Unit tests in `#[cfg(test)] mod tests` next to the code; integration tests in `tests/`. Test the edge cases: empty input, one item, Unicode text, the largest value.

**Cross-platform.** Build paths with `Path::join`, never `format!("{}/{}")`. OS-specific code goes behind `#[cfg(unix)]` / `#[cfg(windows)]`.

**Python bindings (PyO3 + maturin).** `maturin develop --release` inside the venv. Release the GIL around heavy work (`py.detach(|| ...)`, older PyO3: `allow_threads`). Turn errors into Python exceptions (`PyValueError::new_err`); never let a panic cross into Python.

**Unsafe.** Only when the user asks and there is no safe way. Every `unsafe` block gets a `// SAFETY:` comment that says why it is sound.

**Done** means `cargo fmt --check`, `cargo clippy --all-targets -- -D warnings` and `cargo test` pass. Report which of them you ran and what they printed.

## How to think this through

Decide who owns each piece of data before you write the types: one owner, everyone else borrows, and data shared across threads lives in an `Arc`. Most borrow-checker fights come from a design where two places both want to change the same thing; changing the design ends them, adding clones only hides them.

Read the compiler as a collaborator. Its message names the value, the place it was moved or borrowed, and often the fix; read the whole message before changing code. Change one thing, run `cargo check`, and look again. If the same error comes back twice, your idea of who owns the data is wrong: draw it out before the third try.
