//! The SquidWings harness logic, ported from brain/ one module at a time (docs/RUST_MIGRATION.md,
//! fase 11). Each module names the Python file it answers for and gives the same results.

pub mod classifier;
pub mod command_risk;
pub mod dateutil;
pub mod db;
pub mod design_check;
pub mod divergence;
pub mod input;
pub mod json;
pub mod markdown;
pub mod policy;
pub mod prompt_shield;
pub mod pydt;
pub mod pyrandom;
pub mod pyre;
mod pyre_tables;
mod pystr_tables;
pub mod pytext;
pub mod pyurl;
pub mod recovery;
pub mod redactor;
pub mod references;
pub mod relevance;
pub mod repair;
pub mod security;
pub mod skills;
pub mod style_history;
pub mod taint;
pub mod telegram;
pub mod terminal;
pub mod tiers;
pub mod toolcall;
pub mod tools;
pub mod value;
pub mod webapp;

#[cfg(feature = "python")]
mod python;
