//! Port of the date tools of tools/toolbox/units_time_tools.py (`parse_date`, `zone`, `describe`, date_info,
//! date_diff, date_add, timezone_convert, unix_time, age_calc, countdown, the dates hijri_date, weton and
//! cron_next start from) and of `pregnancy_dates` in finance_id_tools.py.
//!
//! Dates run on pydt.rs (Python's datetime and zoneinfo) and dateutil.rs (the parser and relativedelta). The
//! clock is passed in, so tests can fix "now". Arguments the model sends are read by the binding with Python's
//! own `str()`, `float()`, `int()` and comparisons, through [`Amount`] and the enums below, so a strange
//! argument fails with the message Python gave, at the same moment.

use crate::dateutil;
use crate::pydt::{self, DateTime, Delta, R, Tz, Zone};
use crate::pyre::Regex;
use crate::pytext;
use crate::tools::units;
use crate::value::Value;
use std::sync::OnceLock;

const TZ_ALIASES: [(&str, &str); 21] = [
    ("wib", "Asia/Jakarta"),
    ("wita", "Asia/Makassar"),
    ("wit", "Asia/Jayapura"),
    ("jakarta", "Asia/Jakarta"),
    ("utc", "UTC"),
    ("gmt", "UTC"),
    ("z", "UTC"),
    ("jst", "Asia/Tokyo"),
    ("sgt", "Asia/Singapore"),
    ("myt", "Asia/Kuala_Lumpur"),
    ("est", "America/New_York"),
    ("edt", "America/New_York"),
    ("pst", "America/Los_Angeles"),
    ("pdt", "America/Los_Angeles"),
    ("cet", "Europe/Paris"),
    ("bst", "Europe/London"),
    ("ist", "Asia/Kolkata"),
    ("aest", "Australia/Sydney"),
    ("kst", "Asia/Seoul"),
    ("hkt", "Asia/Hong_Kong"),
    ("local", "Asia/Jakarta"),
];
const DAYS_ID: [&str; 7] = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"];
const MONTHS_ID: [&str; 12] = [
    "Januari",
    "Februari",
    "Maret",
    "April",
    "Mei",
    "Juni",
    "Juli",
    "Agustus",
    "September",
    "Oktober",
    "November",
    "Desember",
];
/// `_ID_MONTH_MAP` sorted by name length, longest first (a stable sort over the dict's order).
fn id_months() -> Vec<(String, i64)> {
    let mut map: Vec<(String, i64)> =
        MONTHS_ID.iter().enumerate().map(|(i, m)| (pytext::lower(m), i as i64 + 1)).collect();
    for (k, v) in [
        ("jan", 1),
        ("feb", 2),
        ("mar", 3),
        ("apr", 4),
        ("jun", 6),
        ("jul", 7),
        ("agu", 8),
        ("agt", 8),
        ("ags", 8),
        ("agust", 8),
        ("sep", 9),
        ("sept", 9),
        ("okt", 10),
        ("nov", 11),
        ("des", 12),
        ("nop", 11),
        ("pebruari", 2),
        ("nopember", 11),
    ] {
        map.push((k.to_string(), v));
    }
    map.sort_by_key(|(k, _)| std::cmp::Reverse(k.chars().count()));
    map
}

/// The instant "now" means and the machine's local zone (for dateutil's default date).
pub struct Clock {
    pub secs: i64,
    pub micros: i64,
    pub local: Tz,
}

impl Clock {
    /// The system clock and the local zone as the C library sees it (TZ, else /etc/localtime). When neither names a
    /// zone file (Windows, or a POSIX rule in TZ), `local_offset` gives the local UTC offset now, in seconds.
    pub fn system(local_offset: impl FnOnce() -> R<i64>) -> R<Clock> {
        let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_err(|e| e.to_string())?;
        let local = match local_zone() {
            Some(tz) => tz,
            None => Tz::Offset(None, local_offset()?),
        };
        Ok(Clock { secs: now.as_secs() as i64, micros: now.subsec_micros() as i64, local })
    }

    fn now(&self, tz: &Tz) -> R<DateTime> {
        DateTime::at_instant(self.secs, self.micros, tz)
    }

