//! What the no-code editor may change in an HTML, CSS, JSON or React video project, and the patch
//! that changes it (addons/studio/code_projects.py): sqengine.c's mode_blocks and mode_patch, byte
//! for byte, so the keys, spans and refusals are the ones the editor already knows.
//!
//!   text   the plain text of an element that has an id (no markup inside)
//!   color  a CSS custom property whose value is a #hex colour (in <style> or a .css file)
//!   css    any other CSS custom property (a font, a size)
//!   time   data-start / data-duration of an element that has an id
//!   media  src of an element that has an id (img, video, audio, source)
//!   json   a string or number leaf of a .json file (key path a.b[2].c); a #hex string is a colour
//! React and JS (.tsx .jsx .ts .js), keys are name@line: JSX text, text props, "#hex" colours, frame
//! numbers, media.

use std::io::Write;

use super::{Fail, fail};

fn is_space(c: u8) -> bool {
    matches!(c, b' ' | b'\t' | b'\n' | b'\x0b' | b'\x0c' | b'\r')
}

fn ident_ch(c: u8) -> bool {
    c.is_ascii_alphanumeric() || c == b'_' || c == b'$'
}

struct Out {
    buf: Vec<u8>,
    /// line_at's memory: the last position asked about and its line.
    last_pos: usize,
    last_line: usize,
}

impl Out {
    fn json(&mut self, s: &[u8]) {
        self.buf.push(b'"');
        for &c in s {
            match c {
                b'"' | b'\\' => self.buf.extend_from_slice(&[b'\\', c]),
                b'\n' => self.buf.extend_from_slice(b"\\n"),
                b'\r' => self.buf.extend_from_slice(b"\\r"),
                b'\t' => self.buf.extend_from_slice(b"\\t"),
                c if c < 0x20 => self.buf.extend_from_slice(format!("\\u{c:04x}").as_bytes()),
                c => self.buf.push(c),
            }
        }
        self.buf.push(b'"');
    }

    fn emit_q(&mut self, kind: &str, key: &[u8], buf: &[u8], start: usize, len: usize, quote: u8) {
        self.buf.extend_from_slice(b"{\"kind\":");
        self.json(kind.as_bytes());
        self.buf.extend_from_slice(b",\"key\":");
        self.json(key);
        self.buf.extend_from_slice(b",\"value\":");
        self.json(&buf[start..start + len]);
        if quote != 0 {
            self.buf.extend_from_slice(b",\"quote\":");
            self.json(&[quote]);
        }
        self.buf.extend_from_slice(format!(",\"start\":{start},\"len\":{len}}}\n").as_bytes());
    }

    fn emit(&mut self, kind: &str, key: &[u8], buf: &[u8], start: usize, len: usize) {
        self.emit_q(kind, key, buf, start, len, 0);
    }

    fn line_at(&mut self, buf: &[u8], pos: usize) -> usize {
        if pos < self.last_pos {
            self.last_pos = 0;
            self.last_line = 1;
        }
        self.last_line += buf[self.last_pos..pos].iter().filter(|&&c| c == b'\n').count();
        self.last_pos = pos;
        self.last_line
    }

    fn emit_at(&mut self, kind: &str, name: &[u8], buf: &[u8], start: usize, len: usize, quote: u8) {
        let mut key = name[..name.len().min(100)].to_vec();
        key.extend_from_slice(format!("@{}", self.line_at(buf, start)).as_bytes());
        self.emit_q(kind, &key, buf, start, len, quote);
    }
}

fn is_hex_color(s: &[u8]) -> bool {
    matches!(s.len(), 4 | 7 | 9) && s[0] == b'#' && s[1..].iter().all(u8::is_ascii_hexdigit)
}

fn trim_span(buf: &[u8], mut a: usize, mut b: usize) -> (usize, usize) {
    while a < b && is_space(buf[a]) {
        a += 1;
    }
    while b > a && is_space(buf[b - 1]) {
        b -= 1;
    }
    (a, b)
}

fn find(buf: &[u8], from: usize, needle: &[u8]) -> Option<usize> {
    if from > buf.len() {
        return None;
    }
    buf[from..].windows(needle.len()).position(|w| w == needle).map(|p| from + p)
}

