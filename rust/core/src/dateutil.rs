//! Port of the parts of python-dateutil 4.0 the date tools use: `parser.parse` (default `parserinfo`, no
//! `tzinfos`, no fuzzy), `parser.isoparse`, and `relativedelta` (the difference of two dates, adding months or
//! years, and the next given weekday).
//!
//! The lexer and parser follow `dateutil/parser/_parser.py` branch by branch, numbers are read as `Decimal`
//! does (so "0.35 h" is 21 minutes, not 20), and every failure carries the message the Python raised: a
//! `ParserError` ("<cause>: <text>"), or the raw `OverflowError` a too large field gives.

use crate::pydt::{self, C_INT_OVERFLOW, DateTime, Delta, R, Tz};
use crate::pytext;

// ── the lexer (_timelex) ───────────────────────────────────────────────────────

fn is_word(c: char) -> bool {
    pytext::is_alpha(c)
}

fn is_num(c: char) -> bool {
    pytext::is_digit(c)
}

/// `_timelex.split(text)`.
pub fn timelex(text: &str) -> Vec<String> {
    let chars: Vec<char> = text.chars().filter(|&c| c != '\0').collect();
    let mut pos = 0;
    let mut charstack: Vec<char> = Vec::new();
    let mut tokenstack: Vec<String> = Vec::new();
    let mut out = Vec::new();
    let mut eof = false;
    loop {
        if !tokenstack.is_empty() {
            out.push(tokenstack.remove(0));
            continue;
        }
        let mut seen_letters = false;
        let mut token: Option<String> = None;
        let mut state: Option<char> = None; // 'a', '0', 'A' (a.), 'N' (0.)
        while !eof {
            let next = if !charstack.is_empty() {
                charstack.remove(0)
            } else if pos < chars.len() {
                pos += 1;
                chars[pos - 1]
            } else {
                eof = true;
                break;
            };
            let tok = token.get_or_insert_with(String::new);
            match state {
                None => {
                    *tok = next.to_string();
                    if is_word(next) {
                        state = Some('a');
                    } else if is_num(next) {
                        state = Some('0');
                    } else if pytext::is_space(next) {
                        *tok = " ".into();
                        break;
                    } else {
                        break;
                    }
                }
                Some('a') => {
                    seen_letters = true;
                    if is_word(next) {
                        tok.push(next);
                    } else if next == '.' {
                        tok.push(next);
                        state = Some('A');
                    } else {
                        charstack.push(next);
                        break;
                    }
                }
                Some('0') => {
                    if is_num(next) {
                        tok.push(next);
                    } else if next == '.' || (next == ',' && tok.chars().count() >= 2) {
                        tok.push(next);
                        state = Some('N');
                    } else {
                        charstack.push(next);
                        break;
                    }
                }
                Some('A') => {
                    seen_letters = true;
                    if next == '.' || is_word(next) {
                        tok.push(next);
                    } else if is_num(next) && tok.ends_with('.') {
                        tok.push(next);
                        state = Some('N');
                    } else {
                        charstack.push(next);
                        break;
                    }
                }
                _ => {
                    if next == '.' || is_num(next) {
                        tok.push(next);
                    } else if is_word(next) && tok.ends_with('.') {
                        tok.push(next);
                        state = Some('A');
                    } else {
                        charstack.push(next);
                        break;
                    }
                }
            }
        }
        let Some(mut tok) = token else { break };
        if matches!(state, Some('A') | Some('N'))
            && (seen_letters || tok.matches('.').count() > 1 || tok.ends_with(['.', ',']))
        {
            // re.split("([.,])", token): the first piece stays the token, the rest wait on the stack
            let mut pieces = Vec::new();
            let mut cur = String::new();
            for c in tok.chars() {
                if c == '.' || c == ',' {
                    pieces.push(std::mem::take(&mut cur));
                    pieces.push(c.to_string());
                } else {
                    cur.push(c);
                }
            }
            pieces.push(cur);
            tok = pieces[0].clone();
            tokenstack.extend(pieces.into_iter().skip(1).filter(|p| !p.is_empty()));
        }
        if state == Some('N') && !tok.contains('.') {
            tok = tok.replace(',', ".");
        }
        out.push(tok);
    }
    out
}

// ── numbers, as float() and Decimal read the tokens ────────────────────────────

/// A finite decimal token: whole part (saturated when huge) and the digits after the point.
#[derive(Clone, Debug)]
struct Dec {
    int: i128,
    frac: String,
}

const HUGE: i128 = i128::MAX / 4;

fn digits_value(digits: &str) -> i128 {
    let ascii = pytext::ascii_digits(digits);
    ascii.parse::<i128>().unwrap_or(HUGE).min(HUGE)
}

/// `float(token)` succeeds: Some(Some(dec)) for a finite number, Some(None) for inf/nan.
fn as_number(token: &str) -> Option<Option<Dec>> {
    let low = pytext::lower(token);
    if ["inf", "infinity", "nan"].contains(&low.as_str()) {
        return Some(None);
    }
    let (int, frac) = match token.split_once('.') {
        Some((a, b)) => (a, b),
        None => (token, ""),
    };
    let decimal = |s: &str| s.chars().all(pytext::is_decimal);
    if frac.contains('.') || (int.is_empty() && frac.is_empty()) || !decimal(int) || !decimal(frac) {
        return None;
    }
    Some(Some(Dec { int: if int.is_empty() { 0 } else { digits_value(int) }, frac: pytext::ascii_digits(frac) }))
}

