//! Python face of pyre.rs (Python's `re` ported to Rust), for the tests that hold it to the real `re`.

use crate::pyre::{Match, Regex};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

fn compile(pattern: &str, flags: u32) -> PyResult<Regex> {
    Regex::new(pattern, flags).map_err(|e| PyValueError::new_err(e.msg))
}

/// The span of each group, None when it did not take part.
type Spans = Vec<Option<(usize, usize)>>;

fn spans(m: &Match) -> Spans {
    m.spans.clone()
}

#[pyfunction]
#[pyo3(signature = (pattern, flags, text, pos = 0))]
fn search(pattern: &str, flags: u32, text: &str, pos: usize) -> PyResult<Option<Spans>> {
    let chars: Vec<char> = text.chars().collect();
    Ok(compile(pattern, flags)?.search_at(&chars, pos).as_ref().map(spans))
}

#[pyfunction]
fn match_(pattern: &str, flags: u32, text: &str) -> PyResult<Option<Spans>> {
    let chars: Vec<char> = text.chars().collect();
    Ok(compile(pattern, flags)?.match_at(&chars, 0).as_ref().map(spans))
}

#[pyfunction]
fn fullmatch(pattern: &str, flags: u32, text: &str) -> PyResult<Option<Spans>> {
    let chars: Vec<char> = text.chars().collect();
    Ok(compile(pattern, flags)?.fullmatch_at(&chars, 0).as_ref().map(spans))
}

#[pyfunction]
fn finditer(pattern: &str, flags: u32, text: &str) -> PyResult<Vec<Spans>> {
    Ok(compile(pattern, flags)?.finditer(text).iter().map(spans).collect())
}

#[pyfunction]
fn findall(pattern: &str, flags: u32, text: &str) -> PyResult<Vec<Vec<String>>> {
    Ok(compile(pattern, flags)?.findall(text))
}

#[pyfunction]
fn sub(pattern: &str, flags: u32, repl: &str, text: &str, count: usize) -> PyResult<String> {
    compile(pattern, flags)?.sub(repl, text, count).map_err(|e| PyValueError::new_err(e.msg))
}

#[pyfunction]
fn split(pattern: &str, flags: u32, text: &str, maxsplit: usize) -> PyResult<Vec<Option<String>>> {
    Ok(compile(pattern, flags)?.split(text, maxsplit))
}

#[pyfunction]
fn groups(pattern: &str, flags: u32) -> PyResult<usize> {
    Ok(compile(pattern, flags)?.groups)
}

/// `str.lower()` / `str.upper()` as pytext.rs reproduces them.
#[pyfunction]
fn str_lower(text: &str) -> String {
    crate::pytext::lower(text)
}

#[pyfunction]
fn str_upper(text: &str) -> String {
    crate::pytext::upper(text)
}

/// `repr(value)` / `float(text)` as pytext.rs reproduces them.
#[pyfunction]
fn float_repr(value: f64) -> String {
    crate::pytext::float_repr(value)
}

#[pyfunction]
fn parse_float(text: &str) -> PyResult<f64> {
    crate::pytext::parse_float(text).map_err(pyo3::exceptions::PyValueError::new_err)
}

pub(super) fn module(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    let m = PyModule::new(py, "pyre")?;
    m.add_function(wrap_pyfunction!(str_lower, &m)?)?;
    m.add_function(wrap_pyfunction!(str_upper, &m)?)?;
    m.add_function(wrap_pyfunction!(float_repr, &m)?)?;
    m.add_function(wrap_pyfunction!(parse_float, &m)?)?;
    m.add_function(wrap_pyfunction!(search, &m)?)?;
    m.add_function(wrap_pyfunction!(match_, &m)?)?;
    m.add_function(wrap_pyfunction!(fullmatch, &m)?)?;
    m.add_function(wrap_pyfunction!(finditer, &m)?)?;
    m.add_function(wrap_pyfunction!(findall, &m)?)?;
    m.add_function(wrap_pyfunction!(sub, &m)?)?;
    m.add_function(wrap_pyfunction!(split, &m)?)?;
    m.add_function(wrap_pyfunction!(groups, &m)?)?;
    Ok(m)
}
