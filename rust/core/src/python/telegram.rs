//! Python face of telegram.rs (brain/agent/telegram_format.py and chat_widgets.as_text, ported): the
//! message to send for an answer, its pieces, and the page a button opens.

use super::text;
use crate::telegram::{self, Error, Json};
use pyo3::exceptions::{PyIndexError, PyOverflowError, PyRecursionError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString};

fn raise(err: Error) -> PyErr {
    match err {
        Error::Index(msg) => PyIndexError::new_err(msg),
        Error::Overflow(msg) => PyOverflowError::new_err(msg),
        Error::Value(msg) => PyValueError::new_err(msg),
    }
}

/// What to send: `parts` (each one message), `html` (False: plain text), `cut` (the full content did not
/// fit, so offer the web page).
#[pyclass(name = "Message", module = "squidwings_core.telegram", frozen, get_all)]
struct Message {
    parts: Vec<String>,
    html: bool,
    cut: bool,
}

#[pymethods]
impl Message {
    fn __repr__(&self) -> String {
        let py_bool = |b: bool| if b { "True" } else { "False" };
        format!("Message(parts={:?}, html={}, cut={})", self.parts, py_bool(self.html), py_bool(self.cut))
    }
}

/// A value `json.loads` could have made, read from Python.
fn json(value: &Bound<'_, PyAny>, depth: usize) -> PyResult<Json> {
    if depth > 1000 {
        return Err(PyRecursionError::new_err("maximum recursion depth exceeded while reading a JSON value"));
    }
    if value.is_none() {
        return Ok(Json::Null);
    }
    if let Ok(flag) = value.cast::<PyBool>() {
        return Ok(Json::Bool(flag.is_true()));
    }
    if value.is_instance_of::<PyInt>() {
        return Ok(Json::int(&value.call_method0("__index__")?.str()?.to_string_lossy()));
    }
    if let Ok(number) = value.cast::<PyFloat>() {
        return Ok(Json::Float(number.value()));
    }
    if value.is_instance_of::<PyString>() {
        return Ok(Json::Str(text(value)?));
    }
    if let Ok(items) = value.cast::<PyList>() {
        return items.iter().map(|item| json(&item, depth + 1)).collect::<PyResult<_>>().map(Json::List);
    }
    if let Ok(fields) = value.cast::<PyDict>() {
        let mut out = Vec::with_capacity(fields.len());
        for (key, item) in fields.iter() {
            if !key.is_instance_of::<PyString>() {
                return Err(PyTypeError::new_err("JSON object keys are text"));
            }
            out.push((text(&key)?, json(&item, depth + 1)?));
        }
        return Ok(Json::Dict(out));
    }
    Err(PyTypeError::new_err(format!(
        "not a JSON value: {} (dict, list, str, int, float, bool or None)",
        value.get_type().name()?
    )))
}

/// What to send for `text`: "auto" makes it read well, "plain" sends it as it is. With `summarize` (a web
/// page can hold the rest), long text or a long table becomes one short message.
#[pyfunction]
#[pyo3(signature = (text, style = "auto", summarize = false))]
fn compose(py: Python<'_>, text: &Bound<'_, PyAny>, style: &str, summarize: bool) -> PyResult<Message> {
    let body = super::text(text)?;
    let message = py.detach(|| telegram::compose(&body, style, summarize)).map_err(raise)?;
    Ok(Message { parts: message.parts, html: message.html, cut: message.cut })
}

/// Markdown as the HTML Telegram accepts.
#[pyfunction]
fn markdown_to_html(py: Python<'_>, text: &Bound<'_, PyAny>) -> PyResult<String> {
    let body = super::text(text)?;
    Ok(py.detach(|| telegram::markdown_to_html(&body)))
}

/// A JSON value as a short message: `(html, something_left_out)`.
#[pyfunction]
#[pyo3(signature = (data, rows = telegram::SUMMARY_ROWS))]
fn json_to_html(data: &Bound<'_, PyAny>, rows: i64) -> PyResult<(String, bool)> {
    telegram::json_to_html(&json(data, 0)?, rows).map_err(raise)
}

/// The content of the page: rows as a table, an object as a list of fields, anything else as Markdown.
#[pyfunction]
fn body_html(py: Python<'_>, text: &Bound<'_, PyAny>) -> PyResult<String> {
    let body = super::text(text)?;
    py.detach(|| telegram::body_html(&body)).map_err(raise)
}

/// A whole page for Telegram's in-app window or a browser.
#[pyfunction]
fn page_html(
    py: Python<'_>,
    title: &Bound<'_, PyAny>,
    subtitle: &Bound<'_, PyAny>,
    text: &Bound<'_, PyAny>,
) -> PyResult<String> {
    let (title, subtitle, body) = (super::text(title)?, super::text(subtitle)?, super::text(text)?);
    py.detach(|| telegram::page_html(&title, &subtitle, &body)).map_err(raise)
}

/// Lines that only link to this server, which are dead text in Telegram, removed.
#[pyfunction]
fn drop_local_links(py: Python<'_>, text: &Bound<'_, PyAny>) -> PyResult<String> {
    let body = super::text(text)?;
    Ok(py.detach(|| telegram::drop_local_links(&body)))
}

/// chat_widgets.as_text: cards as their text, for places that cannot draw them (Telegram, the terminal).
#[pyfunction]
fn as_text(py: Python<'_>, markdown: &Bound<'_, PyAny>) -> PyResult<String> {
    let body = super::text(markdown)?;
    Ok(py.detach(|| telegram::as_text(&body)))
}

/// Telegram HTML as messages it accepts, each at most `limit` characters.
#[pyfunction]
#[pyo3(signature = (html, limit = 4000))]
fn fit(py: Python<'_>, html: &Bound<'_, PyAny>, limit: usize) -> PyResult<Vec<String>> {
    let body = super::text(html)?;
    Ok(py.detach(|| telegram::fit(&body, limit)))
}

pub(super) fn module(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    let m = PyModule::new(py, "telegram")?;
    m.add_class::<Message>()?;
    m.add_function(wrap_pyfunction!(compose, &m)?)?;
    m.add_function(wrap_pyfunction!(markdown_to_html, &m)?)?;
    m.add_function(wrap_pyfunction!(json_to_html, &m)?)?;
    m.add_function(wrap_pyfunction!(body_html, &m)?)?;
    m.add_function(wrap_pyfunction!(page_html, &m)?)?;
    m.add_function(wrap_pyfunction!(drop_local_links, &m)?)?;
    m.add_function(wrap_pyfunction!(as_text, &m)?)?;
    m.add_function(wrap_pyfunction!(fit, &m)?)?;
    m.add("MESSAGE_LIMIT", telegram::MESSAGE_LIMIT)?;
    m.add("SUMMARY_ROWS", telegram::SUMMARY_ROWS)?;
    m.add("LONG_TEXT", telegram::LONG_TEXT)?;
    Ok(m)
}