impl Dec {
    fn has_frac(&self) -> bool {
        self.frac.bytes().any(|b| b != b'0')
    }

    /// `self > n`
    fn gt(&self, n: i128) -> bool {
        self.int > n || (self.int == n && self.has_frac())
    }

    /// `int(60 * (self % 1))`
    fn sixty_frac(&self) -> i128 {
        // 60 * 0.ddd as an exact decimal: the integer part of (ddd * 60) / 10^len
        let mut carry = 0u32;
        let mut prod: Vec<u32> = Vec::new();
        for b in self.frac.bytes().rev() {
            let v = (b - b'0') as u32 * 60 + carry;
            prod.push(v % 10);
            carry = v / 10;
        }
        while carry > 0 {
            prod.push(carry % 10);
            carry /= 10;
        }
        let n = self.frac.len();
        prod.iter().enumerate().skip(n).rev().fold(0i128, |acc, (_, d)| acc * 10 + *d as i128)
    }
}

/// `int(text)` for the strings the parser hands it: digits only.
fn py_int(text: &str) -> R<i128> {
    if !text.is_empty() && text.chars().all(pytext::is_decimal) {
        Ok(digits_value(text))
    } else {
        Err(format!("invalid literal for int() with base 10: {}", pytext::repr(text)))
    }
}

/// `Decimal(text)` for a token (`_to_decimal`): a finite decimal, or the parse fails.
fn to_decimal(text: &str) -> R<Dec> {
    match as_number(text) {
        Some(Some(d)) => Ok(d),
        _ => Err("Unknown numeric token".into()),
    }
}

// ── parserinfo (defaults) ───────────────────────────────────────────────────────

const JUMP: [&str; 18] =
    [" ", ".", ",", ";", "-", "/", "'", "at", "on", "and", "ad", "m", "t", "of", "st", "nd", "rd", "th"];
const WEEKDAYS: [&[&str]; 7] = [
    &["mon", "monday"],
    &["tue", "tuesday"],
    &["wed", "wednesday"],
    &["thu", "thursday"],
    &["fri", "friday"],
    &["sat", "saturday"],
    &["sun", "sunday"],
];
const MONTHS: [&[&str]; 12] = [
    &["jan", "january"],
    &["feb", "february"],
    &["mar", "march"],
    &["apr", "april"],
    &["may", "may"],
    &["jun", "june"],
    &["jul", "july"],
    &["aug", "august"],
    &["sep", "sept", "september"],
    &["oct", "october"],
    &["nov", "november"],
    &["dec", "december"],
];
const HMS: [&[&str]; 3] = [&["h", "hour", "hours"], &["m", "minute", "minutes"], &["s", "second", "seconds"]];
const AMPM: [&[&str]; 2] = [&["am", "a"], &["pm", "p"]];
const UTCZONE: [&str; 4] = ["UTC", "GMT", "Z", "z"];

fn lookup(table: &[&[&str]], name: &str) -> Option<usize> {
    let low = pytext::lower(name);
    table.iter().position(|names| names.contains(&low.as_str()))
}

fn jump(name: &str) -> bool {
    JUMP.contains(&pytext::lower(name).as_str())
}

fn utczone(name: &str) -> bool {
    UTCZONE.iter().any(|z| pytext::lower(z) == pytext::lower(name))
}

// ── the result and the y/m/d list ──────────────────────────────────────────────

#[derive(Default, Debug)]
struct Res {
    year: Option<i128>,
    month: Option<i128>,
    day: Option<i128>,
    weekday: Option<usize>,
    hour: Option<i128>,
    minute: Option<i128>,
    second: Option<i128>,
    microsecond: Option<i128>,
    tzname: Option<String>,
    tzoffset: Option<i128>,
    ampm: Option<usize>,
    century_specified: bool,
}

#[derive(Default)]
struct Ymd {
    vals: Vec<i128>,
    century_specified: bool,
    dstridx: Option<usize>,
    mstridx: Option<usize>,
    ystridx: Option<usize>,
}

enum YmdVal<'a> {
    Text(&'a str),
    Num(Dec),
    Int(i128),
}

fn monthrange_days(year: i128, month: i128) -> R<i128> {
    if !(1..=12).contains(&month) {
        return Err(format!("bad month number {month}; must be 1-12"));
    }
    let leap = year % 4 == 0 && (year % 100 != 0 || year % 400 == 0);
    Ok(match month {
        2 if leap => 29,
        2 => 28,
        4 | 6 | 9 | 11 => 30,
        _ => 31,
    })
}

impl Ymd {
    fn could_be_day(&self, value: &Dec) -> bool {
        let le = |n: i128| value.int < n || (value.int == n && !value.has_frac());
        if self.dstridx.is_some() {
            return false;
        }
        let ge1 = value.int >= 1;
        let Some(mi) = self.mstridx else { return ge1 && le(31) };
        let month = self.vals[mi];
        let year = self.ystridx.map_or(2000, |yi| self.vals[yi]);
        ge1 && monthrange_days(year, month).is_ok_and(le)
    }

