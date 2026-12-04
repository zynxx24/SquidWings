//! Python's text rules, for code ported from Python that must answer exactly as it did.
//!
//! Rust's `char::is_alphabetic` and `split_whitespace` follow other Unicode properties than Python's
//! `str.isalpha`, `str.isspace` and the `\w` of `re` (combining marks, U+001C to U+001F), so ported
//! code that groups words or finds letters asks these instead.

use crate::pystr_tables::{CASE_IGNORABLE, LOWER_FULL, SIGMA_CASED, UPPER_FULL};
use unicode_properties::{GeneralCategory, UnicodeGeneralCategory};

/// `str.isalpha` for one character: the letter categories (Lu, Ll, Lt, Lm, Lo).
pub fn is_alpha(c: char) -> bool {
    matches!(
        c.general_category(),
        GeneralCategory::UppercaseLetter
            | GeneralCategory::LowercaseLetter
            | GeneralCategory::TitlecaseLetter
            | GeneralCategory::ModifierLetter
            | GeneralCategory::OtherLetter
    )
}

/// `str.isdecimal` for one character, which is also `\d` in `re`: category Nd.
pub fn is_decimal(c: char) -> bool {
    c.general_category() == GeneralCategory::DecimalNumber
}

/// `str.isalnum` for one character: a letter or any number (Nd, Nl, No).
/// Code points whose decimal value is 0 (Unicode 16.0.0, Python's tables); every decimal
/// digit is one of these plus its value.
const DECIMAL_ZEROS: [u32; 76] = [
    0x30, 0x660, 0x6f0, 0x7c0, 0x966, 0x9e6, 0xa66, 0xae6, 0xb66, 0xbe6, 0xc66, 0xce6, 0xd66, 0xde6, 0xe50, 0xed0,
    0xf20, 0x1040, 0x1090, 0x17e0, 0x1810, 0x1946, 0x19d0, 0x1a80, 0x1a90, 0x1b50, 0x1bb0, 0x1c40, 0x1c50, 0xa620,
    0xa8d0, 0xa900, 0xa9d0, 0xa9f0, 0xaa50, 0xabf0, 0xff10, 0x104a0, 0x10d30, 0x10d40, 0x11066, 0x110f0, 0x11136,
    0x111d0, 0x112f0, 0x11450, 0x114d0, 0x11650, 0x116c0, 0x116d0, 0x116da, 0x11730, 0x118e0, 0x11950, 0x11bf0,
    0x11c50, 0x11d50, 0x11da0, 0x11f50, 0x16130, 0x16a60, 0x16ac0, 0x16b50, 0x16d70, 0x1ccf0, 0x1d7ce, 0x1d7d8,
    0x1d7e2, 0x1d7ec, 0x1d7f6, 0x1e140, 0x1e2f0, 0x1e4f0, 0x1e5f1, 0x1e950, 0x1fbf0,
];

/// Characters Python's `str.isdigit` accepts that are not decimal (superscripts, circled digits...).
const DIGIT_ONLY: [(u32, u32); 20] = [
    (0xb2, 0xb3),
    (0xb9, 0xb9),
    (0x1369, 0x1371),
    (0x19da, 0x19da),
    (0x2070, 0x2070),
    (0x2074, 0x2079),
    (0x2080, 0x2089),
    (0x2460, 0x2468),
    (0x2474, 0x247c),
    (0x2488, 0x2490),
    (0x24ea, 0x24ea),
    (0x24f5, 0x24fd),
    (0x24ff, 0x24ff),
    (0x2776, 0x277e),
    (0x2780, 0x2788),
    (0x278a, 0x2792),
    (0x10a40, 0x10a43),
    (0x10e60, 0x10e68),
    (0x11052, 0x1105a),
    (0x1f100, 0x1f10a),
];

/// The value of a decimal digit, as `int()` and `float()` read it (`unicodedata.decimal`).
pub fn decimal_value(c: char) -> Option<u32> {
    if !is_decimal(c) {
        return None;
    }
    let code = c as u32;
    let at = DECIMAL_ZEROS.partition_point(|&z| z <= code);
    at.checked_sub(1).map(|i| code - DECIMAL_ZEROS[i]).filter(|&v| v <= 9)
}

