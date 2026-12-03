//! A small HTTP/1.1 client for the router (plain HTTP on the home network) and the request reader for
//! the daemon's own loopback API. Standard library only: the router speaks simple HTTP.

use std::io::{self, BufRead, BufReader, Read, Write};
use std::net::{TcpStream, ToSocketAddrs};
use std::time::Duration;

const MAX_BODY: usize = 8 << 20;

pub struct Reply {
    pub status: u16,
    headers: Vec<(String, String)>,
    pub body: String,
}

impl Reply {
    pub fn header(&self, name: &str) -> Option<&str> {
        self.headers
            .iter()
            .find(|(k, _)| k.eq_ignore_ascii_case(name))
            .map(|(_, v)| v.as_str())
    }
}

fn bad(what: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, what.to_string())
}

/// `application/x-www-form-urlencoded`, as a browser sends a form.
pub fn encode(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for b in s.bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'*' => {
                out.push(b as char)
            }
            b' ' => out.push('+'),
            _ => out.push_str(&format!("%{b:02X}")),
        }
    }
    out
}

pub fn form(pairs: &[(String, String)]) -> String {
    pairs
        .iter()
        .map(|(k, v)| format!("{}={}", encode(k), encode(v)))
        .collect::<Vec<_>>()
        .join("&")
}

pub fn request(
    host: &str,
    method: &str,
    path: &str,
    cookie: Option<&str>,
    body: Option<&str>,
    timeout: Duration,
) -> io::Result<Reply> {
    let addr = if host.contains(':') {
        host.to_string()
    } else {
        format!("{host}:80")
    };
    let sock = addr
        .to_socket_addrs()?
        .next()
        .ok_or_else(|| bad("alamat router tidak dikenal"))?;
    let stream = TcpStream::connect_timeout(&sock, Duration::from_secs(4))?;
    stream.set_read_timeout(Some(timeout))?;
    stream.set_write_timeout(Some(timeout))?;
    let mut head = format!(
        "{method} {path} HTTP/1.1\r\nHost: {host}\r\nUser-Agent: Mozilla/5.0 (SquidWings wifid)\r\nAccept: */*\r\nConnection: close\r\n"
    );
    if let Some(c) = cookie {
        head.push_str(&format!("Cookie: {c}\r\n"));
    }
    if let Some(b) = body {
        head.push_str(&format!(
            "Content-Type: application/x-www-form-urlencoded\r\nContent-Length: {}\r\n",
            b.len()
        ));
    }
    head.push_str("\r\n");
    if let Some(b) = body {
        head.push_str(b);
    }
    (&stream).write_all(head.as_bytes())?;
    read_reply(&mut BufReader::new(stream))
}

pub fn read_reply<R: BufRead>(r: &mut R) -> io::Result<Reply> {
    let mut line = String::new();
    r.read_line(&mut line)?;
    let status = line
        .split_whitespace()
        .nth(1)
        .and_then(|s| s.parse().ok())
        .ok_or_else(|| bad("jawaban router tidak bisa dibaca"))?;
    let headers = read_headers(r)?;
    let find = |n: &str| {
        headers
            .iter()
            .find(|(k, _)| k.eq_ignore_ascii_case(n))
            .map(|(_, v)| v.clone())
    };
    let mut body = Vec::new();
    if find("transfer-encoding").is_some_and(|v| v.to_ascii_lowercase().contains("chunked")) {
        loop {
            line.clear();
            if r.read_line(&mut line)? == 0 {
                break;
            }
            let size_text = line
                .trim()
                .split(';')
                .next()
                .unwrap_or("")
                .trim()
                .to_string();
            let size = usize::from_str_radix(&size_text, 16)
                .map_err(|_| bad("potongan jawaban router rusak"))?;
            if size == 0 {
                break;
            }
            if body.len() + size > MAX_BODY {
                return Err(bad("jawaban router terlalu besar"));
            }
            let start = body.len();
            body.resize(start + size, 0);
            r.read_exact(&mut body[start..])?;
            line.clear();
            r.read_line(&mut line)?;
        }
    } else if let Some(n) = find("content-length").and_then(|v| v.parse::<usize>().ok()) {
        if n > MAX_BODY {
            return Err(bad("jawaban router terlalu besar"));
        }
        body.resize(n, 0);
        r.read_exact(&mut body)?;
    } else {
        r.by_ref().take(MAX_BODY as u64).read_to_end(&mut body)?;
    }
    let mut text = String::from_utf8_lossy(&body).into_owned();
    if text.starts_with('\u{feff}') {
        text.drain(..'\u{feff}'.len_utf8());
    }
    Ok(Reply {
        status,
        headers,
        body: text,
    })
}

