//! Python's `datetime` and `zoneinfo`, for code ported from Python that must answer exactly as it did.
//!
//! What is reproduced, from CPython 3.14 (`Modules/_datetimemodule.c`, `Lib/zoneinfo/_zoneinfo.py`):
//! * the proleptic Gregorian calendar, `toordinal`, `weekday`, `isocalendar`;
//! * `timedelta` (normalised days/seconds/microseconds, its float constructor with round-half-even on the
//!   leftover microseconds, the "days=N; must have magnitude <= 999999999" overflow with N exact however big);
//! * aware arithmetic as Python does it: adding a timedelta moves the wall clock and keeps the zone; comparing or
//!   subtracting two datetimes whose zone is *the same object* ignores the offsets, otherwise both go to UTC;
//! * zones: `zoneinfo.ZoneInfo` read from the system TZif files (TZPATH), with the POSIX TZ string for times
//!   after the last transition and the fold rules of `_find_trans` and `fromutc`; dateutil's `tzutc` and
//!   `tzoffset`; `datetime.timezone.utc`;
//! * `fromtimestamp` with its three failures (NaN, time_t range, glibc gmtime's EOVERFLOW), `timestamp`,
//!   `isoformat`, and the `strftime` directives in the C locale.
//!
//! Errors are the message `str(exc)` gives.

use std::collections::HashMap;
use std::sync::{Arc, Mutex, OnceLock};

pub type R<T> = Result<T, String>;

pub const MAX_DELTA_DAYS: i64 = 999_999_999;
const US: i128 = 1_000_000;
const DAY_US: i128 = 86_400 * US;

// ── calendar ───────────────────────────────────────────────────────────────────

pub fn is_leap(y: i64) -> bool {
    y % 4 == 0 && (y % 100 != 0 || y % 400 == 0)
}

pub fn days_in_month(y: i64, m: i64) -> i64 {
    match m {
        2 if is_leap(y) => 29,
        2 => 28,
        4 | 6 | 9 | 11 => 30,
        _ => 31,
    }
}

fn days_before_year(y: i64) -> i64 {
    let y = y - 1;
    y * 365 + y.div_euclid(4) - y.div_euclid(100) + y.div_euclid(400)
}

fn days_before_month(y: i64, m: i64) -> i64 {
    const BEFORE: [i64; 13] = [0, 0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334];
    BEFORE[m as usize] + i64::from(m > 2 && is_leap(y))
}

/// `date(y, m, d).toordinal()` (no range check).
pub fn ymd_to_ord(y: i64, m: i64, d: i64) -> i64 {
    days_before_year(y) + days_before_month(y, m) + d
}

/// `date.fromordinal(n)` fields (CPython's `ord_to_ymd`), any n.
pub fn ord_to_ymd(n: i64) -> (i64, i64, i64) {
    let n = n - 1;
    let (n400, n) = (n.div_euclid(146_097), n.rem_euclid(146_097));
    let mut year = n400 * 400 + 1;
    let (n100, n) = (n / 36_524, n % 36_524);
    let (n4, n) = (n / 1_461, n % 1_461);
    let (n1, n) = (n / 365, n % 365);
    year += n100 * 100 + n4 * 4 + n1;
    if n1 == 4 || n100 == 4 {
        return (year - 1, 12, 31);
    }
    let leap = n1 == 3 && (n4 != 24 || n100 == 3);
    let mut month = (n + 50) >> 5;
    let mut preceding =
        days_before_month(year, month) - i64::from(month > 2 && is_leap(year)) + i64::from(month > 2 && leap);
    if preceding > n {
        month -= 1;
        preceding -= if month == 2 && leap { 29 } else { days_in_month(year, month) };
    }
    (year, month, n - preceding + 1)
}

/// Monday 0 .. Sunday 6.
pub fn weekday_of_ord(n: i64) -> i64 {
    (n + 6).rem_euclid(7)
}

fn iso_week1_monday(year: i64) -> i64 {
    let first = ymd_to_ord(year, 1, 1);
    let wd = (first + 6).rem_euclid(7);
    let mut monday = first - wd;
    if wd > 3 {
        monday += 7;
    }
    monday
}

/// `date.isocalendar()`: (ISO year, week, weekday 1..7).
pub fn isocalendar(y: i64, m: i64, d: i64) -> (i64, i64, i64) {
    let today = ymd_to_ord(y, m, d);
    let mut year = y;
    let mut week1 = iso_week1_monday(year);
    let mut week = (today - week1).div_euclid(7);
    let mut day = (today - week1).rem_euclid(7);
    if week < 0 {
        year -= 1;
        week1 = iso_week1_monday(year);
        week = (today - week1).div_euclid(7);
        day = (today - week1).rem_euclid(7);
    } else if week >= 52 && today >= iso_week1_monday(year + 1) {
        year += 1;
        week = 0;
    }
    (year, week + 1, day + 1)
}

pub const WEEKDAY_NAMES: [&str; 7] = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const MONTH_NAMES: [&str; 12] = [
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
];

// ── timedelta ──────────────────────────────────────────────────────────────────

/// Python's `timedelta`, normalised: seconds in 0..86400, micros in 0..1e6.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Default)]
pub struct Delta {
    pub days: i64,
    pub seconds: i64,
    pub micros: i64,
}

/// Python 3.14 turns the days of a timedelta into a C int before checking the range.
pub const C_INT_OVERFLOW: &str = "Python int too large to convert to C int";

/// The day count a timedelta may hold: a C int first, then at most 999999999 days either way.
fn check_days(days: i128) -> R<i64> {
    if days < i32::MIN as i128 || days > i32::MAX as i128 {
        return Err(C_INT_OVERFLOW.into());
    }
    if days.abs() > MAX_DELTA_DAYS as i128 {
        return Err(format!("days={days}; must have magnitude <= {MAX_DELTA_DAYS}"));
    }
    Ok(days as i64)
}

impl Delta {
    pub fn from_micros(total: i128) -> R<Delta> {
        let days = check_days(total.div_euclid(DAY_US))?;
        let rest = total.rem_euclid(DAY_US);
        Ok(Delta { days, seconds: (rest / US) as i64, micros: (rest % US) as i64 })
    }

