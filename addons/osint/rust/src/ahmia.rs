//! .onion search through Ahmia (https://ahmia.fi), on the clear web: no Tor needed to search, only to
//! open what it finds. Ahmia's search form carries a hidden field with a random name and value; a search
//! without it is refused. The field stays the same for a while, so it is kept (`TOKEN_FILE`) and the front
//! page is read again only when a search is turned away. Answers are kept for `CACHE_HOURS`, so the same
//! search twice costs one trip.

use crate::http::{Fetch, PAGE_BYTES, Request, quote_plus};
use serde_json::{Map, Value, json};
use std::fs;
use std::path::Path;

pub const DEFAULT_BASE: &str = "https://ahmia.fi/";
const TOKEN_FILE: &str = "ahmia_token.json";
const CACHE_FILE: &str = "ahmia_cache.json";
/// A kept form field older than this is not tried; the front page is read instead.
const TOKEN_HOURS: f64 = 6.0;
pub const CACHE_HOURS: f64 = 6.0;
const CACHE_ENTRIES: usize = 100;
/// The most hits kept per search: the tool shows at most 100.
pub const KEPT_HITS: usize = 200;

#[derive(Clone, Debug, PartialEq)]
pub struct Hit {
    pub title: String,
    pub url: String,
    pub snippet: String,
    pub site: String,
    pub last_seen: String,
    pub last_seen_ago: String,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Found {
    pub total: usize,
    pub hits: Vec<Hit>,
    /// Ahmia showed its help page instead of results: its filter holds back this query.
    pub withheld: bool,
    /// The form field that worked, to keep for the next search.
    pub token: (String, String),
}

/// Why a search came back empty-handed. `slow`: Ahmia did not answer in time (worth finishing later).
#[derive(Clone, Debug, PartialEq)]
pub struct Failed {
    pub slow: bool,
    pub message: String,
}

impl Failed {
    fn said(message: String) -> Failed {
        Failed { slow: false, message }
    }
}

/// One page from Ahmia. A redirect is returned as it is: on a search it means the form field was refused.
fn get(fetch: &dyn Fetch, url: String, follow_redirects: bool) -> Result<(u16, String), Failed> {
    // A search page with every hit is about 1 MB.
    let request = Request { follow_redirects, ..Request::get(url, 4 * PAGE_BYTES) };
    let answer = fetch.fetch(&request).map_err(|f| Failed {
        slow: f.kind == "Timeout",
        message: format!("Ahmia tidak terjangkau ({}: {})", f.kind, f.detail),
    })?;
    if answer.cut {
        return Err(Failed { slow: true, message: "Ahmia belum selesai menjawab dalam batas waktu".into() });
    }
    if !(200..400).contains(&answer.status) {
        return Err(Failed::said(format!("Ahmia menjawab kode {}", answer.status)));
    }
    Ok((answer.status, answer.body))
}

/// Ahmia answers some queries (those its abuse filter flags) with a page of help links, not results.
pub fn withheld(page: &str) -> bool {
    page.contains("<title>Ahmia &mdash; Help Us to Help You")
}

/// The value of attribute `name` in one tag's text (`<input type="hidden" name="x" value="y">`).
fn attribute(tag: &str, name: &str) -> Option<String> {
    let mut rest = tag;
    loop {
        let at = rest.find(name)?;
        let before = rest[..at].chars().next_back();
        let after = rest[at + name.len()..].trim_start();
        rest = &rest[at + name.len()..];
        if !before.is_some_and(char::is_whitespace) || !after.starts_with('=') {
            continue;
        }
        let value = after[1..].trim_start();
        let quote = value.chars().next()?;
        return if quote == '"' || quote == '\'' {
            value[1..].find(quote).map(|end| unescape(&value[1..1 + end]))
        } else {
            let end = value.find(|c: char| c.is_whitespace() || c == '>').unwrap_or(value.len());
            Some(unescape(&value[..end]))
        };
    }
}

/// The hidden field of the search form: its name and value.
pub fn form_token(page: &str) -> Result<(String, String), String> {
    let start = page.find("id=\"searchForm\"").ok_or("halaman depan Ahmia berubah: form pencarian tidak ditemukan")?;
    let form = &page[start..page[start..].find("</form>").map_or(page.len(), |end| start + end)];
    form.split('<')
        .filter(|tag| tag.starts_with("input"))
        .filter(|tag| attribute(tag, "type").is_some_and(|t| t.eq_ignore_ascii_case("hidden")))
        .find_map(|tag| Some((attribute(tag, "name")?, attribute(tag, "value").unwrap_or_default())))
        .ok_or_else(|| "halaman depan Ahmia berubah: kode form tidak ditemukan".to_string())
}

/// HTML character references: the numeric ones and the few named ones Ahmia's templates write.
pub fn unescape(text: &str) -> String {
    if !text.contains('&') {
        return text.to_string();
    }
    let mut out = String::with_capacity(text.len());
    let mut rest = text;
    while let Some(at) = rest.find('&') {
        out.push_str(&rest[..at]);
        rest = &rest[at..];
        let end = rest[1..].find(';').map(|e| e + 1).filter(|&e| e <= 10);
        let decoded = end.and_then(|e| {
            let name = &rest[1..e];
            let ch = match name {
                "amp" => Some('&'),
                "lt" => Some('<'),
                "gt" => Some('>'),
                "quot" => Some('"'),
                "apos" => Some('\''),
                "nbsp" => Some('\u{a0}'),
                "mdash" => Some('\u{2014}'),
                "ndash" => Some('\u{2013}'),
                "hellip" => Some('\u{2026}'),
                _ => {
                    let number = name.strip_prefix('#')?;
                    let code = match number.strip_prefix(['x', 'X']) {
                        Some(hex) => u32::from_str_radix(hex, 16).ok()?,
                        None => number.parse().ok()?,
                    };
                    char::from_u32(code)
                }
            }?;
            Some((ch, e + 1))
        });
        match decoded {
            Some((ch, used)) => {
                out.push(ch);
                rest = &rest[used..];
            }
            None => {
                out.push('&');
                rest = &rest[1..];
            }
        }
    }
    out.push_str(rest);
    out
}

/// The text of an HTML fragment: tags out, references decoded, spaces collapsed.
fn text_of(fragment: &str) -> String {
    let mut plain = String::with_capacity(fragment.len());
    let mut in_tag = false;
    for ch in fragment.chars() {
        match ch {
            '<' => in_tag = true,
            '>' if in_tag => {
                in_tag = false;
                plain.push(' ');
            }
            _ if !in_tag => plain.push(ch),
            _ => {}
        }
    }
    unescape(&plain).split_whitespace().collect::<Vec<_>>().join(" ")
}

fn between<'a>(text: &'a str, open: &str, close: &str) -> Option<&'a str> {
    let start = text.find(open)? + open.len();
    let end = text[start..].find(close)?;
    Some(&text[start..start + end])
}

