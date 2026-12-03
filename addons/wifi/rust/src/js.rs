//! The router's pages carry their data as JavaScript: `new stX("a","b",...)` calls and `var name = '...';`.
//! These read them without running any script.

/// A JavaScript string body with its escapes resolved. `\xHH` is a byte, so a UTF-8 name escaped byte by
/// byte comes back whole.
pub fn unescape(raw: &str) -> String {
    let mut out: Vec<u8> = Vec::with_capacity(raw.len());
    let mut chars = raw.chars();
    while let Some(c) = chars.next() {
        if c != '\\' {
            let mut buf = [0u8; 4];
            out.extend_from_slice(c.encode_utf8(&mut buf).as_bytes());
            continue;
        }
        match chars.next() {
            Some('x') => {
                let hex: String = chars.by_ref().take(2).collect();
                match u8::from_str_radix(&hex, 16) {
                    Ok(b) => out.push(b),
                    Err(_) => out.extend_from_slice(format!("\\x{hex}").as_bytes()),
                }
            }
            Some('u') => {
                let hex: String = chars.by_ref().take(4).collect();
                let ch = u32::from_str_radix(&hex, 16)
                    .ok()
                    .and_then(char::from_u32)
                    .unwrap_or('\u{fffd}');
                let mut buf = [0u8; 4];
                out.extend_from_slice(ch.encode_utf8(&mut buf).as_bytes());
            }
            Some('n') => out.push(b'\n'),
            Some('t') => out.push(b'\t'),
            Some('r') => out.push(b'\r'),
            Some(other) => {
                let mut buf = [0u8; 4];
                out.extend_from_slice(other.encode_utf8(&mut buf).as_bytes());
            }
            None => out.push(b'\\'),
        }
    }
    String::from_utf8_lossy(&out).into_owned()
}

/// The arguments of every `new <ctor>(...)` call whose arguments are all literals (strings or numbers).
/// Calls built from variables are page code, not data, and are skipped.
pub fn calls(text: &str, ctor: &str) -> Vec<Vec<String>> {
    let needle = format!("new {ctor}(");
    let mut out = Vec::new();
    let mut from = 0;
    while let Some(pos) = text[from..].find(&needle) {
        let start = from + pos + needle.len();
        match args(&text[start..]) {
            Some((list, used)) => {
                out.push(list);
                from = start + used;
            }
            None => from = start,
        }
    }
    out
}

fn args(s: &str) -> Option<(Vec<String>, usize)> {
    let b = s.as_bytes();
    let mut i = 0;
    let mut list = Vec::new();
    let skip_ws = |i: &mut usize| {
        while *i < b.len() && b[*i].is_ascii_whitespace() {
            *i += 1;
        }
    };
    loop {
        skip_ws(&mut i);
        let c = *b.get(i)?;
        if c == b')' && list.is_empty() {
            return Some((list, i + 1));
        }
        if c == b'"' || c == b'\'' {
            let start = i + 1;
            let mut j = start;
            while j < b.len() && b[j] != c {
                if b[j] == b'\\' {
                    j += 1;
                }
                j += 1;
            }
            if j >= b.len() {
                return None;
            }
            list.push(unescape(&s[start..j]));
            i = j + 1;
        } else {
            let start = i;
            while i < b.len() && b[i] != b',' && b[i] != b')' {
                i += 1;
            }
            let token = s[start..i].trim();
            let numeric = !token.is_empty()
                && token
                    .bytes()
                    .all(|c| c.is_ascii_digit() || c == b'-' || c == b'.');
            if !numeric {
                return None;
            }
            list.push(token.to_string());
        }
        skip_ws(&mut i);
        match b.get(i) {
            Some(b',') => i += 1,
            Some(b')') => return Some((list, i + 1)),
            _ => return None,
        }
    }
}

/// The first `var <name> = '<value>'` (either quote), unescaped.
pub fn var(text: &str, name: &str) -> Option<String> {
    let needle = format!("var {name}");
    let mut from = 0;
    while let Some(pos) = text[from..].find(&needle) {
        let rest = &text[from + pos + needle.len()..];
        from += pos + needle.len();
        let rest = rest.trim_start();
        let Some(rest) = rest.strip_prefix('=') else {
            continue;
        };
        let rest = rest.trim_start();
        let quote = rest.chars().next()?;
        if quote != '\'' && quote != '"' {
            continue;
        }
        let body = &rest[1..];
        let bytes = body.as_bytes();
        let mut j = 0;
        while j < bytes.len() && bytes[j] != quote as u8 {
            if bytes[j] == b'\\' {
                j += 1;
            }
            j += 1;
        }
        return (j <= bytes.len()).then(|| unescape(&body[..j.min(bytes.len())]));
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn escapes_and_utf8_bytes() {
        assert_eq!(unescape(r"Rumah\x205G"), "Rumah 5G");
        assert_eq!(unescape(r"\x2d65"), "-65");
        assert_eq!(unescape(r"caf\xc3\xa9"), "café");
        assert_eq!(unescape(r"aA\'b"), "aA'b");
    }

    #[test]
    fn reads_literal_calls_and_skips_code() {
        let text = r#"var a = new Array(new stX("d\x2e1","1",'x y',-3),new stX("d2","0","",4),null);
            new stX(domainValue, Tmp.IpAddr); new stXY("no")"#;
        let found = calls(text, "stX");
        assert_eq!(found.len(), 2);
        assert_eq!(found[0], vec!["d.1", "1", "x y", "-3"]);
        assert_eq!(found[1], vec!["d2", "0", "", "4"]);
        assert!(calls("new stX()", "stX")[0].is_empty());
    }

    #[test]
    fn reads_vars() {
        let text = "var cpuUsed = '3%';\nvar dev_uptime='243480';\nvar x = foo();";
        assert_eq!(var(text, "cpuUsed").as_deref(), Some("3%"));
        assert_eq!(var(text, "dev_uptime").as_deref(), Some("243480"));
        assert_eq!(var(text, "x"), None);
        assert_eq!(var(text, "missing"), None);
    }
}
