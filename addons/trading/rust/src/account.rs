//! The account: connect, disconnect, and the four changes (order, close, modify SL/TP, cancel a pending order).
//! Each change goes through the server's own preview first, so its rules (volume, stop side and distance, risk
//! limits) refuse a bad one with the reason before the user is even asked.

use crate::args::Call;
use crate::server::{Server, plain};
use serde_json::{Value, json};

const TIMEOUT_S: u64 = 30;
const SEND_TIMEOUT_S: u64 = 60;
/// The longest list the model sees from a report; the newest items are kept.
const LIST_CAP: usize = 20;

pub fn connect(server: &Server, call: &Call) -> Result<Value, String> {
    let backend = call.word("backend", "mt4", &["mt4", "mt5", "sim"])?;
    let login = call.whole("login", 0, 0, i64::MAX)?;
    // A password never travels through the chat: MT5 uses the terminal's own login, or the panel's form.
    let body = json!({"backend": backend, "login": login, "password": "", "server": call.text("server"), "path": null});
    let answer = server.post("/api/mt5/connect", &body, SEND_TIMEOUT_S)?;
    let live = answer["live"].as_bool().unwrap_or(false);
    Ok(json!({
        "ok": true, "connected": true, "backend": answer["backend"], "live": live,
        "account": pick(&answer["account"], &["login", "server", "name", "currency", "balance", "equity",
                                               "free_margin", "profit", "leverage"]),
        "note": if live { "AKUN RIIL: setiap order memakai uang sungguhan." } else { "Akun demo atau simulasi." },
    }))
}

pub fn disconnect(server: &Server) -> Result<Value, String> {
    let answer = server.post("/api/mt5/disconnect", &json!({}), TIMEOUT_S)?;
    Ok(json!({
        "ok": true, "connected": false, "stopped": answer["stopped"],
        "note": "Posisi yang terbuka tetap terbuka di broker dengan SL dan TP-nya. EA tidak disambung lagi sampai \
                 trading_connect atau Koneksi di panel.",
    }))
}

pub fn order(server: &Server, call: &Call) -> Result<Value, String> {
    let symbol = call.symbol("symbol")?;
    let side = match call.text("side").to_lowercase().as_str() {
        "buy" | "beli" | "long" => "buy",
        "sell" | "jual" | "short" => "sell",
        _ => return Err("side harus buy atau sell".to_string()),
    };
    let volume = call.number("volume")?.filter(|v| *v > 0.0).ok_or("volume (lot) harus lebih dari nol")?;
    let sl = call.number("sl")?.filter(|v| *v > 0.0);
    let tp = call.number("tp")?.filter(|v| *v > 0.0);
    let reason: String = call.text("reason").chars().take(300).collect();
    let order = json!({"symbol": symbol, "side": side, "volume": volume, "sl": sl, "tp": tp,
                       "comment": "SquidWings chat", "reason": reason});
    let action = format!("order {side} {volume} lot {symbol}, SL {}, TP {}", level(sl), level(tp));
    let preview = server.post("/api/mt5/preview", &order, TIMEOUT_S)?;
    if !call.confirmed {
        let risk = match preview.get("risk").filter(|r| !r.is_null()) {
            Some(r) => format!(
                " (rugi {} {} kalau SL kena, {}% ekuitas)",
                plain(&r["money"]),
                currency(server),
                plain(&r["pct_of_equity"])
            ),
            None => " (tanpa stop loss: rugi tidak dibatasi)".to_string(),
        };
        let ask = format!(
            "Kirim {} {volume} lot {symbol} di harga sekitar {}, SL {}{risk}, TP {}? Jawab ya untuk mengirim.",
            side_word(side),
            plain(&preview["price"]),
            level(sl),
            level(tp)
        );
        let shown = json!({"price": preview["price"], "risk": preview["risk"], "equity": preview["equity"],
                           "margin": preview["check"]["margin"]});
        return Ok(json!({"ok": true, "ask": ask, "action": action, "preview": shown}));
    }
    approved(call, &action)?;
    let done = server.post("/api/mt5/order/confirm", &json!({"preview_id": preview["preview_id"]}), SEND_TIMEOUT_S)?;
    Ok(result("Order terkirim", &done["result"]))
}