    fn append(&mut self, val: YmdVal, label: Option<char>) -> R<()> {
        let mut label = label;
        let int = match val {
            YmdVal::Text(s) => {
                if s.chars().count() > 2 && s.chars().all(pytext::is_digit) {
                    self.century_specified = true;
                    label = Some('Y');
                }
                py_int(s)?
            }
            YmdVal::Num(d) => {
                if d.gt(100) {
                    self.century_specified = true;
                    label = Some('Y');
                }
                d.int
            }
            YmdVal::Int(n) => {
                if n > 100 {
                    self.century_specified = true;
                    label = Some('Y');
                }
                n
            }
        };
        self.vals.push(int);
        let at = self.vals.len() - 1;
        match label {
            Some('M') => {
                if self.mstridx.is_some() {
                    return Err("Month is already set".into());
                }
                self.mstridx = Some(at);
            }
            Some('D') => {
                if self.dstridx.is_some() {
                    return Err("Day is already set".into());
                }
                self.dstridx = Some(at);
            }
            Some('Y') => {
                if self.ystridx.is_some() {
                    return Err("Year is already set".into());
                }
                self.ystridx = Some(at);
            }
            _ => {}
        }
        Ok(())
    }

    fn resolve(&self, yearfirst: bool, dayfirst: bool) -> R<(Option<i128>, Option<i128>, Option<i128>)> {
        let v = &self.vals;
        let n = v.len();
        let mut strids: Vec<(char, usize)> = [('y', self.ystridx), ('m', self.mstridx), ('d', self.dstridx)]
            .iter()
            .filter_map(|(k, i)| i.map(|i| (*k, i)))
            .collect();
        if (n == strids.len() && n > 0) || (n == 3 && strids.len() == 2) {
            if n == 3 && strids.len() == 2 {
                let missing = (0..3).find(|x| !strids.iter().any(|s| s.1 == *x)).unwrap_or(0);
                let key = ['y', 'm', 'd'].into_iter().find(|k| !strids.iter().any(|s| s.0 == *k)).unwrap_or('y');
                strids.push((key, missing));
            }
            let get = |k: char| strids.iter().find(|s| s.0 == k).map(|s| v[s.1]);
            return Ok((get('y'), get('m'), get('d')));
        }
        let mstridx = self.mstridx;
        let (mut year, mut month, mut day) = (None, None, None);
        if n > 3 {
            return Err("More than three YMD values".into());
        } else if n == 1 || (mstridx.is_some() && n == 2) {
            let other = match mstridx {
                Some(mi) => {
                    month = Some(v[mi]);
                    v[(mi + n - 1) % n] // self[mstridx - 1], Python's negative index
                }
                None => v[0],
            };
            if n > 1 || mstridx.is_none() {
                if other > 31 {
                    year = Some(other);
                } else {
                    day = Some(other);
                }
            }
        } else if n == 2 {
            if v[0] > 31 {
                (year, month) = (Some(v[0]), Some(v[1]));
            } else if v[1] > 31 {
                (month, year) = (Some(v[0]), Some(v[1]));
            } else if dayfirst && v[1] <= 12 {
                (day, month) = (Some(v[0]), Some(v[1]));
            } else {
                (month, day) = (Some(v[0]), Some(v[1]));
            }
        } else if n == 3 {
            let (a, b, c) = (v[0], v[1], v[2]);
            match mstridx {
                Some(0) => {
                    if b > 31 {
                        (month, year, day) = (Some(a), Some(b), Some(c));
                    } else {
                        (month, day, year) = (Some(a), Some(b), Some(c));
                    }
                }
                Some(1) => {
                    if a > 31 || (yearfirst && c <= 31) {
                        (year, month, day) = (Some(a), Some(b), Some(c));
                    } else {
                        (day, month, year) = (Some(a), Some(b), Some(c));
                    }
                }
                Some(2) => {
                    if b > 31 {
                        (day, year, month) = (Some(a), Some(b), Some(c));
                    } else {
                        (year, day, month) = (Some(a), Some(b), Some(c));
                    }
                }
                _ => {
                    if a > 31 || self.ystridx == Some(0) || (yearfirst && b <= 12 && c <= 31) {
                        if dayfirst && c <= 12 {
                            (year, day, month) = (Some(a), Some(b), Some(c));
                        } else {
                            (year, month, day) = (Some(a), Some(b), Some(c));
                        }
                    } else if a > 12 || (dayfirst && b <= 12) {
                        (day, month, year) = (Some(a), Some(b), Some(c));
                    } else {
                        (month, day, year) = (Some(a), Some(b), Some(c));
                    }
                }
            }
        }
        Ok((year, month, day))
    }
}

fn adjust_ampm(hour: i128, ampm: usize) -> i128 {
    if hour < 12 && ampm == 1 {
        hour + 12
    } else if hour == 12 && ampm == 0 {
        0
    } else {
        hour
    }
}

fn parsems(value: &str) -> R<(i128, i128)> {
    if !value.contains('.') {
        return Ok((py_int(value)?, 0));
    }
    let parts: Vec<&str> = value.split('.').collect();
    if parts.len() != 2 {
        return Err("too many values to unpack".into());
    }
    let mut f: String = parts[1].to_string();
    while f.chars().count() < 6 {
        f.push('0');
    }
    let f: String = f.chars().take(6).collect();
    Ok((py_int(parts[0])?, py_int(&f)?))
}

fn parse_min_sec(value: &Dec) -> (i128, Option<i128>) {
    (value.int, if value.has_frac() { Some(value.sixty_frac()) } else { None })
}

fn could_be_tzname(res: &Res, token: &str) -> bool {
    res.hour.is_some()
        && res.tzname.is_none()
        && res.tzoffset.is_none()
        && token.chars().count() <= 5
        && (token.chars().all(|c| c.is_ascii_uppercase()) || UTCZONE.contains(&token))
}