/// find_ci: the first case-insensitive `needle` (lowercase) in [from, n), or n.
fn find_ci(buf: &[u8], from: usize, n: usize, needle: &[u8]) -> usize {
    let mut i = from;
    while i + needle.len() <= n {
        if buf[i..i + needle.len()].iter().zip(needle).all(|(a, b)| a.to_ascii_lowercase() == *b) {
            return i;
        }
        i += 1;
    }
    n
}

fn tag_is(buf: &[u8], at: usize, n: usize, name: &[u8]) -> bool {
    if at + name.len() > n {
        return false;
    }
    if !buf[at..at + name.len()].iter().zip(name).all(|(a, b)| a.to_ascii_lowercase() == *b) {
        return false;
    }
    at + name.len() == n || !buf[at + name.len()].is_ascii_alphanumeric()
}

/// scan_css: custom properties between from and to.
fn scan_css(o: &mut Out, buf: &[u8], from: usize, to: usize) {
    let mut i = from;
    while i + 2 < to {
        if buf[i] == b'/' && buf[i + 1] == b'*' {
            i = match find(buf, i + 2, b"*/") {
                Some(e) if e < to => e + 2,
                _ => to,
            };
            continue;
        }
        if buf[i] == b'-' && buf[i + 1] == b'-' && (i == from || b"{; \t\r\n".contains(&buf[i - 1])) {
            let mut k = i + 2;
            while k < to && (buf[k].is_ascii_alphanumeric() || buf[k] == b'-' || buf[k] == b'_') {
                k += 1;
            }
            let name_end = k;
            while k < to && is_space(buf[k]) {
                k += 1;
            }
            if k < to && buf[k] == b':' && name_end > i + 2 {
                let vs = k + 1;
                let mut ve = vs;
                while ve < to && buf[ve] != b';' && buf[ve] != b'}' {
                    ve += 1;
                }
                let (a, b) = trim_span(buf, vs, ve);
                if b > a {
                    let kind = if is_hex_color(&buf[a..b]) { "color" } else { "css" };
                    o.emit(kind, &buf[i..name_end], buf, a, b - a);
                }
                i = ve;
                continue;
            }
        }
        i += 1;
    }
}

