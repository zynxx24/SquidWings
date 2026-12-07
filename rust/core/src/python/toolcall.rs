//! Python face of toolcall.rs: tool calls a model wrote in its reply text.

use super::repair::to_py;
use super::texts;
use crate::toolcall;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

/// `(calls, text)`: each call a dict with `id`, `name`, `arguments` and `raw_match` (the text it was read
/// from), and the reply without the calls. `known`: the offered tools' names, which a bare JSON object or a
/// Python-style call must use to count.
#[pyfunction]
#[pyo3(signature = (text, known = None))]
fn extract<'py>(
    py: Python<'py>,
    text: &Bound<'py, PyAny>,
    known: Option<&Bound<'py, PyAny>>,
) -> PyResult<(Bound<'py, PyList>, String)> {
    let body = super::text(text)?;
    let names = match known {
        Some(names) => texts(names)?,
        None => Vec::new(),
    };
    let found = py.detach(|| toolcall::extract(&body, &names));
    let calls = PyList::empty(py);
    for call in &found.calls {
        let item = PyDict::new(py);
        item.set_item("id", &call.id)?;
        item.set_item("name", &call.name)?;
        item.set_item("arguments", to_py(py, &call.arguments)?)?;
        item.set_item("raw_match", &call.raw)?;
        calls.append(item)?;
    }
    Ok((calls, found.text))
}

/// The reply without DSML markup that holds no readable call, or None when there is no such markup.
#[pyfunction]
fn unreadable(py: Python<'_>, text: &Bound<'_, PyAny>) -> PyResult<Option<String>> {
    let body = super::text(text)?;
    Ok(py.detach(|| toolcall::unreadable(&body)))
}

pub(super) fn module(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    let m = PyModule::new(py, "toolcall")?;
    m.add_function(wrap_pyfunction!(extract, &m)?)?;
    m.add_function(wrap_pyfunction!(unreadable, &m)?)?;
    Ok(m)
}