    pub fn days(n: i64) -> R<Delta> {
        Delta::from_micros(n as i128 * DAY_US)
    }

    /// `timedelta(days=N)` for a Python int given in decimal digits (any size, any Unicode digits).
    pub fn days_from_int_text(text: &str) -> R<Delta> {
        let digits = crate::pytext::ascii_digits(text);
        match digits.parse::<i128>() {
            Ok(n) if n.unsigned_abs() < (1u128 << 64) => Delta::from_micros(n * DAY_US),
            Ok(_) => Err(C_INT_OVERFLOW.into()),
            Err(_) if digits.trim_start_matches(['+', '-']).bytes().all(|b| b.is_ascii_digit()) => {
                Err(C_INT_OVERFLOW.into())
            }
            Err(_) => Err(format!("invalid literal for int() with base 10: {}", crate::pytext::repr(text))),
        }
    }

    /// `timedelta(<unit>=x)` for one float argument, `unit_us` microseconds per unit (CPython's `accum`, with
    /// round-half-even on the leftover microseconds).
    pub fn from_float(x: f64, unit_us: i64) -> R<Delta> {
        if x.is_nan() {
            return Err("cannot convert float NaN to integer".into());
        }
        if x.is_infinite() {
            return Err("cannot convert float infinity to integer".into());
        }
        let int_part = x.trunc();
        let frac = x - int_part;
        if int_part.abs() >= 2f64.powi(126) / unit_us as f64 {
            return Err(C_INT_OVERFLOW.into()); // far beyond a C int of days
        }
        let mut sum = int_part as i128 * unit_us as i128;
        let mut leftover = 0.0f64;
        if frac != 0.0 {
            let d = unit_us as f64 * frac;
            let ip = d.trunc();
            sum += ip as i128;
            leftover = d - ip;
        }
        if leftover != 0.0 {
            let mut whole = leftover.round();
            if (whole - leftover).abs() == 0.5 {
                let odd = if sum.rem_euclid(2) == 1 { 1.0 } else { 0.0 };
                whole = 2.0 * ((leftover + odd) * 0.5).round() - odd;
            }
            sum += whole as i128;
        }
        Delta::from_micros(sum)
    }

    pub fn total_micros(&self) -> i128 {
        self.days as i128 * DAY_US + self.seconds as i128 * US + self.micros as i128
    }

    /// `total_seconds()`: microseconds / 10**6, correctly rounded.
    pub fn total_seconds(&self) -> f64 {
        div_round(self.total_micros(), US)
    }
}

/// `a / b` for integers, correctly rounded to the nearest float (Python's int true division), b > 0.
pub fn div_round(a: i128, b: i128) -> f64 {
    if a == 0 {
        return 0.0;
    }
    let neg = a < 0;
    let (a, b) = (a.unsigned_abs(), b as u128);
    if a < (1 << 53) && b < (1 << 53) {
        let v = a as f64 / b as f64;
        return if neg { -v } else { v };
    }
    let la = 128 - a.leading_zeros() as i64;
    let lb = 128 - b.leading_zeros() as i64;
    let shift = 56 - (la - lb); // quotient ends up with 55..57 bits
    let (q, sticky) = if shift >= 0 {
        let n = a << shift;
        (n / b, !n.is_multiple_of(b))
    } else {
        let n = a >> (-shift);
        let lost = a & ((1u128 << (-shift)) - 1) != 0;
        (n / b, lost || !n.is_multiple_of(b))
    };
    let bits = 128 - q.leading_zeros() as i64;
    let extra = bits - 53;
    let mut mant = q >> extra;
    let rest = q & ((1u128 << extra) - 1);
    let half = 1u128 << (extra - 1);
    if rest > half || (rest == half && (sticky || mant & 1 == 1)) {
        mant += 1;
    }
    let exp = extra - shift;
    let v = mant as f64 * 2f64.powi(exp as i32);
    if neg { -v } else { v }
}

// ── zones ──────────────────────────────────────────────────────────────────────

#[derive(Clone, Debug, PartialEq)]
pub struct TtInfo {
    pub utcoff: i64,
    pub dstoff: i64,
    pub name: String,
}

#[derive(Clone, Debug)]
struct Rule {
    // (julian, d) or (month, week, weekday), and the time of day in seconds
    kind: RuleKind,
    secs: i64,
}

#[derive(Clone, Debug)]
enum RuleKind {
    Day { d: i64, julian: bool },
    Calendar { m: i64, w: i64, d: i64 },
}

impl Rule {
    fn year_to_epoch(&self, year: i64) -> i64 {
        let days_before = days_before_year(year) - EPOCH_ORD;
        let day = match self.kind {
            RuleKind::Day { d, julian } => {
                let mut d = d;
                if julian && d >= 59 && is_leap(year) {
                    d += 1;
                }
                days_before + d
            }
            RuleKind::Calendar { m, w, d } => {
                let first_day = weekday_of_ord(ymd_to_ord(year, m, 1));
                let dim = days_in_month(year, m);
                let mut month_day = (d - (first_day + 1)).rem_euclid(7) + 1;
                month_day += (w - 1) * 7;
                if month_day > dim {
                    month_day -= 7;
                }
                // _CalendarOffset._ymd2ord: days before year (post epoch) + days before month + day
                days_before + days_before_month(year, m) + month_day
            }
        };
        day * 86_400 + self.secs
    }
}

#[derive(Clone, Debug)]
struct TzStr {
    std: TtInfo,
    dst: TtInfo,
    start: Rule,
    end: Rule,
    dst_diff: i64,
}

impl TzStr {
    fn transitions(&self, year: i64) -> (i64, i64) {
        (self.start.year_to_epoch(year), self.end.year_to_epoch(year))
    }

    fn get(&self, ts: i64, year: i64, fold: u8) -> &TtInfo {
        let (mut start, mut end) = self.transitions(year);
        if (fold == 1) == (self.dst_diff >= 0) {
            end -= self.dst_diff;
        } else {
            start += self.dst_diff;
        }
        let isdst = if start < end { start <= ts && ts < end } else { !(end <= ts && ts < start) };
        if isdst { &self.dst } else { &self.std }
    }

