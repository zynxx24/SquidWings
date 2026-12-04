//! Links as markdown-it-py writes them: `normalizeLink`, `normalizeLinkText` and `validateLink`, over the
//! `mdurl` package (parse, encode, decode, format) and Python's `punycode` codec.

use crate::pytext;

/// mdurl's `URL`; an empty string stands for None, which every reader treats the same.
#[derive(Default)]
struct Url {
    protocol: String,
    slashes: bool,
    auth: String,
    port: String,
    hostname: String,
    hash: String,
    search: String,
    pathname: String,
}

/// `[a-z0-9.+-]` with IGNORECASE, as `re` reads it: also U+0130, U+0131, U+017F and U+212A.
fn is_protocol_char(c: char) -> bool {
    c.is_ascii_alphanumeric() || matches!(c, '.' | '+' | '-' | '\u{130}' | '\u{131}' | '\u{17f}' | '\u{212a}')
}

fn is_hostname_part_char(c: char) -> bool {
    c.is_ascii_alphanumeric() || matches!(c, '+' | '_' | '-')
}

/// `^[+a-z0-9A-Z_-]{0,63}$`.
fn is_hostname_part(part: &[char]) -> bool {
    part.len() <= 63 && part.iter().all(|&c| is_hostname_part_char(c))
}

/// mdurl's NON_HOST_CHARS: `% / ? ; #`, then AUTO_ESCAPE (`'`, UNWISE and DELIMS).
const NON_HOST_CHARS: [char; 20] =
    ['%', '/', '?', ';', '#', '\'', '{', '}', '|', '\\', '^', '`', '<', '>', '"', '`', ' ', '\r', '\n', '\t'];

fn is_slashed_protocol(proto: &str) -> bool {
    matches!(proto, "http" | "https" | "ftp" | "gopher" | "file" | "http:" | "https:" | "ftp:" | "gopher:" | "file:")
}

fn is_hostless_protocol(proto: &str) -> bool {
    matches!(proto, "javascript" | "javascript:")
}

fn find(chars: &[char], c: char) -> Option<usize> {
    chars.iter().position(|&x| x == c)
}

fn text(chars: &[char]) -> String {
    chars.iter().collect()
}