    /// `datetime.now()` (naive, local) at midnight: dateutil's default.
    fn local_midnight(&self) -> R<DateTime> {
        let local = DateTime::at_instant(self.secs, self.micros, &self.local)?;
        DateTime::date(local.year, local.month, local.day)
    }
}

/// The machine's local zone: the key in TZ, else the file /etc/localtime; None when neither gives one.
pub fn local_zone() -> Option<Tz> {
    if let Ok(tz) = std::env::var("TZ") {
        return Zone::load(tz.trim_start_matches(':')).ok().map(Tz::Zone);
    }
    let bytes = std::fs::read("/etc/localtime").ok()?;
    Zone::from_tzif("localtime", &bytes).ok().map(|z| Tz::Zone(std::sync::Arc::new(z)))
}

/// A zone argument as Python's `(name or "local").strip()` sees it.
pub enum ZoneName {
    /// A str (an empty one means "local").
    Text(String),
    /// Something falsy that is not a str (None, 0, False, []): "local".
    Local,
    /// A truthy non-str: `.strip()` fails on it; the type's name.
    NotStr(String),
}

/// `zone(name)`.
pub fn zone(name: &ZoneName) -> R<Tz> {
    let raw = match name {
        ZoneName::Text(s) if !s.is_empty() => s.clone(),
        ZoneName::Text(_) | ZoneName::Local => "local".to_string(),
        ZoneName::NotStr(t) => return Err(format!("'{t}' object has no attribute 'strip'")),
    };
    let key = pytext::strip(&raw);
    let low = pytext::lower(key);
    let target = TZ_ALIASES.iter().find(|(a, _)| *a == low).map_or(key, |(_, k)| k);
    Zone::load(target).map(Tz::Zone).map_err(|_| {
        let shown = match name {
            ZoneName::Text(s) => s.clone(),
            _ => "None".into(),
        };
        format!("unknown time zone '{shown}'; use an IANA name like Asia/Jakarta or WIB/WITA/WIT/UTC")
    })
}

fn re(pattern: &str) -> Regex {
    Regex::new(pattern, 0).expect("time pattern")
}

struct Patterns {
    relative: Regex,
    weekdays: Regex,
    dmy: Regex,
    iso: Regex,
    unix: Regex,
    months: Vec<(Regex, String)>,
}

fn patterns() -> &'static Patterns {
    static P: OnceLock<Patterns> = OnceLock::new();
    P.get_or_init(|| Patterns {
        relative: re(r"([+-]\d+)\s*(d|day|days|hari|w|week|weeks|minggu)"),
        weekdays: re(r"\b(senin|selasa|rabu|kamis|jumat|jum'at|sabtu|minggu|pukul|jam|tanggal|tgl)\b"),
        dmy: re(r"(\d{1,2})\s+(\d{2})\s+(\d{4})"),
        iso: re(r"\d{4}-\d{2}-\d{2}.*"),
        unix: re(r"-?\d+(\.\d+)?"),
        months: id_months()
            .into_iter()
            .map(|(name, n)| (re(&format!("(?<![a-z]){name}(?![a-z])")), format!(" {n:02} ")))
            .collect(),
    })
}

fn full(re: &Regex, text: &str) -> Option<crate::pyre::Match> {
    let chars: Vec<char> = text.chars().collect();
    re.fullmatch_at(&chars, 0)
}

