//! `trading_snapshot`: what the trading server sees now (account, positions, AI trading with its test trades and the
//! council's last round, the EA bridge, the trader's checklist), read only.

use crate::args::{Call, valid_symbol};
use crate::server::{Fail, Server};
use serde_json::{Map, Value, json};

pub const SECTIONS: [&str; 8] = ["status", "account", "positions", "orders", "history", "ai", "bridge", "levels"];
const DEFAULT_SECTIONS: [&str; 4] = ["status", "account", "positions", "ai"];
const TIMEOUT_S: u64 = 8;
const NOTE: &str = "Data baca saja. Untuk bertindak pakai tool trading lain (panggil find_tools \"trading order\" kalau \
                    belum ada): trading_order, trading_close, trading_modify, trading_cancel (masing-masing menunggu ya \
                    dari user), trading_connect, trading_disconnect, trading_auto. Jangan menjanjikan profit.";
const SEASONALITY_KEYS: [&str; 7] = ["ok", "days", "next_hour", "today", "significant", "verdict", "reason"];

fn path(section: &str, symbol: &str, days: i64) -> (String, u64) {
    match section {
        "status" => ("/api/mt5/status".to_string(), TIMEOUT_S),
        "account" => ("/api/mt5/account".to_string(), TIMEOUT_S),
        "positions" => ("/api/mt5/positions".to_string(), TIMEOUT_S),
        "orders" => ("/api/mt5/orders".to_string(), TIMEOUT_S),
        "history" => (format!("/api/mt5/history?days={days}"), TIMEOUT_S),
        "ai" => ("/api/quant/ai/status".to_string(), TIMEOUT_S * 2),
        "bridge" => ("/api/quant/bridge".to_string(), TIMEOUT_S),
        _ => (format!("/api/quant/considerations?symbol={symbol}&timeframe=H1"), 30),
    }
}

pub fn run(server: &Server, call: &Call) -> Result<Value, String> {
    let symbol = call.text("symbol").to_uppercase();
    let days = match call.whole("history_days", 7, i64::MIN, i64::MAX)? {
        0 => 7,
        d => d.clamp(1, 90),
    };
    let mut wanted: Vec<&str> = Vec::new();
    for asked in call.list("sections") {
        if let Some(section) = SECTIONS.iter().find(|s| **s == asked)
            && !wanted.contains(section)
        {
            wanted.push(section);
        }
    }
    if wanted.is_empty() {
        wanted = DEFAULT_SECTIONS.to_vec();
    }
    if wanted.contains(&"levels") && !valid_symbol(&symbol) {
        return Err("Simbol seperti XAUUSD atau EURUSD dibutuhkan untuk levels.".to_string());
    }
    let mut out = Map::new();
    out.insert("ok".into(), json!(true));
    out.insert("server".into(), json!(server.base));
    out.insert("symbol".into(), if symbol.is_empty() { Value::Null } else { json!(symbol) });
    for section in wanted {
        let (path, timeout) = path(section, &symbol, days);
        let body = match server.get(&path, timeout) {
            Ok(body) => body,
            Err(Fail::Down(message)) => return Err(message),
            Err(Fail::Http { status, detail }) => json!({"error": detail, "http_status": status}),
        };
        out.insert(section.into(), body);
    }
    if let Some(view) = out.get_mut("levels")
        && view.get("levels").is_some()
    {
        *view = trim_levels(view);
    }
    out.insert("note".into(), json!(NOTE));
    Ok(Value::Object(out))
}

/// The checklist without what only the chart needs: every hour's row, every far zone.
fn trim_levels(view: &Value) -> Value {
    let empty = Map::new();
    let map = view.as_object().unwrap_or(&empty);
    let mut out: Map<String, Value> = map
        .iter()
        .filter(|(k, _)| !matches!(k.as_str(), "seasonality" | "levels"))
        .map(|(k, v)| (k.clone(), v.clone()))
        .collect();
    let levels: Map<String, Value> = map
        .get("levels")
        .and_then(Value::as_object)
        .map(|l| l.iter().filter(|(k, _)| k.as_str() != "zones").map(|(k, v)| (k.clone(), v.clone())).collect())
        .unwrap_or_default();
    out.insert("levels".into(), Value::Object(levels));
    let season = map.get("seasonality").and_then(Value::as_object);
    let kept: Map<String, Value> = SEASONALITY_KEYS
        .iter()
        .filter_map(|k| season.and_then(|s| s.get(*k)).map(|v| (k.to_string(), v.clone())))
        .collect();
    out.insert("seasonality".into(), Value::Object(kept));
    Value::Object(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_checklist_drops_what_only_the_chart_needs() {
        let view = json!({"ok": true, "levels": {"pivot": 2, "zones": [3]},
                          "seasonality": {"verdict": "naik", "hours": [4], "days": 30}, "clock": "x"});
        assert_eq!(
            trim_levels(&view),
            json!({"ok": true, "clock": "x", "levels": {"pivot": 2},
                                              "seasonality": {"days": 30, "verdict": "naik"}})
        );
    }
}