/// `mdurl.parse(url, slashes_denote_host=True)`.
fn parse(url: &str) -> Url {
    let mut out = Url::default();
    let stripped: Vec<char> = pytext::strip(url).chars().collect();
    let mut rest: &[char] = &stripped;
    let mut proto = String::new();
    let mut lower_proto = String::new();
    let run = rest.iter().take_while(|&&c| is_protocol_char(c)).count();
    if run > 0 && rest.get(run) == Some(&':') {
        proto = text(&rest[..=run]);
        lower_proto = pytext::lower(&proto);
        out.protocol = proto.clone();
        rest = &rest[run + 1..];
    }
    let slashes = rest.starts_with(&['/', '/']);
    if slashes && (proto.is_empty() || !is_hostless_protocol(&proto)) {
        rest = &rest[2..];
        out.slashes = true;
    }
    // The host, with what follows kept as owned text: a bad label puts part of the host back in front of it.
    let mut tail: Vec<char> = rest.to_vec();
    if !is_hostless_protocol(&proto) && (slashes || (!proto.is_empty() && !is_slashed_protocol(&proto))) {
        let host_end = ['/', '?', '#'].iter().filter_map(|&c| find(&tail, c)).min();
        let at_sign = match host_end {
            None => tail.iter().rposition(|&c| c == '@'),
            Some(end) => tail[..(end + 1).min(tail.len())].iter().rposition(|&c| c == '@'),
        };
        if let Some(at) = at_sign {
            out.auth = text(&tail[..at]);
            tail.drain(..=at);
        }
        let mut host_end = NON_HOST_CHARS.iter().filter_map(|&c| find(&tail, c)).min().unwrap_or(tail.len());
        if host_end > 0 && tail[host_end - 1] == ':' {
            host_end -= 1;
        }
        let mut host: Vec<char> = tail.drain(..host_end).collect();
        // parse_host: a port is the last ':' when only ASCII digits follow it.
        if let Some(colon) = host.iter().rposition(|&c| c == ':')
            && host[colon + 1..].iter().all(|c| c.is_ascii_digit())
        {
            if colon + 1 < host.len() {
                out.port = text(&host[colon + 1..]);
            }
            host.truncate(colon);
        }
        let mut hostname = host;
        let ipv6 = hostname.first() == Some(&'[') && hostname.last() == Some(&']');
        if !ipv6 {
            let parts: Vec<&[char]> = hostname.split(|&c| c == '.').collect();
            let mut replaced: Option<(Vec<char>, Vec<char>)> = None;
            for (i, part) in parts.iter().enumerate() {
                if part.is_empty() || is_hostname_part(part) {
                    continue;
                }
                let ascii: Vec<char> = part.iter().map(|&c| if (c as u32) > 127 { 'x' } else { c }).collect();
                if is_hostname_part(&ascii) {
                    continue;
                }
                let lead = part.iter().take_while(|&&c| is_hostname_part_char(c)).count().min(63);
                let mut valid: Vec<&[char]> = parts[..i].to_vec();
                valid.push(&part[..lead]);
                let mut not_host: Vec<&[char]> = vec![&part[lead..]];
                not_host.extend_from_slice(&parts[i + 1..]);
                let mut new_tail = not_host.join(&'.');
                new_tail.extend_from_slice(&tail);
                replaced = Some((valid.join(&'.'), new_tail));
                break;
            }
            if let Some((name, new_tail)) = replaced {
                hostname = name;
                tail = new_tail;
            }
        }
        if hostname.len() > 255 {
            hostname.clear();
        }
        if ipv6 && hostname.len() >= 2 {
            hostname = hostname[1..hostname.len() - 1].to_vec();
        }
        out.hostname = text(&hostname);
    }
    if let Some(at) = find(&tail, '#') {
        out.hash = text(&tail[at..]);
        tail.truncate(at);
    }
    if let Some(at) = find(&tail, '?') {
        out.search = text(&tail[at..]);
        tail.truncate(at);
    }
    out.pathname = text(&tail);
    // `if SLASHED_PROTOCOL[lower_proto] and hostname and not pathname: pathname = ""` changes nothing here.
    let _ = lower_proto;
    out
}

/// `mdurl.format`.
fn format(url: &Url) -> String {
    let mut out = String::new();
    out.push_str(&url.protocol);
    if url.slashes {
        out.push_str("//");
    }
    if !url.auth.is_empty() {
        out.push_str(&url.auth);
        out.push('@');
    }
    if url.hostname.contains(':') {
        out.push('[');
        out.push_str(&url.hostname);
        out.push(']');
    } else {
        out.push_str(&url.hostname);
    }
    if !url.port.is_empty() {
        out.push(':');
        out.push_str(&url.port);
    }
    out.push_str(&url.pathname);
    out.push_str(&url.search);
    out.push_str(&url.hash);
    out
}

const ENCODE_DEFAULT_CHARS: &str = ";/?:@&=+$,-_.!~*'()#";

fn push_percent(out: &mut String, byte: u8) {
    const HEX: &[u8; 16] = b"0123456789ABCDEF";
    out.push('%');
    out.push(HEX[(byte >> 4) as usize] as char);
    out.push(HEX[(byte & 15) as usize] as char);
}

/// `mdurl.encode(text)`: everything but letters, digits and the default characters percent-encoded as
/// UTF-8, and `%XX` already there kept.
fn encode(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let mut out = String::with_capacity(text.len() + 8);
    let mut i = 0;
    while i < chars.len() {
        let c = chars[i];
        if c == '%' && i + 2 < chars.len() && chars[i + 1].is_ascii_hexdigit() && chars[i + 2].is_ascii_hexdigit() {
            out.extend(&chars[i..i + 3]);
            i += 3;
            continue;
        }
        if c.is_ascii() {
            if c.is_ascii_alphanumeric() || ENCODE_DEFAULT_CHARS.contains(c) {
                out.push(c);
            } else {
                push_percent(&mut out, c as u8);
            }
        } else {
            let mut buf = [0u8; 4];
            for &b in c.encode_utf8(&mut buf).as_bytes() {
                push_percent(&mut out, b);
            }
        }
        i += 1;
    }
    out
}

