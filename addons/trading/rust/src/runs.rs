//! The runs the panel starts: auto trade (real orders by itself), the paper simulation and the forward test
//! (orders on a demo account), the candle model lab, the neural brain and the LLM analyst. Starting something
//! that sends orders, deletes a model run or lifts the risk stop asks the user first; reading and stopping do not.

use crate::account::{approved, pick, trimmed};
use crate::args::Call;
use crate::server::{Fail, Server, plain};
use serde_json::{Value, json};

const TIMEOUT_S: u64 = 30;
const START_TIMEOUT_S: u64 = 120;
const ANALYST_TIMEOUT_S: u64 = 300;
const TIMEFRAMES: [&str; 4] = ["m15", "m30", "h1", "h4"];
const LAB_SIZES: [&str; 4] = ["fast", "base", "large", "xl"];

pub fn auto(server: &Server, call: &Call) -> Result<Value, String> {
    match call.word("action", "status", &["status", "start", "stop", "reset_risk"])?.as_str() {
        "status" => Ok(json!({"ok": true, "auto": trimmed(server.get("/api/quant/auto/status", TIMEOUT_S)?)})),
        "stop" => {
            let report = server.post("/api/quant/auto/stop", &json!({}), TIMEOUT_S)?;
            Ok(json!({"ok": true, "done": "Auto trade dihentikan", "auto": trimmed(report)}))
        }
        "reset_risk" => reset_risk(server, call),
        _ => auto_start(server, call),
    }
}

fn auto_start(server: &Server, call: &Call) -> Result<Value, String> {
    let symbol = call.symbol("symbol")?;
    let timeframe = call.word("timeframe", "h1", &TIMEFRAMES)?.to_uppercase();
    let mode = call.word("mode", "brain", &["brain", "llm", "agree"])?;
    let lots = call.number("lots")?.unwrap_or(0.01);
    let trail = call.number("trail_atr")?.unwrap_or(1.0);
    let daily = call.number("max_daily_loss_pct")?.unwrap_or(2.0);
    let hours = call.number("max_hours")?.unwrap_or(24.0);
    let allow_live = call.flag("allow_live");
    if lots <= 0.0 {
        return Err("lots harus lebih dari nol".to_string());
    }
    let account = server.get("/api/mt5/account", TIMEOUT_S)?;
    let live = account["live"].as_bool().unwrap_or(false);
    if live && !allow_live {
        return Err("Akun ini LIVE (uang riil). Auto trade di akun live butuh allow_live=true, dan hanya kalau user \
                    sendiri memintanya."
            .to_string());
    }
    if server.get("/api/quant/auto/status", TIMEOUT_S)?["state"] == "running" {
        return Err("Auto trade masih berjalan. Hentikan dulu dengan trading_auto action=stop.".to_string());
    }
    let action = format!(
        "auto trade {symbol} {timeframe}, mode {mode}, {lots} lot, trailing {trail} ATR, rugi harian \
                          maks {daily}%, {hours} jam, akun live {}",
        if allow_live { "boleh" } else { "tidak" }
    );
    if !call.confirmed {
        let who = match mode.as_str() {
            "brain" => "otak neural",
            "llm" => "LLM",
            _ => "otak neural dan LLM harus sepakat",
        };
        let ask = format!(
            "Mulai auto trade {symbol} {timeframe} di akun {} (saldo {} {}): keputusan {who}, {lots} lot per order, \
             trailing stop {trail} ATR, berhenti kalau rugi {daily}% sehari atau setelah {hours} jam. Ia mengirim \
             order sendiri tanpa tanya lagi. Jawab ya untuk mulai.",
            if live { "LIVE (uang riil)" } else { "demo" },
            plain(&account["balance"]),
            plain(&account["currency"])
        );
        return Ok(json!({"ok": true, "ask": ask, "action": action}));
    }
    approved(call, &action)?;
    let body = json!({"symbol": symbol, "timeframe": timeframe, "mode": mode, "lots": lots, "trail_atr": trail,
                      "max_daily_loss_pct": daily, "max_hours": hours, "allow_live": allow_live});
    let report = server.post("/api/quant/auto/start", &body, START_TIMEOUT_S)?;
    Ok(json!({"ok": true, "done": "Auto trade berjalan", "auto": trimmed(report)}))
}

