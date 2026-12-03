//! Port of the pure parts of tools/toolbox/units_time_tools.py: unit conversion, the month calendar,
//! the tabular Hijri calendar, the Javanese weton and cron schedules. Dates are still parsed in Python (dateutil and
//! zoneinfo) and arrive here as year, month and day.

use crate::pytext;
use crate::value::{Fail, Value, round};
use std::collections::BTreeSet;

/// Every unit as (name, dimension, factor to the base unit), in the order Python's dict kept them.
pub const UNITS: [(&str, &str, f64); 216] = [
    ("m", "length", 1.0),
    ("meter", "length", 1.0),
    ("metre", "length", 1.0),
    ("meters", "length", 1.0),
    ("km", "length", 1000.0),
    ("kilometer", "length", 1000.0),
    ("kilometre", "length", 1000.0),
    ("cm", "length", 0.01),
    ("centimeter", "length", 0.01),
    ("sentimeter", "length", 0.01),
    ("mm", "length", 0.001),
    ("millimeter", "length", 0.001),
    ("milimeter", "length", 0.001),
    ("um", "length", 1e-06),
    ("micrometer", "length", 1e-06),
    ("mikrometer", "length", 1e-06),
    ("nm", "length", 1e-09),
    ("nanometer", "length", 1e-09),
    ("dm", "length", 0.1),
    ("decimeter", "length", 0.1),
    ("desimeter", "length", 0.1),
    ("dam", "length", 10.0),
    ("dekameter", "length", 10.0),
    ("hm", "length", 100.0),
    ("hektometer", "length", 100.0),
    ("in", "length", 0.0254),
    ("inch", "length", 0.0254),
    ("inci", "length", 0.0254),
    ("inches", "length", 0.0254),
    ("ft", "length", 0.3048),
    ("foot", "length", 0.3048),
    ("feet", "length", 0.3048),
    ("kaki", "length", 0.3048),
    ("yd", "length", 0.9144),
    ("yard", "length", 0.9144),
    ("mi", "length", 1609.344),
    ("mile", "length", 1609.344),
    ("mil", "length", 1609.344),
    ("miles", "length", 1609.344),
    ("nmi", "length", 1852.0),
    ("nautical_mile", "length", 1852.0),
    ("mil_laut", "length", 1852.0),
    ("ly", "length", 9460700000000000.0),
    ("light_year", "length", 9460700000000000.0),
    ("tahun_cahaya", "length", 9460700000000000.0),
    ("au", "length", 149597870700.0),
    ("kg", "mass", 1.0),
    ("kilogram", "mass", 1.0),
    ("g", "mass", 0.001),
    ("gram", "mass", 0.001),
    ("mg", "mass", 1e-06),
    ("milligram", "mass", 1e-06),
    ("miligram", "mass", 1e-06),
    ("t", "mass", 1000.0),
    ("ton", "mass", 1000.0),
    ("tonne", "mass", 1000.0),
    ("kuintal", "mass", 100.0),
    ("quintal", "mass", 100.0),
    ("ons", "mass", 0.1),
    ("ons_id", "mass", 0.1),
    ("hg", "mass", 0.1),
    ("hektogram", "mass", 0.1),
    ("dag", "mass", 0.01),
    ("dekagram", "mass", 0.01),
    ("lb", "mass", 0.45359237),
    ("pound", "mass", 0.45359237),
    ("pon", "mass", 0.45359237),
    ("lbs", "mass", 0.45359237),
    ("oz", "mass", 0.028349523125),
    ("ounce", "mass", 0.028349523125),
    ("st", "mass", 6.35029318),
    ("stone", "mass", 6.35029318),
    ("ct", "mass", 0.0002),
    ("carat", "mass", 0.0002),
    ("karat", "mass", 0.0002),
    ("l", "volume", 1.0),
    ("liter", "volume", 1.0),
    ("litre", "volume", 1.0),
    ("ml", "volume", 0.001),
    ("milliliter", "volume", 0.001),
    ("mililiter", "volume", 0.001),
    ("cc", "volume", 0.001),
    ("m3", "volume", 1000.0),
    ("cubic_meter", "volume", 1000.0),
    ("meter_kubik", "volume", 1000.0),
    ("cm3", "volume", 0.001),
    ("dm3", "volume", 1.0),
    ("gal", "volume", 3.785411784),
    ("gallon", "volume", 3.785411784),
    ("galon", "volume", 3.785411784),
    ("qt", "volume", 0.946352946),
    ("quart", "volume", 0.946352946),
    ("pt", "volume", 0.473176473),
    ("pint", "volume", 0.473176473),
    ("cup", "volume", 0.24),
    ("gelas", "volume", 0.24),
    ("floz", "volume", 0.0295735295625),
    ("fl_oz", "volume", 0.0295735295625),
    ("tbsp", "volume", 0.015),
    ("sdm", "volume", 0.015),
    ("tsp", "volume", 0.005),
    ("sdt", "volume", 0.005),
    ("barrel", "volume", 158.987294928),
    ("bbl", "volume", 158.987294928),
    ("m2", "area", 1.0),
    ("square_meter", "area", 1.0),
    ("meter_persegi", "area", 1.0),
    ("km2", "area", 1000000.0),
    ("cm2", "area", 0.0001),
    ("ha", "area", 10000.0),
    ("hectare", "area", 10000.0),
    ("hektar", "area", 10000.0),
    ("are", "area", 100.0),
    ("a", "area", 100.0),
    ("acre", "area", 4046.8564224),
    ("ekar", "area", 4046.8564224),
    ("ft2", "area", 0.09290304),
    ("sqft", "area", 0.09290304),
    ("mi2", "area", 2589988.110336),
    ("m/s", "speed", 1.0),
    ("mps", "speed", 1.0),
    ("km/h", "speed", 0.2777777777777778),
    ("kmh", "speed", 0.2777777777777778),
    ("km/jam", "speed", 0.2777777777777778),
    ("kph", "speed", 0.2777777777777778),
    ("mph", "speed", 0.44704),
    ("knot", "speed", 0.514444),
    ("kn", "speed", 0.514444),
    ("knots", "speed", 0.514444),
    ("ft/s", "speed", 0.3048),
    ("mach", "speed", 343.0),
    ("s", "time", 1.0),
    ("sec", "time", 1.0),
    ("second", "time", 1.0),
    ("detik", "time", 1.0),
    ("ms", "time", 0.001),
    ("millisecond", "time", 0.001),
    ("min", "time", 60.0),
    ("minute", "time", 60.0),
    ("menit", "time", 60.0),
    ("h", "time", 3600.0),
    ("hr", "time", 3600.0),
    ("hour", "time", 3600.0),
    ("jam", "time", 3600.0),
    ("day", "time", 86400.0),
    ("hari", "time", 86400.0),
    ("d", "time", 86400.0),
    ("week", "time", 604800.0),
    ("minggu", "time", 604800.0),
    ("wk", "time", 604800.0),
    ("month", "time", 2629746.0),
    ("bulan", "time", 2629746.0),
    ("year", "time", 31556952.0),
    ("tahun", "time", 31556952.0),
    ("yr", "time", 31556952.0),
    ("b", "data", 1.0),
    ("byte", "data", 1.0),
    ("bytes", "data", 1.0),
    ("bit", "data", 0.125),
    ("bits", "data", 0.125),
    ("kb", "data", 1000.0),
    ("kilobyte", "data", 1000.0),
    ("mb", "data", 1000000.0),
    ("megabyte", "data", 1000000.0),
    ("gb", "data", 1000000000.0),
    ("gigabyte", "data", 1000000000.0),
    ("tb", "data", 1000000000000.0),
    ("terabyte", "data", 1000000000000.0),
    ("kib", "data", 1024.0),
    ("mib", "data", 1048576.0),
    ("gib", "data", 1073741824.0),
    ("tib", "data", 1099511627776.0),
    ("j", "energy", 1.0),
    ("joule", "energy", 1.0),
    ("kj", "energy", 1000.0),
    ("kilojoule", "energy", 1000.0),
    ("cal", "energy", 4.184),
    ("kalori_kecil", "energy", 4.184),
    ("kcal", "energy", 4184.0),
    ("kalori", "energy", 4184.0),
    ("calorie", "energy", 4184.0),
    ("kkal", "energy", 4184.0),
    ("wh", "energy", 3600.0),
    ("kwh", "energy", 3600000.0),
    ("ev", "energy", 1.602176634e-19),
    ("btu", "energy", 1055.05585),
    ("pa", "pressure", 1.0),
    ("pascal", "pressure", 1.0),
    ("kpa", "pressure", 1000.0),
    ("mpa", "pressure", 1000000.0),
    ("bar", "pressure", 100000.0),
    ("mbar", "pressure", 100.0),
    ("atm", "pressure", 101325.0),
    ("psi", "pressure", 6894.757293168),
    ("mmhg", "pressure", 133.322387415),
    ("torr", "pressure", 133.322387415),
    ("w", "power", 1.0),
    ("watt", "power", 1.0),
    ("kw", "power", 1000.0),
    ("kilowatt", "power", 1000.0),
    ("mw", "power", 1000000.0),
    ("megawatt", "power", 1000000.0),
    ("hp", "power", 745.7),
    ("pk", "power", 745.7),
    ("horsepower", "power", 745.7),
    ("rad", "angle", 1.0),
    ("radian", "angle", 1.0),
    ("deg", "angle", 0.017453292519943295),
    ("degree", "angle", 0.017453292519943295),
    ("derajat", "angle", 0.017453292519943295),
    ("grad", "angle", 0.015707963267948967),
    ("turn", "angle", std::f64::consts::TAU),
    ("putaran", "angle", std::f64::consts::TAU),
    ("km/l", "fuel", 1.0),
    ("kmpl", "fuel", 1.0),
    ("mpg", "fuel", 0.425143707),
];
pub const TEMPS: [(&str, char); 11] = [
    ("c", 'c'),
    ("celsius", 'c'),
    ("°c", 'c'),
    ("f", 'f'),
    ("fahrenheit", 'f'),
    ("°f", 'f'),
    ("k", 'k'),
    ("kelvin", 'k'),
    ("r", 'r'),
    ("reamur", 'r'),
    ("réaumur", 'r'),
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
const MONTHS_EN: [&str; 12] = [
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
const HIJRI_MONTHS: [&str; 12] = [
    "Muharram",
    "Safar",
    "Rabiul Awal",
    "Rabiul Akhir",
    "Jumadil Awal",
    "Jumadil Akhir",
    "Rajab",
    "Syaban",
    "Ramadan",
    "Syawal",
    "Dzulkaidah",
    "Dzulhijjah",
];
const PASARAN: [(&str, i64); 5] = [("Legi", 5), ("Pahing", 9), ("Pon", 7), ("Wage", 4), ("Kliwon", 8)];
/// Neptu of each weekday, Monday first.
const NEPTU_HARI: [i64; 7] = [4, 3, 7, 8, 6, 9, 5];

/// `str(name).strip().lower()`, spaces as `_`, superscript 2 and 3 as digits.
pub fn unit_key(name: &str) -> String {
    pytext::strip(name).to_lowercase().replace(' ', "_").replace('²', "2").replace('³', "3")
}

fn unit(key: &str) -> Option<(&'static str, f64)> {
    UNITS.iter().find(|u| u.0 == key).map(|u| (u.1, u.2))
}

fn temperature(key: &str) -> Option<char> {
    TEMPS.iter().find(|t| t.0 == key).map(|t| t.1)
}

fn to_c(v: f64, scale: char) -> f64 {
    match scale {
        'c' => v,
        'f' => (v - 32.0) * 5.0 / 9.0,
        'k' => v - 273.15,
        _ => v * 5.0 / 4.0,
    }
}

fn from_c(v: f64, scale: char) -> f64 {
    match scale {
        'c' => v,
        'f' => v * 9.0 / 5.0 + 32.0,
        'k' => v + 273.15,
        _ => v * 4.0 / 5.0,
    }
}

/// `float(f"{x:.10g}")`: ten significant digits.
fn ten_digits(x: f64) -> f64 {
    if !x.is_finite() {
        return x;
    }
    format!("{x:.9e}").parse().unwrap_or(x)
}

/// `unit_convert`: `from` and `to` are `str()` of the arguments, echoed back as arguments 0 and 1;
/// `value` is read where Python read it, after the units are known.
pub fn unit_convert(value: impl FnOnce() -> Result<f64, Fail>, from: &str, to: &str) -> Result<Value, Fail> {
    let (a, b) = (unit_key(from), unit_key(to));
    let answer = |result: f64, dimension: &str| {
        Value::map(vec![
            ("result", Value::Float(result)),
            ("from", Value::Echo(0)),
            ("to", Value::Echo(1)),
            ("dimension", Value::str(dimension)),
        ])
    };
    if let (Some(ta), Some(tb)) = (temperature(&a), temperature(&b)) {
        return Ok(answer(round(from_c(to_c(value()?, ta), tb), 6), "temperature"));
    }
    let (Some((da, fa)), Some((db, fb))) = (unit(&a), unit(&b)) else {
        let unknown = if unit(&a).is_none() { &a } else { &b };
        let head: String = unknown.chars().take(2).collect();
        let close: Vec<&str> = UNITS.iter().map(|u| u.0).filter(|u| u.starts_with(&head)).take(8).collect();
        let hint = if close.is_empty() { String::new() } else { format!("; did you mean {}", close.join(", ")) };
        return Err(format!("unknown unit '{unknown}'{hint}"));
    };
    if da != db {
        return Err(format!("cannot convert {da} ({from}) to {db} ({to})"));
    }
    Ok(answer(ten_digits(value()? * fa / fb), da))
}

/// `unit_list`'s groups: each dimension's units in table order, then the temperature names sorted.
pub fn unit_groups() -> Vec<(&'static str, Vec<&'static str>)> {
    let mut groups: Vec<(&str, Vec<&str>)> = Vec::new();
    for &(name, dimension, _) in &UNITS {
        match groups.iter_mut().find(|g| g.0 == dimension) {
            Some(group) => group.1.push(name),
            None => groups.push((dimension, vec![name])),
        }
    }
    let mut temps: Vec<&str> = TEMPS.iter().map(|t| t.0).collect();
    temps.sort_unstable();
    temps.dedup();
    groups.push(("temperature", temps));
    groups
}

// ── Calendar ──────────────────────────────────────────────────────────────────

fn is_leap(year: i64) -> bool {
    year % 4 == 0 && (year % 100 != 0 || year % 400 == 0)
}

/// Days in a month (1..=12).
fn month_days(year: i64, month: i64) -> i64 {
    match month {
        2 if is_leap(year) => 29,
        2 => 28,
        4 | 6 | 9 | 11 => 30,
        _ => 31,
    }
}

/// Days since 1970-01-01 of a proleptic Gregorian date (Howard Hinnant's days_from_civil).
fn days_from_civil(year: i64, month: i64, day: i64) -> i64 {
    let y = if month <= 2 { year - 1 } else { year };
    let era = y.div_euclid(400);
    let yoe = y - era * 400;
    let mp = (month + 9) % 12;
    let doy = (153 * mp + 2) / 5 + day - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146_097 + doe - 719_468
}

/// `calendar.weekday`: Monday 0. Python 3.14 maps a year outside 1..9999 to `2000 + year % 400`.
fn weekday(year: i64, month: i64, day: i64) -> usize {
    let year = if (1..=9999).contains(&year) { year } else { 2000 + year.rem_euclid(400) };
    // 1970-01-01 was a Thursday (3).
    (days_from_civil(year, month, day) + 3).rem_euclid(7) as usize
}

/// Python's `str.center(width)`.
fn center(text: &str, width: usize) -> String {
    let len = text.chars().count();
    if len >= width {
        return text.to_string();
    }
    let margin = width - len;
    let left = margin / 2 + (margin & width & 1);
    format!("{}{text}{}", " ".repeat(left), " ".repeat(margin - left))
}

/// `calendar.Calendar(MONDAY).monthdayscalendar(year, month)`.
fn month_weeks(year: i64, month: i64) -> Vec<Vec<i64>> {
    let before = weekday(year, month, 1);
    let days = month_days(year, month);
    let mut cells: Vec<i64> = std::iter::repeat_n(0, before).chain(1..=days).collect();
    while !cells.len().is_multiple_of(7) {
        cells.push(0);
    }
    cells.chunks(7).map(<[i64]>::to_vec).collect()
}

/// `calendar.TextCalendar(MONDAY).formatmonth(year, month)`, in the C locale.
fn month_text(year: i64, month: i64, weeks: &[Vec<i64>]) -> String {
    let title = center(&format!("{} {year}", MONTHS_EN[month as usize - 1]), 20);
    let mut out = format!("{}\nMo Tu We Th Fr Sa Su\n", title.trim_end());
    for week in weeks {
        let cells: Vec<String> =
            week.iter().map(|&d| if d == 0 { "  ".to_string() } else { format!("{d:2}") }).collect();
        out.push_str(cells.join(" ").trim_end());
        out.push('\n');
    }
    out
}

/// `calendar_month`: `month` is checked before `year` is read.
pub fn calendar_month(month: i64, year: impl FnOnce() -> Result<i64, Fail>) -> Result<Value, Fail> {
    if !(1..=12).contains(&month) {
        return Err("month 1..12".into());
    }
    let year = year()?;
    let weeks = month_weeks(year, month);
    let rows = weeks.iter().map(|w| Value::List(w.iter().map(|&d| Value::Int(d)).collect())).collect();
    Ok(Value::map(vec![
        ("text", Value::Str(month_text(year, month, &weeks))),
        ("weeks", Value::List(rows)),
        ("days_in_month", Value::Int(month_days(year, month))),
        ("first_day", Value::str(DAYS_ID[weekday(year, month, 1)])),
        ("month_name", Value::str(MONTHS_ID[month as usize - 1])),
    ]))
}

fn julian_day(year: i64, month: i64, day: i64) -> i64 {
    let a = (14 - month).div_euclid(12);
    let (y, m) = (year + 4800 - a, month + 12 * a - 3);
    day + (153 * m + 2).div_euclid(5) + 365 * y + y.div_euclid(4) - y.div_euclid(100) + y.div_euclid(400) - 32045
}

fn iso_date(year: i64, month: i64, day: i64) -> String {
    format!("{year:04}-{month:02}-{day:02}")
}

/// `hijri_date` for a Gregorian date (1..=9999): the arithmetical (tabular) Islamic calendar.
pub fn hijri_date(year: i64, month: i64, day: i64) -> Result<Value, Fail> {
    let jd = julian_day(year, month, day);
    let mut l = jd - 1_948_440 + 10_632;
    let n = (l - 1).div_euclid(10_631);
    l = l - 10_631 * n + 354;
    let j =
        (10_985 - l).div_euclid(5316) * (50 * l).div_euclid(17_719) + l.div_euclid(5670) * (43 * l).div_euclid(15_238);
    l = l - (30 - j).div_euclid(15) * (17_719 * j).div_euclid(50) - j.div_euclid(16) * (15_238 * j).div_euclid(43) + 29;
    let h_month = (24 * l).div_euclid(709);
    let h_day = l - (709 * h_month).div_euclid(24);
    let h_year = 30 * n + j - 30;
    // Python indexes HIJRI_MONTHS[month - 1]: -1 is the last one, 12 and up fail.
    let slot = if h_month >= 1 { h_month - 1 } else { h_month - 1 + 12 };
    let name = usize::try_from(slot).ok().and_then(|i| HIJRI_MONTHS.get(i)).ok_or("list index out of range")?;
    Ok(Value::map(vec![
        ("gregorian", Value::Str(iso_date(year, month, day))),
        ("hijri", Value::Str(format!("{h_day} {name} {h_year} H"))),
        ("day", Value::Int(h_day)),
        ("month", Value::Int(h_month)),
        ("month_name", Value::str(*name)),
        ("year", Value::Int(h_year)),
        ("note", Value::str("tabular calculation; official dates may differ by one day")),
    ]))
}

/// `weton`: weekday plus pasaran (Julian Day mod 5) and their neptu.
pub fn weton(year: i64, month: i64, day: i64) -> Value {
    let (pasaran, neptu) = PASARAN[julian_day(year, month, day).rem_euclid(5) as usize];
    let wd = weekday(year, month, day);
    Value::map(vec![
        ("date", Value::Str(iso_date(year, month, day))),
        ("weton", Value::Str(format!("{} {pasaran}", DAYS_ID[wd]))),
        ("neptu", Value::Int(NEPTU_HARI[wd] + neptu)),
    ])
}

// ── Cron ──────────────────────────────────────────────────────────────────────

const CRON_NAMES: [(&str, i64); 19] = [
    ("jan", 1),
    ("feb", 2),
    ("mar", 3),
    ("apr", 4),
    ("may", 5),
    ("jun", 6),
    ("jul", 7),
    ("aug", 8),
    ("sep", 9),
    ("oct", 10),
    ("nov", 11),
    ("dec", 12),
    ("sun", 0),
    ("mon", 1),
    ("tue", 2),
    ("wed", 3),
    ("thu", 4),
    ("fri", 5),
    ("sat", 6),
];
const CRON_MACROS: [(&str, &str); 7] = [
    ("@yearly", "0 0 1 1 *"),
    ("@annually", "0 0 1 1 *"),
    ("@monthly", "0 0 1 * *"),
    ("@weekly", "0 0 * * 0"),
    ("@daily", "0 0 * * *"),
    ("@midnight", "0 0 * * *"),
    ("@hourly", "0 * * * *"),
];
const DAYS_EN: [&str; 7] = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
/// What datetime arithmetic past year 9999 raises (OverflowError in Python).
pub const OUT_OF_RANGE: &str = "date value out of range";

/// One field of a cron expression: the values it allows.
fn cron_field(text: &str, lo: i64, hi: i64) -> Result<BTreeSet<i64>, Fail> {
    let mut out = BTreeSet::new();
    for raw in text.to_lowercase().split(',') {
        let mut part = raw.to_string();
        let mut step = 1;
        if let Some((head, s)) = raw.split_once('/') {
            step = pytext::parse_int(s)?;
            if step < 1 {
                return Err("cron step must be >= 1".into());
            }
            part = head.to_string();
        }
        for (name, number) in CRON_NAMES {
            part = part.replace(name, &number.to_string());
        }
        let (a, b) = if part == "*" || part.is_empty() {
            (lo, hi)
        } else if let Some((x, y)) = part.split_once('-') {
            (pytext::parse_int(x)?, pytext::parse_int(y)?)
        } else {
            let a = pytext::parse_int(&part)?;
            (a, if step > 1 { hi } else { a })
        };
        if a < lo || b > hi || a > b {
            return Err(format!("cron value {part} outside {lo}-{hi}"));
        }
        let mut v = a;
        while v <= b {
            out.insert(v);
            match v.checked_add(step) {
                Some(next) => v = next,
                None => break,
            }
        }
    }
    Ok(out)
}

/// A parsed 5-field cron expression (Vixie rules: with both day fields set, either may match).
pub struct Cron {
    minutes: BTreeSet<i64>,
    hours: BTreeSet<i64>,
    doms: BTreeSet<i64>,
    months: BTreeSet<i64>,
    dows: BTreeSet<i64>,
    dom_set: bool,
    dow_set: bool,
}

/// Wall-clock minutes since 1970-01-01 00:00; arithmetic on them is what Python does on datetimes
/// sharing one tzinfo.
fn minutes_of(year: i64, month: i64, day: i64, hour: i64, minute: i64) -> i64 {
    (days_from_civil(year, month, day) * 24 + hour) * 60 + minute
}

/// The latest minute a datetime can hold: 9999-12-31 23:59.
fn last_minute() -> i64 {
    minutes_of(9999, 12, 31, 23, 59)
}

fn later(t: i64, minutes: i64) -> Result<i64, Fail> {
    let out = t + minutes;
    if out > last_minute() { Err(OUT_OF_RANGE.into()) } else { Ok(out) }
}

/// (year, month, day, hour, minute, weekday Monday 0) of wall-clock minutes (Hinnant's civil_from_days).
fn civil(t: i64) -> (i64, i64, i64, i64, i64, usize) {
    let (days, rest) = (t.div_euclid(1440), t.rem_euclid(1440));
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = doy - (153 * mp + 2) / 5 + 1;
    let month = if mp < 10 { mp + 3 } else { mp - 9 };
    let year = yoe + era * 400 + i64::from(month <= 2);
    (year, month, day, rest / 60, rest % 60, (days + 3).rem_euclid(7) as usize)
}

impl Cron {
    /// `cron_parse(expr)` of `expr.strip()`; the weekday field is read first, as Python did.
    pub fn parse(stripped: &str) -> Result<Cron, Fail> {
        let lowered = stripped.to_lowercase();
        let text = CRON_MACROS.iter().find(|m| m.0 == lowered).map_or(stripped, |m| m.1);
        let fields: Vec<&str> = pytext::split(text).collect();
        let [minute, hour, dom, month, dow] = fields[..] else {
            return Err("a cron expression has 5 fields: minute hour day month weekday".into());
        };
        let dows = cron_field(dow, 0, 7)?.into_iter().map(|d| d % 7).collect();
        Ok(Cron {
            minutes: cron_field(minute, 0, 59)?,
            hours: cron_field(hour, 0, 23)?,
            doms: cron_field(dom, 1, 31)?,
            months: cron_field(month, 1, 12)?,
            dows,
            dom_set: dom != "*",
            dow_set: dow != "*",
        })
    }

    /// The next runs after the wall-clock minute `start` (seconds dropped), at most `count` (read when
    /// Python read it) and 50, within five years.
    pub fn next_runs(
        &self,
        start: (i64, i64, i64, i64, i64),
        count: impl FnOnce() -> Result<i64, Fail>,
    ) -> Result<Vec<String>, Fail> {
        let (y, mo, d, h, mi) = start;
        let mut t = later(minutes_of(y, mo, d, h, mi), 1)?;
        let limit = later(t, 366 * 5 * 1440)?;
        let wanted = usize::try_from(count()?.min(50)).unwrap_or(0);
        let mut runs = Vec::new();
        while runs.len() < wanted && t < limit {
            let (y, mo, d, h, mi, wd) = civil(t);
            if !self.months.contains(&mo) {
                let (ny, nmo, ..) = civil(later(minutes_of(y, mo, 1, 0, 0), 32 * 1440)?);
                t = minutes_of(ny, nmo, 1, 0, 0);
                continue;
            }
            let by_dom = self.doms.contains(&d);
            let by_dow = self.dows.contains(&((wd as i64 + 1) % 7));
            let day_ok = if self.dom_set && self.dow_set { by_dom || by_dow } else { by_dom && by_dow };
            if !day_ok {
                t = later(minutes_of(y, mo, d, 0, 0), 1440)?;
                continue;
            }
            if !self.hours.contains(&h) {
                t = later(minutes_of(y, mo, d, h, 0), 60)?;
                continue;
            }
            if self.minutes.contains(&mi) {
                runs.push(format!("{y:04}-{mo:02}-{d:02} {h:02}:{mi:02} {}", DAYS_EN[wd]));
            }
            t = later(t, 1)?;
        }
        Ok(runs)
    }

    /// `_cron_explain`: each field as "every" or its values (cut at 60 characters).
    pub fn explain(&self) -> String {
        let show = |values: &BTreeSet<i64>, full: usize| {
            if values.len() == full {
                "every".to_string()
            } else {
                values.iter().map(i64::to_string).collect::<Vec<_>>().join(",").chars().take(60).collect()
            }
        };
        format!(
            "minute {}; hour {}; day {}; month {}; weekday {} (0=Sunday)",
            show(&self.minutes, 60),
            show(&self.hours, 24),
            show(&self.doms, 31),
            show(&self.months, 12),
            show(&self.dows, 7)
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn units_calendar_and_weton() {
        let out = unit_convert(|| Ok(100.0), "Celsius", "F").unwrap();
        assert_eq!(
            out,
            Value::map(vec![
                ("result", Value::Float(212.0)),
                ("from", Value::Echo(0)),
                ("to", Value::Echo(1)),
                ("dimension", Value::str("temperature"))
            ])
        );
        assert!(unit_convert(|| Ok(1.0), "km", "kg").unwrap_err().starts_with("cannot convert length"));
        assert_eq!(unit_convert(|| Ok(1.0), "zz", "kg").unwrap_err(), "unknown unit 'zz'");
        assert_eq!(center("February 2026", 20), "   February 2026    ");
        assert_eq!(weekday(2026, 12, 3), 3);
        assert_eq!(weekday(0, 1, 1), 5);
        assert_eq!(
            weton(1945, 8, 17),
            Value::map(vec![
                ("date", Value::str("1945-08-17")),
                ("weton", Value::str("Jumat Legi")),
                ("neptu", Value::Int(11))
            ])
        );
        assert_eq!(month_weeks(2026, 2)[0], [0, 0, 0, 0, 0, 0, 1]);
    }
}