/// `mdurl.decode(text, ";/?:@&=+$,#%")`: runs of `%XX` decoded as UTF-8, the excluded characters kept
/// encoded (in capitals), broken sequences as U+FFFD.
fn decode(text: &str) -> String {
    const EXCLUDE: &str = ";/?:@&=+$,#%";
    let chars: Vec<char> = text.chars().collect();
    let hex = |i: usize| -> Option<u8> {
        let hi = chars.get(i)?.to_digit(16)?;
        let lo = chars.get(i + 1)?.to_digit(16)?;
        if chars[i].is_ascii() && chars[i + 1].is_ascii() { Some((hi * 16 + lo) as u8) } else { None }
    };
    let mut out = String::with_capacity(text.len());
    let mut i = 0;
    while i < chars.len() {
        if chars[i] != '%' || hex(i + 1).is_none() {
            out.push(chars[i]);
            i += 1;
            continue;
        }
        let mut bytes = Vec::new();
        while i < chars.len() && chars[i] == '%' {
            match hex(i + 1) {
                Some(b) => bytes.push(b),
                None => break,
            }
            i += 3;
        }
        decode_run(&bytes, EXCLUDE, &mut out);
    }
    out
}

/// `repl_func_with_cache` over one run of bytes.
fn decode_run(bytes: &[u8], exclude: &str, out: &mut String) {
    let mut i = 0;
    let n = bytes.len();
    while i < n {
        let b1 = bytes[i];
        if b1 < 0x80 {
            if exclude.contains(b1 as char) {
                push_percent(out, b1);
            } else {
                out.push(b1 as char);
            }
            i += 1;
            continue;
        }
        // The lead byte's mask picks the width; the mask checks exclude each other, so a broken sequence
        // falls through to one U+FFFD for the lead byte.
        let width = if b1 & 0xE0 == 0xC0 && i + 1 < n {
            2
        } else if b1 & 0xF0 == 0xE0 && i + 2 < n {
            3
        } else if b1 & 0xF8 == 0xF0 && i + 3 < n {
            4
        } else {
            0
        };
        if width > 0 && bytes[i + 1..i + width].iter().all(|b| b & 0xC0 == 0x80) {
            match std::str::from_utf8(&bytes[i..i + width]) {
                Ok(s) => out.push_str(s),
                Err(_) => (0..width).for_each(|_| out.push('\u{FFFD}')),
            }
            i += width;
        } else {
            out.push('\u{FFFD}');
            i += 1;
        }
    }
}

// ── Python's punycode codec ────────────────────────────────────────────────────────────────────────

fn threshold(j: u128, bias: u128) -> u128 {
    let res = (36 * (j + 1)) as i128 - bias as i128;
    res.clamp(1, 26) as u128
}

fn adapt(delta: u128, first: bool, numchars: u128) -> u128 {
    let mut delta = if first { delta / 700 } else { delta / 2 };
    delta += delta / numchars;
    let mut divisions = 0;
    while delta > 455 {
        delta /= 35;
        divisions += 36;
    }
    divisions + (36 * delta / (delta + 38))
}