/// The risk stop (daily loss, a losing streak) halts trading; lifting it is the user's call.
fn reset_risk(server: &Server, call: &Call) -> Result<Value, String> {
    let state = server.get("/api/quant/state", TIMEOUT_S)?;
    let action = "reset risk state".to_string();
    if !call.confirmed {
        let ask = if state["halted"].as_bool() == Some(true) {
            let notes = match &state["notes"] {
                Value::Array(notes) => notes.iter().map(plain).collect::<Vec<_>>().join("; "),
                other => plain(other),
            };
            format!(
                "Pengaman risiko sedang menghentikan trading ({notes}). Reset dan izinkan trading lagi? Jawab ya \
                     untuk reset."
            )
        } else {
            "Reset hitungan risiko (rugi harian dan kalah beruntun)? Jawab ya untuk reset.".to_string()
        };
        return Ok(json!({"ok": true, "ask": ask, "action": action, "state": state}));
    }
    approved(call, &action)?;
    server.post("/api/quant/reset", &json!({}), TIMEOUT_S)?;
    Ok(json!({"ok": true, "done": "Hitungan risiko direset"}))
}

pub fn test(server: &Server, call: &Call) -> Result<Value, String> {
    let kind = call.word("kind", "sim", &["sim", "forward"])?;
    let base = format!("/api/quant/{kind}");
    match call.word("action", "status", &["status", "start", "stop"])?.as_str() {
        "status" => match server.get(&format!("{base}/status"), TIMEOUT_S) {
            Ok(report) => Ok(json!({"ok": true, "kind": kind, "report": trimmed(report)})),
            Err(Fail::Http { status: 404, .. }) => Ok(json!({"ok": true, "kind": kind, "report": {"state": "none"}})),
            Err(fail) => Err(fail.into()),
        },
        "stop" => {
            let report = server.post(&format!("{base}/stop"), &json!({}), TIMEOUT_S)?;
            Ok(json!({"ok": true, "kind": kind, "done": "Dihentikan", "report": trimmed(report)}))
        }
        _ if kind == "sim" => sim_start(server, call),
        _ => forward_start(server, call),
    }
}

/// The paper simulation: virtual positions on the live price, no order is ever sent.
fn sim_start(server: &Server, call: &Call) -> Result<Value, String> {
    let symbol = call.symbol("symbol")?;
    let minutes = call.number("minutes")?.unwrap_or(60.0);
    let timeframe = call.word("timeframe", "", &["", "m15", "m30", "h1", "h4"])?.to_uppercase();
    let body = json!({"symbol": symbol, "max_minutes": minutes, "timeframe": timeframe});
    let report = server.post("/api/quant/sim/start", &body, START_TIMEOUT_S)?;
    Ok(
        json!({"ok": true, "kind": "sim", "done": "Simulasi berjalan (tanpa order sungguhan)", "report": trimmed(report)}),
    )
}

/// The forward test sends real orders, on a demo account only.
fn forward_start(server: &Server, call: &Call) -> Result<Value, String> {
    let symbol = call.symbol("symbol")?;
    let minutes = call.number("minutes")?.unwrap_or(60.0);
    if server.get("/api/mt5/account", TIMEOUT_S)?["live"].as_bool() == Some(true) {
        return Err("Forward test hanya untuk akun demo.".to_string());
    }
    let action = format!("forward test {symbol} {minutes} menit");
    if !call.confirmed {
        let ask = format!(
            "Mulai forward test {symbol} selama {minutes} menit di akun demo? Ia mengirim order \
                           sungguhan ke akun demo sendiri. Jawab ya untuk mulai."
        );
        return Ok(json!({"ok": true, "ask": ask, "action": action}));
    }
    approved(call, &action)?;
    let report =
        server.post("/api/quant/forward/start", &json!({"symbol": symbol, "minutes": minutes}), START_TIMEOUT_S)?;
    Ok(json!({"ok": true, "kind": "forward", "done": "Forward test berjalan", "report": trimmed(report)}))
}