/// Python's `str.isdigit` for one character.
pub fn is_digit(c: char) -> bool {
    is_decimal(c) || DIGIT_ONLY.iter().any(|&(lo, hi)| (lo..=hi).contains(&(c as u32)))
}

/// Decimal digits made ASCII, the way `int()` and `float()` read them; other characters stay.
pub fn ascii_digits(text: &str) -> String {
    text.chars().map(|c| decimal_value(c).map_or(c, |v| char::from_digit(v, 10).unwrap_or(c))).collect()
}

pub fn is_alnum(c: char) -> bool {
    is_alpha(c)
        || matches!(
            c.general_category(),
            GeneralCategory::DecimalNumber | GeneralCategory::LetterNumber | GeneralCategory::OtherNumber
        )
}

/// `\w` in a `re` pattern on `str`.
pub fn is_word(c: char) -> bool {
    is_alnum(c) || c == '_'
}

/// `[^\W\d_]` in a `re` pattern: a word character that is not a digit or the underscore.
pub fn is_word_letter(c: char) -> bool {
    is_alnum(c) && !is_decimal(c) && c != '_'
}

/// `str.isspace` for one character: Rust's whitespace plus the four separators U+001C to U+001F.
pub fn is_space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

/// `str.isspace` for a string: not empty, and every character a space.
pub fn all_space(text: &str) -> bool {
    !text.is_empty() && text.chars().all(is_space)
}

/// `str.strip()`.
pub fn strip(text: &str) -> &str {
    text.trim_matches(is_space)
}

/// `str.rstrip()`.
pub fn rstrip(text: &str) -> &str {
    text.trim_end_matches(is_space)
}

/// `str.split()` with no separator.
pub fn split(text: &str) -> impl Iterator<Item = &str> {
    text.split(is_space).filter(|piece| !piece.is_empty())
}

fn is_title(c: char) -> bool {
    c.general_category() == GeneralCategory::TitlecaseLetter
}

/// `str.isupper()`: at least one upper-case letter and no lower-case or title-case one.
pub fn is_upper(text: &str) -> bool {
    let mut cased = false;
    for c in text.chars() {
        if c.is_lowercase() || is_title(c) {
            return false;
        }
        cased |= c.is_uppercase();
    }
    cased
}

/// `str.islower()`: at least one lower-case letter and no upper-case or title-case one.
pub fn is_lower(text: &str) -> bool {
    let mut cased = false;
    for c in text.chars() {
        if c.is_uppercase() || is_title(c) {
            return false;
        }
        cased |= c.is_lowercase();
    }
    cased
}

/// `round(value, digits)`: the nearest multiple of 10^-digits, ties to even on the exact binary value.
pub fn round(value: f64, digits: usize) -> f64 {
    if !value.is_finite() {
        return value;
    }
    format!("{value:.digits$}").parse().unwrap_or(value)
}

/// Python 3.12's `sum()` of floats: Neumaier's compensated sum, so a column of values adds up the
/// way Python adds it, to the last bit.
pub fn fsum_like_python(values: impl IntoIterator<Item = f64>) -> f64 {
    let (mut total, mut compensation) = (0.0f64, 0.0f64);
    for value in values {
        let t = total + value;
        if total.abs() >= value.abs() {
            compensation += (total - t) + value;
        } else {
            compensation += (value - t) + total;
        }
        total = t;
    }
    if compensation != 0.0 && compensation.is_finite() { total + compensation } else { total }
}

/// `str.isprintable()` for one character: not a control, format, surrogate, private-use, unassigned or
/// separator character, except the plain space.
pub fn is_printable(c: char) -> bool {
    if c == ' ' {
        return true;
    }
    !matches!(
        c.general_category(),
        GeneralCategory::Control
            | GeneralCategory::Format
            | GeneralCategory::Surrogate
            | GeneralCategory::PrivateUse
            | GeneralCategory::Unassigned
            | GeneralCategory::LineSeparator
            | GeneralCategory::ParagraphSeparator
            | GeneralCategory::SpaceSeparator
    )
}