fn read_headers<R: BufRead>(r: &mut R) -> io::Result<Vec<(String, String)>> {
    let mut headers = Vec::new();
    let mut line = String::new();
    loop {
        line.clear();
        if r.read_line(&mut line)? == 0 {
            break;
        }
        let t = line.trim_end();
        if t.is_empty() {
            break;
        }
        if headers.len() > 64 {
            return Err(bad("terlalu banyak header"));
        }
        if let Some((k, v)) = t.split_once(':') {
            headers.push((k.trim().to_string(), v.trim().to_string()));
        }
    }
    Ok(headers)
}

/// A request to the daemon's own API.
pub struct Incoming {
    pub method: String,
    pub path: String,
    pub query: String,
    pub key: String,
    pub body: Vec<u8>,
}

pub fn read_request<R: BufRead>(r: &mut R, max_body: usize) -> io::Result<Incoming> {
    let mut line = String::new();
    r.read_line(&mut line)?;
    let mut parts = line.split_whitespace();
    let method = parts
        .next()
        .ok_or_else(|| bad("permintaan kosong"))?
        .to_string();
    let target = parts.next().ok_or_else(|| bad("permintaan tanpa alamat"))?;
    let (path, query) = target.split_once('?').unwrap_or((target, ""));
    let (path, query) = (path.to_string(), query.to_string());
    let headers = read_headers(r)?;
    let find = |n: &str| {
        headers
            .iter()
            .find(|(k, _)| k.eq_ignore_ascii_case(n))
            .map(|(_, v)| v.clone())
    };
    let length = find("content-length")
        .and_then(|v| v.parse::<usize>().ok())
        .unwrap_or(0);
    if length > max_body {
        return Err(bad("isi permintaan terlalu besar"));
    }
    let mut body = vec![0; length];
    r.read_exact(&mut body)?;
    Ok(Incoming {
        method,
        path,
        query,
        key: find("x-wifi-key").unwrap_or_default(),
        body,
    })
}

pub fn respond<W: Write>(w: &mut W, status: u16, json: &str) -> io::Result<()> {
    let reason = match status {
        200 => "OK",
        400 => "Bad Request",
        401 => "Unauthorized",
        404 => "Not Found",
        409 => "Conflict",
        502 => "Bad Gateway",
        _ => "Error",
    };
    write!(
        w,
        "HTTP/1.1 {status} {reason}\r\nContent-Type: application/json; charset=utf-8\r\nContent-Length: {}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n{json}",
        json.len()
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Cursor;

    #[test]
    fn chunked_reply_with_bom() {
        let raw = "HTTP/1.1 200 OK\r\nSet-cookie:Cookie=sid=ab;path=/\r\nTransfer-Encoding: chunked\r\n\r\n6\r\n\u{feff}abc\r\n3\r\ndef\r\n0\r\n\r\n";
        let reply = read_reply(&mut Cursor::new(raw.as_bytes())).unwrap();
        assert_eq!(reply.status, 200);
        assert_eq!(reply.body, "abcdef");
        assert_eq!(reply.header("set-cookie"), Some("Cookie=sid=ab;path=/"));
    }

    #[test]
    fn form_encoding_like_a_browser() {
        assert_eq!(encode("Rumah 5G&x=ü"), "Rumah+5G%26x%3D%C3%BC");
        assert_eq!(form(&[("y.SSID".into(), "a b".into())]), "y.SSID=a+b");
    }

    #[test]
    fn reads_a_request() {
        let raw = "POST /action?x=1 HTTP/1.1\r\nX-Wifi-Key: k\r\nContent-Length: 2\r\n\r\n{}";
        let req = read_request(&mut Cursor::new(raw.as_bytes()), 100).unwrap();
        assert_eq!(
            (
                req.method.as_str(),
                req.path.as_str(),
                req.query.as_str(),
                req.key.as_str()
            ),
            ("POST", "/action", "x=1", "k")
        );
        assert_eq!(req.body, b"{}");
        assert!(
            read_request(
                &mut Cursor::new("POST / HTTP/1.1\r\nContent-Length: 999\r\n\r\n".as_bytes()),
                100
            )
            .is_err()
        );
    }
}
