//! markdown-it-py's `common/utils.py`: entities, escapes, the character classes the rules ask about, and
//! reference labels.

use super::tables::{ENTITIES, PUNCT};
use crate::pytext;

/// `entities[name]`: html.entities.html5 without the final ';'.
pub fn entity(name: &str) -> Option<&'static str> {
    ENTITIES.binary_search_by(|(key, _)| (*key).cmp(name)).ok().map(|i| ENTITIES[i].1)
}

pub fn is_valid_entity_code(c: u64) -> bool {
    !((0xD800..=0xDFFF).contains(&c)
        || (0xFDD0..=0xFDEF).contains(&c)
        || (c & 0xFFFF) == 0xFFFF
        || (c & 0xFFFF) == 0xFFFE
        || c <= 0x08
        || c == 0x0B
        || (0x0E..=0x1F).contains(&c)
        || (0x7F..=0x9F).contains(&c)
        || c > 0x10FFFF)
}

/// `chr(code)`. A lone surrogate cannot live in a Rust string; markdown-it never makes one from an
/// entity (they are not valid codes), so this only guards the type.
pub fn from_code_point(code: u64) -> char {
    char::from_u32(code as u32).unwrap_or('\u{FFFD}')
}

/// `isStrSpace`: a tab or a space.
pub fn is_str_space(c: char) -> bool {
    c == ' ' || c == '\t'
}

/// `isWhiteSpace`: Zs plus tab, line feed, vertical tab, form feed and carriage return.
pub fn is_white_space(c: char) -> bool {
    let c = c as u32;
    (0x2000..=0x200A).contains(&c) || matches!(c, 0x09..=0x0D | 0x20 | 0xA0 | 0x1680 | 0x202F | 0x205F | 0x3000)
}

/// The characters `mdTrim` removes: `isWhiteSpace` plus U+2028 and U+2029.
pub fn is_trim_char(c: char) -> bool {
    is_white_space(c) || c == '\u{2028}' || c == '\u{2029}'
}

/// `mdTrim`: `str.strip(MD_TRIM_CHARS)`.
pub fn md_trim(text: &str) -> &str {
    text.trim_matches(is_trim_char)
}

/// `isPunctChar`: Unicode categories P* and S* (Python's unicodedata).
pub fn is_punct_char(c: char) -> bool {
    let c = c as u32;
    PUNCT
        .binary_search_by(|&(lo, hi)| {
            if hi < c {
                std::cmp::Ordering::Less
            } else if lo > c {
                std::cmp::Ordering::Greater
            } else {
                std::cmp::Ordering::Equal
            }
        })
        .is_ok()
}

/// `isMdAsciiPunct`.
pub fn is_md_ascii_punct(c: char) -> bool {
    c.is_ascii_punctuation()
}

/// `escapeHtml`: `&`, `<`, `>` and `"` (not `'`).
pub fn escape_html(raw: &str) -> String {
    if !raw.contains(['&', '<', '>', '"']) {
        return raw.to_string();
    }
    let mut out = String::with_capacity(raw.len() + 16);
    for c in raw.chars() {
        match c {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '"' => out.push_str("&quot;"),
            c => out.push(c),
        }
    }
    out
}

fn is_escapable(c: char) -> bool {
    c.is_ascii_punctuation()
}

/// `replaceEntityPattern(match, name)`.
fn replace_entity(whole: &str, name: &str) -> String {
    if let Some(found) = entity(name) {
        return found.to_string();
    }
    let code = if let Some(digits) = name.strip_prefix('#') {
        if !digits.is_empty() && digits.len() <= 8 && digits.bytes().all(|b| b.is_ascii_digit()) {
            digits.parse::<u64>().ok()
        } else if let Some(hex) = digits.strip_prefix(['x', 'X']) {
            if !hex.is_empty() && hex.len() <= 8 && hex.bytes().all(|b| b.is_ascii_hexdigit()) {
                u64::from_str_radix(hex, 16).ok()
            } else {
                None
            }
        } else {
            None
        }
    } else {
        None
    };
    match code {
        Some(code) if is_valid_entity_code(code) => from_code_point(code).to_string(),
        _ => whole.to_string(),
    }
}

