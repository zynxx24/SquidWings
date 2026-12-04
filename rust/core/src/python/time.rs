//! Python face of tools/time.rs: the date tools. Arguments are read with Python's own `str()`, `float()`,
//! `int()`, truthiness and `>=`, in the order units_time_tools.py read them, so a strange argument fails with
//! the same message.

use super::finance::{float, to_py};
use crate::tools::time::{self as t, Amount, Clock, Text, Unit, ZoneName};
use crate::value::Value;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyInt, PyList, PyString};

fn raise(message: String) -> PyErr {
    PyValueError::new_err(message)
}

fn message(err: PyErr, py: Python<'_>) -> String {
    let text = err.value(py).str().map(|s| s.to_string()).unwrap_or_default();
    if text.is_empty() { err.get_type(py).name().map(|n| n.to_string()).unwrap_or_default() } else { text }
}

fn type_name(x: &Bound<'_, PyAny>) -> String {
    x.get_type().name().map(|n| n.to_string()).unwrap_or_default()
}

/// `str(x)`.
fn text(x: &Bound<'_, PyAny>) -> PyResult<String> {
    Ok(x.str()?.to_string())
}

/// A zone argument as `(name or "local").strip()` sees it.
fn zone_name(x: &Bound<'_, PyAny>) -> PyResult<ZoneName> {
    if let Ok(s) = x.cast::<PyString>() {
        return Ok(ZoneName::Text(s.to_string()));
    }
    Ok(if x.is_truthy()? { ZoneName::NotStr(type_name(x)) } else { ZoneName::Local })
}

/// `time.localtime().tm_gmtoff`: the local offset where no zone file names the local zone (Windows).
fn local_offset() -> Result<i64, String> {
    Python::attach(|py| {
        let tm = py.import("time")?.call_method0("localtime")?;
        tm.getattr("tm_gmtoff")?.extract::<i64>()
    })
    .map_err(|e| e.to_string())
}

/// The clock: the system's, or (for tests) a fixed instant and local zone.
fn clock(now: Option<(i64, i64, String)>) -> PyResult<Clock> {
    match now {
        None => Clock::system(local_offset).map_err(raise),
        Some((secs, micros, local)) => {
            let zone = crate::pydt::Zone::load(&local).map_err(raise)?;
            Ok(Clock { secs, micros, local: crate::pydt::Tz::Zone(zone) })
        }
    }
}

struct PyAmount<'py>(Bound<'py, PyAny>);

impl Amount for PyAmount<'_> {
    fn ge_zero(&self) -> Result<bool, String> {
        self.0.ge(0).map_err(|e| message(e, self.0.py()))
    }

    fn int(&self) -> Result<i128, String> {
        let py = self.0.py();
        let n = py.get_type::<PyInt>().call1((&self.0,)).map_err(|e| message(e, py))?;
        Ok(match n.extract::<i128>() {
            Ok(v) => v,
            Err(_) => {
                if n.lt(0).unwrap_or(false) {
                    i128::MIN / 4
                } else {
                    i128::MAX / 4
                }
            }
        })
    }

    fn float(&self) -> Result<f64, String> {
        float(&self.0).map_err(|e| message(e, self.0.py()))
    }
}

fn out<'py>(
    py: Python<'py>,
    value: Result<Value, String>,
    echoes: &[&Bound<'py, PyAny>],
) -> PyResult<Bound<'py, PyAny>> {
    to_py(py, &value.map_err(raise)?, echoes)
}

#[pyfunction]
#[pyo3(signature = (value, timezone, now = None))]
fn date_info<'py>(
    value: &Bound<'py, PyAny>,
    timezone: &Bound<'py, PyAny>,
    now: Option<(i64, i64, String)>,
) -> PyResult<Bound<'py, PyAny>> {
    let (value, tz, clock) = (text(value)?, zone_name(timezone)?, clock(now)?);
    out(timezone.py(), t::date_info(&value, &tz, &clock), &[])
}