    fn get_fromutc(&self, ts: i64, year: i64) -> (&TtInfo, bool) {
        let (mut start, mut end) = self.transitions(year);
        start -= self.std.utcoff;
        end -= self.dst.utcoff;
        let isdst = if start < end { start <= ts && ts < end } else { !(end <= ts && ts < start) };
        let (ambig_start, ambig_end) =
            if self.dst_diff > 0 { (end, end + self.dst_diff) } else { (start, start - self.dst_diff) };
        let fold = ambig_start <= ts && ts < ambig_end;
        (if isdst { &self.dst } else { &self.std }, fold)
    }
}

#[derive(Clone, Debug)]
enum After {
    Fixed(TtInfo),
    Rule(TzStr),
}

const EPOCH_ORD: i64 = 719_163; // date(1970, 1, 1).toordinal()

/// A `zoneinfo.ZoneInfo`.
#[derive(Debug)]
pub struct Zone {
    pub key: String,
    trans_utc: Vec<i64>,
    trans_local: [Vec<i64>; 2],
    ttinfos: Vec<TtInfo>,
    tti_before: Option<TtInfo>,
    after: After,
}

/// CPython's default TZPATH on POSIX builds (Windows builds have none).
const TZPATH: [&str; 4] = ["/usr/share/zoneinfo", "/usr/lib/zoneinfo", "/usr/share/lib/zoneinfo", "/etc/zoneinfo"];

/// The folders `zoneinfo` searches, in order: PYTHONTZPATH when set (absolute entries only), else the default.
fn tzpath() -> Vec<String> {
    if let Ok(raw) = std::env::var("PYTHONTZPATH") {
        let sep = if cfg!(windows) { ';' } else { ':' };
        return raw
            .split(sep)
            .filter(|p| !p.is_empty() && std::path::Path::new(p).is_absolute())
            .map(String::from)
            .collect();
    }
    if cfg!(windows) { Vec::new() } else { TZPATH.iter().map(|p| p.to_string()).collect() }
}

/// The `tzdata` package's zoneinfo folder: `zoneinfo` reads a key there when no TZPATH folder has it (Windows
/// has no system zone files). Set once by whoever knows where the package is.
pub static TZDATA: OnceLock<std::path::PathBuf> = OnceLock::new();

fn validate_key(key: &str) -> R<()> {
    if key.starts_with('/') {
        return Err(format!("ZoneInfo keys may not be absolute paths, got: {key}"));
    }
    let normal = crate::command_risk::normpath(key);
    if normal.chars().count() != key.chars().count() {
        return Err(format!("ZoneInfo keys must be normalized relative paths, got: {key}"));
    }
    let resolved = crate::command_risk::normpath(&format!("_/{normal}"));
    if !resolved.starts_with("_/") {
        return Err(format!("ZoneInfo keys must refer to subdirectories of TZPATH, got: {key}"));
    }
    Ok(())
}

fn read_be(bytes: &[u8], at: &mut usize, n: usize) -> R<i64> {
    let slice = bytes.get(*at..*at + n).ok_or("Invalid TZif file: unexpected end of file")?;
    *at += n;
    Ok(match n {
        1 => slice[0] as i64,
        4 => i32::from_be_bytes(slice.try_into().map_err(|_| "bad TZif")?) as i64,
        _ => i64::from_be_bytes(slice.try_into().map_err(|_| "bad TZif")?),
    })
}

fn parse_offset(text: &str) -> Option<i64> {
    // [+-]?h{1,3}(:mm(:ss)?)?, returned as seconds; POSIX offsets are west-positive, negated by the caller
    let (sign, body) = match text.as_bytes().first() {
        Some(b'-') => (-1, &text[1..]),
        Some(b'+') => (1, &text[1..]),
        _ => (1, text),
    };
    let mut parts = body.split(':');
    let h = parts.next()?;
    if h.is_empty() || h.len() > 3 || !h.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    let mut total = h.parse::<i64>().ok()? * 3600;
    for (i, p) in parts.enumerate() {
        if i > 1 || p.len() != 2 || !p.bytes().all(|b| b.is_ascii_digit()) {
            return None;
        }
        total += p.parse::<i64>().ok()? * if i == 0 { 60 } else { 1 };
    }
    Some(sign * total)
}

fn parse_rule(text: &str) -> R<Rule> {
    let (date, time) = match text.split_once('/') {
        Some((d, t)) => (d, Some(t)),
        None => (text, None),
    };
    let kind = if let Some(rest) = date.strip_prefix('M') {
        let nums: Vec<i64> = rest.split('.').map(|p| p.parse().unwrap_or(-1)).collect();
        if nums.len() != 3 || !(1..=12).contains(&nums[0]) || !(1..=5).contains(&nums[1]) || !(0..=6).contains(&nums[2])
        {
            return Err(format!("Invalid dst start/end date: {text}"));
        }
        RuleKind::Calendar { m: nums[0], w: nums[1], d: nums[2] }
    } else {
        let (julian, digits) = match date.strip_prefix('J') {
            Some(rest) => (true, rest),
            None => (false, date),
        };
        let d: i64 = digits.parse().map_err(|_| format!("Invalid dst start/end date: {text}"))?;
        if d < i64::from(julian) || d > 365 {
            return Err(format!("Invalid dst start/end date: {text}"));
        }
        RuleKind::Day { d, julian }
    };
    let secs = match time {
        Some(t) => parse_offset(t).ok_or_else(|| format!("Invalid time: {t}"))?,
        None => 7200,
    };
    Ok(Rule { kind, secs })
}

fn parse_abbr(text: &str) -> Option<(&str, &str)> {
    if let Some(rest) = text.strip_prefix('<') {
        let end = rest.find('>')?;
        Some((&rest[..end], &rest[end + 1..]))
    } else {
        let end = text.find(|c: char| c.is_ascii_digit() || ":.+-".contains(c)).unwrap_or(text.len());
        if end == 0 {
            return None;
        }
        Some((&text[..end], &text[end..]))
    }
}