/// The length of `[a-z#][a-z0-9]{1,31};` (IGNORECASE) at the start of `rest`, the ';' included. Python's
/// class also takes U+0130, U+0131, U+017F and U+212A, but a name with one of them is no entity and is
/// written back as it was, with nothing inside it that another match could use, so ASCII answers the same.
fn entity_name_len(rest: &[char]) -> Option<usize> {
    let first = *rest.first()?;
    if !(first.is_ascii_alphabetic() || first == '#') {
        return None;
    }
    let run = rest[1..].iter().take_while(|c| c.is_ascii_alphanumeric()).count();
    if (1..=31).contains(&run) && rest.get(1 + run) == Some(&';') { Some(run + 2) } else { None }
}

/// `unescapeAll`: backslash escapes and entities.
pub fn unescape_all(text: &str) -> String {
    if !text.contains(['\\', '&']) {
        return text.to_string();
    }
    let chars: Vec<char> = text.chars().collect();
    let mut out = String::with_capacity(text.len());
    let mut i = 0;
    while i < chars.len() {
        let c = chars[i];
        if c == '\\'
            && let Some(&next) = chars.get(i + 1)
            && is_escapable(next)
        {
            out.push(next);
            i += 2;
            continue;
        } else if c == '&'
            && let Some(len) = entity_name_len(&chars[i + 1..])
        {
            let whole: String = chars[i..i + 1 + len].iter().collect();
            let name: String = chars[i + 1..i + len].iter().collect();
            out.push_str(&replace_entity(&whole, &name));
            i += 1 + len;
            continue;
        }
        out.push(c);
        i += 1;
    }
    out
}

/// `normalizeReference`: trimmed, inner whitespace runs as one space, then `.lower().upper()`.
pub fn normalize_reference(text: &str) -> String {
    let trimmed = md_trim(text);
    let mut collapsed = String::with_capacity(trimmed.len());
    let mut in_run = false;
    for c in trimmed.chars() {
        if is_trim_char(c) {
            if !in_run {
                collapsed.push(' ');
            }
            in_run = true;
        } else {
            collapsed.push(c);
            in_run = false;
        }
    }
    pytext::upper(&pytext::lower(&collapsed))
}

/// `isLinkOpen`: `^<a[>\s]`, IGNORECASE.
pub fn is_link_open(text: &str) -> bool {
    let mut chars = text.chars();
    chars.next() == Some('<')
        && matches!(chars.next(), Some('a' | 'A'))
        && chars.next().is_some_and(|c| c == '>' || pytext::is_space(c))
}

/// `isLinkClose`: `^</a\s*>`, IGNORECASE.
pub fn is_link_close(text: &str) -> bool {
    let Some(rest) = text.strip_prefix("</") else { return false };
    let mut chars = rest.chars();
    if !matches!(chars.next(), Some('a' | 'A')) {
        return false;
    }
    chars.find(|c| !pytext::is_space(*c)) == Some('>')
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn utils_like_markdown_it_py() {
        assert_eq!(entity("amp"), Some("&"));
        assert_eq!(entity("nbsp"), Some("\u{a0}"));
        assert_eq!(unescape_all(r"a\*b &amp; &#65; &#x42; &bogus; &#0; \q"), "a*b & A B &bogus; &#0; \\q");
        assert_eq!(normalize_reference("  Foo \t\n Bar ẞ "), "FOO BAR SS");
        assert!(is_link_open("<a href") && is_link_open("<A>") && !is_link_open("<ab>"));
        assert!(is_link_close("</a  >") && !is_link_close("</a b>"));
        assert!(is_punct_char('—') && is_punct_char('$') && !is_punct_char('a'));
        assert_eq!(md_trim("\u{2028} x \u{a0}"), "x");
    }
}