/// Only an http(s) address on a .onion host is kept: the link out of Ahmia's redirect.
fn onion_url(href: &str) -> Option<String> {
    let target = &href[href.find("redirect_url=")? + "redirect_url=".len()..];
    let rest = target.strip_prefix("http://").or_else(|| target.strip_prefix("https://"))?;
    let host = rest.split(['/', '?', '#']).next()?;
    let host =
        host.rsplit_once(':').map_or(host, |(h, port)| if port.chars().all(|c| c.is_ascii_digit()) { h } else { host });
    let ok = host.ends_with(".onion")
        && host.len() > ".onion".len()
        && host.chars().all(|c| c.is_ascii_alphanumeric() || c == '.' || c == '-');
    (ok && !target.chars().any(|c| c.is_whitespace() || c.is_control())).then(|| target.to_string())
}

/// Every result on a search page, in Ahmia's order.
pub fn parse_results(page: &str) -> Vec<Hit> {
    page.split("<li class=\"result\">")
        .skip(1)
        .filter_map(|block| {
            let block = &block[..block.find("</li>").unwrap_or(block.len())];
            let link_start = block.find("<a")?;
            let link_tag = &block[link_start..link_start + block[link_start..].find('>')?];
            let url = onion_url(&attribute(link_tag, "href")?)?;
            let title = between(&block[link_start..], ">", "</a>").map(text_of).unwrap_or_default();
            let seen_tag = block.find("class=\"lastSeen\"").map(|at| &block[at..]);
            Some(Hit {
                title: if title.is_empty() { url.clone() } else { title },
                snippet: between(block, "<p>", "</p>").map(text_of).unwrap_or_default(),
                site: between(block, "<cite>", "</cite>").map(text_of).unwrap_or_default(),
                last_seen: seen_tag
                    .and_then(|tag| attribute(&tag[..tag.find('>').unwrap_or(tag.len())], "data-timestamp"))
                    .unwrap_or_default(),
                last_seen_ago: seen_tag.and_then(|tag| between(tag, ">", "</span>")).map(text_of).unwrap_or_default(),
                url,
            })
        })
        .collect()
}