fn parse_tz_str(tz_str: &str) -> R<After> {
    let invalid = || format!("{tz_str} is not a valid TZ string");
    let (offset_str, rules) = match tz_str.split_once(',') {
        Some((a, b)) => (a, Some(b)),
        None => (tz_str, None),
    };
    let (std_abbr, rest) = parse_abbr(offset_str).ok_or_else(invalid)?;
    let off_end = rest.find(|c: char| !(c.is_ascii_digit() || ":+-".contains(c))).unwrap_or(rest.len());
    let (std_off_text, rest) = rest.split_at(off_end);
    let std_offset = if std_off_text.is_empty() { 0 } else { -parse_offset(std_off_text).ok_or_else(invalid)? };
    if rest.is_empty() {
        if rules.is_some() {
            return Err(format!("Transition rule present without DST: {tz_str}"));
        }
        return Ok(After::Fixed(TtInfo { utcoff: std_offset, dstoff: 0, name: std_abbr.to_string() }));
    }
    let (dst_abbr, rest) = parse_abbr(rest).ok_or_else(invalid)?;
    let dst_offset = if rest.is_empty() { std_offset + 3600 } else { -parse_offset(rest).ok_or_else(invalid)? };
    let rules = rules.ok_or_else(|| format!("Missing transition rules: {tz_str}"))?;
    let (s, e) = rules.split_once(',').ok_or_else(|| format!("Invalid TZ string: {tz_str}"))?;
    let (start, end) = (parse_rule(s)?, parse_rule(e)?);
    let dst_diff = dst_offset - std_offset;
    Ok(After::Rule(TzStr {
        std: TtInfo { utcoff: std_offset, dstoff: 0, name: std_abbr.to_string() },
        dst: TtInfo { utcoff: dst_offset, dstoff: dst_diff, name: dst_abbr.to_string() },
        start,
        end,
        dst_diff,
    }))
}

impl Zone {
    pub fn from_tzif(key: &str, bytes: &[u8]) -> R<Zone> {
        let mut at = 0usize;
        let header = |at: &mut usize| -> R<(u8, [i64; 6])> {
            if bytes.get(*at..*at + 4) != Some(b"TZif") {
                return Err("Invalid TZif file: magic not found".into());
            }
            let version = match bytes.get(*at + 4) {
                Some(0) => 1,
                Some(v) => (*v as char).to_digit(10).ok_or("Invalid TZif file")? as u8,
                None => return Err("Invalid TZif file".into()),
            };
            *at += 20;
            let mut counts = [0i64; 6];
            for c in counts.iter_mut() {
                *c = read_be(bytes, at, 4)?;
            }
            Ok((version, counts))
        };
        let (mut version, mut c) = header(&mut at)?;
        let mut time_size = 4;
        if version >= 2 {
            let [isut, isstd, leap, timecnt, typecnt, charcnt] = c;
            at += (timecnt * 5 + typecnt * 6 + charcnt + leap * 8 + isstd + isut) as usize;
            let (v2, c2) = header(&mut at)?;
            version = v2;
            c = c2;
            time_size = 8;
        }
        let [isut, isstd, leap, timecnt, typecnt, charcnt] = c;
        let mut trans_utc = Vec::with_capacity(timecnt as usize);
        for _ in 0..timecnt {
            trans_utc.push(read_be(bytes, &mut at, time_size)?);
        }
        let mut trans_idx = Vec::with_capacity(timecnt as usize);
        for _ in 0..timecnt {
            trans_idx.push(read_be(bytes, &mut at, 1)? as usize);
        }
        if trans_idx.iter().any(|&i| i as i64 >= typecnt) {
            return Err(format!(
                "Invalid transition index found while reading TZif: {}",
                trans_idx.iter().max().unwrap()
            ));
        }
        let mut types = Vec::with_capacity(typecnt as usize);
        for _ in 0..typecnt {
            let utcoff = read_be(bytes, &mut at, 4)?;
            let isdst = read_be(bytes, &mut at, 1)? != 0;
            let abbrind = read_be(bytes, &mut at, 1)? as usize;
            types.push((utcoff, isdst, abbrind));
        }
        let chars = bytes.get(at..at + charcnt as usize).ok_or("Invalid TZif file: unexpected end of file")?;
        at += charcnt as usize;
        let abbr = |i: usize| -> String {
            let end = chars[i.min(chars.len())..].iter().position(|&b| b == 0).map_or(chars.len(), |p| p + i);
            String::from_utf8_lossy(&chars[i.min(chars.len())..end]).into_owned()
        };
        let mut tz_str = None;
        if version >= 2 {
            at += (isut + isstd + leap * 12) as usize;
            if bytes.get(at) != Some(&b'\n') {
                return Err("Invalid TZif file".into());
            }
            at += 1;
            let end =
                bytes[at..].iter().position(|&b| b == b'\n').ok_or("Invalid TZif file: unexpected end of file")?;
            tz_str = Some(String::from_utf8_lossy(&bytes[at..at + end]).into_owned());
        }
        // dstoff per type (_utcoff_to_dstoff)
        let typecnt = types.len();
        let isdsts: Vec<bool> = types.iter().map(|t| t.1).collect();
        let utcoffs: Vec<i64> = types.iter().map(|t| t.0).collect();
        let mut dstoffs = vec![0i64; typecnt];
        let dst_cnt = isdsts.iter().filter(|&&d| d).count();
        let mut dst_found = 0;
        let mut broke = false;
        for i in 1..trans_idx.len() {
            if dst_cnt == dst_found {
                broke = true;
                break;
            }
            let idx = trans_idx[i];
            if !isdsts[idx] || dstoffs[idx] != 0 {
                continue;
            }
            let mut dstoff = 0;
            let utcoff = utcoffs[idx];
            let comp = trans_idx[i - 1];
            if !isdsts[comp] {
                dstoff = utcoff - utcoffs[comp];
            }
            if dstoff == 0 && idx < typecnt - 1 && i + 1 < trans_idx.len() {
                let comp = trans_idx[i + 1];
                if isdsts[comp] {
                    continue;
                }
                dstoff = utcoff - utcoffs[comp];
            }
            if dstoff != 0 {
                dst_found += 1;
                dstoffs[idx] = dstoff;
            }
        }
        if !broke {
            for idx in 0..typecnt {
                if dstoffs[idx] == 0 && isdsts[idx] {
                    dstoffs[idx] = 3600;
                }
            }
        }
        // wall-clock transition lists for fold 0 and 1 (_ts_to_local)
        let mut trans_local = [trans_utc.clone(), trans_utc.clone()];
        if !trans_utc.is_empty() {
            let (mut o0, mut o1) =
                if utcoffs.len() > 1 { (utcoffs[0], utcoffs[trans_idx[0]]) } else { (utcoffs[0], utcoffs[0]) };
            if o1 > o0 {
                std::mem::swap(&mut o0, &mut o1);
            }
            trans_local[0][0] += o0;
            trans_local[1][0] += o1;
            for i in 1..trans_idx.len() {
                let (mut o0, mut o1) = (utcoffs[trans_idx[i - 1]], utcoffs[trans_idx[i]]);
                if o1 > o0 {
                    std::mem::swap(&mut o0, &mut o1);
                }
                trans_local[0][i] += o0;
                trans_local[1][i] += o1;
            }
        }
        let tti_list: Vec<TtInfo> =
            types.iter().zip(&dstoffs).map(|(t, &d)| TtInfo { utcoff: t.0, dstoff: d, name: abbr(t.2) }).collect();
        let ttinfos: Vec<TtInfo> = trans_idx.iter().map(|&i| tti_list[i].clone()).collect();
        let tti_before = match isdsts.iter().position(|d| !d) {
            Some(i) => Some(tti_list[i].clone()),
            None => ttinfos.first().cloned(),
        };
        let after = match tz_str.as_deref() {
            Some(s) if !s.is_empty() => parse_tz_str(s)?,
            _ => {
                if ttinfos.is_empty() && tti_list.is_empty() {
                    return Err("No time zone information found.".into());
                }
                After::Fixed(ttinfos.last().or(tti_list.last()).cloned().unwrap_or(TtInfo {
                    utcoff: 0,
                    dstoff: 0,
                    name: String::new(),
                }))
            }
        };
        Ok(Zone { key: key.to_string(), trans_utc, trans_local, ttinfos, tti_before, after })
    }

