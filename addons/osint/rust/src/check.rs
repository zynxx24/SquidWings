//! One username on one site, decided the way Maigret's `checking.py` decides it: the request from
//! `make_site_result`, the error page test from `error_detection.detect_error_page`, and the verdict
//! from `process_site_result`.

use crate::common_errors::COMMON_ERRORS;
use crate::http::{Body, Enough, Fetch, Method, PAGE_BYTES, Request, Response, USER_AGENT, quote};
use crate::sites::Site;
use serde_json::Value;
use squidwings_core::pyre::Regex;

#[derive(Clone, Debug, PartialEq)]
pub enum Verdict {
    /// The account exists.
    Claimed,
    /// The site answered and the account does not exist.
    Available,
    /// The site did not give a usable answer (blocked, captcha, timeout): nothing is known.
    Unknown { kind: String, detail: String },
    /// The site was not asked: the username does not fit its rules, or it needs Tor or DNS.
    Skipped { reason: String },
}

#[derive(Clone, Debug, PartialEq)]
pub struct Outcome {
    pub site: String,
    pub url: String,
    pub tags: Vec<String>,
    pub rank: u64,
    pub http_status: Option<u16>,
    pub verdict: Verdict,
    /// How long the site took to answer, in milliseconds (0 when nothing was sent).
    pub millis: u32,
    /// The time ran out while the page arrived, and its start settled the answer.
    pub cut: bool,
}

/// `site.url.format(urlMain=..., urlSubpath=..., username=quote(username))`, `{{` and `}}` included.
fn format_url(template: &str, site: &Site, username: &str) -> String {
    let quoted = quote(username, "/");
    let mut out = String::with_capacity(template.len() + quoted.len());
    let mut rest = template;
    while let Some(i) = rest.find(['{', '}']) {
        out.push_str(&rest[..i]);
        let tail = &rest[i..];
        if tail.starts_with("{{") || tail.starts_with("}}") {
            out.push_str(&tail[..1]);
            rest = &tail[2..];
            continue;
        }
        if let Some(end) = tail.find('}').filter(|_| tail.starts_with('{')) {
            match &tail[1..end] {
                "urlMain" => out.push_str(&site.url_main),
                "urlSubpath" => out.push_str(&site.url_subpath),
                "username" => out.push_str(&quoted),
                other => {
                    out.push('{');
                    out.push_str(other);
                    out.push('}');
                }
            }
            rest = &tail[end + 1..];
        } else {
            out.push_str(&tail[..1]);
            rest = &tail[1..];
        }
    }
    out.push_str(rest);
    out
}

/// `re.sub("(?<!:)/+", "/", url)`: a run of slashes becomes one, except right after a colon.
fn collapse_slashes(url: &str) -> String {
    let mut out = String::with_capacity(url.len());
    for ch in url.chars() {
        // A slash after a slash goes, unless that slash follows a colon: "://" stays.
        if ch == '/' && out.ends_with('/') && !out.ends_with(":/") {
            continue;
        }
        out.push(ch);
    }
    out
}

/// `format_payload`: `{username}` in every string of the payload, at any depth (`str.format`).
fn format_payload(value: &Value, username: &str) -> Value {
    match value {
        Value::String(text) => Value::String(text.replace("{username}", username)),
        Value::Array(items) => Value::Array(items.iter().map(|v| format_payload(v, username)).collect()),
        Value::Object(items) => {
            Value::Object(items.iter().map(|(k, v)| (k.clone(), format_payload(v, username))).collect())
        }
        other => other.clone(),
    }
}

fn form_value(value: &Value) -> String {
    match value {
        Value::String(text) => text.clone(),
        other => other.to_string(),
    }
}

/// How much of a page a status check reads: a block page says so near the top, and a real profile
/// page does not need to arrive whole for its 200 to count. A refusal (404, 403) needs even less.
pub const STATUS_PAGE_BYTES: u64 = 64 * 1024;
pub const REFUSED_PAGE_BYTES: u64 = 16 * 1024;

