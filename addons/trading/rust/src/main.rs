//! `trading`: the chat agent's tools for the trading add-on. Every answer is one JSON object on stdout.
//!
//! The harness runs it as addon.json says (addons/native.py): `trading tool <name>` with the arguments as a
//! JSON object on stdin. The tools call the local trading server (`python main.py trading`, port 80), which
//! holds the MT4 EA's stream, through the same API as the panel: its volume, stop and risk rules, the
//! demo-only runs and the preview step apply unchanged.
//!
//! A tool that changes the account answers first without doing it (`confirmed` false): `ask` is the question
//! for the user and `action` says exactly what would be done. The harness runs it for real (`confirmed` true,
//! `approved` that same action) only after the user's own yes in their next message (rust/core/src/taint.rs).
//! The model never sets `confirmed`; the harness does.
//!
//! ```text
//! trading tool <name>     arguments as a JSON object on stdin; answers like a tool
//! trading version
//! ```

mod account;
mod args;
mod runs;
mod server;
mod snapshot;

use serde_json::{Map, Value, json};
use std::io::Read;

fn main() {
    let argv: Vec<String> = std::env::args().skip(1).collect();
    let answer = match (argv.first().map(String::as_str), argv.get(1)) {
        (Some("tool"), Some(name)) => tool(name),
        (Some("version"), _) => json!({"ok": true, "version": env!("CARGO_PKG_VERSION")}),
        _ => fail("pakai: trading tool <nama> (argumen JSON di stdin), atau trading version"),
    };
    println!("{answer}");
}

fn tool(name: &str) -> Value {
    let mut input = String::new();
    if let Err(e) = std::io::stdin().read_to_string(&mut input) {
        return fail(format!("argumen tidak terbaca: {e}"));
    }
    let text = if input.trim().is_empty() { "{}" } else { input.as_str() };
    let arguments: Map<String, Value> = match serde_json::from_str(text) {
        Ok(Value::Object(map)) => map,
        Ok(_) => return fail("argumen harus satu objek JSON"),
        Err(e) => return fail(format!("argumen bukan JSON: {e}")),
    };
    let server = match server::Server::from_env() {
        Ok(server) => server,
        Err(message) => return fail(message),
    };
    let call = args::Call::new(arguments);
    let answer = match name {
        "trading_snapshot" => snapshot::run(&server, &call),
        "trading_connect" => account::connect(&server, &call),
        "trading_disconnect" => account::disconnect(&server),
        "trading_order" => account::order(&server, &call),
        "trading_close" => account::close(&server, &call),
        "trading_modify" => account::modify(&server, &call),
        "trading_cancel" => account::cancel(&server, &call),
        "trading_auto" => runs::auto(&server, &call),
        "trading_test" => runs::test(&server, &call),
        "trading_lab" => runs::lab(&server, &call),
        "trading_brain" => runs::brain(&server, &call),
        "trading_analyst" => runs::analyst(&server, &call),
        _ => Err(format!("tool {name} tidak dikenal")),
    };
    answer.unwrap_or_else(fail)
}

/// The answer of a tool that could not do what was asked, with the reason.
pub fn fail(message: impl Into<String>) -> Value {
    json!({"ok": false, "error": message.into()})
}