    /// `ZoneInfo(key)`, cached like the class cache (one object per key).
    pub fn load(key: &str) -> R<Arc<Zone>> {
        static CACHE: OnceLock<Mutex<HashMap<String, Arc<Zone>>>> = OnceLock::new();
        let cache = CACHE.get_or_init(|| Mutex::new(HashMap::new()));
        if let Some(z) = cache.lock().map_err(|_| "zone cache poisoned")?.get(key) {
            return Ok(z.clone());
        }
        validate_key(key)?;
        let path = tzpath()
            .into_iter()
            .map(|p| std::path::Path::new(&p).join(key))
            .chain(TZDATA.get().map(|dir| dir.join(key)))
            .find(|p| p.is_file());
        let Some(path) = path else {
            return Err(format!("'No time zone found with key {key}'"));
        };
        let bytes = std::fs::read(&path).map_err(|e| e.to_string())?;
        let zone = Arc::new(Zone::from_tzif(key, &bytes)?);
        cache.lock().map_err(|_| "zone cache poisoned")?.insert(key.to_string(), zone.clone());
        Ok(zone)
    }

    fn find_trans(&self, ts: i64, year: i64, fold: u8) -> TtInfo {
        let lt = &self.trans_local[fold as usize];
        if !lt.is_empty() && ts < lt[0] {
            return self.tti_before.clone().unwrap_or(TtInfo { utcoff: 0, dstoff: 0, name: String::new() });
        }
        if lt.is_empty() || ts > *lt.last().unwrap() {
            return match &self.after {
                After::Rule(r) => r.get(ts, year, fold).clone(),
                After::Fixed(t) => t.clone(),
            };
        }
        let idx = lt.partition_point(|&t| t <= ts) - 1;
        self.ttinfos[idx].clone()
    }

    /// `fromutc` on the UTC wall fields as a local timestamp: the offset to add and the fold.
    fn fromutc(&self, ts: i64, year: i64) -> (i64, u8) {
        let n = self.trans_utc.len();
        if n >= 1 && ts < self.trans_utc[0] {
            return (self.tti_before.as_ref().map_or(0, |t| t.utcoff), 0);
        }
        if (n == 0 || ts > self.trans_utc[n - 1])
            && let After::Rule(r) = &self.after
        {
            let (tti, fold) = r.get_fromutc(ts, year);
            return (tti.utcoff, u8::from(fold));
        }
        if n == 0 {
            return (
                match &self.after {
                    After::Fixed(t) => t.utcoff,
                    After::Rule(r) => r.std.utcoff,
                },
                0,
            );
        }
        let idx = self.trans_utc.partition_point(|&t| t <= ts);
        let (prev, tti) = if n > 1 && ts >= self.trans_utc[1] {
            (self.ttinfos[idx - 2].clone(), self.ttinfos[idx - 1].clone())
        } else if ts > self.trans_utc[n - 1] {
            (
                self.ttinfos[n - 1].clone(),
                match &self.after {
                    After::Fixed(t) => t.clone(),
                    After::Rule(r) => r.std.clone(),
                },
            )
        } else {
            (
                self.tti_before.clone().unwrap_or(TtInfo { utcoff: 0, dstoff: 0, name: String::new() }),
                self.ttinfos[0].clone(),
            )
        };
        let shift = prev.utcoff - tti.utcoff;
        let fold = shift > ts - self.trans_utc[idx - 1];
        (tti.utcoff, u8::from(fold))
    }
}

/// A `tzinfo` this code meets.
#[derive(Clone, Debug)]
pub enum Tz {
    /// `zoneinfo.ZoneInfo(key)`.
    Zone(Arc<Zone>),
    /// dateutil's `tz.UTC` (`tzutc()`).
    DateutilUtc,
    /// dateutil's `tzoffset(name, seconds)`.
    Offset(Option<String>, i64),
    /// `datetime.timezone.utc`.
    PyUtc,
}