/// The request Maigret makes for this site and username, or why it makes none.
pub fn plan(site: &Site, username: &str) -> Result<(String, Request), Verdict> {
    let url = collapse_slashes(&format_url(&site.url, site, username));
    if let Some(protocol) = site.protocol.as_deref().filter(|p| !p.is_empty()) {
        return Err(Verdict::Skipped { reason: format!("butuh gateway {protocol}") });
    }
    if let Some(pattern) = &site.regex_check {
        let fits = Regex::new(pattern, 0).map(|rx| rx.is_match(username)).unwrap_or(true);
        if !fits {
            return Err(Verdict::Skipped { reason: format!("format username tidak cocok ({pattern})") });
        }
    }
    let probe = match &site.url_probe {
        Some(template) => format_url(template, site, username),
        None => url.clone(),
    };
    let method = match site.method.as_deref().map(str::to_ascii_lowercase).as_deref() {
        Some("post") => Method::Post,
        Some("head") => Method::Head,
        Some(_) => Method::Get,
        None if site.check_type == "status_code" && site.head_only => Method::Head,
        None => Method::Get,
    };
    let mut headers = vec![("User-Agent".to_string(), USER_AGENT.to_string()), ("Connection".into(), "close".into())];
    for (name, value) in &site.headers {
        match headers.iter_mut().find(|(n, _)| n == name) {
            Some(slot) => slot.1 = value.clone(),
            None => headers.push((name.clone(), value.clone())),
        }
    }
    let body = match (&site.payload, method) {
        (Some(payload), Method::Post) if !payload.is_null() => {
            let filled = format_payload(payload, username);
            let form = headers.iter().any(|(n, v)| n == "Content-Type" && v == "application/x-www-form-urlencoded");
            Some(match (&filled, form) {
                (Value::Object(items), true) => Body::Form(
                    items
                        .iter()
                        .map(|(k, v)| format!("{}={}", quote(k, ""), quote(&form_value(v), "")))
                        .collect::<Vec<_>>()
                        .join("&"),
                ),
                _ => Body::Json(filled.to_string()),
            })
        }
        _ => None,
    };
    let follow_redirects = site.check_type != "response_url";
    // The start of the page settles a status check (block pages say so at the top) and a message
    // check whose "not found" marker has arrived; the rest is not downloaded.
    let enough = match site.check_type.as_str() {
        "status_code" => {
            Enough { bytes: Some(STATUS_PAGE_BYTES), refused_bytes: Some(REFUSED_PAGE_BYTES), markers: Vec::new() }
        }
        "message" => Enough {
            markers: site
                .absence
                .iter()
                .map(|m| match m.contains("{username}") {
                    true => (m.replace("{username}", username).to_lowercase(), true),
                    false => (m.clone(), false),
                })
                .collect(),
            ..Enough::default()
        },
        _ => Enough::default(),
    };
    let request = Request { method, url: probe, headers, body, follow_redirects, max_bytes: PAGE_BYTES, enough };
    Ok((url, request))
}

/// `_marker_in`: a marker with `{username}` is filled in and compared without case; others exactly.
fn marker_in(marker: &str, page: &str, username: &str) -> bool {
    if !username.is_empty() && marker.contains("{username}") {
        return page.to_lowercase().contains(&marker.replace("{username}", username).to_lowercase());
    }
    page.contains(marker)
}

/// `detect_error_page`: the site's own failure wording, then the common block pages, then the codes
/// that say the site refused rather than answered.
fn error_page(site: &Site, page: &str, status: u16) -> Option<(String, String)> {
    if !page.is_empty()
        && let Some((_, message)) = site.errors.iter().find(|(flag, _)| page.contains(flag.as_str()))
    {
        return Some(("Site-specific".into(), message.clone()));
    }
    if let Some((_, kind, detail)) = COMMON_ERRORS.iter().find(|(flag, _, _)| page.contains(flag)) {
        return Some(((*kind).into(), (*detail).into()));
    }
    let kind = match status {
        403 if !site.ignore403 => "Access denied",
        401 => "Login required",
        429 => "Rate limited",
        999 => "Access denied",
        s if s >= 500 => "Server",
        _ => return None,
    };
    Some((kind.into(), format!("kode status {status}")))
}