fn find_hms_idx(idx: usize, t: &[String], allow_jump: bool) -> Option<usize> {
    let n = t.len();
    let hms = |i: usize| lookup(&HMS, &t[i]).is_some();
    if idx + 1 < n && hms(idx + 1) {
        Some(idx + 1)
    } else if allow_jump && idx + 2 < n && t[idx + 1] == " " && hms(idx + 2) {
        Some(idx + 2)
    } else if idx > 0 && hms(idx - 1) {
        Some(idx - 1)
    } else if 1 < idx && idx == n - 1 && t[idx - 1] == " " && hms(idx - 2) {
        Some(idx - 2)
    } else {
        None
    }
}

fn parse_numeric(t: &[String], mut idx: usize, ymd: &mut Ymd, res: &mut Res) -> R<usize> {
    let repr = &t[idx];
    let value = to_decimal(repr)?;
    let len_li = repr.chars().count();
    let n = t.len();
    let chars: Vec<char> = repr.chars().collect();
    let sub = |a: usize, b: usize| -> String { chars[a.min(chars.len())..b.min(chars.len())].iter().collect() };
    if ymd.vals.len() == 3
        && (len_li == 2 || len_li == 4)
        && res.hour.is_none()
        && (idx + 1 >= n || (t[idx + 1] != ":" && lookup(&HMS, &t[idx + 1]).is_none()))
    {
        res.hour = Some(py_int(&sub(0, 2))?);
        if len_li == 4 {
            res.minute = Some(py_int(&sub(2, len_li))?);
        }
    } else if len_li == 6 || (len_li > 6 && repr.chars().position(|c| c == '.') == Some(6)) {
        if ymd.vals.is_empty() && !repr.contains('.') {
            ymd.append(YmdVal::Text(&sub(0, 2)), None)?;
            ymd.append(YmdVal::Text(&sub(2, 4)), None)?;
            ymd.append(YmdVal::Text(&sub(4, len_li)), None)?;
        } else {
            res.hour = Some(py_int(&sub(0, 2))?);
            res.minute = Some(py_int(&sub(2, 4))?);
            let (s, us) = parsems(&sub(4, len_li))?;
            res.second = Some(s);
            res.microsecond = Some(us);
        }
    } else if len_li == 8 || len_li == 12 || len_li == 14 {
        ymd.append(YmdVal::Text(&sub(0, 4)), Some('Y'))?;
        ymd.append(YmdVal::Text(&sub(4, 6)), None)?;
        ymd.append(YmdVal::Text(&sub(6, 8)), None)?;
        if len_li > 8 {
            res.hour = Some(py_int(&sub(8, 10))?);
            res.minute = Some(py_int(&sub(10, 12))?);
            if len_li > 12 {
                res.second = Some(py_int(&sub(12, len_li))?);
            }
        }
    } else if let Some(hms_idx) = find_hms_idx(idx, t, true) {
        let hms = if hms_idx > idx {
            let h = lookup(&HMS, &t[hms_idx]).unwrap_or(0);
            idx = hms_idx;
            h
        } else {
            lookup(&HMS, &t[hms_idx]).unwrap_or(0) + 1
        };
        let value = to_decimal(repr)?;
        match hms {
            0 => {
                res.hour = Some(value.int);
                if value.has_frac() {
                    res.minute = Some(value.sixty_frac());
                }
            }
            1 => {
                let (m, s) = parse_min_sec(&value);
                res.minute = Some(m);
                res.second = s;
            }
            2 => {
                let (s, us) = parsems(repr)?;
                res.second = Some(s);
                res.microsecond = Some(us);
            }
            _ => {}
        }
    } else if idx + 2 < n && t[idx + 1] == ":" {
        res.hour = Some(value.int);
        let v2 = to_decimal(&t[idx + 2])?;
        let (m, s) = parse_min_sec(&v2);
        res.minute = Some(m);
        res.second = s;
        if idx + 4 < n && t[idx + 3] == ":" {
            let (s, us) = parsems(&t[idx + 4])?;
            res.second = Some(s);
            res.microsecond = Some(us);
            idx += 2;
        }
        idx += 2;
    } else if idx + 1 < n && ["-", "/", "."].contains(&t[idx + 1].as_str()) {
        let sep = t[idx + 1].clone();
        ymd.append(YmdVal::Text(repr), None)?;
        if idx + 2 < n && !jump(&t[idx + 2]) {
            if !t[idx + 2].is_empty() && t[idx + 2].chars().all(pytext::is_digit) {
                ymd.append(YmdVal::Text(&t[idx + 2]), None)?;
            } else {
                match lookup(&MONTHS, &t[idx + 2]) {
                    Some(m) => ymd.append(YmdVal::Int(m as i128 + 1), Some('M'))?,
                    None => return Err(String::new()),
                }
            }
            if idx + 3 < n && t[idx + 3] == sep {
                let next = t.get(idx + 4).ok_or("list index out of range")?;
                match lookup(&MONTHS, next) {
                    Some(m) => ymd.append(YmdVal::Int(m as i128 + 1), Some('M'))?,
                    None => ymd.append(YmdVal::Text(next), None)?,
                }
                idx += 2;
            }
            idx += 1;
        }
        idx += 1;
    } else if idx + 1 >= n || jump(&t[idx + 1]) {
        if idx + 2 < n && lookup(&AMPM, &t[idx + 2]).is_some() {
            res.hour = Some(adjust_ampm(value.int, lookup(&AMPM, &t[idx + 2]).unwrap_or(0)));
            idx += 1;
        } else {
            ymd.append(YmdVal::Num(value), None)?;
        }
        idx += 1;
    } else if lookup(&AMPM, &t[idx + 1]).is_some() && value.int < 24 {
        res.hour = Some(adjust_ampm(value.int, lookup(&AMPM, &t[idx + 1]).unwrap_or(0)));
        idx += 1;
    } else if ymd.could_be_day(&value) {
        ymd.append(YmdVal::Num(value), None)?;
    } else {
        return Err(String::new());
    }
    Ok(idx)
}