fn scan_html(o: &mut Out, buf: &[u8]) {
    let n = buf.len();
    let mut i = 0;
    while i < n {
        if buf[i] != b'<' {
            i += 1;
            continue;
        }
        if i + 3 < n && &buf[i..i + 4] == b"<!--" {
            let e = find_ci(buf, i + 4, n, b"-->");
            i = if e < n { e + 3 } else { n };
            continue;
        }
        if i + 1 >= n || !buf[i + 1].is_ascii_alphabetic() {
            i += 1;
            continue;
        }
        let name_s = i + 1;
        let mut k = name_s;
        while k < n && (buf[k].is_ascii_alphanumeric() || buf[k] == b'-') {
            k += 1;
        }
        let name_e = k;
        let (mut id, mut ds, mut dd, mut src) = (None, None, None, None);
        let mut self_close = false;
        while k < n && buf[k] != b'>' {
            if buf[k] == b'/' && k + 1 < n && buf[k + 1] == b'>' {
                self_close = true;
                k += 1;
                break;
            }
            if is_space(buf[k]) {
                k += 1;
                continue;
            }
            let an_s = k;
            while k < n && !is_space(buf[k]) && buf[k] != b'=' && buf[k] != b'>' && buf[k] != b'/' {
                k += 1;
            }
            let an_e = k;
            let (mut vs, mut ve) = (0, 0);
            while k < n && is_space(buf[k]) {
                k += 1;
            }
            if k < n && buf[k] == b'=' {
                k += 1;
                while k < n && is_space(buf[k]) {
                    k += 1;
                }
                if k < n && (buf[k] == b'"' || buf[k] == b'\'') {
                    let q = buf[k];
                    k += 1;
                    vs = k;
                    while k < n && buf[k] != q {
                        k += 1;
                    }
                    ve = k;
                    if k < n {
                        k += 1;
                    }
                } else {
                    vs = k;
                    while k < n && !is_space(buf[k]) && buf[k] != b'>' {
                        k += 1;
                    }
                    ve = k;
                }
            } else if an_e == an_s {
                k += 1;
                continue;
            }
            match &buf[an_s..an_e] {
                b"id" => id = (ve > vs).then_some((vs, ve)),
                b"data-start" => ds = Some((vs, ve)),
                b"data-duration" => dd = Some((vs, ve)),
                b"src" => src = Some((vs, ve)),
                _ => {}
            }
        }
        let after = if k < n { k + 1 } else { n };
        if tag_is(buf, name_s, name_e, b"style") {
            let close = find_ci(buf, after, n, b"</style");
            scan_css(o, buf, after, close);
            i = close;
            continue;
        }
        if tag_is(buf, name_s, name_e, b"script") {
            i = find_ci(buf, after, n, b"</script");
            continue;
        }
        if let Some((id_s, id_e)) = id {
            let idl = (id_e - id_s).min(200);
            let id_bytes = &buf[id_s..id_s + idl];
            let keyed = |suffix: &str| [id_bytes, suffix.as_bytes()].concat();
            if let Some((s, e)) = ds {
                o.emit("time", &keyed(".data-start"), buf, s, e - s);
            }
            if let Some((s, e)) = dd {
                o.emit("time", &keyed(".data-duration"), buf, s, e - s);
            }
            if let Some((s, e)) = src {
                o.emit("media", &keyed(".src"), buf, s, e - s);
            }
            if !self_close && after < n {
                let nl = name_e - name_s;
                let mut lt = after;
                while lt < n && buf[lt] != b'<' {
                    lt += 1;
                }
                let mut closes = lt + 2 + nl <= n && buf[lt + 1] == b'/';
                for j in 0..nl {
                    if !closes {
                        break;
                    }
                    if !buf[lt + 2 + j].eq_ignore_ascii_case(&buf[name_s + j]) {
                        closes = false;
                    }
                }
                if closes && lt + 2 + nl < n && buf[lt + 2 + nl].is_ascii_alphanumeric() {
                    closes = false;
                }
                let (a, b) = trim_span(buf, after, lt);
                if closes && b > a {
                    o.emit("text", id_bytes, buf, a, b - a);
                }
            }
        }
        i = after;
    }
}

/// snprintf into a char[128]: at most 127 bytes.
fn cap(mut v: Vec<u8>, size: usize) -> Vec<u8> {
    v.truncate(size - 1);
    v
}