/// Search Ahmia. `token` is a form field kept from an earlier search: tried first, and replaced from the
/// front page when Ahmia turns it away. A field read from the front page goes to `read` at once, so it is
/// kept even when the search itself is too slow.
pub fn search(
    fetch: &dyn Fetch,
    base: &str,
    query: &str,
    limit: usize,
    token: Option<(String, String)>,
    read: &mut dyn FnMut(&(String, String)),
) -> Result<Found, Failed> {
    let base = if base.ends_with('/') { base.to_string() } else { format!("{base}/") };
    let mut fresh = |fetch: &dyn Fetch| -> Result<(String, String), Failed> {
        let token = form_token(&get(fetch, base.clone(), true)?.1).map_err(Failed::said)?;
        read(&token);
        Ok(token)
    };
    let mut kept = token.is_some();
    let mut token = match token {
        Some(token) => token,
        None => fresh(fetch)?,
    };
    loop {
        let url = format!("{base}search/?q={}&{}={}", quote_plus(query), quote_plus(&token.0), quote_plus(&token.1));
        let (status, page) = get(fetch, url, false)?;
        if (200..300).contains(&status) {
            let mut hits = parse_results(&page);
            let total = hits.len();
            hits.truncate(limit);
            return Ok(Found { total, hits, token, withheld: withheld(&page) });
        }
        if kept {
            // A kept field was refused (Ahmia sends the search back to its front page): read a new one, once.
            kept = false;
            token = fresh(fetch)?;
            continue;
        }
        return Err(Failed::said(format!("Ahmia menolak pencarian (kode {status})")));
    }
}

fn read_json(path: &Path) -> Map<String, Value> {
    fs::read_to_string(path)
        .ok()
        .and_then(|t| serde_json::from_str::<Value>(&t).ok())
        .and_then(|v| match v {
            Value::Object(map) => Some(map),
            _ => None,
        })
        .unwrap_or_default()
}

fn write_json(path: &Path, value: &Value) {
    if let Some(dir) = path.parent() {
        let _ = fs::create_dir_all(dir);
    }
    let fresh = path.with_extension("json.new");
    if fs::write(&fresh, value.to_string()).is_ok() {
        let _ = fs::rename(&fresh, path);
    }
}

/// The form field kept from the last search, if it is recent and was for the same Ahmia.
pub fn kept_token(dir: &Path, base: &str, now: f64) -> Option<(String, String)> {
    let kept = read_json(&dir.join(TOKEN_FILE));
    let fresh =
        kept.get("at").and_then(Value::as_f64).is_some_and(|at| (0.0..TOKEN_HOURS * 3600.0).contains(&(now - at)));
    let same = kept.get("base").and_then(Value::as_str) == Some(base);
    let field = |key: &str| kept.get(key).and_then(Value::as_str).filter(|s| !s.is_empty()).map(str::to_string);
    if fresh && same { Some((field("name")?, field("value")?)) } else { None }
}

pub fn keep_token(dir: &Path, base: &str, token: &(String, String), now: f64) {
    write_json(&dir.join(TOKEN_FILE), &json!({"base": base, "name": token.0, "value": token.1, "at": now}));
}

fn cache_key(base: &str, query: &str) -> String {
    format!("{base} {}", query.split_whitespace().collect::<Vec<_>>().join(" ").to_lowercase())
}

pub fn hit_json(hit: &Hit) -> Value {
    json!({"title": hit.title, "url": hit.url, "snippet": hit.snippet, "site": hit.site,
           "last_seen": hit.last_seen, "last_seen_ago": hit.last_seen_ago})
}