pub fn close(server: &Server, call: &Call) -> Result<Value, String> {
    let ticket = call.whole("ticket", 0, 0, i64::MAX)?;
    let volume = call.number("volume")?.filter(|v| *v > 0.0);
    let symbol = call.text("symbol").to_uppercase();
    let positions: Vec<Value> = open(server, "positions")?
        .into_iter()
        .filter(|p| match ticket {
            0 => symbol.is_empty() || p["symbol"].as_str().is_some_and(|s| s.eq_ignore_ascii_case(&symbol)),
            t => p["ticket"].as_i64() == Some(t),
        })
        .collect();
    if positions.is_empty() {
        return Err(match (ticket, symbol.is_empty()) {
            (0, true) => "Tidak ada posisi terbuka.".to_string(),
            (0, false) => format!("Tidak ada posisi {symbol} yang terbuka."),
            (t, _) => format!("Posisi #{t} tidak terbuka (mungkin sudah tertutup oleh SL, TP, atau di MT4)."),
        });
    }
    if volume.is_some() && positions.len() > 1 {
        return Err("volume hanya untuk menutup sebagian dari satu posisi: isi ticket-nya.".to_string());
    }
    let size = |p: &Value| volume.map(|v| format!("{v} lot")).unwrap_or_else(|| format!("{} lot", plain(&p["volume"])));
    let action = format!(
        "close {}",
        positions.iter().map(|p| format!("#{} {}", plain(&p["ticket"]), size(p))).collect::<Vec<_>>().join(", ")
    );
    if !call.confirmed {
        for p in &positions {
            server.post("/api/mt5/close/preview", &json!({"ticket": p["ticket"], "volume": volume}), TIMEOUT_S)?;
        }
        let total: f64 = positions.iter().filter_map(|p| p["profit"].as_f64()).sum();
        let listed: Vec<String> = positions
            .iter()
            .map(|p| {
                format!(
                    "#{} {} {} {} (profit {})",
                    plain(&p["ticket"]),
                    side_word(p["side"].as_str().unwrap_or("")),
                    size(p),
                    plain(&p["symbol"]),
                    plain(&p["profit"])
                )
            })
            .collect();
        let what = if positions.len() == 1 { "posisi".to_string() } else { format!("{} posisi", positions.len()) };
        let ask = format!(
            "Tutup {what}: {}? Profit sekarang {total:.2} {}. Jawab ya untuk menutup.",
            listed.join("; "),
            currency(server)
        );
        return Ok(json!({"ok": true, "ask": ask, "action": action, "positions": positions}));
    }
    approved(call, &action)?;
    let (mut closed, mut failed) = (Vec::new(), Vec::new());
    for p in &positions {
        let sent = server
            .post("/api/mt5/close/preview", &json!({"ticket": p["ticket"], "volume": volume}), TIMEOUT_S)
            .and_then(|preview| {
                server.post("/api/mt5/close/confirm", &json!({"preview_id": preview["preview_id"]}), SEND_TIMEOUT_S)
            });
        match sent {
            Ok(done) if done["result"]["ok"].as_bool() == Some(true) => {
                closed.push(json!({"ticket": p["ticket"], "result": done["result"]}))
            }
            Ok(done) => failed.push(json!({"ticket": p["ticket"],
                                           "error": format!("Broker menolak: {}", plain(&done["result"]["comment"]))})),
            Err(fail) => failed.push(json!({"ticket": p["ticket"], "error": String::from(fail)})),
        }
    }
    Ok(json!({"ok": failed.is_empty(), "closed": closed, "failed": failed}))
}

pub fn modify(server: &Server, call: &Call) -> Result<Value, String> {
    let ticket = call.whole("ticket", 0, 1, i64::MAX).map_err(|_| "ticket (nomor posisi) wajib diisi".to_string())?;
    if !call.has("sl") && !call.has("tp") {
        return Err("isi sl atau tp yang baru (0 untuk menghapusnya)".to_string());
    }
    let position = open(server, "positions")?
        .into_iter()
        .find(|p| p["ticket"].as_i64() == Some(ticket))
        .ok_or_else(|| format!("Posisi #{ticket} tidak terbuka (mungkin sudah tertutup oleh SL, TP, atau di MT4)."))?;
    let now = |name: &str| position[name].as_f64().filter(|v| *v > 0.0);
    // A level not given keeps its value: leaving tp out must not remove the take profit.
    let new = |name: &str| -> Result<Option<f64>, String> {
        if call.has(name) { Ok(call.number(name)?.filter(|v| *v > 0.0)) } else { Ok(now(name)) }
    };
    let (sl, tp) = (new("sl")?, new("tp")?);
    let action = format!("modify #{ticket}: SL {}, TP {}", level(sl), level(tp));
    let preview = server.post("/api/mt5/modify/preview", &json!({"ticket": ticket, "sl": sl, "tp": tp}), TIMEOUT_S)?;
    if !call.confirmed {
        let risk = match preview.get("risk").filter(|r| !r.is_null()) {
            Some(r) => format!(" (rugi {} {} kalau SL kena)", plain(&r["money"]), currency(server)),
            None => " (tanpa stop loss: rugi tidak dibatasi)".to_string(),
        };
        let ask = format!(
            "Ubah #{ticket} {} {} lot {}: SL {} → {}{risk}, TP {} → {}? Jawab ya untuk mengubah.",
            side_word(position["side"].as_str().unwrap_or("")),
            plain(&position["volume"]),
            plain(&position["symbol"]),
            level(now("sl")),
            level(sl),
            level(now("tp")),
            level(tp)
        );
        return Ok(json!({"ok": true, "ask": ask, "action": action, "position": position, "price": preview["price"]}));
    }
    approved(call, &action)?;
    let done = server.post("/api/mt5/modify/confirm", &json!({"preview_id": preview["preview_id"]}), SEND_TIMEOUT_S)?;
    Ok(result("SL/TP diubah", &done["result"]))
}