impl Tz {
    /// Python's `is`: the same tzinfo object (ZoneInfo and tzoffset are cached per key / per arguments).
    pub fn same(&self, other: &Tz) -> bool {
        match (self, other) {
            (Tz::Zone(a), Tz::Zone(b)) => a.key == b.key,
            (Tz::DateutilUtc, Tz::DateutilUtc) | (Tz::PyUtc, Tz::PyUtc) => true,
            (Tz::Offset(a, x), Tz::Offset(b, y)) => a == b && x == y,
            _ => false,
        }
    }

    /// `str(tzinfo)`.
    pub fn text(&self) -> String {
        match self {
            Tz::Zone(z) => z.key.clone(),
            Tz::DateutilUtc => "tzutc()".into(),
            Tz::Offset(name, secs) => {
                format!("tzoffset({}, {secs})", name.as_deref().map_or("None".into(), crate::pytext::repr))
            }
            Tz::PyUtc => "UTC".into(),
        }
    }

    fn utcoffset(&self, local_ts: i64, year: i64, fold: u8) -> i64 {
        match self {
            Tz::Zone(z) => z.find_trans(local_ts, year, fold).utcoff,
            Tz::DateutilUtc | Tz::PyUtc => 0,
            Tz::Offset(_, s) => *s,
        }
    }
}

// ── datetime ───────────────────────────────────────────────────────────────────

/// A Python `datetime` (naive when `tz` is None).
#[derive(Clone, Debug)]
pub struct DateTime {
    pub year: i64,
    pub month: i64,
    pub day: i64,
    pub hour: i64,
    pub minute: i64,
    pub second: i64,
    pub micro: i64,
    pub fold: u8,
    pub tz: Option<Tz>,
}

fn check_fields(y: i64, m: i64, d: i64, h: i64, mi: i64, s: i64, us: i64) -> R<()> {
    if !(1..=9999).contains(&y) {
        return Err(format!("year must be in 1..9999, not {y}"));
    }
    if !(1..=12).contains(&m) {
        return Err(format!("month must be in 1..12, not {m}"));
    }
    let dim = days_in_month(y, m);
    if !(1..=dim).contains(&d) {
        return Err(format!("day {d} must be in range 1..{dim} for month {m} in year {y}"));
    }
    if !(0..=23).contains(&h) {
        return Err(format!("hour must be in 0..23, not {h}"));
    }
    if !(0..=59).contains(&mi) {
        return Err(format!("minute must be in 0..59, not {mi}"));
    }
    if !(0..=59).contains(&s) {
        return Err(format!("second must be in 0..59, not {s}"));
    }
    if !(0..=999_999).contains(&us) {
        return Err(format!("microsecond must be in 0..999999, not {us}"));
    }
    Ok(())
}

const MIN_ORD: i64 = 1;
const MAX_ORD: i64 = 3_652_059; // date(9999, 12, 31)

#[allow(clippy::too_many_arguments)]
impl DateTime {
    pub fn new(y: i64, m: i64, d: i64, h: i64, mi: i64, s: i64, us: i64, tz: Option<Tz>) -> R<DateTime> {
        check_fields(y, m, d, h, mi, s, us)?;
        Ok(DateTime { year: y, month: m, day: d, hour: h, minute: mi, second: s, micro: us, fold: 0, tz })
    }

    pub fn date(y: i64, m: i64, d: i64) -> R<DateTime> {
        DateTime::new(y, m, d, 0, 0, 0, 0, None)
    }

    pub fn ordinal(&self) -> i64 {
        ymd_to_ord(self.year, self.month, self.day)
    }

    pub fn weekday(&self) -> i64 {
        weekday_of_ord(self.ordinal())
    }

    /// Microseconds since 0001-01-01 00:00 on this datetime's own wall clock.
    fn wall_us(&self) -> i128 {
        (self.ordinal() as i128 * 86_400 + self.hour as i128 * 3600 + self.minute as i128 * 60 + self.second as i128)
            * US
            + self.micro as i128
    }

    fn from_wall_us(us: i128, tz: Option<Tz>) -> R<DateTime> {
        let days = us.div_euclid(DAY_US) as i64;
        if !(MIN_ORD..=MAX_ORD).contains(&days) {
            return Err("date value out of range".into());
        }
        let rest = us.rem_euclid(DAY_US) as i64;
        let (y, m, d) = ord_to_ymd(days);
        let secs = rest / 1_000_000;
        Ok(DateTime {
            year: y,
            month: m,
            day: d,
            hour: secs / 3600,
            minute: secs % 3600 / 60,
            second: secs % 60,
            micro: rest % 1_000_000,
            fold: 0,
            tz,
        })
    }

    /// `self + delta` (wall clock, zone kept, fold reset).
    pub fn add(&self, delta: Delta) -> R<DateTime> {
        DateTime::from_wall_us(self.wall_us() + delta.total_micros(), self.tz.clone())
    }

    /// `replace(tzinfo=...)`.
    pub fn with_tz(&self, tz: Option<Tz>) -> DateTime {
        DateTime { tz, ..self.clone() }
    }

    /// The local timestamp `zoneinfo` uses (`_get_local_timestamp`).
    fn local_ts(&self) -> i64 {
        (self.ordinal() - EPOCH_ORD) * 86_400 + self.hour * 3600 + self.minute * 60 + self.second
    }

    /// `utcoffset()` in seconds, None when naive. Python checks what the tzinfo gave: a dateutil `tzoffset` can
    /// hold a day or more ("-29" parses), and only this call refuses it.
    pub fn utcoffset(&self) -> R<Option<i64>> {
        let Some(tz) = self.tz.as_ref() else { return Ok(None) };
        let secs = tz.utcoffset(self.local_ts(), self.year, self.fold);
        if secs.abs() >= 86_400 {
            return Err(format!(
                "offset must be a timedelta strictly between -timedelta(hours=24) and timedelta(hours=24), not {}",
                delta_repr(secs)
            ));
        }
        Ok(Some(secs))
    }