/// `codecs.encode(text, "punycode")`.
fn punycode_encode(text: &[char]) -> String {
    const DIGITS: &[u8; 36] = b"abcdefghijklmnopqrstuvwxyz0123456789";
    let base: String = text.iter().filter(|c| (**c as u32) < 128).collect();
    let mut extended: Vec<char> = text.iter().copied().filter(|c| (*c as u32) >= 128).collect();
    extended.sort_unstable();
    extended.dedup();
    // insertion_unsort, in signed numbers as Python's ints are
    let mut deltas: Vec<i128> = Vec::new();
    let mut oldchar = 0x80i128;
    let mut oldindex: i128 = -1;
    for &c in &extended {
        let ch = c as i128;
        let curlen = text.iter().filter(|x| (**x as i128) < ch).count() as i128;
        let mut delta = (curlen + 1) * (ch - oldchar);
        let mut index: i128 = -1;
        let mut pos: usize = 0;
        let mut started = false;
        loop {
            // selective_find: the next occurrence of c, counting the characters below it on the way
            let mut found = false;
            loop {
                if started {
                    pos += 1;
                } else {
                    started = true;
                }
                if pos >= text.len() {
                    break;
                }
                let x = text[pos];
                if x == c {
                    index += 1;
                    found = true;
                    break;
                } else if x < c {
                    index += 1;
                }
            }
            if !found {
                break;
            }
            delta += index - oldindex;
            deltas.push(delta - 1);
            oldindex = index;
            delta = 0;
        }
        oldchar = ch;
    }
    let mut result = String::new();
    let mut bias = 72u128;
    let baselen = base.chars().count() as u128;
    for (points, &delta) in deltas.iter().enumerate() {
        let delta = delta.max(0) as u128;
        let mut n = delta;
        let mut j = 0u128;
        loop {
            let t = threshold(j, bias);
            if n < t {
                result.push(DIGITS[n as usize] as char);
                break;
            }
            result.push(DIGITS[(t + (n - t) % (36 - t)) as usize] as char);
            n = (n - t) / (36 - t);
            j += 1;
        }
        bias = adapt(delta, points == 0, baselen + points as u128 + 1);
    }
    if base.is_empty() { result } else { format!("{base}-{result}") }
}

/// `codecs.decode(text, "punycode")` (strict). None where Python raises.
fn punycode_decode(text: &str) -> Option<String> {
    if !text.is_ascii() {
        return None;
    }
    let bytes = text.as_bytes();
    let (mut base, extended): (Vec<char>, Vec<u8>) = match bytes.iter().rposition(|&b| b == b'-') {
        None => (Vec::new(), bytes.to_ascii_uppercase()),
        Some(pos) => (text[..pos].chars().collect(), bytes[pos + 1..].to_ascii_uppercase()),
    };
    let mut ch = 0x80u128;
    let mut pos = u128::MAX; // -1, wrapped: the first `pos += delta + 1` brings it back
    let mut first_pos = true;
    let mut bias = 72u128;
    let mut extpos = 0usize;
    while extpos < extended.len() {
        // decode_generalized_number
        let mut result = 0u128;
        let mut w = 1u128;
        let mut j = 0u128;
        let mut at = extpos;
        let delta = loop {
            let c = *extended.get(at)?;
            at += 1;
            let digit = match c {
                b'A'..=b'Z' => (c - b'A') as u128,
                b'0'..=b'9' => (c - 22) as u128,
                _ => return None,
            };
            let t = threshold(j, bias);
            result = result.saturating_add(digit.saturating_mul(w));
            if digit < t {
                break result;
            }
            w = w.saturating_mul(36 - t);
            j += 1;
        };
        pos = if first_pos { delta } else { pos.saturating_add(delta).saturating_add(1) };
        first_pos = false;
        let len = base.len() as u128 + 1;
        ch = ch.saturating_add(pos / len);
        if ch > 0x10FFFF {
            return None;
        }
        pos %= len;
        // A surrogate cannot be kept in a Rust string; Python would keep it.
        base.insert(pos as usize, char::from_u32(ch as u32).unwrap_or('\u{FFFD}'));
        bias = adapt(delta, extpos == 0, base.len() as u128);
        extpos = at;
    }
    Some(base.into_iter().collect())
}

fn is_label_separator(c: char) -> bool {
    matches!(c, '.' | '\u{3002}' | '\u{FF0E}' | '\u{FF61}')
}

