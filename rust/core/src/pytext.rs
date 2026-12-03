//! Python's text rules, for code ported from Python that must answer exactly as it did.
//!
//! Rust's `char::is_alphabetic` and `split_whitespace` follow other Unicode properties than Python's
//! `str.isalpha`, `str.isspace` and the `\w` of `re` (combining marks, U+001C to U+001F), so ported
//! code that groups words or finds letters asks these instead.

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