/// A recent answer to the same search: `{"at", "total", "results"}`.
pub fn cached(dir: &Path, base: &str, query: &str, now: f64) -> Option<Value> {
    let entry = read_json(&dir.join(CACHE_FILE)).remove(&cache_key(base, query))?;
    let at = entry.get("at").and_then(Value::as_f64)?;
    (0.0..CACHE_HOURS * 3600.0).contains(&(now - at)).then_some(entry)
}

pub fn remember(dir: &Path, base: &str, query: &str, found: &Found, now: f64) {
    let path = dir.join(CACHE_FILE);
    let mut cache = read_json(&path);
    cache.retain(|_, entry| entry.get("at").and_then(Value::as_f64).is_some_and(|at| now - at < CACHE_HOURS * 3600.0));
    let results: Vec<Value> = found.hits.iter().take(KEPT_HITS).map(hit_json).collect();
    cache.insert(
        cache_key(base, query),
        json!({"at": now, "total": found.total, "results": results, "withheld": found.withheld}),
    );
    while cache.len() > CACHE_ENTRIES {
        let oldest = cache
            .iter()
            .min_by(|a, b| {
                let at = |v: &Value| v.get("at").and_then(Value::as_f64).unwrap_or(0.0);
                at(a.1).total_cmp(&at(b.1))
            })
            .map(|(key, _)| key.clone());
        match oldest {
            Some(key) => cache.remove(&key),
            None => break,
        };
    }
    write_json(&path, &Value::Object(cache));
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::http::{Failure, Response};
    use std::sync::Mutex;

    const HOME: &str = r#"<form id="searchForm" class="autocomplete" action="/search/" method="get">
      <input id="id_q" type="search" name="q" title="q">
      <input type="hidden" name="9e4686" value="ea27fc">
      <input type="submit" value="Search"></form>"#;

    const RESULTS: &str = r#"<ol><li class="result">
        <h4><a
          href="/search/redirect?search_term=kopi&amp;redirect_url=http://abcdefghijklmnop.onion/index.php?tag=Kopi+Bali">
            Kopi &amp; Teh: Bali
        </a></h4>
        <p>Toko <b>kopi</b> &#x27;asli&#x27;.</p>
        <cite>abcdefghijklmnop.onion</cite> &mdash;
        <span class="lastSeen" data-timestamp="Nov. 22, 2026, 8:17 a.m.">
            1 week, 4 days
        </span></li>
      <li class="result"><h4><a href="/search/redirect?search_term=kopi&redirect_url=http://evil.example.com/">x</a></h4></li>
      <li class="result"><h4><a href="/search/redirect?redirect_url=http://qrstuvwx.onion">Kedua</a></h4></li>
    </ol>"#;

    /// Ahmia on a plate: the search answers only with the field on the front page, and sends anything
    /// else back to the front page (a redirect), as the real one does.
    struct Fake {
        asked: Mutex<Vec<String>>,
    }

    impl Fetch for Fake {
        fn fetch(&self, request: &Request) -> Result<Response, Failure> {
            self.asked.lock().expect("lock").push(request.url.clone());
            let (status, body) = match request.url.contains("/search/") {
                true if request.url.ends_with("&9e4686=ea27fc") => (200, RESULTS),
                true => (302, ""),
                false => (200, HOME),
            };
            Ok(Response { status, body: body.into(), truncated: false, cut: false })
        }
    }

    fn fake() -> Fake {
        Fake { asked: Mutex::new(Vec::new()) }
    }

    #[test]
    fn the_hidden_form_field_goes_with_the_search() {
        assert_eq!(form_token(HOME), Ok(("9e4686".into(), "ea27fc".into())));
        assert!(form_token("<html></html>").is_err());
        let plate = fake();
        let found = search(&plate, "https://ahmia.fi", "kopi bali", 1, None, &mut |_| {}).expect("found");
        assert_eq!(
            *plate.asked.lock().expect("lock"),
            ["https://ahmia.fi/", "https://ahmia.fi/search/?q=kopi+bali&9e4686=ea27fc"]
        );
        assert_eq!(found.total, 2, "the address off .onion is dropped");
        assert_eq!(found.hits.len(), 1);
        assert_eq!(found.token, ("9e4686".into(), "ea27fc".into()));
    }

    #[test]
    fn a_kept_field_saves_the_front_page_and_a_refused_one_is_replaced_once() {
        let kept = ("9e4686".to_string(), "ea27fc".to_string());
        let quick = fake();
        search(&quick, "https://ahmia.fi/", "kopi", 5, Some(kept), &mut |_| {}).expect("found");
        assert_eq!(quick.asked.lock().expect("lock").len(), 1, "one trip with a kept field");

        let stale = fake();
        let mut read = Vec::new();
        let found = search(&stale, "https://ahmia.fi/", "kopi", 5, Some(("lama".into(), "x".into())), &mut |t| {
            read.push(t.clone())
        })
        .expect("found");
        assert_eq!(read, [("9e4686".to_string(), "ea27fc".to_string())], "a fresh field is handed over to keep");
        assert_eq!(
            *stale.asked.lock().expect("lock"),
            [
                "https://ahmia.fi/search/?q=kopi&lama=x",
                "https://ahmia.fi/",
                "https://ahmia.fi/search/?q=kopi&9e4686=ea27fc"
            ]
        );
        assert_eq!(found.token.0, "9e4686");
    }

    #[test]
    fn answers_and_the_field_are_kept_for_hours_not_forever() {
        let dir = std::env::temp_dir().join(format!("osint-ahmia-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        let base = "https://ahmia.fi/";
        let found = search(&fake(), base, "kopi", 5, None, &mut |_| {}).expect("found");
        keep_token(&dir, base, &found.token, 1000.0);
        assert_eq!(kept_token(&dir, base, 1000.0 + 3600.0), Some(found.token.clone()));
        assert_eq!(kept_token(&dir, base, 1000.0 + TOKEN_HOURS * 3600.0 + 1.0), None);
        assert_eq!(kept_token(&dir, "http://127.0.0.1:9/", 1000.0), None, "another Ahmia, another field");

        remember(&dir, base, "Kopi  Bali", &found, 1000.0);
        let entry = cached(&dir, base, "kopi bali", 1060.0).expect("cached");
        assert_eq!(
            (entry["total"].as_u64(), entry["results"][0]["site"].as_str()),
            (Some(2), Some("abcdefghijklmnop.onion"))
        );
        assert!(cached(&dir, base, "kopi bali", 1000.0 + CACHE_HOURS * 3600.0 + 1.0).is_none());
        assert!(cached(&dir, base, "teh", 1060.0).is_none());
        for i in 0..CACHE_ENTRIES + 5 {
            remember(&dir, base, &format!("kata {i}"), &found, 2000.0 + i as f64);
        }
        assert!(cached(&dir, base, "kata 0", 2500.0).is_none(), "the oldest answers make room");
        assert!(cached(&dir, base, &format!("kata {}", CACHE_ENTRIES + 4), 2500.0).is_some());
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_result_keeps_title_link_snippet_and_last_seen() {
        let hits = parse_results(RESULTS);
        assert_eq!(
            hits[0],
            Hit {
                title: "Kopi & Teh: Bali".into(),
                url: "http://abcdefghijklmnop.onion/index.php?tag=Kopi+Bali".into(),
                snippet: "Toko kopi 'asli'.".into(),
                site: "abcdefghijklmnop.onion".into(),
                last_seen: "Nov. 22, 2026, 8:17 a.m.".into(),
                last_seen_ago: "1 week, 4 days".into(),
            }
        );
        assert_eq!(hits[1].url, "http://qrstuvwx.onion");
        assert_eq!(hits[1].last_seen, "");
    }

    #[test]
    fn a_help_page_instead_of_results_is_told_apart() {
        let help = "<html><head><title>Ahmia &mdash; Help Us to Help You</title></head><body><li class=\"result\">\
                    <h4><a href=\"/search/redirect?redirect_url=https://help.example/\">Bantuan</a></h4></li></body>";
        assert!(withheld(help));
        assert!(parse_results(help).is_empty(), "help links are not .onion results");
        assert!(!withheld(RESULTS));
    }

    #[test]
    fn references_decode_and_broken_ones_stay() {
        assert_eq!(unescape("a &amp; b &#39;c&#x27; &lt;&gt; &bogus; & x"), "a & b 'c' <> &bogus; & x");
    }
}