/// `parse_date(text, tz)`; `text` is `str(argument)`.
pub fn parse_date(text: &str, tz: &Tz, clock: &Clock) -> R<DateTime> {
    let raw = pytext::strip(text);
    let mut low = pytext::lower(raw);
    let now = clock.now(tz)?;
    let words = [
        ("today", 0),
        ("hari ini", 0),
        ("now", 0),
        ("sekarang", 0),
        ("tomorrow", 1),
        ("besok", 1),
        ("yesterday", -1),
        ("kemarin", -1),
        ("lusa", 2),
    ];
    if let Some((_, k)) = words.iter().find(|(w, _)| *w == low) {
        return now.add(Delta::days(*k)?);
    }
    let p = patterns();
    let chars: Vec<char> = low.chars().collect();
    if let Some(m) = p.relative.fullmatch_at(&chars, 0) {
        let number = m.group(&chars, 1).unwrap_or_default();
        let unit = m.group(&chars, 2).unwrap_or_default();
        let weeks = unit.starts_with(['w', 'm']);
        let delta = if weeks {
            // int(n) * 7 can leave a C int even when n does not: multiply first, as Python's ints do
            let digits = pytext::ascii_digits(&number);
            match digits.parse::<i128>() {
                Ok(n) => Delta::from_micros(n.saturating_mul(7).saturating_mul(86_400_000_000))?,
                Err(_) => return Err(pydt::C_INT_OVERFLOW.into()),
            }
        } else {
            Delta::days_from_int_text(&number)?
        };
        return now.add(delta);
    }
    for (re, number) in &p.months {
        low = re.sub_with(&low, 0, |_, _| number.clone());
    }
    low = p.weekdays.sub(" ", &low, 0).map_err(|e| e.msg)?;
    low = p.dmy.sub(r"\1/\2/\3", pytext::strip(&low), 0).map_err(|e| e.msg)?;
    let parsed = if full(&p.iso, &low).is_some() {
        if low.contains('t') || low.contains(' ') {
            dateutil::isoparse(&pytext::upper(&low).replacen(' ', "T", 1))?
        } else {
            dateutil::isoparse(&low)?
        }
    } else {
        dateutil::parse(&low, &clock.local_midnight()?, &[], None)?
    };
    Ok(if parsed.tz.is_some() { parsed } else { parsed.with_tz(Some(tz.clone())) })
}

fn describe(dt: &DateTime) -> R<Vec<(String, Value)>> {
    let wd = dt.weekday() as usize;
    let (_, week, _) = pydt::isocalendar(dt.year, dt.month, dt.day);
    Ok(vec![
        ("iso".into(), Value::str(dt.isoformat()?)),
        ("date".into(), Value::str(dt.date_iso())),
        ("time".into(), Value::str(dt.strftime("%H:%M:%S")?)),
        ("weekday".into(), Value::str(dt.strftime("%A")?)),
        ("hari".into(), Value::str(DAYS_ID[wd])),
        (
            "tanggal".into(),
            Value::str(format!("{}, {} {} {}", DAYS_ID[wd], dt.day, MONTHS_ID[dt.month as usize - 1], dt.year)),
        ),
        ("tz".into(), Value::str(dt.tz.as_ref().map_or("None".into(), Tz::text))),
        ("iso_week".into(), Value::Int(week)),
        ("day_of_year".into(), Value::Int(dt.ordinal() - pydt::ymd_to_ord(dt.year, 1, 1) + 1)),
    ])
}

fn map(pairs: Vec<(String, Value)>) -> Value {
    Value::Map(pairs)
}

fn day_diff(a: &DateTime, b: &DateTime) -> i64 {
    a.ordinal() - b.ordinal()
}

/// date_info.
pub fn date_info(value: &str, timezone: &ZoneName, clock: &Clock) -> R<Value> {
    let tz = zone(timezone)?;
    let dt = parse_date(value, &tz, clock)?;
    let today = clock.now(&tz)?;
    let delta = day_diff(&dt, &today);
    let mut out = describe(&dt)?;
    out.push(("leap_year".into(), Value::Bool(pydt::is_leap(dt.year))));
    out.push(("days_from_today".into(), Value::Int(delta)));
    let relative = if delta == 0 {
        "today".to_string()
    } else if delta > 0 {
        format!("in {delta} days")
    } else {
        format!("{} days ago", -delta)
    };
    out.push(("relative".into(), Value::str(relative)));
    Ok(map(out))
}

fn workdays(a: &DateTime, b: &DateTime) -> i64 {
    let days = day_diff(b, a);
    let (full, rest) = (days.div_euclid(7), days.rem_euclid(7));
    let mut count = full * 5;
    for i in 0..rest {
        if pydt::weekday_of_ord(a.ordinal() + full * 7 + i) < 5 {
            count += 1;
        }
    }
    count
}