/// `process_site_result` for one answer.
pub fn decide(site: &Site, username: &str, answer: &Response) -> Verdict {
    let page = answer.body.as_str();
    if answer.status != 0
        && let Some((kind, detail)) = error_page(site, page, answer.status)
    {
        return Verdict::Unknown { kind, detail };
    }
    let presence = !page.is_empty()
        && if site.presense.is_empty() {
            username.is_ascii() || page.contains(username)
        } else {
            site.presense.iter().any(|m| marker_in(m, page, username))
        };
    let ok = (200..300).contains(&answer.status);
    let claimed = match site.check_type.as_str() {
        "message" => presence && !site.absence.iter().any(|m| marker_in(m, page, username)),
        "status_code" => ok,
        "response_url" => ok && presence,
        other => {
            return Verdict::Unknown { kind: "Data situs".into(), detail: format!("checkType tidak dikenal: {other}") };
        }
    };
    if claimed { Verdict::Claimed } else { Verdict::Available }
}

/// A page the deadline cut off. A status code check is settled by the code (block pages say so at the
/// top); a message check only when a "not found" marker already arrived; anything else is a timeout.
pub fn decide_cut(site: &Site, username: &str, answer: &Response) -> Verdict {
    let verdict = decide(site, username, answer);
    let settled = match site.check_type.as_str() {
        "message" => verdict == Verdict::Available && site.absence.iter().any(|m| marker_in(m, &answer.body, username)),
        "response_url" => verdict == Verdict::Available && !(200..300).contains(&answer.status),
        _ => true,
    };
    if settled || matches!(verdict, Verdict::Unknown { .. }) {
        verdict
    } else {
        Verdict::Unknown { kind: "Timeout".into(), detail: "halaman belum selesai dalam batas waktu".into() }
    }
}

/// A site the deadline came before: not asked, so not known.
pub fn not_reached(site: &Site, username: &str) -> Outcome {
    let url = plan(site, username).map(|(url, _)| url).unwrap_or_default();
    Outcome {
        site: site.name.clone(),
        url,
        tags: site.tags.clone(),
        rank: site.rank,
        http_status: None,
        verdict: Verdict::Unknown { kind: "Timeout".into(), detail: "tidak sempat dicek dalam batas waktu".into() },
        millis: 0,
        cut: false,
    }
}

/// The hosts the checks of `sites` will ask first, once each, lowercased.
pub fn hosts(sites: &[Site], username: &str) -> Vec<String> {
    let mut seen = std::collections::BTreeSet::new();
    for site in sites {
        if let Ok((_, request)) = plan(site, username) {
            let rest = request.url.split_once("://").map_or("", |(_, rest)| rest);
            let authority = rest.split(['/', '?', '#']).next().unwrap_or("");
            let host = authority.rsplit_once('@').map_or(authority, |(_, h)| h);
            let host = if host.starts_with('[') { host } else { host.split(':').next().unwrap_or("") };
            if !host.is_empty() {
                seen.insert(host.to_ascii_lowercase());
            }
        }
    }
    seen.into_iter().collect()
}