/// scan_json: leaves with their key path. Tolerant: a malformed file yields fewer blocks.
fn scan_json(o: &mut Out, buf: &[u8]) {
    let n = buf.len();
    let mut path: Vec<Vec<u8>> = vec![Vec::new(); 64];
    let mut is_array = [false; 64];
    let mut index = [0i32; 64];
    let mut depth: i32 = -1;
    let mut pending: Vec<u8> = Vec::new();
    let mut have_pending = false;
    let mut i = 0;
    let key_of =
        |path: &[Vec<u8>], is_array: &[bool; 64], index: &[i32; 64], d: usize, pending: &[u8], have: bool| -> Vec<u8> {
            if is_array[d] {
                [&path[d][..], format!("[{}]", index[d]).as_bytes()].concat()
            } else {
                let dot: &[u8] = if path[d].is_empty() { b"" } else { b"." };
                [&path[d][..], dot, if have { pending } else { b"" }].concat()
            }
        };
    while i < n {
        let c = buf[i];
        if c == b'{' || c == b'[' {
            if depth + 1 >= 64 {
                return;
            }
            depth += 1;
            let d = depth as usize;
            path[d] = if d > 0 {
                let parent: &[u8] = if d > 1 { &path[d - 1] } else { b"" };
                if is_array[d - 1] {
                    cap([parent, format!("[{}]", index[d - 1]).as_bytes()].concat(), 128)
                } else {
                    let dot: &[u8] = if d > 1 { b"." } else { b"" };
                    cap([parent, dot, &pending[..]].concat(), 128)
                }
            } else {
                Vec::new()
            };
            is_array[d] = c == b'[';
            index[d] = 0;
            have_pending = false;
            i += 1;
            continue;
        }
        if c == b'}' || c == b']' {
            if depth >= 0 {
                depth -= 1;
            }
            i += 1;
            continue;
        }
        if c == b',' {
            if depth >= 0 && is_array[depth as usize] {
                index[depth as usize] += 1;
            }
            have_pending = false;
            i += 1;
            continue;
        }
        if c == b'"' {
            let s0 = i + 1;
            let mut k = s0;
            while k < n && buf[k] != b'"' {
                if buf[k] == b'\\' {
                    k += 1;
                }
                k += 1;
            }
            let e0 = k.min(n);
            let mut after = k + 1;
            while after < n && is_space(buf[after]) {
                after += 1;
            }
            let is_key = depth >= 0 && !is_array[depth as usize] && after < n && buf[after] == b':';
            if is_key {
                pending = buf[s0..s0 + (e0 - s0).min(120)].to_vec();
                have_pending = true;
                i = after + 1;
                continue;
            }
            if depth >= 0 {
                let key = key_of(&path, &is_array, &index, depth as usize, &pending, have_pending);
                let kind = if is_hex_color(&buf[s0..e0]) { "color" } else { "json" };
                o.emit(kind, &key, buf, s0, e0 - s0);
            }
            have_pending = false;
            i = e0 + 1;
            continue;
        }
        if (c == b'-' || c.is_ascii_digit()) && depth >= 0 {
            let s0 = i;
            while i < n && (buf[i].is_ascii_digit() || b"+-.eE".contains(&buf[i])) {
                i += 1;
            }
            let key = key_of(&path, &is_array, &index, depth as usize, &pending, have_pending);
            o.emit("json", &key, buf, s0, i - s0);
            have_pending = false;
            continue;
        }
        i += 1;
    }
}

fn skip_ws_back(buf: &[u8], mut k: usize) -> usize {
    while k > 0 && is_space(buf[k - 1]) {
        k -= 1;
    }
    k
}

/// The identifier that ends right before `end`, spaces skipped.
fn ident_before(buf: &[u8], end: usize) -> Option<(usize, usize)> {
    let mut k = skip_ws_back(buf, end);
    let e = k;
    while k > 0 && ident_ch(buf[k - 1]) {
        k -= 1;
    }
    (e > k && !buf[k].is_ascii_digit()).then_some((k, e))
}

const TIME_PROPS: &[&str] = &["durationInFrames", "from", "fps", "delay", "duration", "start", "startFrom", "endAt"];
const TEXT_PROPS: &[&str] =
    &["title", "subtitle", "text", "label", "caption", "headline", "heading", "description", "message", "cta", "quote"];

fn name_in(s: &[u8], set: &[&str]) -> bool {
    set.iter().any(|n| n.as_bytes() == s)
}

