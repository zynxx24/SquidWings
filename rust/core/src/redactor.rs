//! Port of brain/security/redactor.py: outbound secret scrubbing. Every string that leaves the process (logs,
//! audit records, payloads, error messages, web responses) passes through here. The patterns are the Python
//! module's, run by the Python-exact regex engine (pyre.rs), so the same text is masked the same way.

use crate::pyre::{DOTALL, Error, Match, Regex};
use crate::pytext;
use std::sync::OnceLock;

pub const MASK: &str = "***REDACTED***";

/// (name, pattern, flags, group holding the secret; 0 = the whole match). Ordered roughly by specificity.
const PATTERNS: [(&str, &str, u32, usize); 13] = [
    ("private_key_block", r#"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----"#, DOTALL, 0),
    ("jwt", r#"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\b"#, 0, 0),
    ("openai_key", r#"\bsk-[A-Za-z0-9_\-]{16,}\b"#, 0, 0),
    ("anthropic_key", r#"\bsk-ant-[A-Za-z0-9_\-]{16,}\b"#, 0, 0),
    ("google_key", r#"\bAIza[0-9A-Za-z_\-]{30,}\b"#, 0, 0),
    ("github_token", r#"\bgh[pousr]_[A-Za-z0-9]{20,}\b"#, 0, 0),
    ("slack_token", r#"\bxox[abprs]-[A-Za-z0-9\-]{10,}\b"#, 0, 0),
    ("aws_access_key", r#"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"#, 0, 0),
    ("bearer_header", r#"(?i)\b(bearer\s+)([A-Za-z0-9._\-+/=]{12,})"#, 0, 2),
    ("basic_header", r#"(?i)\b(basic\s+)([A-Za-z0-9+/=]{12,})"#, 0, 2),
    ("url_credentials", r#"(?i)\b([a-z][a-z0-9+.\-]*://[^/\s:@]+:)([^@\s/]+)(@)"#, 0, 2),
    (
        "assignment",
        r#"(?i)\b([a-z0-9_\-]*(?:api[_\-]?key|secret|token|password|passwd|credential|auth)[a-z0-9_\-]*\s*[=:]\s*)(['\"]?)([^\s'\"&,;]{6,})\2"#,
        0,
        3,
    ),
    ("cli_flag", r#"(?i)(\s--?(?:api[_\-]?key|token|password|secret)[= ])(\S{6,})"#, 0, 2),
];

/// Keys whose values are always masked in structured data.
const SENSITIVE_KEYS: [&str; 19] = [
    "access_token",
    "api-key",
    "api_key",
    "apikey",
    "auth",
    "authorization",
    "client_secret",
    "cookie",
    "credential",
    "credentials",
    "passwd",
    "password",
    "private_key",
    "refresh_token",
    "secret",
    "session",
    "session_id",
    "set-cookie",
    "token",
];
const SENSITIVE_HINTS: [&str; 5] = ["secret", "token", "password", "apikey", "credential"];

struct Secret {
    name: &'static str,
    regex: Regex,
    group: usize,
}

fn secrets() -> &'static [Secret] {
    static ALL: OnceLock<Vec<Secret>> = OnceLock::new();
    ALL.get_or_init(|| {
        PATTERNS
            .iter()
            .map(|(name, p, flags, group)| Secret {
                name,
                regex: Regex::new(p, *flags).expect("redactor pattern"),
                group: *group,
            })
            .collect()
    })
}

/// Words that name a secret, for `variable_name`.
const SECRET_WORDS: [&str; 7] = ["apikey", "api_key", "auth", "credential", "password", "secret", "token"];
/// Types and literals that follow `password:` or `token =` in code.
const CODE_WORDS: [&str; 14] = [
    "Boolean",
    "Buffer",
    "Integer",
    "Optional",
    "SecretStr",
    "String",
    "boolean",
    "integer",
    "nullable",
    "number",
    "object",
    "required",
    "string",
    "undefined",
];

/// `process.env.JWT_SECRET`, `req?.body?.password`: a lowercase root and short names, unlike the dotted keys
/// of Discord (`MTAx...`) or SendGrid (`SG....`).
fn dotted_path(value: &str) -> bool {
    let parts: Vec<&str> =
        value.trim_end_matches(['!', '?']).split('.').map(|p| p.trim_end_matches(['!', '?'])).collect();
    parts.len() > 1
        && parts[0].starts_with(|c: char| c.is_ascii_lowercase() || c == '_')
        && parts.iter().all(|p| {
            p.len() <= 40
                && p.starts_with(|c: char| c.is_ascii_alphabetic() || c == '_')
                && p.chars().all(|c| c.is_ascii_alphanumeric() || c == '_')
        })
}

/// `$VAR`, `${VAR}`, `$(cmd)`, `<your key>`, `{password}`: filled in elsewhere. A `$2y$...` hash is not one.
fn placeholder(value: &str) -> bool {
    match value.strip_prefix('$') {
        Some(rest) => rest.starts_with(|c: char| c.is_ascii_alphabetic() || c == '_' || c == '{' || c == '('),
        None => value.starts_with(['<', '{', '%', '`', ':']),
    }
}

/// A variable named after the secret it holds (`self.password = password`, `token = accessToken`), not the secret.
fn variable_name(key: &str, value: &str) -> bool {
    if !value.chars().all(|c| c.is_ascii_alphabetic() || c == '_') {
        return false;
    }
    let lowered = value.to_ascii_lowercase();
    let joined = value.contains('_')
        || value.chars().zip(value.chars().skip(1)).any(|(a, b)| a.is_lowercase() && b.is_uppercase());
    lowered == key || (joined && SECRET_WORDS.iter().any(|w| lowered.contains(w)))
}

/// "basic configuration", "bearer responsibilities": a word of a sentence, not an encoded login.
fn ordinary_word(value: &str) -> bool {
    value.trim_end_matches('.').split('-').all(|part| {
        part.chars().next().is_some_and(|c| c.is_ascii_alphabetic())
            && part.chars().skip(1).all(|c| c.is_ascii_lowercase())
    })
}

/// In a tool result the model reads and edits, a value that is plainly code or prose is not a secret. Quoted
/// literals and key-shaped strings are still masked; logs and audit records never ask this.
fn plain_code(secret: &Secret, text: &[char], m: &Match) -> bool {
    let group = |i: usize| m.span(i).map(|(a, b)| text[a..b].iter().collect::<String>()).unwrap_or_default();
    let value = group(secret.group);
    match secret.name {
        "bearer_header" | "basic_header" => ordinary_word(&value),
        "url_credentials" => placeholder(&value),
        "cli_flag" => placeholder(value.trim_start_matches(['"', '\''])),
        "assignment" => {
            // group 1 is the name with its "=" or ":": "DB_PASSWORD = "
            let key = group(1).trim_end().trim_end_matches(['=', ':']).trim_end().to_ascii_lowercase();
            // "author" holds "auth", but names a person
            if key.contains("author") && !key.contains("authori") {
                return true;
            }
            group(2).is_empty()
                && (placeholder(&value)
                    || value.contains(['(', ')', '[', ']', '{', '}'])
                    || value.contains("::")
                    || value.contains("->")
                    || dotted_path(&value)
                    || CODE_WORDS.contains(&value.as_str())
                    || variable_name(&key, &value)
                    || (key.contains("token") && value.chars().all(|c| c.is_ascii_digit() || c == '_')))
        }
        _ => false,
    }
}

/// `SecretPattern.mask`: the whole match replaced (a `re.sub` template), or only the secret group.
fn mask(secret: &Secret, text: &[char], replacement: &str, keep_code: bool) -> Result<String, Error> {
    if secret.group == 0 {
        return secret.regex.sub_chars(replacement, text, 0);
    }
    Ok(secret.regex.sub_with_chars(text, 0, |chars, m| match m.span(secret.group) {
        None => chars[m.start()..m.end()].iter().collect(),
        Some(_) if keep_code && plain_code(secret, chars, m) => chars[m.start()..m.end()].iter().collect(),
        Some((a, b)) => {
            let mut out: String = chars[m.start()..a].iter().collect();
            out.push_str(replacement);
            out.extend(&chars[b..m.end()]);
            out
        }
    }))
}

/// `Redactor.scrub`: every detected secret masked; a result longer than `max_string` characters is cut.
pub fn scrub(text: &str, replacement: &str, max_string: usize) -> Result<String, Error> {
    scrub_with(text, replacement, max_string, false)
}

/// `scrub`, leaving code and prose readable when `keep_code` is set (tool results, see `plain_code`).
pub fn scrub_with(text: &str, replacement: &str, max_string: usize, keep_code: bool) -> Result<String, Error> {
    if text.is_empty() {
        return Ok(String::new());
    }
    let mut out = text.to_string();
    let mut chars: Vec<char> = out.chars().collect();
    for secret in secrets() {
        if secret.regex.search_at(&chars, 0).is_some() {
            out = mask(secret, &chars, replacement, keep_code)?;
            chars = out.chars().collect();
        }
    }
    if chars.len() > max_string {
        out = chars[..max_string].iter().collect::<String>() + "…<truncated>";
    }
    Ok(out)
}

/// `Redactor.contains_secret`.
pub fn contains_secret(text: &str) -> bool {
    if text.is_empty() {
        return false;
    }
    let chars: Vec<char> = text.chars().collect();
    secrets().iter().any(|s| s.regex.search_at(&chars, 0).is_some())
}

/// `Redactor.find`: the names of the patterns that matched, never the values.
pub fn find(text: &str) -> Vec<&'static str> {
    if text.is_empty() {
        return Vec::new();
    }
    let chars: Vec<char> = text.chars().collect();
    secrets().iter().filter(|s| s.regex.search_at(&chars, 0).is_some()).map(|s| s.name).collect()
}

/// `_is_sensitive_key`.
pub fn is_sensitive_key(key: &str) -> bool {
    let lowered = key.to_lowercase();
    let lowered = pytext::strip(&lowered);
    SENSITIVE_KEYS.contains(&lowered) || SENSITIVE_HINTS.iter().any(|h| lowered.contains(h))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn masks_like_python() {
        let key = format!("sk-{}", "a".repeat(24));
        assert_eq!(scrub(&format!("token={key}"), MASK, 8000).unwrap(), "token=***REDACTED***");
        // The "assignment" pattern also takes "Bearer" after "Authorization:", as the Python does.
        assert_eq!(
            scrub("Authorization: Bearer abcdefghijklmnop", MASK, 8000).unwrap(),
            "Authorization: ***REDACTED*** ***REDACTED***"
        );
        assert_eq!(scrub("Bearer abcdefghijklmnop", MASK, 8000).unwrap(), "Bearer ***REDACTED***");
        assert_eq!(scrub("postgres://user:hunter2@db/x", MASK, 8000).unwrap(), "postgres://user:***REDACTED***@db/x");
        assert_eq!(scrub("nothing here", MASK, 8000).unwrap(), "nothing here");
        assert_eq!(scrub("abcdef", MASK, 3).unwrap(), "abc…<truncated>");
        assert_eq!(find("aws AKIAABCDEFGHIJKLMNOP"), ["aws_access_key"]);
        assert!(is_sensitive_key(" X-Api-Token ") && !is_sensitive_key("name"));
    }

    #[test]
    fn tool_results_keep_code_and_still_hide_literals() {
        let kept = [
            r#"password = request.form["password"]"#,
            "self.password = password",
            "  accessToken: string;",
            "max_tokens = 120000",
            "secret: process.env.JWT_SECRET!,",
            "$password = Hash::make($request->password);",
            "postgres://{user}:{password}@db/app",
            "docker login --password $DOCKER_PASSWORD",
            "This is a basic configuration.",
            "author: Radityaputra",
        ];
        for line in kept {
            assert_eq!(scrub_with(line, MASK, 8000, true).unwrap(), line);
        }
        let hidden = [
            r#"password = "rahasia123""#,
            "DB_PASSWORD=s3cretPassw0rd",
            "PASSWORD=supersecret",
            "Bearer abc123def456ghi789",
            "DISCORD_TOKEN=MTAxNDQ3.GaBcDe.f4k3t0k3nXyZ0123456789abcdef",
            "SENDGRID_API_KEY=SG.aB3dE6fG9h.Jk2mN5pQ8sT1vW4yZ7bC0eF3",
            "password: $2y$10$abcdefghijklmnopqrstuv",
        ];
        for line in hidden {
            assert!(scrub_with(line, MASK, 8000, true).unwrap().contains(MASK), "{line}");
        }
    }
}

#[cfg(test)]
mod bench {
    use super::*;

    #[test]
    #[ignore]
    fn per_pattern_timing() {
        let path = std::env::var("PYRE_BENCH_TEXTS").expect("PYRE_BENCH_TEXTS");
        let texts: Vec<String> = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
        let chars: Vec<Vec<char>> = texts.iter().map(|t| t.chars().collect()).collect();
        for s in secrets() {
            let t = std::time::Instant::now();
            let mut hits = 0;
            for _ in 0..5 {
                for c in &chars {
                    hits += s.regex.search_at(c, 0).is_some() as usize;
                }
            }
            println!("BENCH {:18} {:8.1} ms  hits {}", s.name, t.elapsed().as_secs_f64() * 1000.0 / 5.0, hits / 5);
        }
        let t = std::time::Instant::now();
        for _ in 0..5 {
            for x in &texts {
                let _: Vec<char> = x.chars().collect();
            }
        }
        println!("BENCH collect chars       {:8.1} ms", t.elapsed().as_secs_f64() * 1000.0 / 5.0);
    }
}