/// date_diff.
pub fn date_diff(start: &str, end: &str, timezone: &ZoneName, clock: &Clock) -> R<Value> {
    let tz = zone(timezone)?;
    let a = parse_date(start, &tz, clock)?;
    let b = parse_date(end, &tz, clock)?;
    let forward = b.compare(&a)? != std::cmp::Ordering::Less;
    let (lo, hi) = if forward { (&a, &b) } else { (&b, &a) };
    let (years, months, days) = dateutil::relativedelta_diff(hi, lo)?;
    let seconds = hi.sub(lo)?.total_seconds();
    let day_count = day_diff(hi, lo);
    Ok(map(vec![
        ("start".into(), Value::str(a.isoformat()?)),
        ("end".into(), Value::str(b.isoformat()?)),
        ("direction".into(), Value::str(if forward { "forward" } else { "backward" })),
        ("days".into(), Value::Int(day_count)),
        ("weeks".into(), Value::Float(pytext::round(day_count as f64 / 7.0, 2))),
        ("hours".into(), Value::Float(pytext::round(seconds / 3600.0, 2))),
        ("total_months".into(), Value::Int(years * 12 + months)),
        ("breakdown".into(), Value::str(format!("{years} years {months} months {days} days"))),
        ("working_days".into(), Value::Int(workdays(lo, hi))),
    ]))
}

/// The `amount` argument of date_add, read with Python's own operations.
pub trait Amount {
    /// `amount >= 0`
    fn ge_zero(&self) -> R<bool>;
    /// `int(amount)` (saturated far beyond any date)
    fn int(&self) -> R<i128>;
    /// `float(amount)`
    fn float(&self) -> R<f64>;
}

/// date_add's `unit` as `timedelta(**{unit: ...})` meets it: a str, a hashable non-str, or an unhashable value
/// (its type name).
pub enum Unit {
    Text(String),
    NotStr,
    Unhashable(String),
}

/// date_add.
pub fn date_add(
    amount: &dyn Amount,
    start: &str,
    unit: &Unit,
    holidays: &[String],
    timezone: &ZoneName,
    clock: &Clock,
) -> R<Value> {
    let tz = zone(timezone)?;
    let mut dt = parse_date(start, &tz, clock)?;
    let unit_text = match unit {
        Unit::Text(s) => Some(s.as_str()),
        Unit::NotStr | Unit::Unhashable(_) => None,
    };
    match unit_text {
        Some("workdays") => {
            let mut skip = Vec::new();
            for h in holidays {
                let d = parse_date(h, &tz, clock)?;
                skip.push(d.ordinal());
            }
            let step = if amount.ge_zero()? { 1 } else { -1 };
            let mut left = amount.int()?.unsigned_abs();
            while left > 0 {
                dt = dt.add(Delta::days(step)?)?;
                if dt.weekday() < 5 && !skip.contains(&dt.ordinal()) {
                    left -= 1;
                }
            }
        }
        Some(u @ ("months" | "years")) => {
            let n = amount.int()?;
            let split = if u == "months" {
                dateutil::months_split(n)?
            } else {
                (n.clamp(i64::MIN as i128 / 2, i64::MAX as i128 / 2) as i64, 0)
            };
            dt = dateutil::add_months(&dt, split)?;
        }
        _ => {
            let value = amount.float()?;
            let unit_us: i64 = match unit_text {
                None => {
                    return Err(match unit {
                        Unit::Unhashable(t) => format!("cannot use '{t}' as a dict key (unhashable type: '{t}')"),
                        _ => "keywords must be strings".into(),
                    });
                }
                Some("days") => 86_400_000_000,
                Some("weeks") => 604_800_000_000,
                Some("hours") => 3_600_000_000,
                Some("minutes") => 60_000_000,
                Some("seconds") => 1_000_000,
                Some("milliseconds") => 1_000,
                Some("microseconds") => 1,
                Some(other) => {
                    return Err(format!("__new__() got an unexpected keyword argument {}", pytext::repr(other)));
                }
            };
            dt = dt.add(Delta::from_float(value, unit_us)?)?;
        }
    }
    Ok(map(describe(&dt)?))
}