/// Plan, ask and decide for one site.
pub fn check(fetch: &dyn Fetch, site: &Site, username: &str) -> Outcome {
    let mut outcome = Outcome {
        site: site.name.clone(),
        url: String::new(),
        tags: site.tags.clone(),
        rank: site.rank,
        http_status: None,
        verdict: Verdict::Available,
        millis: 0,
        cut: false,
    };
    match plan(site, username) {
        Err(verdict) => outcome.verdict = verdict,
        Ok((url, request)) => {
            outcome.url = url;
            let started = std::time::Instant::now();
            let answer = fetch.fetch(&request);
            outcome.millis = started.elapsed().as_millis().min(u32::MAX as u128) as u32;
            outcome.verdict = match answer {
                Ok(answer) => {
                    outcome.http_status = Some(answer.status);
                    outcome.cut = answer.cut;
                    if answer.cut { decide_cut(site, username, &answer) } else { decide(site, username, &answer) }
                }
                Err(failure) => Verdict::Unknown { kind: failure.kind.into(), detail: failure.detail },
            };
        }
    }
    outcome
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::http::Failure;

    fn site(check_type: &str) -> Site {
        Site {
            name: "Contoh".into(),
            url: "{urlMain}//u/{username}".into(),
            url_main: "https://contoh.example/".into(),
            check_type: check_type.into(),
            ..Site::default()
        }
    }

    fn page(status: u16, body: &str) -> Response {
        Response { status, body: body.into(), truncated: false, cut: false }
    }

    #[test]
    fn the_url_is_formatted_and_quoted_as_maigret_does() {
        let s = site("status_code");
        let (url, request) = plan(&s, "jo hn#1").expect("planned");
        assert_eq!(url, "https://contoh.example/u/jo%20hn%231");
        assert_eq!(request.url, url);
        assert_eq!(request.method, Method::Get);
        assert!(request.follow_redirects);
        assert_eq!(collapse_slashes("https:///a//b///c"), "https://a/b/c");
        assert_eq!(format_url("{{x}} {urlSubpath}{other}", &s, "a"), "{x} {other}");
    }

    #[test]
    fn a_request_reads_only_what_its_check_needs() {
        let (_, status) = plan(&site("status_code"), "budi").expect("planned");
        assert_eq!(
            status.enough,
            Enough { bytes: Some(STATUS_PAGE_BYTES), refused_bytes: Some(REFUSED_PAGE_BYTES), markers: vec![] }
        );
        let mut message = site("message");
        message.absence = vec!["Not Found".into(), "No user {username}".into()];
        let (_, request) = plan(&message, "Budi").expect("planned");
        assert_eq!(request.enough.bytes, None);
        assert_eq!(request.enough.markers, [("Not Found".to_string(), false), ("no user budi".to_string(), true)]);
        assert_eq!(plan(&site("response_url"), "budi").expect("planned").1.enough, Enough::default());
    }

    #[test]
    fn a_cut_page_decides_only_what_its_start_settles() {
        let cut = |status: u16, body: &str| Response { status, body: body.into(), truncated: false, cut: true };
        assert_eq!(decide_cut(&site("status_code"), "budi", &cut(200, "<html>profil")), Verdict::Claimed);
        assert_eq!(decide_cut(&site("status_code"), "budi", &cut(404, "")), Verdict::Available);
        let mut message = site("message");
        message.presense = vec!["profil".into()];
        message.absence = vec!["tidak ada".into()];
        assert_eq!(decide_cut(&message, "budi", &cut(200, "<p>tidak ada</p>")), Verdict::Available);
        let timeout = |v: Verdict| matches!(v, Verdict::Unknown { kind, .. } if kind == "Timeout");
        assert!(timeout(decide_cut(&message, "budi", &cut(200, "<p>profil budi"))), "the 'not found' may come later");
        assert!(timeout(decide_cut(&message, "budi", &cut(200, "<html>"))));
        let blocked = decide_cut(&message, "budi", &cut(200, "<title>Just a moment...</title>"));
        assert!(matches!(blocked, Verdict::Unknown { kind, .. } if kind == "Bot protection"));
    }

    #[test]
    fn regex_check_uses_python_rules_and_protocol_sites_are_skipped() {
        let mut s = site("status_code");
        s.regex_check = Some(r"^(?![_.])[a-zA-Z0-9_.]{3,15}(?<![_.])$".into());
        assert!(plan(&s, "budi_s").is_ok());
        assert!(matches!(plan(&s, "_budi"), Err(Verdict::Skipped { .. })));
        s.regex_check = None;
        s.protocol = Some("tor".into());
        assert_eq!(plan(&s, "budi"), Err(Verdict::Skipped { reason: "butuh gateway tor".into() }));
    }

    #[test]
    fn method_redirects_headers_and_payload_follow_the_site() {
        let mut s = site("response_url");
        s.url_probe = Some("https://api.contoh.example/check?u={username}".into());
        s.headers = vec![
            ("User-Agent".into(), "custom".into()),
            ("Content-Type".into(), "application/x-www-form-urlencoded".into()),
        ];
        s.method = Some("POST".into());
        s.payload = Some(serde_json::json!({"name": "{username}", "n": 1}));
        let (url, request) = plan(&s, "a b").expect("planned");
        assert_eq!(url, "https://contoh.example/u/a%20b");
        assert_eq!(request.url, "https://api.contoh.example/check?u=a%20b");
        assert!(!request.follow_redirects);
        assert_eq!(request.method, Method::Post);
        assert_eq!(request.headers[0], ("User-Agent".into(), "custom".into()));
        assert_eq!(request.body, Some(Body::Form("name=a%20b&n=1".into())));
        let mut j = site("status_code");
        j.head_only = true;
        assert_eq!(plan(&j, "x").expect("planned").1.method, Method::Head);
    }

    #[test]
    fn verdicts_match_process_site_result() {
        let mut m = site("message");
        m.presense = vec!["\"login\":\"{username}\"".into()];
        m.absence = vec!["Not Found".into()];
        assert_eq!(decide(&m, "Budi", &page(200, r#"{"login":"budi"}"#)), Verdict::Claimed);
        assert_eq!(decide(&m, "budi", &page(200, "Not Found")), Verdict::Available);
        assert_eq!(decide(&m, "budi", &page(200, r#"{"login":"budi"} Not Found"#)), Verdict::Available);

        let s = site("status_code");
        assert_eq!(decide(&s, "budi", &page(200, "")), Verdict::Claimed);
        assert_eq!(decide(&s, "budi", &page(404, "")), Verdict::Available);
        assert!(matches!(decide(&s, "budi", &page(403, "")), Verdict::Unknown { .. }));
        assert!(matches!(decide(&s, "budi", &page(503, "")), Verdict::Unknown { .. }));
        let blocked = decide(&s, "budi", &page(200, "<title>Just a moment...</title>"));
        assert_eq!(
            blocked,
            Verdict::Unknown { kind: "Bot protection".into(), detail: "Cloudflare challenge page".into() }
        );

        let r = site("response_url");
        assert_eq!(decide(&r, "budi", &page(200, "profil")), Verdict::Claimed);
        assert_eq!(decide(&r, "budi", &page(302, "")), Verdict::Available);
        assert_eq!(decide(&r, "宝宝", &page(200, "halaman umum")), Verdict::Available, "#2633");
        assert_eq!(decide(&r, "宝宝", &page(200, "profil 宝宝")), Verdict::Claimed);

        let mut own = site("status_code");
        own.errors = vec![("Banned".into(), "situs memblokir".into())];
        own.ignore403 = true;
        assert_eq!(decide(&own, "x", &page(403, "")), Verdict::Available);
        assert_eq!(
            decide(&own, "x", &page(200, "You are Banned")),
            Verdict::Unknown { kind: "Site-specific".into(), detail: "situs memblokir".into() }
        );
    }

    struct Down;
    impl Fetch for Down {
        fn fetch(&self, _: &Request) -> Result<Response, Failure> {
            Err(Failure { kind: "Timeout", detail: "habis waktu".into() })
        }
    }

    #[test]
    fn a_site_that_does_not_answer_is_unknown_not_free() {
        let outcome = check(&Down, &site("status_code"), "budi");
        assert_eq!(outcome.verdict, Verdict::Unknown { kind: "Timeout".into(), detail: "habis waktu".into() });
        assert_eq!(outcome.http_status, None);
    }
}