/// Python's `repr(text)`.
pub fn repr(text: &str) -> String {
    let quote = if text.contains('\'') && !text.contains('"') { '"' } else { '\'' };
    let mut out = String::with_capacity(text.len() + 2);
    out.push(quote);
    for c in text.chars() {
        match c {
            _ if c == quote || c == '\\' => {
                out.push('\\');
                out.push(c);
            }
            '\t' => out.push_str("\\t"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            _ if c < ' ' || c == '\x7f' => out.push_str(&format!("\\x{:02x}", c as u32)),
            _ if c.is_ascii() || is_printable(c) => out.push(c),
            _ if (c as u32) <= 0xff => out.push_str(&format!("\\x{:02x}", c as u32)),
            _ if (c as u32) <= 0xffff => out.push_str(&format!("\\u{:04x}", c as u32)),
            _ => out.push_str(&format!("\\U{:08x}", c as u32)),
        }
    }
    out.push(quote);
    out
}

/// Python's `int(text)` for a str, base 10: Unicode spaces and decimal digits count, single
/// underscores may sit between digits. A value past i64 is clamped (callers only compare it).
pub fn parse_int(text: &str) -> Result<i64, String> {
    // Non-ASCII spaces become ' ', non-ASCII decimals their digit, anything else non-ASCII fails;
    // then the ASCII rules apply (so '\x1c' is not stripped, as in CPython).
    let ascii: Option<String> = text
        .chars()
        .map(|c| {
            if c.is_ascii() {
                Some(c)
            } else if is_space(c) {
                Some(' ')
            } else {
                decimal_value(c).and_then(|d| char::from_digit(d, 10))
            }
        })
        .collect();
    let invalid =
        || format!("invalid literal for int() with base 10: {}", repr(text).chars().take(200).collect::<String>());
    let ascii = ascii.ok_or_else(invalid)?;
    let body = ascii.trim_matches(|c: char| matches!(c, ' ' | '\t' | '\n' | '\r' | '\x0b' | '\x0c'));
    let (negative, digits) = match body.as_bytes().first() {
        Some(b'-') => (true, &body[1..]),
        Some(b'+') => (false, &body[1..]),
        _ => (false, body),
    };
    let bytes = digits.as_bytes();
    let well_formed = !bytes.is_empty()
        && bytes[0].is_ascii_digit()
        && bytes[bytes.len() - 1].is_ascii_digit()
        && bytes.iter().all(|b| b.is_ascii_digit() || *b == b'_')
        && !digits.contains("__");
    if !well_formed {
        return Err(invalid());
    }
    let mut value: i64 = 0;
    for b in bytes.iter().filter(|b| b.is_ascii_digit()) {
        value = value.saturating_mul(10).saturating_add(i64::from(b - b'0'));
    }
    Ok(if negative { -value } else { value })
}

fn in_ranges(table: &[(u32, u32)], c: char) -> bool {
    let c = c as u32;
    let i = table.partition_point(|r| r.1 < c);
    i < table.len() && table[i].0 <= c
}

fn push_mapped(out: &mut String, table: &[(u32, &[u32])], c: char) {
    match table.binary_search_by_key(&(c as u32), |e| e.0) {
        Ok(i) => out.extend(table[i].1.iter().filter_map(|&m| char::from_u32(m))),
        Err(_) => out.push(c),
    }
}

/// `str.lower()`: Python's full lowercase mapping (Unicode 16, not Rust's newer std tables), with CPython's
/// final-sigma rule for U+03A3: ς when a cased letter comes before it (case-ignorable characters skipped) and
/// none after it, else σ.
pub fn lower(text: &str) -> String {
    if text.is_ascii() {
        return text.to_ascii_lowercase();
    }
    let mut out = String::with_capacity(text.len());
    for (i, c) in text.char_indices() {
        if c.is_ascii() {
            out.push(c.to_ascii_lowercase());
        } else if c != '\u{3a3}' {
            push_mapped(&mut out, &LOWER_FULL, c);
        } else {
            let ignorable = |c: char| in_ranges(&CASE_IGNORABLE, c);
            let cased = |c: char| in_ranges(&SIGMA_CASED, c);
            let mut fin = text[..i].chars().rev().find(|&c| !ignorable(c)).is_some_and(cased);
            let after = &text[i + c.len_utf8()..];
            if fin && !after.is_empty() {
                fin = after.chars().find(|&c| !ignorable(c)).is_none_or(|c| !cased(c));
            }
            out.push(if fin { '\u{3c2}' } else { '\u{3c3}' });
        }
    }
    out
}

/// `str.upper()`: Python's full uppercase mapping (Unicode 16).
pub fn upper(text: &str) -> String {
    if text.is_ascii() {
        return text.to_ascii_uppercase();
    }
    let mut out = String::with_capacity(text.len());
    for c in text.chars() {
        push_mapped(&mut out, &UPPER_FULL, c);
    }
    out
}

/// Python `str.splitlines()`: splits on LF, CR, CRLF, VT, FF, FS, GS, RS, NEL, LS, PS; drops the breaks.
pub fn splitlines(text: &str) -> Vec<&str> {
    let is_break = |c: char| {
        matches!(
            c,
            '\n' | '\r' | '\u{0b}' | '\u{0c}' | '\u{1c}' | '\u{1d}' | '\u{1e}' | '\u{85}' | '\u{2028}' | '\u{2029}'
        )
    };
    let bytes = text.as_bytes();
    let mut out = Vec::new();
    let mut start = 0;
    let mut i = 0;
    while i < text.len() {
        let c = text[i..].chars().next().unwrap();
        if is_break(c) {
            out.push(&text[start..i]);
            // CRLF counts as one break.
            if c == '\r' && i + 1 < bytes.len() && bytes[i + 1] == b'\n' {
                i += 1;
            }
            i += c.len_utf8();
            start = i;
        } else {
            i += c.len_utf8();
        }
    }
    if start < text.len() {
        out.push(&text[start..]);
    }
    out
}

/// `repr(float)`: the shortest digits that read back, fixed between 1e-4 and 1e16, else with an exponent of
/// at least two digits (`1e+16`, `1.5e-05`), and `.0` on a whole number.
pub fn float_repr(value: f64) -> String {
    if value.is_nan() {
        return "nan".into();
    }
    if value.is_infinite() {
        return if value > 0.0 { "inf" } else { "-inf" }.into();
    }
    if value == 0.0 {
        return if value.is_sign_negative() { "-0.0" } else { "0.0" }.into();
    }
    // `{:e}` gives the shortest length that reads back; at that length the digits are taken from the exact,
    // half-even rounding, which is the closest string Python's repr picks (`{:e}` may round a tie up).
    let shortest = format!("{:e}", value.abs());
    let length = shortest.split_once('e').map_or(1, |(m, _)| m.chars().filter(char::is_ascii_digit).count());
    let sci = format!("{:.*e}", length.saturating_sub(1), value.abs());
    let (mantissa, exponent) = sci.split_once('e').expect("LowerExp has an exponent");
    let digits: String = mantissa.chars().filter(|c| *c != '.').collect();
    let decpt = exponent.parse::<i32>().expect("exponent") + 1;
    let sign = if value < 0.0 { "-" } else { "" };
    let n = digits.len() as i32;
    if -4 < decpt && decpt <= 16 {
        let body = if decpt <= 0 {
            format!("0.{}{digits}", "0".repeat((-decpt) as usize))
        } else if decpt >= n {
            format!("{digits}{}.0", "0".repeat((decpt - n) as usize))
        } else {
            format!("{}.{}", &digits[..decpt as usize], &digits[decpt as usize..])
        };
        return format!("{sign}{body}");
    }
    let rest = if n > 1 { format!(".{}", &digits[1..]) } else { String::new() };
    let exp = decpt - 1;
    format!("{sign}{}{rest}e{}{:02}", &digits[..1], if exp < 0 { '-' } else { '+' }, exp.abs())
}

/// `float(text)` for a str: Unicode spaces and decimal digits count, `_` only between digits, `inf`,
/// `infinity` and `nan` in any case with a sign; the error is Python's.
pub fn parse_float(text: &str) -> Result<f64, String> {
    let invalid = || format!("could not convert string to float: {}", repr(text));
    let ascii: String = text
        .chars()
        .map(|c| {
            if c.is_ascii() {
                c
            } else if is_space(c) {
                ' '
            } else {
                decimal_value(c).and_then(|d| char::from_digit(d, 10)).unwrap_or('?')
            }
        })
        .collect();
    let body = ascii.trim_matches(|c: char| matches!(c, ' ' | '\t' | '\n' | '\r' | '\x0b' | '\x0c'));
    let bytes = body.as_bytes();
    for (i, b) in bytes.iter().enumerate() {
        if *b == b'_' {
            let before = i > 0 && bytes[i - 1].is_ascii_digit();
            let after = bytes.get(i + 1).is_some_and(u8::is_ascii_digit);
            if !(before && after) {
                return Err(invalid());
            }
        }
    }
    let plain = body.replace('_', "");
    let (negative, unsigned) = match plain.as_bytes().first() {
        Some(b'-') => (true, &plain[1..]),
        Some(b'+') => (false, &plain[1..]),
        _ => (false, plain.as_str()),
    };
    let lowered = unsigned.to_ascii_lowercase();
    let magnitude = match lowered.as_str() {
        "inf" | "infinity" => f64::INFINITY,
        "nan" => f64::NAN,
        _ => {
            let b = unsigned.as_bytes();
            let mut i = 0;
            let int_digits = b.iter().take_while(|c| c.is_ascii_digit()).count();
            i += int_digits;
            let mut frac_digits = 0;
            if b.get(i) == Some(&b'.') {
                i += 1;
                frac_digits = b[i..].iter().take_while(|c| c.is_ascii_digit()).count();
                i += frac_digits;
            }
            if int_digits + frac_digits == 0 {
                return Err(invalid());
            }
            if matches!(b.get(i), Some(b'e' | b'E')) {
                i += 1;
                if matches!(b.get(i), Some(b'+' | b'-')) {
                    i += 1;
                }
                let exp_digits = b[i..].iter().take_while(|c| c.is_ascii_digit()).count();
                if exp_digits == 0 {
                    return Err(invalid());
                }
                i += exp_digits;
            }
            if i != b.len() {
                return Err(invalid());
            }
            unsigned.parse::<f64>().map_err(|_| invalid())?
        }
    };
    Ok(if negative { -magnitude } else { magnitude })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn letters_and_spaces_follow_python() {
        assert!(is_alpha('é') && !is_alpha('\u{0301}') && !is_alpha('5'));
        assert!(is_word_letter('²') && !is_word_letter('5') && !is_word_letter('_'));
        assert!(is_space('\u{1f}') && is_space('\u{a0}') && !is_space('x'));
        assert_eq!(split(" a\u{1c}b  c ").collect::<Vec<_>>(), ["a", "b", "c"]);
        assert!(is_upper("ABC-1") && !is_upper("AbC") && !is_upper("123"));
        assert!(is_lower("abc1") && !is_lower("aBc"));
    }

    #[test]
    fn round_and_sum_match_python() {
        assert_eq!(round(17.249999281249984, 3), 17.25);
        assert_eq!(round(0.0625, 3), 0.062); // python: round(0.0625, 3) == 0.062
        assert_eq!(round(2.675, 2), 2.67); // the binary value is below 2.675
        // python: sum([0.1] * 10) == 1.0 (3.12+), while adding left to right gives 0.9999999999999999
        assert_eq!(fsum_like_python([0.1; 10]), 1.0);
        assert_eq!(fsum_like_python([1e100, 1.0, -1e100]), 1.0);
    }
}
