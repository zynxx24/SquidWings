//! Python's `urllib.parse` for the parts ported code calls: `urlsplit` (with its IPv6, IPvFuture and
//! NFKC checks, raising `ValueError` as an `Err`), `urlunsplit`, `parse_qsl`, `unquote_plus`, `quote_plus`
//! and `urlencode`, as Python 3.14 writes them.

use crate::pytext;
use unicode_normalization::UnicodeNormalization;

/// `ipaddress.IPv4Address(text)` succeeds.
pub(crate) fn ipv4(text: &str) -> bool {
    if text.contains('/') || text.is_empty() {
        return false;
    }
    let octets: Vec<&str> = text.split('.').collect();
    octets.len() == 4
        && octets.iter().all(|o| {
            !o.is_empty()
                && o.len() <= 3
                && o.bytes().all(|b| b.is_ascii_digit())
                && (*o == "0" || !o.starts_with('0'))
                && o.parse::<u32>().is_ok_and(|v| v <= 255)
        })
}

/// `ipaddress.IPv6Address(text)` succeeds.
pub(crate) fn ipv6(text: &str) -> bool {
    if text.contains('/') {
        return false;
    }
    let addr = match text.split_once('%') {
        Some((addr, scope)) => {
            if scope.is_empty() || scope.contains('%') {
                return false;
            }
            addr
        }
        None => text,
    };
    if addr.is_empty() || addr.chars().count() > 45 {
        return false;
    }
    let mut parts: Vec<String> = addr.splitn(10, ':').map(str::to_string).collect();
    if parts.len() < 3 {
        return false;
    }
    if parts.last().is_some_and(|p| p.contains('.')) {
        let last = parts.pop().unwrap_or_default();
        if !ipv4(&last) {
            return false;
        }
        parts.push("0".to_string());
        parts.push("0".to_string());
    }
    if parts.len() > 9 {
        return false;
    }
    let mut skip = None;
    for (i, part) in parts.iter().enumerate().take(parts.len() - 1).skip(1) {
        if part.is_empty() {
            if skip.is_some() {
                return false;
            }
            skip = Some(i);
        }
    }
    let (hi, lo) = match skip {
        Some(skip) => {
            let mut hi = skip;
            let mut lo = parts.len() - skip - 1;
            if parts[0].is_empty() {
                hi -= 1;
                if hi != 0 {
                    return false;
                }
            }
            if parts[parts.len() - 1].is_empty() {
                lo -= 1;
                if lo != 0 {
                    return false;
                }
            }
            if 8 < hi + lo + 1 {
                return false;
            }
            (hi, lo)
        }
        None => {
            if parts.len() != 8 || parts[0].is_empty() || parts[7].is_empty() {
                return false;
            }
            (8, 0)
        }
    };
    let hextet = |h: &String| !h.is_empty() && h.len() <= 4 && h.bytes().all(|b| b.is_ascii_hexdigit());
    parts[..hi].iter().all(hextet) && parts[parts.len() - lo..].iter().all(hextet)
}

pub(crate) fn check_bracketed_host(hostname: &str) -> Result<(), String> {
    if let Some(rest) = hostname.strip_prefix('v') {
        let hex = rest.bytes().take_while(|b| b.is_ascii_hexdigit()).count();
        let after = &rest[hex..];
        let ok = hex > 0 && after.starts_with('.') && after.len() > 1 && !after[1..].contains('\n');
        return if ok { Ok(()) } else { Err("IPvFuture address is invalid".into()) };
    }
    if ipv4(hostname) {
        return Err("An IPv4 address cannot be in brackets".into());
    }
    if ipv6(hostname) {
        return Ok(());
    }
    Err(format!("{} does not appear to be an IPv4 or IPv6 address", pytext::repr(hostname)))
}

pub(crate) fn check_bracketed_netloc(netloc: &str) -> Result<(), String> {
    let hostport = netloc.rsplit_once('@').map_or(netloc, |(_, h)| h);
    let hostname = match hostport.split_once('[') {
        Some((before, bracketed)) => {
            if !before.is_empty() {
                return Err("Invalid IPv6 URL".into());
            }
            let (host, port) = bracketed.split_once(']').unwrap_or((bracketed, ""));
            if !port.is_empty() && !port.starts_with(':') {
                return Err("Invalid IPv6 URL".into());
            }
            host
        }
        None => hostport.split_once(':').map_or(hostport, |(h, _)| h),
    };
    check_bracketed_host(hostname)
}