    /// Microseconds on the common axis two datetimes are compared or subtracted on.
    /// Two tzinfo objects that are not the same one: both offsets are read, `self`'s first, as CPython does.
    fn axis(&self, other: &DateTime) -> R<(i128, i128)> {
        let same = match (&self.tz, &other.tz) {
            (None, None) => true,
            (Some(a), Some(b)) => a.same(b),
            _ => true, // naive with aware does not happen in these ports
        };
        if same {
            return Ok((self.wall_us(), other.wall_us()));
        }
        let mine = self.utcoffset()?.unwrap_or(0) as i128;
        let theirs = other.utcoffset()?.unwrap_or(0) as i128;
        Ok((self.wall_us() - mine * US, other.wall_us() - theirs * US))
    }

    /// `self - other`.
    pub fn sub(&self, other: &DateTime) -> R<Delta> {
        let (a, b) = self.axis(other)?;
        Delta::from_micros(a - b)
    }

    /// Python's comparison operators: same tzinfo naive, else in UTC (both offsets read).
    pub fn compare(&self, other: &DateTime) -> R<std::cmp::Ordering> {
        let (a, b) = self.axis(other)?;
        Ok(a.cmp(&b))
    }

    /// `tz.fromutc(self with tzinfo=tz)`: from UTC wall fields to the zone's wall clock.
    fn fromutc(&self, tz: &Tz) -> R<DateTime> {
        let (offset, fold) = match tz {
            Tz::Zone(z) => z.fromutc(self.local_ts(), self.year),
            Tz::Offset(_, s) => (*s, 0),
            Tz::DateutilUtc | Tz::PyUtc => (0, 0),
        };
        let mut out = DateTime::from_wall_us(self.wall_us() + offset as i128 * US, Some(tz.clone()))?;
        out.fold = fold;
        Ok(out)
    }

    /// `astimezone(tz)` for an aware datetime.
    pub fn astimezone(&self, tz: &Tz) -> R<DateTime> {
        if self.tz.as_ref().is_some_and(|t| t.same(tz)) {
            return Ok(self.clone());
        }
        let offset = self.utcoffset()?.unwrap_or(0);
        let utc = DateTime::from_wall_us(self.wall_us() - offset as i128 * US, Some(tz.clone()))?;
        utc.fromutc(tz)
    }

    /// `datetime.fromtimestamp(t, tz)`.
    pub fn fromtimestamp(t: f64, tz: &Tz) -> R<DateTime> {
        if t.is_nan() {
            return Err("Invalid value NaN (not a number)".into());
        }
        let mut int_part = t.trunc();
        let mut frac = round_half_even((t - int_part) * 1e6);
        if frac >= 1e6 {
            frac -= 1e6;
            int_part += 1.0;
        } else if frac < 0.0 {
            frac += 1e6;
            int_part -= 1.0;
        }
        let limit = 9_223_372_036_854_775_808.0f64;
        if !(-limit..=limit).contains(&int_part) {
            return Err("timestamp out of range for platform time_t".into());
        }
        let secs: i64 = if int_part == limit { i64::MIN } else { int_part as i64 };
        let days = secs.div_euclid(86_400) as i128;
        let rest = secs.rem_euclid(86_400);
        // glibc gmtime: the year must fit tm_year (an int, counted from 1900)
        let (y, m, d) = ord_to_ymd_wide(days + EPOCH_ORD as i128);
        if y - 1900 > i32::MAX as i128 || y - 1900 < i32::MIN as i128 {
            return Err("[Errno 75] Value too large for defined data type".into());
        }
        let utc = DateTime::new(
            y as i64,
            m,
            d,
            rest / 3600,
            rest % 3600 / 60,
            (rest % 60).min(59),
            frac as i64,
            Some(tz.clone()),
        )?;
        utc.fromutc(tz)
    }

    /// `datetime.now(tz)` at the given instant (UNIX seconds and microseconds).
    pub fn at_instant(secs: i64, micros: i64, tz: &Tz) -> R<DateTime> {
        let days = secs.div_euclid(86_400);
        let rest = secs.rem_euclid(86_400);
        let (y, m, d) = ord_to_ymd(days + EPOCH_ORD);
        let utc = DateTime::new(y, m, d, rest / 3600, rest % 3600 / 60, rest % 60, micros, Some(tz.clone()))?;
        utc.fromutc(tz)
    }

    /// `timestamp()` for an aware datetime.
    pub fn timestamp(&self) -> R<f64> {
        let epoch = ymd_to_ord(1970, 1, 1) as i128 * DAY_US;
        let utc = self.wall_us() - self.utcoffset()?.unwrap_or(0) as i128 * US;
        Ok(div_round(utc - epoch, US))
    }

    pub fn isoformat(&self) -> R<String> {
        let mut out = format!(
            "{:04}-{:02}-{:02}T{:02}:{:02}:{:02}",
            self.year, self.month, self.day, self.hour, self.minute, self.second
        );
        if self.micro != 0 {
            out.push_str(&format!(".{:06}", self.micro));
        }
        if let Some(off) = self.utcoffset()? {
            out.push_str(&format_offset(off, ":"));
        }
        Ok(out)
    }

    pub fn date_iso(&self) -> String {
        format!("{:04}-{:02}-{:02}", self.year, self.month, self.day)
    }

    /// `strftime` with the directives these ports use, in the C locale.
    pub fn strftime(&self, fmt: &str) -> R<String> {
        let mut out = String::new();
        let mut chars = fmt.chars();
        while let Some(c) = chars.next() {
            if c != '%' {
                out.push(c);
                continue;
            }
            match chars.next() {
                Some('Y') => out.push_str(&format!("{:04}", self.year)),
                Some('y') => out.push_str(&format!("{:02}", self.year % 100)),
                Some('m') => out.push_str(&format!("{:02}", self.month)),
                Some('d') => out.push_str(&format!("{:02}", self.day)),
                Some('H') => out.push_str(&format!("{:02}", self.hour)),
                Some('I') => out.push_str(&format!("{:02}", if self.hour % 12 == 0 { 12 } else { self.hour % 12 })),
                Some('M') => out.push_str(&format!("{:02}", self.minute)),
                Some('S') => out.push_str(&format!("{:02}", self.second)),
                Some('f') => out.push_str(&format!("{:06}", self.micro)),
                Some('p') => out.push_str(if self.hour < 12 { "AM" } else { "PM" }),
                Some('A') => out.push_str(WEEKDAY_NAMES[self.weekday() as usize]),
                Some('a') => out.push_str(&WEEKDAY_NAMES[self.weekday() as usize][..3]),
                Some('B') => out.push_str(MONTH_NAMES[self.month as usize - 1]),
                Some('b') => out.push_str(&MONTH_NAMES[self.month as usize - 1][..3]),
                Some('j') => out.push_str(&format!("{:03}", self.ordinal() - ymd_to_ord(self.year, 1, 1) + 1)),
                Some('z') => {
                    if let Some(off) = self.utcoffset()? {
                        out.push_str(&format_offset(off, ""));
                    }
                }
                Some('%') => out.push('%'),
                Some(other) => {
                    out.push('%');
                    out.push(other);
                }
                None => out.push('%'),
            }
        }
        Ok(out)
    }
}