#[pyfunction]
#[pyo3(signature = (start, end, timezone, now = None))]
fn date_diff<'py>(
    start: &Bound<'py, PyAny>,
    end: &Bound<'py, PyAny>,
    timezone: &Bound<'py, PyAny>,
    now: Option<(i64, i64, String)>,
) -> PyResult<Bound<'py, PyAny>> {
    let (s, e, tz, clock) = (text(start)?, text(end)?, zone_name(timezone)?, clock(now)?);
    out(start.py(), t::date_diff(&s, &e, &tz, &clock), &[])
}

#[pyfunction]
#[pyo3(signature = (amount, start, unit, holidays, timezone, now = None))]
fn date_add<'py>(
    amount: &Bound<'py, PyAny>,
    start: &Bound<'py, PyAny>,
    unit: &Bound<'py, PyAny>,
    holidays: &Bound<'py, PyAny>,
    timezone: &Bound<'py, PyAny>,
    now: Option<(i64, i64, String)>,
) -> PyResult<Bound<'py, PyAny>> {
    let py = amount.py();
    let unit = if let Ok(s) = unit.cast::<PyString>() {
        Unit::Text(s.to_string())
    } else if unit.hash().is_ok() {
        Unit::NotStr
    } else {
        Unit::Unhashable(type_name(unit))
    };
    // `holidays or []`, each one as str(h); read only on the workdays path, where Python read it
    let days: Vec<String> = if holidays.is_truthy()? {
        holidays.try_iter()?.map(|h| h.and_then(|h| text(&h))).collect::<PyResult<_>>()?
    } else {
        Vec::new()
    };
    let (start, tz, clock) = (text(start)?, zone_name(timezone)?, clock(now)?);
    out(py, t::date_add(&PyAmount(amount.clone()), &start, &unit, &days, &tz, &clock), &[])
}

#[pyfunction]
#[pyo3(signature = (value, from_tz, to_tz, now = None))]
fn timezone_convert<'py>(
    value: &Bound<'py, PyAny>,
    from_tz: &Bound<'py, PyAny>,
    to_tz: &Bound<'py, PyAny>,
    now: Option<(i64, i64, String)>,
) -> PyResult<Bound<'py, PyAny>> {
    let py = value.py();
    let v = match value.cast::<PyString>() {
        Ok(s) => Text::Str(s.to_string()),
        Err(_) => Text::NotStr(type_name(value)),
    };
    let mut echoes: Vec<Bound<'py, PyAny>> = Vec::new();
    let targets: Option<Vec<(ZoneName, usize)>> = if let Ok(list) = to_tz.cast::<PyList>()
        && !list.is_empty()
    {
        let mut t = Vec::new();
        for item in list.iter() {
            t.push((zone_name(&item)?, echoes.len()));
            echoes.push(item);
        }
        Some(t)
    } else if let Ok(s) = to_tz.cast::<PyString>()
        && !s.to_string().is_empty()
    {
        echoes.push(to_tz.clone());
        Some(vec![(ZoneName::Text(s.to_string()), 0)])
    } else {
        None
    };
    let (src, clock) = (zone_name(from_tz)?, clock(now)?);
    let refs: Vec<&Bound<'py, PyAny>> = echoes.iter().collect();
    out(py, t::timezone_convert(&v, &src, targets.as_deref(), &clock), &refs)
}

#[pyfunction]
#[pyo3(signature = (value, timezone, now = None))]
fn unix_time<'py>(
    value: &Bound<'py, PyAny>,
    timezone: &Bound<'py, PyAny>,
    now: Option<(i64, i64, String)>,
) -> PyResult<Bound<'py, PyAny>> {
    let (tz, v, clock) = (zone_name(timezone)?, text(value)?, clock(now)?);
    out(value.py(), t::unix_time(&v, &tz, &clock), &[])
}

#[pyfunction]
#[pyo3(signature = (birth_date, on_date, now = None))]
fn age_calc<'py>(
    birth_date: &Bound<'py, PyAny>,
    on_date: &Bound<'py, PyAny>,
    now: Option<(i64, i64, String)>,
) -> PyResult<Bound<'py, PyAny>> {
    let (b, o, clock) = (text(birth_date)?, text(on_date)?, clock(now)?);
    out(birth_date.py(), t::age_calc(&b, &o, &clock), &[])
}