pub(crate) fn check_netloc(netloc: &str) -> Result<(), String> {
    if netloc.is_empty() || netloc.is_ascii() {
        return Ok(());
    }
    let n: String = netloc.chars().filter(|c| !"@:#?".contains(*c)).collect();
    let normal: String = n.nfkc().collect();
    if n == normal {
        return Ok(());
    }
    if normal.contains(['/', '?', '#', '@', ':']) {
        return Err(format!("netloc '{netloc}' contains invalid characters under NFKC normalization"));
    }
    Ok(())
}

/// `urlsplit(url)`'s five parts.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Split {
    pub scheme: String,
    pub netloc: String,
    pub path: String,
    pub query: String,
    pub fragment: String,
}

/// `urllib.parse.urlsplit(url)`; `Err` carries the `ValueError` message.
pub fn urlsplit(url: &str) -> Result<Split, String> {
    let url = url.trim_start_matches(|c: char| (c as u32) <= 0x20);
    let url: String = url.chars().filter(|c| !matches!(c, '\t' | '\r' | '\n')).collect();
    let mut out = Split::default();
    let mut rest = url.as_str();
    if let Some(i) = rest.find(':')
        && i > 0
        && rest.as_bytes()[0].is_ascii_alphabetic()
        && rest[..i].chars().all(|c| c.is_ascii_alphanumeric() || "+-.".contains(c))
    {
        out.scheme = rest[..i].to_ascii_lowercase();
        rest = &rest[i + 1..];
    }
    if let Some(after) = rest.strip_prefix("//") {
        let end = after.find(['/', '?', '#']).unwrap_or(after.len());
        let loc = &after[..end];
        rest = &after[end..];
        let (open, close) = (loc.contains('['), loc.contains(']'));
        if open != close {
            return Err("Invalid IPv6 URL".into());
        }
        if open && close {
            check_bracketed_netloc(loc)?;
        }
        out.netloc = loc.to_string();
    }
    if let Some((before, fragment)) = rest.split_once('#') {
        out.fragment = fragment.to_string();
        rest = before;
    }
    if let Some((before, query)) = rest.split_once('?') {
        out.query = query.to_string();
        rest = before;
    }
    check_netloc(&out.netloc)?;
    out.path = rest.to_string();
    Ok(out)
}

const USES_NETLOC: [&str; 27] = [
    "",
    "ftp",
    "http",
    "gopher",
    "nntp",
    "telnet",
    "imap",
    "wais",
    "file",
    "mms",
    "https",
    "shttp",
    "snews",
    "prospero",
    "rtsp",
    "rtsps",
    "rtspu",
    "rsync",
    "svn",
    "svn+ssh",
    "sftp",
    "nfs",
    "git",
    "git+ssh",
    "ws",
    "wss",
    "itms-services",
];

/// `urllib.parse.urlunsplit(parts)`.
pub fn urlunsplit(parts: &Split) -> String {
    let netloc = if !parts.netloc.is_empty() {
        Some(parts.netloc.as_str())
    } else if !parts.scheme.is_empty()
        && USES_NETLOC.contains(&parts.scheme.as_str())
        && (parts.path.is_empty() || parts.path.starts_with('/'))
    {
        Some("")
    } else {
        None
    };
    let mut url = parts.path.clone();
    match netloc {
        Some(netloc) => {
            if !url.is_empty() && !url.starts_with('/') {
                url.insert(0, '/');
            }
            url = format!("//{netloc}{url}");
        }
        None if url.starts_with("//") => url = format!("//{url}"),
        None => {}
    }
    if !parts.scheme.is_empty() {
        url = format!("{}:{url}", parts.scheme);
    }
    if !parts.query.is_empty() {
        url = format!("{url}?{}", parts.query);
    }
    if !parts.fragment.is_empty() {
        url = format!("{url}#{}", parts.fragment);
    }
    url
}

