//! The local trading server (`python main.py trading`), over plain HTTP on this machine only.

use serde_json::Value;
use std::time::Duration;

const CONNECT_TIMEOUT_S: u64 = 2;
const BODY_LIMIT: u64 = 64 * 1024 * 1024;

pub struct Server {
    pub base: String,
}

/// Why a call came back without an answer.
pub enum Fail {
    /// Nothing answered: the server is not running, or it hung.
    Down(String),
    /// The server answered with an error; `detail` is FastAPI's.
    Http { status: u16, detail: Value },
}

impl From<Fail> for String {
    fn from(fail: Fail) -> String {
        match &fail {
            Fail::Down(message) => message.clone(),
            Fail::Http { detail, .. } => detail_text(detail),
        }
    }
}

/// FastAPI's `detail` as one sentence: a text, the rule problems of an order, or the fields a request got wrong.
pub fn detail_text(detail: &Value) -> String {
    match detail {
        Value::String(text) => text.clone(),
        Value::Object(map) => match map.get("problems") {
            Some(Value::Array(problems)) => problems.iter().map(plain).collect::<Vec<_>>().join(" "),
            _ => detail.to_string(),
        },
        Value::Array(items) => items
            .iter()
            .map(|item| {
                let place = item
                    .get("loc")
                    .and_then(Value::as_array)
                    .map(|loc| loc.iter().map(plain).collect::<Vec<_>>().join("."))
                    .unwrap_or_default();
                format!("{place}: {}", item.get("msg").map(plain).unwrap_or_default())
            })
            .collect::<Vec<_>>()
            .join("; "),
        other => other.to_string(),
    }
}

/// A JSON value as text, a text without its quotes.
pub fn plain(value: &Value) -> String {
    match value {
        Value::String(text) => text.clone(),
        Value::Null => "-".to_string(),
        other => other.to_string(),
    }
}

impl Server {
    /// `TRADING_SERVER_URL`, or this machine on `TRADING_PORT` (80 by default). Only this machine: the tools
    /// read and move an account, they are not a way to call other hosts.
    pub fn from_env() -> Result<Server, String> {
        let given = std::env::var("TRADING_SERVER_URL").unwrap_or_default();
        let base = if given.trim().is_empty() {
            let port = std::env::var("TRADING_PORT").ok().and_then(|p| p.trim().parse::<u16>().ok()).unwrap_or(80);
            if port == 80 { "http://127.0.0.1".to_string() } else { format!("http://127.0.0.1:{port}") }
        } else {
            given.trim().trim_end_matches('/').to_string()
        };
        let refused = || "TRADING_SERVER_URL harus http:// ke komputer ini (127.0.0.1 atau localhost)".to_string();
        let authority = base.strip_prefix("http://").ok_or_else(refused)?.split('/').next().unwrap_or("");
        let host = match authority.strip_prefix('[') {
            Some(rest) => rest.split(']').next().unwrap_or(""),
            None => authority.split(':').next().unwrap_or(""),
        };
        if matches!(host, "127.0.0.1" | "localhost" | "::1") { Ok(Server { base }) } else { Err(refused()) }
    }

    pub fn get(&self, path: &str, timeout_s: u64) -> Result<Value, Fail> {
        let response = agent(timeout_s).get(format!("{}{path}", self.base)).header("Accept", "application/json").call();
        self.read(response, timeout_s)
    }

    pub fn post(&self, path: &str, body: &Value, timeout_s: u64) -> Result<Value, Fail> {
        let response = agent(timeout_s)
            .post(format!("{}{path}", self.base))
            .header("Accept", "application/json")
            .header("Content-Type", "application/json")
            .send(body.to_string());
        self.read(response, timeout_s)
    }

    fn read(
        &self,
        response: Result<ureq::http::Response<ureq::Body>, ureq::Error>,
        timeout_s: u64,
    ) -> Result<Value, Fail> {
        let mut response = response.map_err(|e| self.down(e, timeout_s))?;
        let status = response.status().as_u16();
        let text = response
            .body_mut()
            .with_config()
            .limit(BODY_LIMIT)
            .read_to_string()
            .map_err(|e| self.down(e, timeout_s))?;
        let body: Value =
            serde_json::from_str(&text).unwrap_or_else(|_| Value::String(text.chars().take(300).collect()));
        if (200..300).contains(&status) {
            return Ok(body);
        }
        let detail = match body {
            Value::Object(mut map) if map.contains_key("detail") => map.remove("detail").unwrap_or(Value::Null),
            other => other,
        };
        Err(Fail::Http { status, detail })
    }

    fn down(&self, error: ureq::Error, timeout_s: u64) -> Fail {
        let why = match error {
            ureq::Error::Timeout(_) => format!("tidak menjawab dalam {timeout_s} detik"),
            other => other.to_string(),
        };
        Fail::Down(format!("Server trading di {} tidak menjawab ({why}). Jalankan: python main.py trading", self.base))
    }
}

fn agent(timeout_s: u64) -> ureq::Agent {
    ureq::Agent::config_builder()
        .timeout_global(Some(Duration::from_secs(timeout_s)))
        .timeout_connect(Some(Duration::from_secs(CONNECT_TIMEOUT_S)))
        .http_status_as_error(false)
        .build()
        .into()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn details_read_as_one_sentence() {
        assert_eq!(detail_text(&json!("Posisi 7 tidak terbuka.")), "Posisi 7 tidak terbuka.");
        assert_eq!(
            detail_text(&json!({"problems": ["Volume harus lebih dari nol.", "Arah salah."]})),
            "Volume harus lebih dari nol. Arah salah."
        );
        assert_eq!(
            detail_text(&json!([{"loc": ["body", "volume"], "msg": "must be > 0"}])),
            "body.volume: must be > 0"
        );
    }
}
