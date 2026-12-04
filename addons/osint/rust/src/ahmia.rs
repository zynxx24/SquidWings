//! .onion search through Ahmia (https://ahmia.fi), on the clear web: no Tor needed to search, only to
//! open what it finds. Ahmia's search form carries a hidden field with a random name and value that
//! changes; a search without it is refused, so the front page is read first.

use crate::http::{Fetch, PAGE_BYTES, Request, quote_plus};

pub const DEFAULT_BASE: &str = "https://ahmia.fi/";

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
}

fn get(fetch: &dyn Fetch, url: String) -> Result<String, String> {
    // A search page with every hit is about 1 MB.
    let answer = fetch
        .fetch(&Request::get(url, 4 * PAGE_BYTES))
        .map_err(|f| format!("Ahmia tidak terjangkau ({}: {})", f.kind, f.detail))?;
    if !(200..300).contains(&answer.status) {
        return Err(format!("Ahmia menjawab kode {}", answer.status));
    }
    Ok(answer.body)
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

pub fn search(fetch: &dyn Fetch, base: &str, query: &str, limit: usize) -> Result<Found, String> {
    let base = if base.ends_with('/') { base.to_string() } else { format!("{base}/") };
    let (name, value) = form_token(&get(fetch, base.clone())?)?;
    let url = format!("{base}search/?q={}&{}={}", quote_plus(query), quote_plus(&name), quote_plus(&value));
    let mut hits = parse_results(&get(fetch, url)?);
    let total = hits.len();
    hits.truncate(limit);
    Ok(Found { total, hits })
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

    struct Fake {
        asked: Mutex<Vec<String>>,
    }

    impl Fetch for Fake {
        fn fetch(&self, request: &Request) -> Result<Response, Failure> {
            self.asked.lock().expect("lock").push(request.url.clone());
            let body = if request.url.contains("/search/") { RESULTS } else { HOME };
            Ok(Response { status: 200, body: body.into(), truncated: false })
        }
    }

    #[test]
    fn the_hidden_form_field_goes_with_the_search() {
        assert_eq!(form_token(HOME), Ok(("9e4686".into(), "ea27fc".into())));
        assert!(form_token("<html></html>").is_err());
        let fake = Fake { asked: Mutex::new(Vec::new()) };
        let found = search(&fake, "https://ahmia.fi", "kopi bali", 1).expect("found");
        assert_eq!(
            *fake.asked.lock().expect("lock"),
            ["https://ahmia.fi/", "https://ahmia.fi/search/?q=kopi+bali&9e4686=ea27fc"]
        );
        assert_eq!(found.total, 2, "the address off .onion is dropped");
        assert_eq!(found.hits.len(), 1);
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
    fn references_decode_and_broken_ones_stay() {
        assert_eq!(unescape("a &amp; b &#39;c&#x27; &lt;&gt; &bogus; & x"), "a & b 'c' <> &bogus; & x");
    }
}