/// `_parse`: the fields found, or None when the text is not a date (any ValueError/IndexError inside).
fn parse_fields(text: &str, dayfirst: bool, this_year: i128) -> Option<Res> {
    let mut l = timelex(text);
    let mut res = Res::default();
    let mut ymd = Ymd::default();
    let n = l.len();
    let mut i = 0;
    let body = (|| -> R<()> {
        while i < n {
            let tok = l[i].clone();
            if as_number(&tok).is_some() {
                i = parse_numeric(&l, i, &mut ymd, &mut res)?;
            } else if let Some(wd) = lookup(&WEEKDAYS, &tok) {
                res.weekday = Some(wd);
            } else if let Some(m) = lookup(&MONTHS, &tok) {
                ymd.append(YmdVal::Int(m as i128 + 1), Some('M'))?;
                if i + 1 < n {
                    if l[i + 1] == "-" || l[i + 1] == "/" {
                        let sep = l[i + 1].clone();
                        let v = l.get(i + 2).ok_or("list index out of range")?.clone();
                        ymd.append(YmdVal::Text(&v), None)?;
                        if i + 3 < n && l[i + 3] == sep {
                            let v = l.get(i + 4).ok_or("list index out of range")?.clone();
                            ymd.append(YmdVal::Text(&v), None)?;
                            i += 2;
                        }
                        i += 2;
                    } else if i + 4 < n && l[i + 1] == " " && l[i + 3] == " " && pytext::lower(&l[i + 2]) == "of" {
                        if !l[i + 4].is_empty() && l[i + 4].chars().all(pytext::is_digit) {
                            let value = py_int(&l[i + 4])?;
                            let year = convert_year(value, false, this_year);
                            ymd.append(YmdVal::Text(&year.to_string()), Some('Y'))?;
                        }
                        i += 4;
                    }
                }
            } else if let Some(ap) = lookup(&AMPM, &tok) {
                match res.hour {
                    None => return Err("No hour specified with AM or PM flag.".into()),
                    Some(h) if !(0..=12).contains(&h) => return Err("Invalid hour specified for 12-hour clock.".into()),
                    Some(h) => {
                        res.hour = Some(adjust_ampm(h, ap));
                        res.ampm = Some(ap);
                    }
                }
            } else if could_be_tzname(&res, &tok) {
                res.tzname = Some(tok.clone());
                // parserinfo.tzoffset: only the lowercase keys of its UTC table count (case-sensitive)
                res.tzoffset = if ["utc", "gmt", "z"].contains(&tok.as_str()) { Some(0) } else { None };
                if i + 1 < n && (l[i + 1] == "+" || l[i + 1] == "-") {
                    l[i + 1] = if l[i + 1] == "+" { "-".into() } else { "+".into() };
                    res.tzoffset = None;
                    if utczone(&tok) {
                        res.tzname = None;
                    }
                }
            } else if res.hour.is_some() && (tok == "+" || tok == "-") {
                let signal: i128 = if tok == "+" { 1 } else { -1 };
                let next = l.get(i + 1).ok_or("list index out of range")?.clone();
                let nc: Vec<char> = next.chars().collect();
                let len_li = nc.len();
                let (h, m);
                if len_li == 4 {
                    h = py_int(&nc[..2].iter().collect::<String>())?;
                    m = py_int(&nc[2..].iter().collect::<String>())?;
                } else if i + 2 < n && l[i + 2] == ":" {
                    h = py_int(&next)?;
                    m = py_int(l.get(i + 3).ok_or("list index out of range")?)?;
                    i += 2;
                } else if len_li <= 2 {
                    h = py_int(&nc[..len_li.min(2)].iter().collect::<String>())?;
                    m = 0;
                } else {
                    return Err(text.to_string());
                }
                res.tzoffset = Some(signal * (h * 3600 + m * 60));
                if i + 5 < n
                    && jump(&l[i + 2])
                    && l[i + 3] == "("
                    && l[i + 5] == ")"
                    && 3 <= l[i + 4].chars().count()
                    && {
                        let probe = Res { hour: res.hour, tzname: res.tzname.clone(), ..Res::default() };
                        could_be_tzname(&probe, &l[i + 4])
                    }
                {
                    res.tzname = Some(l[i + 4].clone());
                    i += 4;
                }
                i += 1;
            } else if !jump(&tok) {
                return Err(text.to_string());
            }
            i += 1;
        }
        let (y, m, d) = ymd.resolve(false, dayfirst)?;
        res.century_specified = ymd.century_specified;
        res.year = y;
        res.month = m;
        res.day = d;
        Ok(())
    })();
    body.ok()?;
    // parserinfo.validate
    if let Some(y) = res.year {
        res.year = Some(convert_year(y, res.century_specified, this_year));
    }
    let tzname_empty = res.tzname.as_deref().is_none_or(str::is_empty);
    if (res.tzoffset == Some(0) && tzname_empty) || matches!(res.tzname.as_deref(), Some("Z" | "z")) {
        res.tzname = Some("UTC".into());
        res.tzoffset = Some(0);
    } else if res.tzoffset != Some(0) && !tzname_empty && utczone(res.tzname.as_deref().unwrap_or("")) {
        res.tzoffset = Some(0);
    }
    Some(res)
}

