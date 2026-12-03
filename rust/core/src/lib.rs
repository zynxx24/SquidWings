//! The SquidWings harness logic, ported from brain/ one module at a time (docs/RUST_MIGRATION.md,
//! fase 11). Each module names the Python file it answers for and gives the same results.

pub mod input;
pub mod pytext;
pub mod relevance;

#[cfg(feature = "python")]
mod python;