/// `repr(timedelta(seconds=secs))`.
fn delta_repr(secs: i64) -> String {
    let (days, rest) = (secs.div_euclid(86_400), secs.rem_euclid(86_400));
    let mut parts = Vec::new();
    if days != 0 {
        parts.push(format!("days={days}"));
    }
    if rest != 0 {
        parts.push(format!("seconds={rest}"));
    }
    if parts.is_empty() {
        return "datetime.timedelta(0)".into();
    }
    format!("datetime.timedelta({})", parts.join(", "))
}

/// `date.fromordinal`-style fields for ordinals beyond i64 days (glibc gmtime works in wider years).
fn ord_to_ymd_wide(n: i128) -> (i128, i64, i64) {
    let cycles = (n - 1).div_euclid(146_097);
    let rest = (n - 1).rem_euclid(146_097) + 1;
    let (y, m, d) = ord_to_ymd(rest as i64);
    (cycles * 400 + y as i128, m, d)
}

/// `+HH:MM[:SS]` (the separator is ":" in isoformat, "" in %z).
fn format_offset(secs: i64, sep: &str) -> String {
    let sign = if secs < 0 { '-' } else { '+' };
    let a = secs.abs();
    let (h, m, s) = (a / 3600, a % 3600 / 60, a % 60);
    let mut out = format!("{sign}{h:02}{sep}{m:02}");
    if s != 0 {
        out.push_str(&format!("{sep}{s:02}"));
    }
    out
}

/// C's rint with round-half-even (`_PyTime_Round(x, HALF_EVEN)`).
pub fn round_half_even(x: f64) -> f64 {
    let r = x.round();
    if (r - x).abs() == 0.5 { 2.0 * (x / 2.0).round() } else { r }
}

/// Python's `format(x, "g")` (6 significant digits, trailing zeros removed).
pub fn format_g(x: f64) -> String {
    if x.is_nan() {
        return "nan".into();
    }
    if x.is_infinite() {
        return if x > 0.0 { "inf".into() } else { "-inf".into() };
    }
    if x == 0.0 {
        return if x.is_sign_negative() { "-0".into() } else { "0".into() };
    }
    let e = format!("{:.5e}", x);
    let (mant, exp) = e.split_once('e').unwrap_or((&e, "0"));
    let exp: i32 = exp.parse().unwrap_or(0);
    if (-4..6).contains(&exp) {
        let decimals = (5 - exp).max(0) as usize;
        let s = format!("{:.*}", decimals, x);
        if s.contains('.') { s.trim_end_matches('0').trim_end_matches('.').to_string() } else { s }
    } else {
        let mant = if mant.contains('.') { mant.trim_end_matches('0').trim_end_matches('.') } else { mant };
        format!("{mant}e{}{:02}", if exp < 0 { '-' } else { '+' }, exp.abs())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn calendar_like_python() {
        for n in [1, 365, 366, 719_163, 730_119, 3_652_059] {
            let (y, m, d) = ord_to_ymd(n);
            assert_eq!(ymd_to_ord(y, m, d), n);
        }
        assert_eq!(ord_to_ymd(719_163), (1970, 1, 1));
        assert_eq!(isocalendar(2026, 1, 1), (2026, 1, 4));
        assert_eq!(isocalendar(2021, 1, 1), (2020, 53, 5));
        assert_eq!(format_g(8.0 + 1.0 / 3600.0), "8.00028");
        assert_eq!(format_g(123456789.0), "1.23457e+08");
        assert_eq!(format_g(1e-5), "1e-05");
        assert_eq!(Delta::from_float(1e30, 3_600_000_000).unwrap_err(), C_INT_OVERFLOW);
        assert_eq!(
            Delta::from_float(1e9, 86_400_000_000).unwrap_err(),
            "days=1000000000; must have magnitude <= 999999999"
        );
        assert_eq!(Delta::days_from_int_text("1000000000000000000").unwrap_err(), C_INT_OVERFLOW);
        assert_eq!(div_round(1_800_000_000_123_457, 1_000_000), 1_800_000_000.123457);
    }

    #[test]
    fn zones_like_python() {
        let jkt = Tz::Zone(Zone::load("Asia/Jakarta").unwrap());
        let d = DateTime::new(5, 3, 7, 4, 5, 6, 0, Some(jkt.clone())).unwrap();
        assert_eq!(d.isoformat().unwrap(), "0005-03-07T04:05:06+07:07:12");
        let ny = Tz::Zone(Zone::load("America/New_York").unwrap());
        let d = DateTime::new(2026, 11, 1, 1, 30, 0, 0, Some(ny.clone())).unwrap();
        assert_eq!(d.utcoffset(), Ok(Some(-4 * 3600)));
        let d = DateTime::new(2026, 3, 8, 2, 30, 0, 0, Some(ny)).unwrap();
        assert_eq!(d.isoformat().unwrap(), "2026-03-08T02:30:00-05:00");
        // a dateutil tzoffset of a day or more parses, and fails where Python reads the offset
        let far = DateTime::new(2026, 1, 1, 0, 0, 0, 0, Some(Tz::Offset(None, -104_400))).unwrap();
        assert_eq!(
            far.isoformat().unwrap_err(),
            "offset must be a timedelta strictly between -timedelta(hours=24) and timedelta(hours=24), not datetime.timedelta(days=-2, seconds=68400)"
        );
        assert_eq!(far.strftime("%H").unwrap(), "00");
    }
}