#[pyfunction]
#[pyo3(signature = (target, timezone, now = None))]
fn countdown<'py>(
    target: &Bound<'py, PyAny>,
    timezone: &Bound<'py, PyAny>,
    now: Option<(i64, i64, String)>,
) -> PyResult<Bound<'py, PyAny>> {
    let (tz, v, clock) = (zone_name(timezone)?, text(target)?, clock(now)?);
    out(target.py(), t::countdown(&v, &tz, &clock), &[])
}

#[pyfunction]
#[pyo3(signature = (value, now = None))]
fn hijri_date<'py>(value: &Bound<'py, PyAny>, now: Option<(i64, i64, String)>) -> PyResult<Bound<'py, PyAny>> {
    let (v, clock) = (text(value)?, clock(now)?);
    out(value.py(), t::hijri_date(&v, &clock), &[])
}

#[pyfunction]
#[pyo3(signature = (value, now = None))]
fn weton<'py>(value: &Bound<'py, PyAny>, now: Option<(i64, i64, String)>) -> PyResult<Bound<'py, PyAny>> {
    let (v, clock) = (text(value)?, clock(now)?);
    out(value.py(), t::weton(&v, &clock), &[])
}

/// cron_next's start as (year, month, day, hour, minute): now in the zone when `start` is "now"/"sekarang".
#[pyfunction]
#[pyo3(signature = (start, timezone, now = None))]
fn cron_start(
    start: &Bound<'_, PyAny>,
    timezone: &Bound<'_, PyAny>,
    now: Option<(i64, i64, String)>,
) -> PyResult<(i64, i64, i64, i64, i64)> {
    let is_now = start.eq("now")? || start.eq("sekarang")?;
    let tz = zone_name(timezone)?;
    let s = if is_now { String::new() } else { text(start)? };
    t::cron_start(is_now, &s, &tz, &clock(now)?).map_err(raise)
}

#[pyfunction]
#[pyo3(signature = (last_period, now = None))]
fn pregnancy_dates<'py>(
    last_period: &Bound<'py, PyAny>,
    now: Option<(i64, i64, String)>,
) -> PyResult<Bound<'py, PyAny>> {
    let (v, clock) = (text(last_period)?, clock(now)?);
    out(last_period.py(), t::pregnancy_dates(&v, &clock), &[])
}

/// `parse_date(text, zone(timezone))` as an isoformat string (for the tests of the parser itself).
#[pyfunction]
#[pyo3(signature = (text_value, timezone, now = None))]
fn parse_date(
    text_value: &Bound<'_, PyAny>,
    timezone: &Bound<'_, PyAny>,
    now: Option<(i64, i64, String)>,
) -> PyResult<String> {
    let (v, tz, clock) = (text(text_value)?, zone_name(timezone)?, clock(now)?);
    let zone = t::zone(&tz).map_err(raise)?;
    t::parse_date(&v, &zone, &clock).and_then(|d| d.isoformat()).map_err(raise)
}

pub(super) fn module(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    let m = PyModule::new(py, "time")?;
    // zoneinfo's fallback after TZPATH: the tzdata package, when it is installed
    if let Ok(tzdata) = py.import("tzdata")
        && let Ok(file) = tzdata.getattr("__file__").and_then(|f| f.extract::<String>())
        && let Some(dir) = std::path::Path::new(&file).parent()
    {
        let _ = crate::pydt::TZDATA.set(dir.join("zoneinfo"));
    }
    for f in [
        wrap_pyfunction!(date_info, &m)?,
        wrap_pyfunction!(date_diff, &m)?,
        wrap_pyfunction!(date_add, &m)?,
        wrap_pyfunction!(timezone_convert, &m)?,
        wrap_pyfunction!(unix_time, &m)?,
        wrap_pyfunction!(age_calc, &m)?,
        wrap_pyfunction!(countdown, &m)?,
        wrap_pyfunction!(hijri_date, &m)?,
        wrap_pyfunction!(weton, &m)?,
        wrap_pyfunction!(cron_start, &m)?,
        wrap_pyfunction!(pregnancy_dates, &m)?,
        wrap_pyfunction!(parse_date, &m)?,
    ] {
        m.add_function(f)?;
    }

    Ok(m)
}