fn convert_year(year: i128, century_specified: bool, this_year: i128) -> i128 {
    let mut year = year;
    if year < 100 && !century_specified {
        year += this_year / 100 * 100;
        if year >= this_year + 50 {
            year -= 100;
        } else if year < this_year - 50 {
            year += 100;
        }
    }
    year
}

/// What a parse may fail with: a `ParserError`/`ValueError` message, or a raw `OverflowError` message.
fn c_int(v: i128) -> R<i64> {
    if v < i32::MIN as i128 || v > i32::MAX as i128 { Err(C_INT_OVERFLOW.into()) } else { Ok(v as i64) }
}

/// `parser.parse(text, dayfirst=True)` with `default` (local midnight today) and this year (for 2-digit years).
/// Errors: ParserError messages end in ": <text>"; an OverflowError message is returned as it is.
pub fn parse(text: &str, default: &DateTime, local_tznames: &[String], local: Option<&Tz>) -> R<DateTime> {
    let Some(res) = parse_fields(text, true, default.year as i128) else {
        return Err(format!("Unknown string format: {text}"));
    };
    let filled = [res.year, res.month, res.day, res.hour, res.minute, res.second, res.microsecond];
    if filled.iter().all(Option::is_none)
        && res.weekday.is_none()
        && res.tzname.is_none()
        && res.tzoffset.is_none()
        && res.ampm.is_none()
    {
        // len(res) counts the slots set; century_specified is not one of them
        return Err(format!("String does not contain a date: {text}"));
    }
    let parser_error = |e: String| format!("{e}: {text}");
    // _build_naive
    let mut day = res.day;
    if res.day.is_none() {
        let cyear = res.year.unwrap_or(default.year as i128);
        let cmonth = res.month.unwrap_or(default.month as i128);
        let cday = default.day as i128;
        let dim = monthrange_days(cyear, cmonth).map_err(parser_error)?;
        if cday > dim {
            day = Some(dim);
        }
    }
    // datetime.replace: every given field becomes a C int (in field order), then the ranges are checked
    let fields = [res.year, res.month, day, res.hour, res.minute, res.second, res.microsecond];
    let base = [default.year, default.month, default.day, default.hour, default.minute, default.second, default.micro];
    let mut vals = [0i64; 7];
    for k in 0..7 {
        vals[k] = match fields[k] {
            Some(v) => c_int(v)?,
            None => base[k],
        };
    }
    let mut naive =
        DateTime::new(vals[0], vals[1], vals[2], vals[3], vals[4], vals[5], vals[6], None).map_err(parser_error)?;
    if let Some(wd) = res.weekday
        && res.day.is_none_or(|d| d == 0)
    {
        let jump = (7 - naive.weekday() + wd as i64).rem_euclid(7);
        naive = naive.add(Delta::days(jump)?)?;
    }
    // _build_tzaware (no tzinfos)
    let tzname = res.tzname.clone().unwrap_or_default();
    Ok(if !tzname.is_empty() && local_tznames.contains(&tzname) && local.is_some() {
        naive.with_tz(local.cloned())
    } else if res.tzoffset == Some(0) {
        naive.with_tz(Some(Tz::DateutilUtc))
    } else if let Some(off) = res.tzoffset.filter(|o| *o != 0) {
        naive.with_tz(Some(Tz::Offset(res.tzname.clone(), off as i64)))
    } else {
        naive
    })
}

// ── isoparse ───────────────────────────────────────────────────────────────────

fn iso_digits(s: &[u8], pos: usize, n: usize) -> R<i64> {
    let digits = &s[pos.min(s.len())..(pos + n).min(s.len())];
    if digits.len() != n || !digits.iter().all(u8::is_ascii_digit) {
        return Err(format!("Expected {n} digits, got {}", pytext::repr(&String::from_utf8_lossy(digits))));
    }
    Ok(std::str::from_utf8(digits).unwrap_or("0").parse().unwrap_or(0))
}

fn iso_date_common(s: &[u8]) -> R<([i64; 3], usize)> {
    let n = s.len();
    let mut c = [1i64, 1, 1];
    if n < 4 {
        return Err("ISO string too short".into());
    }
    c[0] = iso_digits(s, 0, 4)?;
    let mut pos = 4;
    if pos >= n {
        return Ok((c, pos));
    }
    let has_sep = s[pos] == b'-';
    if has_sep {
        pos += 1;
    }
    if n - pos < 2 {
        return Err("Invalid common month".into());
    }
    c[1] = iso_digits(s, pos, 2)?;
    pos += 2;
    if pos >= n {
        return if has_sep { Ok((c, pos)) } else { Err("Invalid ISO format".into()) };
    }
    if has_sep {
        if s[pos] != b'-' {
            return Err("Invalid separator in ISO string".into());
        }
        pos += 1;
    }
    if n - pos < 2 {
        return Err("Invalid common day".into());
    }
    c[2] = iso_digits(s, pos, 2)?;
    Ok((c, pos + 2))
}

