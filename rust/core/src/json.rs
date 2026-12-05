//! A JSON value as Python's `json` module reads and writes it, shared by the modules that take one from
//! Python or a model (telegram.rs, repair.rs, toolcall.rs) and hand one back.

use crate::pytext;

/// A value as `json.loads` gives it.
#[derive(Clone, Debug, PartialEq)]
pub enum Json {
    Null,
    Bool(bool),
    /// Python's int: the sign and the decimal digits, without leading zeros (zero is not negative).
    Int {
        negative: bool,
        digits: String,
    },
    Float(f64),
    Str(String),
    List(Vec<Json>),
    /// A dict: its keys once each, in the order they first came.
    Dict(Vec<(String, Json)>),
}

impl Json {
    /// An int from Python's `str(int)` or a JSON integer: an optional `-` and digits.
    pub fn int(text: &str) -> Json {
        let (negative, digits) = match text.strip_prefix('-') {
            Some(rest) => (true, rest),
            None => (false, text),
        };
        let digits = digits.trim_start_matches('0');
        if digits.is_empty() {
            Json::Int { negative: false, digits: "0".into() }
        } else {
            Json::Int { negative, digits: digits.into() }
        }
    }
}

/// `str(value)`.
pub fn py_str(value: &Json) -> String {
    match value {
        Json::Null => "None".into(),
        Json::Bool(b) => if *b { "True" } else { "False" }.into(),
        Json::Int { negative, digits } => format!("{}{digits}", if *negative { "-" } else { "" }),
        Json::Float(f) => pytext::float_repr(*f),
        Json::Str(s) => s.clone(),
        Json::List(_) | Json::Dict(_) => dumps(value, None),
    }
}

/// `json.dumps(value, ensure_ascii=False)`, with `indent` when given.
pub fn dumps(value: &Json, indent: Option<usize>) -> String {
    let mut out = String::new();
    write_json(value, indent, 0, &mut out);
    out
}

fn write_string(text: &str, out: &mut String) {
    out.push('"');
    for c in text.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{8}' => out.push_str("\\b"),
            '\u{c}' => out.push_str("\\f"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out.push('"');
}

fn write_json(value: &Json, indent: Option<usize>, level: usize, out: &mut String) {
    let newline = |out: &mut String, level: usize| {
        if let Some(width) = indent {
            out.push('\n');
            out.extend(std::iter::repeat_n(' ', width * level));
        }
    };
    let separator = if indent.is_some() { "," } else { ", " };
    match value {
        Json::Float(f) if f.is_nan() => out.push_str("NaN"),
        Json::Float(f) if f.is_infinite() => out.push_str(if *f > 0.0 { "Infinity" } else { "-Infinity" }),
        Json::Null => out.push_str("null"),
        Json::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
        Json::Str(s) => write_string(s, out),
        Json::Int { .. } | Json::Float(_) => out.push_str(&py_str(value)),
        Json::List(items) if items.is_empty() => out.push_str("[]"),
        Json::Dict(items) if items.is_empty() => out.push_str("{}"),
        Json::List(items) => {
            out.push('[');
            for (i, item) in items.iter().enumerate() {
                if i > 0 {
                    out.push_str(separator);
                }
                newline(out, level + 1);
                write_json(item, indent, level + 1, out);
            }
            newline(out, level);
            out.push(']');
        }
        Json::Dict(items) => {
            out.push('{');
            for (i, (key, item)) in items.iter().enumerate() {
                if i > 0 {
                    out.push_str(separator);
                }
                newline(out, level + 1);
                write_string(key, out);
                out.push_str(": ");
                write_json(item, indent, level + 1, out);
            }
            newline(out, level);
            out.push('}');
        }
    }
}
