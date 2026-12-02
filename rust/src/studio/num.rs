//! C's number readers as the engine used them: `atof`, `atoi` and `strtof` read the longest number at
//! the start of the text (after spaces) and ignore the rest, 0 when there is none.

/// The length of the decimal number at the start of `s` (sign, digits, point, exponent), or None.
fn number_len(s: &[u8]) -> Option<usize> {
    let mut i = 0;
    if i < s.len() && (s[i] == b'+' || s[i] == b'-') {
        i += 1;
    }
    let int_start = i;
    while i < s.len() && s[i].is_ascii_digit() {
        i += 1;
    }
    let mut digits = i - int_start;
    if i < s.len() && s[i] == b'.' {
        i += 1;
        let frac_start = i;
        while i < s.len() && s[i].is_ascii_digit() {
            i += 1;
        }
        digits += i - frac_start;
    }
    if digits == 0 {
        return None;
    }
    if i < s.len() && (s[i] == b'e' || s[i] == b'E') {
        let mut j = i + 1;
        if j < s.len() && (s[j] == b'+' || s[j] == b'-') {
            j += 1;
        }
        let exp_start = j;
        while j < s.len() && s[j].is_ascii_digit() {
            j += 1;
        }
        if j > exp_start {
            i = j;
        }
    }
    Some(i)
}

/// The words strtod reads besides digits: inf, infinity, nan (any case, with a sign).
fn special(s: &str) -> Option<(f64, usize)> {
    let (sign, body, skip) = match s.as_bytes().first() {
        Some(b'-') => (-1.0, &s[1..], 1),
        Some(b'+') => (1.0, &s[1..], 1),
        _ => (1.0, s, 0),
    };
    let lower: String = body.chars().take(8).collect::<String>().to_ascii_lowercase();
    if lower.starts_with("infinity") {
        Some((sign * f64::INFINITY, skip + 8))
    } else if lower.starts_with("inf") {
        Some((sign * f64::INFINITY, skip + 3))
    } else if lower.starts_with("nan") {
        Some((f64::NAN, skip + 3))
    } else {
        None
    }
}

/// strtod at the start of `s` (no leading spaces skipped): the value and the bytes it used.
pub fn strtod_prefix(s: &str) -> Option<(f64, usize)> {
    match number_len(s.as_bytes()) {
        Some(n) => s[..n].parse::<f64>().ok().map(|v| (v, n)),
        None => special(s),
    }
}

/// strtof at the start of `s`: rounded once, straight to a float, as C does.
pub fn strtof_prefix(s: &str) -> Option<(f32, usize)> {
    match number_len(s.as_bytes()) {
        Some(n) => s[..n].parse::<f32>().ok().map(|v| (v, n)),
        None => special(s).map(|(v, n)| (v as f32, n)),
    }
}

fn skip_space(s: &str) -> &str {
    s.trim_start_matches([' ', '\t', '\n', '\r', '\x0b', '\x0c'])
}

pub fn atof(s: &str) -> f64 {
    strtod_prefix(skip_space(s)).map_or(0.0, |(v, _)| v)
}

/// atoi/strtol: the integer at the start, saturated where C's would be undefined.
pub fn atol(s: &str) -> i64 {
    let s = skip_space(s).as_bytes();
    let (neg, mut i) = match s.first() {
        Some(b'-') => (true, 1),
        Some(b'+') => (false, 1),
        _ => (false, 0),
    };
    let mut v: i64 = 0;
    while i < s.len() && s[i].is_ascii_digit() {
        v = v.saturating_mul(10).saturating_add(i64::from(s[i] - b'0'));
        i += 1;
    }
    if neg { -v } else { v }
}

pub fn atoi(s: &str) -> i32 {
    atol(s).clamp(i64::from(i32::MIN), i64::from(i32::MAX)) as i32
}

/// strtoul(s, NULL, 10) as the 32-bit unsigned the wiggle seed is (a minus sign wraps, as in C).
pub fn atou32(s: &str) -> u32 {
    atol(s) as u32
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_like_c() {
        assert_eq!(atof("1.5abc"), 1.5);
        assert_eq!(atof("  -2e3"), -2000.0);
        assert_eq!(atof("3e"), 3.0);
        assert_eq!(atof("."), 0.0);
        assert_eq!(atof("inf"), f64::INFINITY);
        assert_eq!(atoi("42px"), 42);
        assert_eq!(atoi("-7"), -7);
        assert_eq!(atoi("x"), 0);
        assert_eq!(strtof_prefix("10-5"), Some((10.0, 2)));
        assert_eq!(strtof_prefix(".5.5"), Some((0.5, 2)));
        assert_eq!(strtof_prefix("-"), None);
    }
}