fn iso_date_uncommon(s: &[u8]) -> R<([i64; 3], usize)> {
    if s.len() < 4 {
        return Err("ISO string too short".into());
    }
    let year = iso_digits(s, 0, 4)?;
    let has_sep = s.get(4) == Some(&b'-');
    let mut pos = 4 + usize::from(has_sep);
    let base = if s.get(pos) == Some(&b'W') {
        pos += 1;
        let week = iso_digits(s, pos, 2)?;
        pos += 2;
        let mut dayno = 1;
        if s.len() > pos {
            if (s[pos] == b'-') != has_sep {
                return Err("Inconsistent use of dash separator".into());
            }
            pos += usize::from(has_sep);
            dayno = iso_digits(s, pos, 1)?;
            pos += 1;
        }
        if !(1..54).contains(&week) {
            return Err(format!("Invalid week: {week}"));
        }
        if !(1..8).contains(&dayno) {
            return Err(format!("Invalid weekday: {dayno}"));
        }
        let jan4 = DateTime::date(year, 1, 4)?;
        let (_, _, iso_wd) = pydt::isocalendar(year, 1, 4);
        let week1 = jan4.add(Delta::days(-(iso_wd - 1))?)?;
        week1.add(Delta::days((week - 1) * 7 + (dayno - 1))?)?
    } else {
        if s.len() < pos + 3 {
            return Err("Invalid ordinal day".into());
        }
        let ordinal = iso_digits(s, pos, 3)?;
        pos += 3;
        if ordinal < 1 || ordinal > 365 + i64::from(pydt::is_leap(year)) {
            return Err(format!("Invalid ordinal day {ordinal} for year {year}"));
        }
        DateTime::date(year, 1, 1)?.add(Delta::days(ordinal - 1)?)?
    };
    Ok(([base.year, base.month, base.day], pos))
}

fn iso_tzstr(s: &[u8]) -> R<Tz> {
    if s == b"Z" || s == b"z" {
        return Ok(Tz::DateutilUtc);
    }
    if ![3, 5, 6].contains(&s.len()) {
        return Err("Time zone offset must be 1, 3, 5 or 6 characters".into());
    }
    let mult = match s[0] {
        b'-' => -1,
        b'+' => 1,
        _ => return Err("Time zone offset requires sign".into()),
    };
    let hours = iso_digits(s, 1, 2)?;
    let minutes = if s.len() == 3 {
        0
    } else {
        let pos = if s[3] == b':' { 4 } else { 3 };
        if s.len() != pos + 2 {
            return Err("Invalid minutes in time zone offset".into());
        }
        iso_digits(s, pos, 2)?
    };
    if hours == 0 && minutes == 0 {
        return Ok(Tz::DateutilUtc);
    }
    if minutes > 59 {
        return Err("Invalid minutes in time zone offset".into());
    }
    if hours > 23 {
        return Err("Invalid hours in time zone offset".into());
    }
    Ok(Tz::Offset(None, mult * (hours * 60 + minutes) * 60))
}

fn iso_time(s: &[u8]) -> R<([i64; 4], Option<Tz>)> {
    let n = s.len();
    let mut c = [0i64; 4];
    let mut tz = None;
    let mut pos = 0;
    let mut comp: i64 = -1;
    if n < 2 {
        return Err("ISO time too short".into());
    }
    let mut has_sep = false;
    while pos < n && comp < 5 {
        comp += 1;
        if b"-+Zz".contains(&s[pos]) {
            tz = Some(iso_tzstr(&s[pos..])?);
            pos = n;
            break;
        }
        if comp == 1 && s[pos] == b':' {
            has_sep = true;
            pos += 1;
        } else if comp == 2 && has_sep {
            if s[pos] != b':' {
                return Err("Inconsistent use of colon separator".into());
            }
            pos += 1;
        }
        if comp < 3 {
            c[comp as usize] = iso_digits(s, pos, 2)?;
            pos += 2;
        }
        if comp == 3 {
            let rest = &s[pos..];
            if rest.first().is_some_and(|b| *b == b'.' || *b == b',') {
                let digits = rest[1..].iter().take_while(|b| b.is_ascii_digit()).count();
                if digits > 0 {
                    let us: String = String::from_utf8_lossy(&rest[1..1 + digits.min(6)]).into_owned();
                    c[3] = us.parse::<i64>().unwrap_or(0) * 10i64.pow(6 - us.len() as u32);
                    pos += 1 + digits;
                }
            }
        }
    }
    if pos < n {
        return Err("Unused components in ISO string".into());
    }
    if c[0] == 24 && c[1..].iter().any(|&x| x != 0) {
        return Err("Hour may only be 24 at 24:00:00.000".into());
    }
    Ok((c, tz))
}

/// `parser.isoparse(text)`.
pub fn isoparse(text: &str) -> R<DateTime> {
    if !text.is_ascii() {
        return Err("ISO-8601 strings should contain only ASCII characters".into());
    }
    let s = text.as_bytes();
    let (date, pos) = iso_date_common(s).or_else(|_| iso_date_uncommon(s))?;
    if s.len() > pos {
        let (t, tz) = iso_time(&s[pos + 1..])?;
        if t[0] == 24 {
            let base = DateTime::new(date[0], date[1], date[2], 0, t[1], t[2], t[3], tz)?;
            return base.add(Delta::days(1)?);
        }
        return DateTime::new(date[0], date[1], date[2], t[0], t[1], t[2], t[3], tz);
    }
    DateTime::date(date[0], date[1], date[2])
}

// ── relativedelta ──────────────────────────────────────────────────────────────