/// `_punycode.map_domain`: text before the first '@' kept, only the part after it mapped (any later
/// '@' part is dropped, as markdown-it-py does), labels split on the four dots and joined with '.'.
fn map_domain(text: &str, mut f: impl FnMut(&str) -> Option<String>) -> Option<String> {
    let parts: Vec<&str> = text.split('@').collect();
    let (prefix, domain) = if parts.len() > 1 { (format!("{}@", parts[0]), parts[1]) } else { (String::new(), text) };
    let mut labels = Vec::new();
    for label in domain.split(is_label_separator) {
        labels.push(f(label)?);
    }
    Some(prefix + &labels.join("."))
}

fn to_ascii(text: &str) -> String {
    map_domain(text, |label| {
        Some(if label.chars().any(|c| (c as u32) > 0x7E) {
            let chars: Vec<char> = label.chars().collect();
            format!("xn--{}", punycode_encode(&chars))
        } else {
            label.to_string()
        })
    })
    .unwrap_or_else(|| text.to_string())
}

fn to_unicode(text: &str) -> Option<String> {
    map_domain(text, |label| match label.strip_prefix("xn--") {
        Some(rest) => punycode_decode(&pytext::lower(rest)),
        None => Some(label.to_string()),
    })
}

fn recode_host(protocol: &str) -> bool {
    matches!(protocol, "" | "http:" | "https:" | "mailto:")
}

/// `normalizeLink`: the URL encoded, an international host in punycode.
pub fn normalize_link(url: &str) -> String {
    let mut parsed = parse(url);
    if !parsed.hostname.is_empty() && recode_host(&parsed.protocol) {
        parsed.hostname = to_ascii(&parsed.hostname);
    }
    if !parsed.hostname.contains(':') {
        return encode(&format(&parsed));
    }
    let encoded = Url {
        protocol: encode(&parsed.protocol),
        slashes: parsed.slashes,
        auth: encode(&parsed.auth),
        port: parsed.port.clone(),
        hostname: encode(&parsed.hostname),
        hash: encode(&parsed.hash),
        search: encode(&parsed.search),
        pathname: encode(&parsed.pathname),
    };
    format(&encoded)
}

/// `normalizeLinkText`: the URL as a person reads it.
pub fn normalize_link_text(url: &str) -> String {
    let mut parsed = parse(url);
    if !parsed.hostname.is_empty()
        && recode_host(&parsed.protocol)
        && let Some(host) = to_unicode(&parsed.hostname)
    {
        parsed.hostname = host;
    }
    decode(&format(&parsed))
}

/// `validateLink`: no `vbscript:`, `javascript:`, `file:` or `data:` other than a picture.
pub fn validate_link(url: &str) -> bool {
    let url = pytext::lower(pytext::strip(url));
    let bad = ["vbscript:", "javascript:", "file:", "data:"].iter().any(|p| url.starts_with(p));
    !bad || ["data:image/gif;", "data:image/png;", "data:image/jpeg;", "data:image/webp;"]
        .iter()
        .any(|p| url.starts_with(p))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn links_like_markdown_it_py() {
        assert_eq!(normalize_link("https://contoh.id/a b?x=é"), "https://contoh.id/a%20b?x=%C3%A9");
        assert_eq!(normalize_link("a%20b%zz"), "a%20b%25zz");
        assert_eq!(normalize_link("http://münchen.de/ü"), "http://xn--mnchen-3ya.de/%C3%BC");
        assert_eq!(normalize_link_text("http://xn--mnchen-3ya.de/%C3%BC%2f"), "http://münchen.de/ü%2F");
        assert_eq!(normalize_link("http://[::1]:80/a b"), "http://[::1]:80/a%20b");
        assert!(!validate_link(" JavaScript:alert(1)") && validate_link("data:image/png;base64,AA"));
        assert_eq!(punycode_encode(&"bücher".chars().collect::<Vec<_>>()), "bcher-kva");
        assert_eq!(punycode_decode("bcher-kva").as_deref(), Some("bücher"));
    }
}