pub fn cancel(server: &Server, call: &Call) -> Result<Value, String> {
    let ticket =
        call.whole("ticket", 0, 1, i64::MAX).map_err(|_| "ticket (nomor order tertunda) wajib diisi".to_string())?;
    let action = format!("cancel order #{ticket}");
    let preview = server.post("/api/mt5/cancel/preview", &json!({"ticket": ticket}), TIMEOUT_S)?;
    if !call.confirmed {
        let o = &preview["order"];
        let ask = format!(
            "Batalkan order tertunda #{ticket} ({} {} lot {} di {})? Jawab ya untuk membatalkan.",
            side_word(o["side"].as_str().unwrap_or("")),
            plain(&o["volume"]),
            plain(&o["symbol"]),
            plain(&o["price"])
        );
        return Ok(json!({"ok": true, "ask": ask, "action": action, "order": o}));
    }
    approved(call, &action)?;
    let done = server.post("/api/mt5/cancel/confirm", &json!({"preview_id": preview["preview_id"]}), SEND_TIMEOUT_S)?;
    Ok(result("Order tertunda dibatalkan", &done["result"]))
}

// ── shared by the tools ─────────────────────────────────────────────────────

/// The yes the harness passed is for exactly this action (a position that closed meanwhile changes it).
pub fn approved(call: &Call, action: &str) -> Result<(), String> {
    if call.approved == action {
        Ok(())
    } else {
        Err(format!(
            "Keadaan berubah sejak user ditanya (disetujui: {}; sekarang: {action}). Tanyakan lagi.",
            if call.approved.is_empty() { "-" } else { &call.approved }
        ))
    }
}

/// The open positions or pending orders.
fn open(server: &Server, what: &str) -> Result<Vec<Value>, String> {
    let listed = server.get(&format!("/api/mt5/{what}"), TIMEOUT_S)?;
    Ok(listed[what].as_array().cloned().unwrap_or_default())
}

fn currency(server: &Server) -> String {
    server
        .get("/api/mt5/account", TIMEOUT_S)
        .ok()
        .and_then(|a| a["currency"].as_str().map(str::to_string))
        .unwrap_or_default()
}

fn result(done: &str, result: &Value) -> Value {
    if result["ok"].as_bool() == Some(true) {
        json!({"ok": true, "done": done, "result": result})
    } else {
        json!({"ok": false, "error": format!("Broker menolak: {}", plain(&result["comment"])), "result": result})
    }
}

pub fn side_word(side: &str) -> &'static str {
    if side == "buy" { "BUY" } else { "SELL" }
}

fn level(value: Option<f64>) -> String {
    value.map(|v| v.to_string()).unwrap_or_else(|| "tanpa".to_string())
}

/// Only these keys of an object, in this order.
pub fn pick(value: &Value, keys: &[&str]) -> Value {
    Value::Object(keys.iter().filter_map(|k| value.get(*k).map(|v| (k.to_string(), v.clone()))).collect())
}

/// A report with every long list cut to its newest items, so a run's log does not flood the model.
pub fn trimmed(mut value: Value) -> Value {
    fn cut(value: &mut Value) {
        match value {
            Value::Array(items) => {
                let extra = items.len().saturating_sub(LIST_CAP);
                items.drain(..extra);
                items.iter_mut().for_each(cut);
            }
            Value::Object(map) => map.values_mut().for_each(cut),
            _ => {}
        }
    }
    cut(&mut value);
    value
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn long_lists_keep_their_newest_items_and_keys_keep_their_order() {
        let report = trimmed(json!({"log": (0..30).collect::<Vec<_>>(), "state": "running"}));
        assert_eq!(report["log"].as_array().map(Vec::len), Some(LIST_CAP));
        assert_eq!(report["log"][0], 10);
        assert_eq!(pick(&json!({"b": 1, "a": 2, "c": 3}), &["a", "b", "x"]).to_string(), r#"{"a":2,"b":1}"#);
        assert_eq!(level(Some(2640.0)), "2640");
        assert_eq!(level(None), "tanpa");
    }
}