/// timezone_convert's `value`: a str, or the type name of something else (`.strip()` fails on it).
pub enum Text {
    Str(String),
    NotStr(String),
}

/// timezone_convert. `targets` is None for the default zones, else each name with the index of the argument
/// it came from (echoed back as given).
pub fn timezone_convert(
    value: &Text,
    from_tz: &ZoneName,
    targets: Option<&[(ZoneName, usize)]>,
    clock: &Clock,
) -> R<Value> {
    let src = zone(from_tz)?;
    let text = match value {
        Text::Str(s) => s.clone(),
        Text::NotStr(t) => return Err(format!("'{t}' object has no attribute 'strip'")),
    };
    let key = pytext::lower(pytext::strip(&text));
    let dt = if key == "now" || key == "sekarang" { clock.now(&src)? } else { parse_date(&text, &src, clock)? };
    let defaults: Vec<(ZoneName, Value)> =
        ["UTC", "WIB", "WITA", "WIT"].iter().map(|n| (ZoneName::Text(n.to_string()), Value::str(*n))).collect();
    let list: Vec<(&ZoneName, Value)> = match targets {
        Some(t) => t.iter().map(|(n, i)| (n, Value::Echo(*i))).collect(),
        None => defaults.iter().map(|(n, v)| (n, v.clone())).collect(),
    };
    let mut out = Vec::new();
    for (name, shown) in list {
        let local = dt.astimezone(&zone(name)?)?;
        let offset = local.utcoffset()?.unwrap_or(0);
        let hours = Delta::from_micros(offset as i128 * 1_000_000)?.total_seconds() / 3600.0;
        out.push(map(vec![
            ("zone".into(), shown),
            ("time".into(), Value::str(local.strftime("%Y-%m-%d %H:%M")?)),
            ("weekday".into(), Value::str(local.strftime("%A")?)),
            (
                "utc_offset".into(),
                Value::str(format!("UTC{}{}", if hours >= 0.0 { '+' } else { '-' }, pydt::format_g(hours.abs()))),
            ),
        ]));
    }
    Ok(map(vec![("source".into(), Value::str(dt.isoformat()?)), ("converted".into(), Value::List(out))]))
}

/// unix_time; `value` is `str(argument)`.
pub fn unix_time(value: &str, timezone: &ZoneName, clock: &Clock) -> R<Value> {
    let tz = zone(timezone)?;
    let text = pytext::strip(value);
    if full(&patterns().unix, text).is_some() {
        let mut n: f64 = pytext::ascii_digits(text)
            .parse()
            .map_err(|_| format!("could not convert string to float: {}", pytext::repr(text)))?;
        if n.abs() > 1e11 {
            n /= 1000.0;
        }
        let dt = DateTime::fromtimestamp(n, &tz)?;
        let mut out = vec![("timestamp".to_string(), Value::Float(n))];
        out.extend(describe(&dt)?);
        out.push(("utc".into(), Value::str(DateTime::fromtimestamp(n, &Tz::PyUtc)?.isoformat()?)));
        return Ok(map(out));
    }
    let dt = parse_date(text, &tz, clock)?;
    let ts = dt.timestamp()?;
    let mut out = vec![
        ("timestamp".to_string(), Value::Int(ts.trunc() as i64)),
        ("timestamp_ms".to_string(), Value::Int((ts * 1000.0).trunc() as i64)),
    ];
    out.extend(describe(&dt)?);
    Ok(map(out))
}

fn date_only(dt: &DateTime) -> R<DateTime> {
    DateTime::date(dt.year, dt.month, dt.day)
}