/// `_unquote_impl` over one run of ASCII text: `%XX` as bytes, anything else kept.
fn unquote_bytes(text: &str, out: &mut Vec<u8>) {
    let mut bits = text.split('%');
    out.extend_from_slice(bits.next().unwrap_or("").as_bytes());
    for item in bits {
        let b = item.as_bytes();
        match (b.first(), b.get(1)) {
            (Some(h), Some(l)) if h.is_ascii_hexdigit() && l.is_ascii_hexdigit() => {
                let hex = |c: u8| (c as char).to_digit(16).unwrap_or(0) as u8;
                out.push(hex(*h) * 16 + hex(*l));
                out.extend_from_slice(&b[2..]);
            }
            _ => {
                out.push(b'%');
                out.extend_from_slice(b);
            }
        }
    }
}

/// `urllib.parse.unquote(text)` (UTF-8, errors replaced): ASCII runs unquoted, other characters kept.
pub fn unquote(text: &str) -> String {
    if !text.contains('%') {
        return text.to_string();
    }
    let mut out = String::with_capacity(text.len());
    let mut run_start = None;
    let flush = |out: &mut String, run: &str| {
        let mut bytes = Vec::with_capacity(run.len());
        unquote_bytes(run, &mut bytes);
        out.push_str(&String::from_utf8_lossy(&bytes));
    };
    for (i, c) in text.char_indices() {
        if c.is_ascii() {
            run_start.get_or_insert(i);
        } else {
            if let Some(start) = run_start.take() {
                flush(&mut out, &text[start..i]);
            }
            out.push(c);
        }
    }
    if let Some(start) = run_start {
        flush(&mut out, &text[start..]);
    }
    out
}

/// `urllib.parse.unquote_plus(text)`.
pub fn unquote_plus(text: &str) -> String {
    unquote(&text.replace('+', " "))
}

/// `urllib.parse.quote_plus(text, safe="")`.
pub fn quote_plus(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for byte in text.bytes() {
        match byte {
            b' ' => out.push('+'),
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'_' | b'.' | b'-' | b'~' => out.push(byte as char),
            _ => {
                const HEX: &[u8; 16] = b"0123456789ABCDEF";
                out.push('%');
                out.push(HEX[(byte >> 4) as usize] as char);
                out.push(HEX[(byte & 15) as usize] as char);
            }
        }
    }
    out
}

/// `urllib.parse.parse_qsl(query, keep_blank_values)`.
pub fn parse_qsl(query: &str, keep_blank_values: bool) -> Vec<(String, String)> {
    let mut out = Vec::new();
    if query.is_empty() {
        return out;
    }
    for piece in query.split('&') {
        if piece.is_empty() {
            continue;
        }
        let (name, value) = piece.split_once('=').unwrap_or((piece, ""));
        if !value.is_empty() || keep_blank_values {
            out.push((unquote_plus(name), unquote_plus(value)));
        }
    }
    out
}

/// `urllib.parse.urlencode(pairs)`.
pub fn urlencode(pairs: &[(String, String)]) -> String {
    pairs.iter().map(|(k, v)| format!("{}={}", quote_plus(k), quote_plus(v))).collect::<Vec<_>>().join("&")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn urllib_like_python() {
        let s = urlsplit(" \thttp://a.b:80/p?x=1&utm_source=y#f").expect("valid");
        assert_eq!((s.scheme.as_str(), s.netloc.as_str(), s.path.as_str()), ("http", "a.b:80", "/p"));
        assert_eq!((s.query.as_str(), s.fragment.as_str()), ("x=1&utm_source=y", "f"));
        assert_eq!(urlunsplit(&s), "http://a.b:80/p?x=1&utm_source=y#f");
        assert_eq!(urlsplit("http://[1.2.3.4]/").unwrap_err(), "An IPv4 address cannot be in brackets");
        assert_eq!(urlsplit("http://[::1/").unwrap_err(), "Invalid IPv6 URL");
        assert_eq!(
            parse_qsl("a=1&&b&c=%2F+x&d=%zz%C3", true),
            vec![
                ("a".into(), "1".into()),
                ("b".into(), "".into()),
                ("c".into(), "/ x".into()),
                ("d".into(), "%zz\u{FFFD}".into())
            ]
        );
        assert_eq!(urlencode(&[("a b".into(), "é/".into())]), "a+b=%C3%A9%2F");
        assert_eq!(urlunsplit(&urlsplit("file:/x").expect("valid")), "file:///x");
        assert!(ipv6("::1") && ipv6("fe80::1%eth0") && ipv6("::ffff:1.2.3.4") && !ipv6("1::2::3"));
    }
}
