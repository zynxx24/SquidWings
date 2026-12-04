//! The requests the checks make, behind a trait so the decisions are tested without a network.

use crate::dns;
use std::io::Read;
use std::sync::Arc;
use std::time::{Duration, Instant};
use ureq::unversioned::transport::DefaultConnector;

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

/// When the start of a page already settles a check, so the rest need not come: a search downloads
/// hundreds of pages at once, and on a home line the bytes, not the sites, set the time.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Enough {
    /// Stop after this many bytes.
    pub bytes: Option<u64>,
    /// Stop after this many bytes when the status is not 2xx.
    pub refused_bytes: Option<u64>,
    /// Stop once one of these shows up: (text, caseless); a caseless text is given in lowercase.
    pub markers: Vec<(String, bool)>,
}

impl Enough {
    /// Whether the page so far is enough; `fresh` is how many bytes at its end are new.
    fn reached(&self, status: u16, page: &[u8], fresh: usize) -> bool {
        let limit = if (200..300).contains(&status) { self.bytes } else { self.refused_bytes.or(self.bytes) };
        if limit.is_some_and(|limit| page.len() as u64 >= limit) {
            return true;
        }
        let Some(longest) = self.markers.iter().map(|(m, _)| m.len()).max() else { return false };
        // The new bytes, and enough before them for a marker that began in the last chunk.
        let from = page.len().saturating_sub(fresh + 4 * longest);
        let region = String::from_utf8_lossy(&page[from..]);
        let lower = std::cell::OnceCell::new();
        self.markers.iter().any(|(marker, caseless)| {
            if *caseless {
                lower.get_or_init(|| region.to_lowercase()).contains(marker.as_str())
            } else {
                region.contains(marker.as_str())
            }
        })
    }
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
    pub enough: Enough,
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
            enough: Enough::default(),
        }
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct Response {
    pub status: u16,
    pub body: String,
    /// The answer was longer than `Request::max_bytes`; `body` holds the start of it.
    pub truncated: bool,
    /// The time ran out while the page was still arriving; `body` holds what came.
    pub cut: bool,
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
/// checks look at the first answer). A 4xx or 5xx is an answer, not an error. Every request ends by the
/// client's deadline, the page included.
pub struct Client {
    follow: ureq::Agent,
    stay: ureq::Agent,
    deadline: Instant,
}

impl Client {
    pub fn new(timeout: Duration) -> Client {
        Client::with_hosts(Instant::now() + timeout, &[], true)
    }

    /// A client whose requests to `hosts` skip the system resolver: all of them are looked up together
    /// first (dns.rs). `public_dns` false keeps every lookup on the system resolver.
    pub fn with_hosts(deadline: Instant, hosts: &[String], public_dns: bool) -> Client {
        let servers = if public_dns { dns::PUBLIC.to_vec() } else { Vec::new() };
        let left = deadline.saturating_duration_since(Instant::now());
        let resolver = Arc::new(dns::Prepared::start(hosts, servers, left.min(dns::WAIT)));
        let agent = |redirects: u32| -> ureq::Agent {
            let config = ureq::Agent::config_builder()
                .timeout_connect(Some(left.min(Duration::from_secs(6))))
                .http_status_as_error(false)
                .max_redirects(redirects)
                .max_redirects_will_error(false)
                .build();
            ureq::Agent::with_parts(config, DefaultConnector::new(), Shared(Arc::clone(&resolver)))
        };
        Client { follow: agent(10), stay: agent(0), deadline }
    }
}

/// One resolver for both agents, so a host is looked up once.
#[derive(Debug)]
struct Shared(Arc<dns::Prepared>);

impl ureq::unversioned::resolver::Resolver for Shared {
    fn resolve(
        &self,
        uri: &ureq::http::Uri,
        config: &ureq::config::Config,
        timeout: ureq::unversioned::transport::NextTimeout,
    ) -> Result<ureq::unversioned::resolver::ResolvedSocketAddrs, ureq::Error> {
        self.0.resolve(uri, config, timeout)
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

fn timed_out(err: &std::io::Error) -> bool {
    err.kind() == std::io::ErrorKind::TimedOut
        || err
            .get_ref()
            .and_then(|inner| inner.downcast_ref::<ureq::Error>())
            .is_some_and(|inner| matches!(inner, ureq::Error::Timeout(_)))
}

impl Fetch for Client {
    fn fetch(&self, request: &Request) -> Result<Response, Failure> {
        let agent = if request.follow_redirects { &self.follow } else { &self.stay };
        let left = self.deadline.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return Err(Failure { kind: "Timeout", detail: "batas waktu habis sebelum permintaan dikirim".into() });
        }
        let mut answer = match request.method {
            Method::Get | Method::Head => {
                let builder =
                    if request.method == Method::Get { agent.get(&request.url) } else { agent.head(&request.url) };
                let mut builder = builder.config().timeout_global(Some(left)).build();
                for (name, value) in &request.headers {
                    builder = builder.header(name, value);
                }
                builder.call()
            }
            Method::Post => {
                let mut builder = agent.post(&request.url).config().timeout_global(Some(left)).build();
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
        let mut cut = false;
        if request.method != Method::Head {
            let mut reader =
                answer.body_mut().with_config().limit(u64::MAX).reader().take(request.max_bytes.saturating_add(1));
            let mut chunk = [0u8; 16 * 1024];
            loop {
                match reader.read(&mut chunk) {
                    Ok(0) => break,
                    Ok(n) => {
                        bytes.extend_from_slice(&chunk[..n]);
                        if request.enough.reached(status, &bytes, n) {
                            break;
                        }
                    }
                    Err(err) if err.kind() == std::io::ErrorKind::Interrupted => {}
                    // The status and the start of the page are in: they still say something.
                    Err(err) if timed_out(&err) => {
                        cut = true;
                        break;
                    }
                    Err(err) => return Err(Failure { kind: "Koneksi", detail: err.to_string() }),
                }
            }
        }
        let truncated = bytes.len() as u64 > request.max_bytes;
        bytes.truncate(request.max_bytes as usize);
        Ok(Response { status, body: String::from_utf8_lossy(&bytes).into_owned(), truncated, cut })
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

    #[test]
    fn a_page_is_read_only_until_it_is_enough() {
        let page = format!("{}<p>User Tidak Ditemukan</p>{}", "a".repeat(40_000), "b".repeat(40_000));
        let by_bytes = Enough { bytes: Some(1000), refused_bytes: Some(100), markers: vec![] };
        assert!(!by_bytes.reached(200, &page.as_bytes()[..999], 999));
        assert!(by_bytes.reached(200, &page.as_bytes()[..1000], 1));
        assert!(by_bytes.reached(404, &page.as_bytes()[..100], 100), "a refusal says what it is at the top");
        let exact = Enough { markers: vec![("Tidak Ditemukan".into(), false)], ..Enough::default() };
        let caseless = Enough { markers: vec![("user tidak ditemukan".into(), true)], ..Enough::default() };
        // The marker straddles two chunks: found once its end arrives.
        let end = 40_000 + "<p>User Tidak Ditemukan".len();
        assert!(!exact.reached(200, &page.as_bytes()[..end - 1], 16_384));
        assert!(exact.reached(200, &page.as_bytes()[..end], 5));
        assert!(caseless.reached(404, &page.as_bytes()[..end], 5));
        assert!(!caseless.reached(200, &page.as_bytes()[..40_010], 10));
        assert!(!Enough::default().reached(200, page.as_bytes(), page.len()));
    }

    /// A page still arriving when the time is up comes back cut, with its status and what arrived.
    #[test]
    fn a_page_cut_by_the_deadline_keeps_its_start() {
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind");
        let port = listener.local_addr().expect("addr").port();
        let server = std::thread::spawn(move || {
            let (stream, _) = listener.accept().expect("accept");
            let mut reader = BufReader::new(stream);
            let mut line = String::new();
            while reader.read_line(&mut line).is_ok_and(|n| n > 2) {
                line.clear();
            }
            let head = "HTTP/1.1 200 OK\r\nContent-Length: 100000\r\nConnection: close\r\n\r\nprofil budi";
            reader.get_mut().write_all(head.as_bytes()).expect("write");
            std::thread::sleep(Duration::from_millis(1500));
        });
        let client = Client::new(Duration::from_millis(500));
        let page = client.fetch(&Request::get(format!("http://127.0.0.1:{port}/u/budi"), 1 << 20)).expect("answer");
        assert_eq!((page.status, page.body.as_str(), page.cut, page.truncated), (200, "profil budi", true, false));
        server.join().expect("server");
    }
}
