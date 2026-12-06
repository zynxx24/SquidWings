//! The arguments the model sends, read the way it meant them (a number as text, a list as one string), with a
//! message it can act on when one is wrong.

use serde_json::{Map, Value};

pub struct Call {
    map: Map<String, Value>,
    /// Set by the harness, never by the model: the user said yes to `approved` in their last message.
    pub confirmed: bool,
    pub approved: String,
}

impl Call {
    pub fn new(mut map: Map<String, Value>) -> Call {
        let confirmed = matches!(map.remove("confirmed"), Some(Value::Bool(true)));
        let approved = match map.remove("approved") {
            Some(Value::String(action)) => action,
            _ => String::new(),
        };
        Call { map, confirmed, approved }
    }

    /// The argument was given (not missing, not null, not an empty text).
    pub fn has(&self, name: &str) -> bool {
        match self.map.get(name) {
            None | Some(Value::Null) => false,
            Some(Value::String(s)) => !s.trim().is_empty(),
            Some(_) => true,
        }
    }

    pub fn text(&self, name: &str) -> String {
        match self.map.get(name) {
            None | Some(Value::Null) => String::new(),
            Some(Value::String(s)) => s.trim().to_string(),
            Some(other) => other.to_string(),
        }
    }

    /// One of `allowed` (lower case), or `default` when not given.
    pub fn word(&self, name: &str, default: &str, allowed: &[&str]) -> Result<String, String> {
        let value = self.text(name).to_lowercase();
        let value = if value.is_empty() { default.to_string() } else { value };
        if allowed.contains(&value.as_str()) {
            Ok(value)
        } else {
            Err(format!("{name} harus salah satu dari: {}", allowed.join(", ")))
        }
    }

    pub fn symbol(&self, name: &str) -> Result<String, String> {
        let symbol = self.text(name).to_uppercase();
        if valid_symbol(&symbol) { Ok(symbol) } else { Err(format!("{name} harus simbol seperti XAUUSD atau EURUSD")) }
    }

    pub fn number(&self, name: &str) -> Result<Option<f64>, String> {
        let value = match self.map.get(name) {
            None | Some(Value::Null) => return Ok(None),
            Some(Value::String(s)) if s.trim().is_empty() => return Ok(None),
            Some(Value::String(s)) => s.trim().replace(',', ".").parse::<f64>().ok(),
            Some(Value::Number(n)) => n.as_f64(),
            Some(_) => None,
        };
        match value {
            Some(v) if v.is_finite() => Ok(Some(v)),
            _ => Err(format!("{name} harus angka")),
        }
    }

    /// A whole number, `default` when not given.
    pub fn whole(&self, name: &str, default: i64, low: i64, high: i64) -> Result<i64, String> {
        let value = match self.number(name)? {
            None => default,
            Some(v) if v.fract() != 0.0 => return Err(format!("{name} harus angka bulat")),
            Some(v) => v as i64,
        };
        if (low..=high).contains(&value) { Ok(value) } else { Err(format!("{name} harus antara {low} dan {high}")) }
    }

    pub fn flag(&self, name: &str) -> bool {
        match self.map.get(name) {
            Some(Value::Bool(b)) => *b,
            Some(Value::Number(n)) => n.as_f64().is_some_and(|v| v != 0.0),
            Some(Value::String(s)) => matches!(s.trim().to_lowercase().as_str(), "true" | "ya" | "yes" | "1"),
            _ => false,
        }
    }

    /// A list of words: a JSON array, or one text separated by commas or spaces.
    pub fn list(&self, name: &str) -> Vec<String> {
        let words: Vec<String> = match self.map.get(name) {
            Some(Value::Array(items)) => items.iter().filter_map(Value::as_str).map(str::to_string).collect(),
            Some(Value::String(s)) => s.split(|c: char| c == ',' || c.is_whitespace()).map(str::to_string).collect(),
            _ => Vec::new(),
        };
        words.iter().map(|w| w.trim().to_lowercase()).filter(|w| !w.is_empty()).collect()
    }

    pub fn object(&self, name: &str) -> Map<String, Value> {
        match self.map.get(name) {
            Some(Value::Object(map)) => map.clone(),
            _ => Map::new(),
        }
    }
}

/// What the trading server accepts as a symbol.
pub fn valid_symbol(symbol: &str) -> bool {
    !symbol.is_empty()
        && symbol.len() <= 32
        && symbol.chars().all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '-'))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn call(value: Value) -> Call {
        match value {
            Value::Object(map) => Call::new(map),
            _ => unreachable!(),
        }
    }

    #[test]
    fn loose_values_are_read_as_meant() {
        let c = call(json!({"volume": "0,01", "sl": 0, "sections": "account, positions", "fresh": "ya", "t": 7.0}));
        assert_eq!(c.number("volume"), Ok(Some(0.01)));
        assert_eq!(c.number("tp"), Ok(None));
        assert!(c.has("sl") && !c.has("tp"));
        assert_eq!(c.list("sections"), vec!["account", "positions"]);
        assert!(c.flag("fresh"));
        assert_eq!(c.whole("t", 0, 0, 10), Ok(7));
        assert!(c.whole("volume", 0, 0, 10).is_err());
    }

    #[test]
    fn only_the_harness_flags_reach_confirmed() {
        let c = call(json!({"confirmed": true, "approved": "order buy", "symbol": "xauusd"}));
        assert!(c.confirmed && c.approved == "order buy" && !c.has("confirmed"));
        assert_eq!(c.symbol("symbol"), Ok("XAUUSD".to_string()));
        assert!(!call(json!({"confirmed": "true"})).confirmed, "only a real true from the harness");
        assert!(call(json!({"symbol": "XAU/USD"})).symbol("symbol").is_err());
    }
}