fn media_ext(s: &[u8]) -> bool {
    const EXT: &[&str] =
        &[".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".mp4", ".webm", ".mov", ".mp3", ".wav", ".m4a", ".ogg"];
    EXT.iter().any(|e| {
        let e = e.as_bytes();
        s.len() > e.len() && s[s.len() - e.len()..].iter().zip(e).all(|(a, b)| a.to_ascii_lowercase() == *b)
    })
}

fn js_string(o: &mut Out, buf: &[u8], q: usize, s0: usize, e0: usize) {
    let len = e0 - s0;
    let k = skip_ws_back(buf, q);
    let before = if k > 0 { buf[k - 1] } else { 0 };
    let mut named = None;
    if before == b'=' || before == b':' || before == b'(' {
        named = ident_before(buf, k - 1);
    }
    if before == b'=' && k > 1 && b"=!<>".contains(&buf[k - 2]) {
        named = None;
    }
    let name: &[u8] = named.map_or(b"", |(s, e)| &buf[s..e]);
    let value = &buf[s0..e0];
    if is_hex_color(value) {
        o.emit_at("color", name, buf, s0, len, buf[q]);
    } else if (named.is_some() && before != b'(' && name == b"src")
        || (named.is_some() && before == b'(' && name == b"staticFile")
        || media_ext(value)
    {
        o.emit_at("media", if name.is_empty() { b"src" } else { name }, buf, s0, len, buf[q]);
    } else if named.is_some() && before != b'(' && len > 0 && name_in(name, TEXT_PROPS) {
        o.emit_at("text", name, buf, s0, len, buf[q]);
    }
}

#[derive(Clone, Copy, PartialEq)]
enum Brace {
    Code,
    Attr,
    Child,
}

/// jsx_text: JSX text up to the next tag or expression; where it stops.
fn jsx_text(o: &mut Out, buf: &[u8], from: usize, tag: &[u8]) -> usize {
    let mut k = from;
    while k < buf.len() && buf[k] != b'<' && buf[k] != b'{' {
        k += 1;
    }
    let (a, b) = trim_span(buf, from, k);
    if b > a {
        o.emit_at("text", tag, buf, a, b - a, 0);
    }
    k
}

fn scan_jsx(o: &mut Out, buf: &[u8], jsx_on: bool) {
    let n = buf.len();
    let mut braces: Vec<(Brace, i32)> = Vec::new();
    let mut names: Vec<Vec<u8>> = vec![Vec::new(); 64];
    let (mut depth, mut tag_braces) = (0i32, 0usize);
    let (mut in_tag, mut closing, mut child_next, mut tag_next) = (false, false, false, false);
    let tag_of = |names: &[Vec<u8>], depth: i32| -> Vec<u8> {
        if (1..=64).contains(&depth) && !names[depth as usize - 1].is_empty() {
            names[depth as usize - 1].clone()
        } else {
            b"fragment".to_vec()
        }
    };
    let base_of = |braces: &[(Brace, i32)]| braces.last().map_or(0, |b| b.1);
    let mut i = 0;
    while i < n {
        let c = buf[i];
        if c == b'/' && i + 1 < n && buf[i + 1] == b'/' {
            while i < n && buf[i] != b'\n' {
                i += 1;
            }
            continue;
        }
        if c == b'/' && i + 1 < n && buf[i + 1] == b'*' {
            i = find(buf, i + 2, b"*/").map_or(n, |e| e + 2);
            continue;
        }
        if c == b'"' || c == b'\'' || c == b'`' {
            let s0 = i + 1;
            let mut k = s0;
            while k < n && buf[k] != c && (c == b'`' || buf[k] != b'\n') {
                if buf[k] == b'\\' {
                    k += 1;
                }
                k += 1;
            }
            if c != b'`' && k < n && buf[k] == c {
                js_string(o, buf, i, s0, k);
            }
            i = k + 1;
            continue;
        }
        if c.is_ascii_digit() && (i == 0 || (!ident_ch(buf[i - 1]) && buf[i - 1] != b'.')) {
            let s0 = i;
            while i < n && (buf[i].is_ascii_digit() || buf[i] == b'.') {
                i += 1;
            }
            if i < n && ident_ch(buf[i]) {
                continue;
            }
            let mut k = skip_ws_back(buf, s0);
            if k > 0 && buf[k - 1] == b'{' {
                k = skip_ws_back(buf, k - 1);
            }
            if k > 0
                && (buf[k - 1] == b'=' || buf[k - 1] == b':')
                && !(k > 1 && buf[k - 1] == b'=' && b"=!<>".contains(&buf[k - 2]))
                && let Some((ns, ne)) = ident_before(buf, k - 1)
                && name_in(&buf[ns..ne], TIME_PROPS)
            {
                o.emit_at("time", &buf[ns..ne], buf, s0, i - s0, 0);
            }
            continue;
        }
        if c == b'{' {
            if braces.len() < 256 {
                let kind = if in_tag {
                    Brace::Attr
                } else if child_next {
                    Brace::Child
                } else {
                    Brace::Code
                };
                braces.push((kind, depth));
            }
            child_next = false;
            i += 1;
            continue;
        }
        if c == b'}' {
            let kind = braces.pop().map_or(Brace::Code, |b| b.0);
            i += 1;
            if kind == Brace::Child && depth > base_of(&braces) {
                let tag = tag_of(&names, depth);
                i = jsx_text(o, buf, i, &tag);
                child_next = i < n && buf[i] == b'{';
                tag_next = i < n && buf[i] == b'<';
            }
            continue;
        }
        if jsx_on && c == b'<' && !in_tag {
            let mut prev_ok = tag_next;
            if !prev_ok {
                let k = skip_ws_back(buf, i);
                let p = if k > 0 { buf[k - 1] } else { 0 };
                prev_ok = p == 0
                    || b"(,=:?&|{}[;>".contains(&p)
                    || (k >= 6 && &buf[k - 6..k] == b"return" && (k == 6 || !ident_ch(buf[k - 7])));
            }
            tag_next = false;
            let mut k = i + 1;
            let is_close = k < n && buf[k] == b'/';
            if is_close {
                k += 1;
            }
            let ns = k;
            while k < n && (ident_ch(buf[k]) || buf[k] == b'.' || buf[k] == b'-') {
                k += 1;
            }
            let shaped = (k == ns && k < n && buf[k] == b'>')
                || (k > ns
                    && buf[ns].is_ascii_alphabetic()
                    && k < n
                    && (is_space(buf[k]) || buf[k] == b'>' || buf[k] == b'/'));
            if prev_ok && shaped {
                in_tag = true;
                closing = is_close;
                tag_braces = braces.len();
                if !is_close && depth < 64 {
                    names[depth as usize] = buf[ns..ns + (k - ns).min(47)].to_vec();
                }
                i = k;
                continue;
            }
            i += 1;
            continue;
        }
        if c == b'>' && in_tag && braces.len() == tag_braces {
            let self_close = i > 0 && buf[i - 1] == b'/';
            in_tag = false;
            if closing {
                if depth > 0 {
                    depth -= 1;
                }
            } else if !self_close {
                depth += 1;
            }
            i += 1;
            if depth > base_of(&braces) {
                let tag = tag_of(&names, depth);
                i = jsx_text(o, buf, i, &tag);
                child_next = i < n && buf[i] == b'{';
                tag_next = i < n && buf[i] == b'<';
            }
            continue;
        }
        i += 1;
    }
}

pub fn blocks(file: &str) -> Result<(), Fail> {
    let Ok(buf) = std::fs::read(file) else { return fail(1, format!("cannot read {file}")) };
    let ext = std::path::Path::new(file)
        .extension()
        .map(|e| e.to_string_lossy().chars().take(7).collect::<String>().to_ascii_lowercase())
        .unwrap_or_default();
    let mut o = Out { buf: Vec::new(), last_pos: 0, last_line: 1 };
    match ext.as_str() {
        "html" | "htm" => scan_html(&mut o, &buf),
        "css" => scan_css(&mut o, &buf, 0, buf.len()),
        "json" => scan_json(&mut o, &buf),
        "tsx" | "jsx" => scan_jsx(&mut o, &buf, true),
        "ts" | "js" | "mjs" => scan_jsx(&mut o, &buf, false),
        _ => return fail(2, "blocks: only .html, .css, .json, .tsx, .jsx, .ts and .js"),
    }
    std::io::stdout().write_all(&o.buf).map_err(|e| Fail(1, e.to_string()))
}

struct Edit {
    start: usize,
    len: usize,
    old: Vec<u8>,
    new: Vec<u8>,
}

fn pct_bytes(s: &str) -> Vec<u8> {
    super::scene::pct_decode_bytes(s)
}

pub fn patch(file: &str, edits_path: &str) -> Result<(), Fail> {
    let (Ok(buf), Ok(edits_text)) = (std::fs::read(file), std::fs::read(edits_path)) else {
        return fail(1, format!("cannot read {file} or {edits_path}"));
    };
    let edits_text = String::from_utf8_lossy(&edits_text);
    let mut edits = Vec::new();
    for line in edits_text.split('\n').filter(|l| !l.is_empty()) {
        let f: Vec<&str> = line.splitn(4, '\t').collect();
        if f.len() != 4 {
            return fail(2, "patch: each edit is start, len, old, new");
        }
        edits.push(Edit {
            start: super::num::atol(f[0]).max(0) as usize,
            len: super::num::atol(f[1]).max(0) as usize,
            old: pct_bytes(f[2]),
            new: pct_bytes(f[3]),
        });
    }
    // last span first
    edits.sort_by_key(|e| std::cmp::Reverse(e.start));
    let n = buf.len();
    for (j, e) in edits.iter().enumerate() {
        if e.start + e.len > n {
            return fail(3, format!("patch: span {}+{} is past the end of the file", e.start, e.len));
        }
        if e.old.len() != e.len || buf[e.start..e.start + e.len] != e.old[..] {
            return fail(4, format!("patch: the file changed at {} since it was read; read the blocks again", e.start));
        }
        if j > 0 && e.start + e.len > edits[j - 1].start {
            return fail(3, format!("patch: edits overlap at {}", e.start));
        }
    }
    let mut out = Vec::with_capacity(n);
    let mut src = 0;
    for e in edits.iter().rev() {
        out.extend_from_slice(&buf[src..e.start]);
        out.extend_from_slice(&e.new);
        src = e.start + e.len;
    }
    out.extend_from_slice(&buf[src..]);
    let tmp = format!("{file}.sqpatch");
    std::fs::write(&tmp, &out).map_err(|_| Fail(1, format!("patch: cannot write {tmp}")))?;
    #[cfg(windows)]
    let _ = std::fs::remove_file(file);
    std::fs::rename(&tmp, file).map_err(|_| Fail(1, format!("patch: cannot replace {file}")))?;
    println!("{{\"ok\":true,\"edits\":{},\"bytes\":{}}}", edits.len(), out.len());
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn run(f: impl FnOnce(&mut Out)) -> String {
        let mut o = Out { buf: Vec::new(), last_pos: 0, last_line: 1 };
        f(&mut o);
        String::from_utf8(o.buf).unwrap()
    }

    #[test]
    fn html_ids_styles_and_times() {
        let page = b"<style>:root{--brand: #ff0000; --font: Inter}</style><h1 id=\"t\" data-start=\"1.5\">Halo</h1><img id=i src='a.png'/>";
        let out = run(|o| scan_html(o, page));
        assert!(out.contains("{\"kind\":\"color\",\"key\":\"--brand\",\"value\":\"#ff0000\""));
        assert!(out.contains("{\"kind\":\"css\",\"key\":\"--font\",\"value\":\"Inter\""));
        assert!(out.contains("{\"kind\":\"time\",\"key\":\"t.data-start\",\"value\":\"1.5\""));
        assert!(out.contains("{\"kind\":\"text\",\"key\":\"t\",\"value\":\"Halo\""));
        assert!(out.contains("{\"kind\":\"media\",\"key\":\"i.src\",\"value\":\"a.png\""));
    }

    #[test]
    fn json_paths() {
        let out = run(|o| scan_json(o, br##"{"a":{"b":[1,"#fff"]},"c":"x"}"##));
        assert!(out.contains("\"key\":\"a.b[0]\",\"value\":\"1\""));
        assert!(out.contains("{\"kind\":\"color\",\"key\":\"a.b[1]\""));
        assert!(out.contains("\"key\":\"c\",\"value\":\"x\""));
    }

    #[test]
    fn jsx_text_props_and_frames() {
        let src = b"export const A = () => {\n  return <Sequence from={30} durationInFrames={60}><h1 title=\"Hai\">Judul</h1></Sequence>;\n};";
        let out = run(|o| scan_jsx(o, src, true));
        assert!(out.contains("{\"kind\":\"time\",\"key\":\"from@2\",\"value\":\"30\""), "{out}");
        assert!(out.contains("\"key\":\"durationInFrames@2\""));
        assert!(out.contains("{\"kind\":\"text\",\"key\":\"title@2\",\"value\":\"Hai\",\"quote\":\"\\\"\""), "{out}");
        assert!(out.contains("{\"kind\":\"text\",\"key\":\"h1@2\",\"value\":\"Judul\""), "{out}");
    }
}