/// age_calc.
pub fn age_calc(birth: &str, on: &str, clock: &Clock) -> R<Value> {
    let tz = zone(&ZoneName::Text("WIB".into()))?;
    let born = date_only(&parse_date(birth, &tz, clock)?)?;
    let at = date_only(&parse_date(on, &tz, clock)?)?;
    if born.compare(&at)? == std::cmp::Ordering::Greater {
        return Err("birth date is after the reference date".into());
    }
    let (years, months, days) = dateutil::relativedelta_diff(&at, &born)?;
    let mut next = if born.month == 2 && born.day == 29 {
        DateTime::date(at.year, 3, 1)?
    } else {
        DateTime::date(at.year, born.month, born.day)?
    };
    if next.compare(&at)? != std::cmp::Ordering::Greater {
        next = DateTime::date(at.year + 1, next.month, next.day)?;
    }
    Ok(map(vec![
        ("years".into(), Value::Int(years)),
        ("months".into(), Value::Int(months)),
        ("days".into(), Value::Int(days)),
        ("total_days".into(), Value::Int(day_diff(&at, &born))),
        ("born_on".into(), Value::str(DAYS_ID[born.weekday() as usize])),
        ("next_birthday".into(), Value::str(next.date_iso())),
        ("days_to_next_birthday".into(), Value::Int(day_diff(&next, &at))),
        ("turning".into(), Value::Int(years + 1)),
    ]))
}

/// countdown.
pub fn countdown(target: &str, timezone: &ZoneName, clock: &Clock) -> R<Value> {
    let tz = zone(timezone)?;
    let goal = parse_date(target, &tz, clock)?;
    let left = goal.sub(&clock.now(&tz)?)?;
    let seconds = left.total_seconds().trunc() as i64;
    let past = seconds < 0;
    let seconds = seconds.abs();
    let (d, rem) = (seconds.div_euclid(86_400), seconds.rem_euclid(86_400));
    let (h, rem) = (rem / 3600, rem % 3600);
    let m = rem / 60;
    Ok(map(vec![
        ("target".into(), Value::str(goal.isoformat()?)),
        ("past".into(), Value::Bool(past)),
        ("days".into(), Value::Int(d)),
        ("hours".into(), Value::Int(h)),
        ("minutes".into(), Value::Int(m)),
        ("text".into(), Value::str(format!("{} {d} days {h} hours {m} minutes", if past { "since" } else { "in" }))),
    ]))
}

/// `parse_date(value, zone("WIB")).date()` as (year, month, day): what hijri_date and weton start from.
pub fn wib_date(value: &str, clock: &Clock) -> R<(i64, i64, i64)> {
    let d = parse_date(value, &zone(&ZoneName::Text("WIB".into()))?, clock)?;
    Ok((d.year, d.month, d.day))
}

/// hijri_date.
pub fn hijri_date(value: &str, clock: &Clock) -> R<Value> {
    let (y, m, d) = wib_date(value, clock)?;
    units::hijri_date(y, m, d)
}

/// weton.
pub fn weton(value: &str, clock: &Clock) -> R<Value> {
    let (y, m, d) = wib_date(value, clock)?;
    Ok(units::weton(y, m, d))
}

/// cron_next's start: now in the zone, or the parsed date (`start` already `str()`'d unless it was "now").
pub fn cron_start(start_is_now: bool, start: &str, timezone: &ZoneName, clock: &Clock) -> R<(i64, i64, i64, i64, i64)> {
    let tz = zone(timezone)?;
    let t = if start_is_now { clock.now(&tz)? } else { parse_date(start, &tz, clock)? };
    Ok((t.year, t.month, t.day, t.hour, t.minute))
}

/// pregnancy_dates.
pub fn pregnancy_dates(last_period: &str, clock: &Clock) -> R<Value> {
    let tz = zone(&ZoneName::Text("WIB".into()))?;
    let lmp = date_only(&parse_date(last_period, &tz, clock)?)?;
    let today = date_only(&clock.now(&tz)?)?;
    let days = day_diff(&today, &lmp);
    let due = lmp.add(Delta::days(280)?)?;
    Ok(map(vec![
        ("due_date_hpl".into(), Value::str(due.date_iso())),
        ("weeks".into(), Value::Int(days.div_euclid(7))),
        ("days".into(), Value::Int(days.rem_euclid(7))),
        (
            "trimester".into(),
            Value::Int(if days < 98 {
                1
            } else if days < 196 {
                2
            } else {
                3
            }),
        ),
        ("note".into(), Value::str("estimate only; an ultrasound date is more accurate")),
    ]))
}
