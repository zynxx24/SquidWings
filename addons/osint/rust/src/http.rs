//! The requests the checks make, behind a trait so the decisions are tested without a network.

use std::io::Read;
use std::time::Duration;

/// A browser's User-Agent: many sites answer a bare client with a block page.
pub const USER_AGENT: &str =
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";

/// The most of a page a check reads: profile pages are far smaller, and a check only looks for markers.
pub const PAGE_BYTES: u64 = 2 * 1024 * 1024;

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Method {
    Get,
    Head,
    Post,
}

#[derive(Clone, Debug, PartialEq)]
pub enum Body {
    Json(String),
    Form(String),
}

#[derive(Clone, Debug, PartialEq)]
pub struct Request {
    pub method: Method,
    pub url: String,
    pub headers: Vec<(String, String)>,
    pub body: Option<Body>,
    pub follow_redirects: bool,
    /// Read at most this much of the answer; more sets `Response::truncated`.
    pub max_bytes: u64,
}

impl Request {
    /// A plain GET with the browser User-Agent, following redirects.
    pub fn get(url: impl Into<String>, max_bytes: u64) -> Request {
        Request {
            method: Method::Get,
            url: url.into(),
            headers: vec![("User-Agent".into(), USER_AGENT.into())],
            body: None,
            follow_redirects: true,
            max_bytes,
        }
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct Response {
    pub status: u16,
    pub body: String,
    /// The answer was longer than `Request::max_bytes`; `body` holds the start of it.
    pub truncated: bool,
}

/// Why a request got no answer: a short kind (shown to the user) and the client's own words.
#[derive(Clone, Debug, PartialEq)]
pub struct Failure {
    pub kind: &'static str,
    pub detail: String,
}

pub trait Fetch: Sync {
    fn fetch(&self, request: &Request) -> Result<Response, Failure>;
}

/// The real client: one agent that follows redirects and one that does not (Maigret's `response_url`
/// checks look at the first answer). A 4xx or 5xx is an answer, not an error.
pub struct Client {
    follow: ureq::Agent,
    stay: ureq::Agent,
}

impl Client {
    pub fn new(timeout: Duration) -> Client {
        let agent = |redirects: u32| -> ureq::Agent {
            ureq::Agent::config_builder()
                .timeout_global(Some(timeout))
                .timeout_connect(Some(timeout.min(Duration::from_secs(6))))
                .http_status_as_error(false)
                .max_redirects(redirects)
                .max_redirects_will_error(false)
                .build()
                .into()
        };
        Client { follow: agent(10), stay: agent(0) }
    }
}

fn failure(err: ureq::Error) -> Failure {
    let kind = match &err {
        ureq::Error::Timeout(_) => "Timeout",
        ureq::Error::HostNotFound => "DNS",
        ureq::Error::ConnectionFailed => "Koneksi",
        ureq::Error::Io(_) => "Koneksi",
        ureq::Error::TooManyRedirects => "Redirect",
        _ => "Permintaan",
    };
    Failure { kind, detail: err.to_string() }
}

impl Fetch for Client {
    fn fetch(&self, request: &Request) -> Result<Response, Failure> {
        let agent = if request.follow_redirects { &self.follow } else { &self.stay };
        let mut answer = match request.method {
            Method::Get | Method::Head => {
                let mut builder =
                    if request.method == Method::Get { agent.get(&request.url) } else { agent.head(&request.url) };
                for (name, value) in &request.headers {
                    builder = builder.header(name, value);
                }
                builder.call()
            }
            Method::Post => {
                let mut builder = agent.post(&request.url);
                let has_type = request.headers.iter().any(|(n, _)| n.eq_ignore_ascii_case("content-type"));
                for (name, value) in &request.headers {
                    builder = builder.header(name, value);
                }
                match &request.body {
                    Some(Body::Json(text)) if !has_type => {
                        builder.header("Content-Type", "application/json").send(text)
                    }
                    Some(Body::Json(text)) | Some(Body::Form(text)) => builder.send(text),
                    None => builder.send_empty(),
                }
            }
        }
        .map_err(failure)?;
        let status = answer.status().as_u16();
        let mut bytes = Vec::new();
        if request.method != Method::Head {
            answer
                .body_mut()
                .with_config()
                .limit(u64::MAX)
                .reader()
                .take(request.max_bytes.saturating_add(1))
                .read_to_end(&mut bytes)
                .map_err(|err| Failure { kind: "Koneksi", detail: err.to_string() })?;
        }
        let truncated = bytes.len() as u64 > request.max_bytes;
        bytes.truncate(request.max_bytes as usize);
        Ok(Response { status, body: String::from_utf8_lossy(&bytes).into_owned(), truncated })
    }
}

/// `urllib.parse.quote(text)`: UTF-8 bytes as `%XX`, except letters, digits, `_.-~` and `/`.
pub fn quote(text: &str, safe: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for byte in text.bytes() {
        if byte.is_ascii_alphanumeric() || b"_.-~".contains(&byte) || safe.as_bytes().contains(&byte) {
            out.push(byte as char);
        } else {
            out.push_str(&format!("%{byte:02X}"));
        }
    }
    out
}

/// `urllib.parse.quote_plus(text)`: a space is '+', nothing else is kept.
pub fn quote_plus(text: &str) -> String {
    quote(text, " ").replace(' ', "+")
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{BufRead, BufReader, Write};
    use std::net::TcpListener;

    #[test]
    fn quoting_is_urllibs() {
        assert_eq!(quote("a b/ç?", "/"), "a%20b/%C3%A7%3F");
        assert_eq!(quote_plus("kopi susu/&"), "kopi+susu%2F%26");
    }

    /// A one-shot server on the loopback: the real client keeps a 404 and does not follow a redirect
    /// when asked not to.
    #[test]
    fn the_client_keeps_error_codes_and_redirects_as_answers() {
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind");
        let port = listener.local_addr().expect("addr").port();
        let server = std::thread::spawn(move || {
            for (status, extra) in [("404 Not Found", ""), ("302 Found", "Location: /elsewhere\r\n")] {
                let (stream, _) = listener.accept().expect("accept");
                let mut reader = BufReader::new(stream);
                let mut line = String::new();
                while reader.read_line(&mut line).is_ok_and(|n| n > 2) {
                    line.clear();
                }
                let body = format!("halaman {status}");
                let reply = format!(
                    "HTTP/1.1 {status}\r\n{extra}Content-Length: {}\r\nConnection: close\r\n\r\n{body}",
                    body.len()
                );
                reader.get_mut().write_all(reply.as_bytes()).expect("write");
            }
        });
        let client = Client::new(Duration::from_secs(5));
        let get = |path: &str, follow: bool| Request {
            follow_redirects: follow,
            ..Request::get(format!("http://127.0.0.1:{port}{path}"), 7)
        };
        let missing = client.fetch(&get("/x", true)).expect("answer");
        assert_eq!((missing.status, missing.body.as_str(), missing.truncated), (404, "halaman", true));
        let moved = client.fetch(&get("/y", false)).expect("answer");
        assert_eq!(moved.status, 302);
        server.join().expect("server");
    }
}
