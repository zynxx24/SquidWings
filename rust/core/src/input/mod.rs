//! Port of input/: what reaches the model. Token counts, the input/output budget, output limits,
//! history ranking and trimming, prompt-cache breakpoints, and the think prompts.
//!
//! The Python glue that is left (input/context/context_assembler.py) calls these through
//! brain/utils/rust_core.py; it moves here too once brain/memory does.

pub mod budget;
pub mod cache;
pub mod optimizer;
pub mod ranker;
pub mod think;
pub mod tokens;

pub use tokens::{Block, Content, Message};