pub fn lab(server: &Server, call: &Call) -> Result<Value, String> {
    let action = call.word("action", "status", &["status", "train", "stop", "save", "reset_lr", "settings"])?;
    let symbol = if call.has("symbol") { call.symbol("symbol")? } else { "XAUUSD".to_string() };
    let size = call.word("size", "", &["", "fast", "base", "large", "xl", "boost", "boost-cepat"])?;
    let gpt = if LAB_SIZES.contains(&size.as_str()) { size.as_str() } else { "base" };
    match action.as_str() {
        "status" => {
            let shown = if LAB_SIZES.contains(&size.as_str()) { size.as_str() } else { "" };
            let lab = server.get(&format!("/api/quant/candle/lab?symbol={symbol}&size={shown}"), TIMEOUT_S)?;
            Ok(json!({"ok": true, "lab": lab_brief(&lab)}))
        }
        "train" => {
            let size = if size.is_empty() { "base" } else { size.as_str() };
            let fresh = call.flag("fresh");
            let action = format!("lab train {size} {symbol} dari nol");
            if fresh && !call.confirmed {
                let ask = format!(
                    "Latih {size} {symbol} dari nol? Run lama ukuran ini dihapus (checkpoint, log, dan \
                                   versi terbaiknya). Jawab ya untuk mulai."
                );
                return Ok(json!({"ok": true, "ask": ask, "action": action}));
            }
            if fresh {
                approved(call, &action)?;
            }
            let body = json!({"action": "start", "size": size, "fresh": fresh, "symbol": symbol});
            let started = server.post("/api/quant/candle/train", &body, START_TIMEOUT_S)?;
            Ok(json!({"ok": true, "done": "Training dimulai di latar", "train": started}))
        }
        "stop" => {
            let stopped =
                server.post("/api/quant/candle/train", &json!({"action": "stop", "symbol": symbol}), TIMEOUT_S)?;
            Ok(json!({"ok": true, "done": "Training dihentikan", "train": stopped}))
        }
        "settings" => {
            let values = call.object("values");
            if values.is_empty() {
                return Err("values berisi setelan yang diubah, misalnya {\"lr\": 0.0003}".to_string());
            }
            let saved = server.post(
                "/api/quant/candle/settings",
                &json!({"symbol": symbol, "size": gpt, "values": values}),
                TIMEOUT_S,
            )?;
            Ok(json!({"ok": true, "done": "Setelan disimpan; run yang jalan memakainya setelah epoch ini",
                      "settings": trimmed(saved)}))
        }
        cmd => {
            let done = server.post(
                "/api/quant/candle/control",
                &json!({"symbol": symbol, "size": gpt, "cmd": cmd}),
                TIMEOUT_S,
            )?;
            Ok(json!({"ok": true, "done": cmd, "control": done}))
        }
    }
}

/// What the lab page says about a run, without the settings tables and the machine details.
fn lab_brief(lab: &Value) -> Value {
    let mut brief = pick(
        lab,
        &[
            "instrument",
            "size",
            "running",
            "other_running",
            "epoch",
            "best_score",
            "best_exam",
            "gap",
            "max_gap",
            "best_at",
            "params",
            "train_bars",
            "crowded",
            "served",
            "versus",
            "started_at",
            "limit",
        ],
    );
    let sizes: Vec<Value> = lab["sizes"]
        .as_array()
        .map(|sizes| {
            sizes
                .iter()
                .map(|s| {
                    pick(s, &["size", "has_model", "running", "epoch", "exam_score", "versus", "params", "train_bars"])
                })
                .collect()
        })
        .unwrap_or_default();
    brief["sizes"] = Value::Array(sizes);
    brief
}

pub fn brain(server: &Server, call: &Call) -> Result<Value, String> {
    let action = call.word("action", "status", &["status", "train"])?;
    let symbol = call.symbol("symbol")?;
    let timeframe = call.word("timeframe", "h1", &TIMEFRAMES)?.to_uppercase();
    if action == "train" {
        let started = server.post(
            "/api/quant/brain/train",
            &json!({"symbol": symbol, "timeframe": timeframe}),
            START_TIMEOUT_S,
        )?;
        return Ok(json!({"ok": true, "done": "Pelatihan otak dimulai di latar", "brain": trimmed(started)}));
    }
    let status = server.get(&format!("/api/quant/brain?symbol={symbol}&timeframe={timeframe}&analyse=true"), 60)?;
    Ok(json!({"ok": true, "brain": trimmed(status)}))
}

pub fn analyst(server: &Server, call: &Call) -> Result<Value, String> {
    let symbol = call.symbol("symbol")?;
    let timeframe = call.word("timeframe", "h1", &TIMEFRAMES)?.to_uppercase();
    if call.flag("run") {
        let plan = server.post(
            "/api/quant/analyst/run",
            &json!({"symbol": symbol, "timeframe": timeframe}),
            ANALYST_TIMEOUT_S,
        )?;
        return Ok(json!({"ok": true, "done": "Analyst membuat rencana (satu panggilan model, tanpa order)",
                         "analyst": trimmed(plan)}));
    }
    let plans = server.get(&format!("/api/quant/analyst?symbol={symbol}&timeframe={timeframe}&limit=5"), 60)?;
    Ok(json!({"ok": true, "analyst": trimmed(plans)}))
}
