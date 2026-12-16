//! AI trading, the one run the panel has: every closed bar is decided by the Rust model and the council, first as a test trade, and
//! as a real order only once the test trades passed the gate. Starting asks the user first; reading and stopping do not.

use crate::account::approved;
use crate::args::Call;
use crate::server::{Server, plain};
use serde_json::{Value, json};

const TIMEOUT_S: u64 = 30;
const TIMEFRAMES: [&str; 4] = ["m15", "m30", "h1", "h4"];

pub fn auto(server: &Server, call: &Call) -> Result<Value, String> {
    match call.word("action", "status", &["status", "start", "stop"])?.as_str() {
        "status" => Ok(json!({"ok": true, "ai": server.get("/api/quant/ai/status", TIMEOUT_S)?})),
        "stop" => {
            let report = server.post("/api/quant/ai/stop", &json!({}), TIMEOUT_S)?;
            let done = "AI trading dihentikan. Trade yang terbuka tetap diikuti sampai SL, TP, atau waktunya habis.";
            Ok(json!({"ok": true, "done": done, "ai": report}))
        }
        _ => start(server, call),
    }
}

fn start(server: &Server, call: &Call) -> Result<Value, String> {
    let symbol = broker_name(server, &call.symbol("symbol")?)?;
    let timeframe = call.word("timeframe", "h1", &TIMEFRAMES)?.to_uppercase();
    let status = server.get("/api/quant/ai/status", TIMEOUT_S)?;
    if status["config"]["running"] == true {
        return Err(format!(
            "AI trading masih berjalan di {} {}. Hentikan dulu dengan trading_auto action=stop.",
            plain(&status["symbol"]),
            plain(&status["timeframe"])
        ));
    }
    let action = format!("AI trading {symbol} {timeframe}");
    if !call.confirmed {
        let account = server.get("/api/mt5/account", TIMEOUT_S)?;
        let gate = &status["gate"];
        let ask = format!(
            "Mulai AI trading {symbol} {timeframe}? Setiap bar tutup model Rust dan dewan memutuskan, mulai dari trade uji. Setelah {} \
             trade uji dengan paling banyak {} rugi, ia mengirim order 0.01 lot sendiri tanpa tanya lagi, hanya ke akun demo (akun \
             sekarang: {}). Jawab ya untuk mulai.",
            plain(&gate["needed"]),
            plain(&gate["max_losses"]),
            if account["live"] == true { "uang riil, jadi hanya trade uji" } else { "demo" }
        );
        return Ok(json!({"ok": true, "ask": ask, "action": action}));
    }
    approved(call, &action)?;
    let report = server.post("/api/quant/ai/start", &json!({"symbol": symbol, "timeframe": timeframe}), TIMEOUT_S)?;
    Ok(json!({"ok": true, "done": "AI trading berjalan", "ai": report}))
}

/// The symbol as the broker spells it (`XAUUSDcheck`), from what the user typed in any case, with or without the broker's suffix.
fn broker_name(server: &Server, asked: &str) -> Result<String, String> {
    let listed = server.get(&format!("/api/mt5/symbols?q={asked}"), TIMEOUT_S)?;
    let names: Vec<&str> =
        listed["symbols"].as_array().map(|a| a.iter().filter_map(Value::as_str).collect()).unwrap_or_default();
    let upper = |name: &&&str| name.to_uppercase();
    names
        .iter()
        .find(|n| upper(n) == asked)
        .or_else(|| names.iter().find(|n| upper(n).starts_with(asked)))
        .map(|n| n.to_string())
        .ok_or_else(|| format!("Simbol {asked} tidak ada di akun ini."))
}
