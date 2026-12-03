//! Python face of security.rs: the dangerous-code scanner for tools that guard generated code.

use crate::security::{self, Finding};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use std::path::Path;

fn finding_dict<'py>(py: Python<'py>, f: &Finding) -> PyResult<Bound<'py, PyDict>> {
    let d = PyDict::new(py);
    d.set_item("severity", f.severity)?;
    d.set_item("class", f.class)?;
    d.set_item("rule", f.rule)?;
    d.set_item("file", &f.file)?;
    d.set_item("line", f.line)?;
    d.set_item("code", &f.code)?;
    d.set_item("note", f.note)?;
    Ok(d)
}

fn findings_list<'py>(py: Python<'py>, findings: &[Finding]) -> PyResult<Bound<'py, PyList>> {
    PyList::new(py, findings.iter().map(|f| finding_dict(py, f)).collect::<PyResult<Vec<_>>>()?)
}

/// Findings in one file's text (rule-then-line order), for scanning a single changed file.
#[pyfunction]
fn scan_text<'py>(py: Python<'py>, text: &str, suffix: &str, rel: &str) -> PyResult<Bound<'py, PyList>> {
    findings_list(py, &security::scan_text(text, suffix, rel))
}

/// Scan a tree (or one file) and return {total, counts, findings}, as scan_patterns.py --json does.
#[pyfunction]
#[pyo3(signature = (root, min_sev = "low"))]
fn scan_tree<'py>(py: Python<'py>, root: &str, min_sev: &str) -> PyResult<Bound<'py, PyDict>> {
    let findings = security::scan_tree(Path::new(root), min_sev);
    let counts = PyDict::new(py);
    for (sev, n) in security::counts(&findings) {
        counts.set_item(sev, n)?;
    }
    let out = PyDict::new(py);
    out.set_item("total", findings.len())?;
    out.set_item("counts", counts)?;
    out.set_item("findings", findings_list(py, &findings)?)?;
    Ok(out)
}

pub(super) fn module(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    let m = PyModule::new(py, "security")?;
    m.add_function(wrap_pyfunction!(scan_text, &m)?)?;
    m.add_function(wrap_pyfunction!(scan_tree, &m)?)?;
    m.add("SEVERITIES", security::SEVERITIES)?;
    Ok(m)
}