/// `relativedelta(dt1, dt2)` as (years, months, days) (the sub-day part these tools do not show).
pub fn relativedelta_diff(dt1: &DateTime, dt2: &DateTime) -> R<(i64, i64, i64)> {
    let total_months = (dt1.year - dt2.year) * 12 + (dt1.month - dt2.month);
    let split = |months: i64| -> (i64, i64) {
        if months.abs() > 11 {
            let s = months.signum();
            ((months * s).div_euclid(12) * s, (months * s).rem_euclid(12) * s)
        } else {
            (0, months)
        }
    };
    let mut months = total_months;
    let mut dtm = add_months(dt2, split(months))?;
    let (increment, before) = if dt1.compare(dt2)? == std::cmp::Ordering::Less { (1, true) } else { (-1, false) };
    loop {
        let keep_going = if before {
            dt1.compare(&dtm)? == std::cmp::Ordering::Greater
        } else {
            dt1.compare(&dtm)? == std::cmp::Ordering::Less
        };
        if !keep_going {
            break;
        }
        months += increment;
        dtm = add_months(dt2, split(months))?;
    }
    let delta = dt1.sub(&dtm)?;
    let (years, months) = split(months);
    // _fix: seconds and days of the remaining delta, carried the way relativedelta does
    let mut seconds = delta.seconds as i128 + delta.days as i128 * 86_400;
    let mut minutes = 0i128;
    let mut hours = 0i128;
    let mut days = 0i128;
    let carry = |v: &mut i128, up: &mut i128, base: i128| {
        if v.abs() > base - 1 {
            let s = v.signum();
            let (d, m) = ((*v * s).div_euclid(base), (*v * s).rem_euclid(base));
            *v = m * s;
            *up += d * s;
        }
    };
    let mut micro = delta.micros as i128;
    carry(&mut micro, &mut seconds, 1_000_000);
    carry(&mut seconds, &mut minutes, 60);
    carry(&mut minutes, &mut hours, 60);
    carry(&mut hours, &mut days, 24);
    Ok((years, months, days as i64))
}

/// `dt + relativedelta(years=y, months=m)` (both already split the way `_fix` leaves them).
pub fn add_months(dt: &DateTime, (years, months): (i64, i64)) -> R<DateTime> {
    let mut year = dt.year as i128 + years as i128;
    let mut month = dt.month as i128;
    if months != 0 {
        month += months as i128;
        if month > 12 {
            year += 1;
            month -= 12;
        } else if month < 1 {
            year -= 1;
            month += 12;
        }
    }
    let dim = monthrange_days(year, month)?;
    let day = dim.min(dt.day as i128);
    let y = c_int(year)?;
    let mut out = DateTime::new(y, month as i64, day as i64, dt.hour, dt.minute, dt.second, dt.micro, dt.tz.clone())?;
    out.fold = dt.fold;
    out.add(Delta::default())
}

/// `relativedelta(months=n)` or `(years=n)` for an int n, split as `_fix` does.
pub fn months_split(months: i128) -> R<(i64, i64)> {
    let (years, months) = if months.abs() > 11 {
        let s = months.signum();
        ((months * s).div_euclid(12) * s, (months * s).rem_euclid(12) * s)
    } else {
        (0, months)
    };
    // the year added must stay a C int for replace() later; anything beyond is reported there the same way
    let years = years.clamp(i64::MIN as i128 / 2, i64::MAX as i128 / 2) as i64;
    Ok((years, months as i64))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn default() -> DateTime {
        DateTime::date(2026, 12, 4).unwrap()
    }

    fn p(text: &str) -> String {
        match parse(text, &default(), &[], None) {
            Ok(d) => d.isoformat().unwrap_or_else(|e| format!("ERR {e}")),
            Err(e) => format!("ERR {e}"),
        }
    }

    #[test]
    fn parses_like_dateutil() {
        assert_eq!(timelex("17/08/2026 10:00"), ["17", "/", "08", "/", "2026", " ", "10", ":", "00"]);
        assert_eq!(p("31/02/2026"), "ERR day 31 must be in range 1..28 for month 2 in year 2026: 31/02/2026");
        assert_eq!(p("99999999999"), "ERR Python int too large to convert to C int");
        assert_eq!(p("25:00"), "ERR hour must be in 0..23, not 25: 25:00");
        assert_eq!(p("2026"), "2026-12-04T00:00:00");
        assert_eq!(p("inf"), "ERR Unknown string format: inf");
        assert_eq!(p("²"), "ERR Unknown string format: ²");
        assert_eq!(p("monday"), "2026-12-07T00:00:00");
        assert_eq!(p("10:00 z"), "2026-12-04T10:00:00+00:00");
        assert_eq!(p("17/08/2026 10:00 +07:00"), "2026-08-17T10:00:00+07:00");
        assert_eq!(p("1.5 h"), "2026-12-04T01:30:00");
        assert_eq!(p("0.35 h"), "2026-12-04T00:21:00");
        assert_eq!(p("12."), "2026-12-12T00:00:00");
        assert_eq!(p("3 pm"), "2026-12-04T15:00:00");
        assert_eq!(p("13 pm"), "2026-12-04T13:00:00");
        assert_eq!(isoparse("2026-08-17T10:30:00+07:00").unwrap().isoformat().unwrap(), "2026-08-17T10:30:00+07:00");
        assert_eq!(isoparse("2026-W33-1").unwrap().date_iso(), "2026-08-10");
    }
}
