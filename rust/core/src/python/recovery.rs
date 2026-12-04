//! Python face of recovery.rs: the error catalog and matcher, and the model error words.

use crate::recovery::{self, Case};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use std::path::Path;

/// The loaded catalog of known errors.
#[pyclass(name = "RecoveryCatalog", frozen)]
struct Catalog {
    cases: Vec<Case>,
}

#[pymethods]
impl Catalog {
    #[new]
    fn new(dir: &str) -> PyResult<Self> {
        recovery::load(Path::new(dir)).map(|cases| Catalog { cases }).map_err(PyValueError::new_err)
    }

    /// (id, domain, pattern, example, action, fix, safe) for every case, in catalog order.
    #[allow(clippy::type_complexity)]
    fn cases(&self) -> Vec<(String, String, String, String, String, String, bool)> {
        self.cases
            .iter()
            .map(|c| {
                (
                    c.id.clone(),
                    c.domain.clone(),
                    c.pattern.clone(),
                    c.example.clone(),
                    c.action.clone(),
                    c.fix.clone(),
                    c.safe,
                )
            })
            .collect()
    }

    /// (case index, matched stretch, retry_after) of the best case for the signature `text`, or None.
    #[pyo3(signature = (text, domains = Vec::new()))]
    fn diagnose(&self, py: Python<'_>, text: &str, domains: Vec<String>) -> Option<(usize, String, f64)> {
        let text = text.to_string();
        py.detach(|| recovery::diagnose(&self.cases, &text, &domains)).map(|f| (f.index, f.matched, f.retry_after))
    }
}

#[pyfunction]
#[pyo3(signature = (attribute, text))]
fn model_error_status(attribute: Option<i64>, text: &str) -> i64 {
    recovery::status_of(attribute, text)
}

#[pyfunction]
fn model_error_kind(text: &str, status: i64, type_name: &str) -> &'static str {
    recovery::classify_error(text, status, type_name)
}

#[pyfunction]
#[pyo3(signature = (text, type_name, status, model_id, retry, window, known_fix))]
fn model_error_explain(
    text: &str,
    type_name: &str,
    status: i64,
    model_id: &str,
    retry: Option<i64>,
    window: i64,
    known_fix: Option<&str>,
) -> String {
    recovery::explain(text, type_name, status, model_id, retry, window, known_fix)
}

#[pyfunction]
fn model_error_unknown(model_id: &str) -> String {
    recovery::unknown_model(model_id)
}

pub(super) fn module(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    let m = PyModule::new(py, "recovery")?;
    m.add_class::<Catalog>()?;
    m.add_function(wrap_pyfunction!(model_error_status, &m)?)?;
    m.add_function(wrap_pyfunction!(model_error_kind, &m)?)?;
    m.add_function(wrap_pyfunction!(model_error_explain, &m)?)?;
    m.add_function(wrap_pyfunction!(model_error_unknown, &m)?)?;
    m.add("ACTIONS", recovery::ACTIONS)?;
    Ok(m)
}
