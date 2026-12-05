//! Python face of repair.rs: tool arguments and JSON as models write them, read anyway. Each answer is
//! `(value or None, fixes, problem)`: the fixes name what was wrong, and `problem` (empty when the value
//! was read) says why it could not be.

use crate::json::Json;
use crate::repair::{self, Read};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString};

/// A JSON value as the Python object `json.loads` makes.
pub(super) fn to_py<'py>(py: Python<'py>, value: &Json) -> PyResult<Bound<'py, PyAny>> {
    Ok(match value {
        Json::Null => py.None().into_bound(py),
        Json::Bool(b) => PyBool::new(py, *b).to_owned().into_any(),
        Json::Int { negative, digits } if digits.len() <= 18 => {
            let magnitude: i64 = digits.parse().expect("decimal digits");
            (if *negative { -magnitude } else { magnitude }).into_pyobject(py)?.into_any()
        }
        Json::Int { negative, digits } => {
            py.get_type::<PyInt>().call1((format!("{}{digits}", if *negative { "-" } else { "" }),))?
        }
        Json::Float(f) => PyFloat::new(py, *f).into_any(),
        Json::Str(s) => PyString::new(py, s).into_any(),
        Json::List(items) => {
            let list = PyList::empty(py);
            for item in items {
                list.append(to_py(py, item)?)?;
            }
            list.into_any()
        }
        Json::Dict(pairs) => {
            let dict = PyDict::new(py);
            for (k, v) in pairs {
                dict.set_item(k, to_py(py, v)?)?;
            }
            dict.into_any()
        }
    })
}

type Answer<'py> = (Bound<'py, PyAny>, Vec<&'static str>, String);

fn answer<'py>(py: Python<'py>, body: &str, read: Read) -> PyResult<Answer<'py>> {
    match read {
        Ok((value, fixes)) => Ok((to_py(py, &value)?, fixes.iter().map(|f| f.name()).collect(), String::new())),
        Err(problem) => Ok((py.None().into_bound(py), Vec::new(), problem.message(body))),
    }
}

/// A tool call's arguments: a dict, `{}` for an empty text, or None with the problem.
#[pyfunction]
fn arguments<'py>(py: Python<'py>, text: &Bound<'py, PyAny>) -> PyResult<Answer<'py>> {
    let body = super::text(text)?;
    let read = py.detach(|| repair::arguments(&body));
    answer(py, &body, read)
}

/// Any JSON value with text around it allowed (a reply, a file a model wrote).
#[pyfunction]
fn loads<'py>(py: Python<'py>, text: &Bound<'py, PyAny>) -> PyResult<Answer<'py>> {
    let body = super::text(text)?;
    let read = py.detach(|| repair::value(&body));
    answer(py, &body, read)
}

/// The JSON text made valid: `(json_text or None, fixes, problem)`, indented by `indent` spaces when given.
#[pyfunction]
#[pyo3(signature = (text, indent = None))]
fn fix(
    py: Python<'_>,
    text: &Bound<'_, PyAny>,
    indent: Option<usize>,
) -> PyResult<(Option<String>, Vec<&'static str>, String)> {
    let body = super::text(text)?;
    Ok(py.detach(|| match repair::value(&body) {
        Ok((value, fixes)) => {
            (Some(repair::dumps(&value, indent)), fixes.iter().map(|f| f.name()).collect(), String::new())
        }
        Err(problem) => (None, Vec::new(), problem.message(&body)),
    }))
}

pub(super) fn module(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    let m = PyModule::new(py, "repair")?;
    m.add_function(wrap_pyfunction!(arguments, &m)?)?;
    m.add_function(wrap_pyfunction!(loads, &m)?)?;
    m.add_function(wrap_pyfunction!(fix, &m)?)?;
    m.add("MAX_DEPTH", repair::MAX_DEPTH)?;
    Ok(m)
}
