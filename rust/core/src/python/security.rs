//! Python face of security.rs: the dangerous-code scanner for tools that guard generated code.

use crate::command_risk::{self, Machine, Stop};
use crate::security::{self, Finding};
use pyo3::exceptions::{PyFileNotFoundError, PyValueError};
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

/// command_risk.assess with what the caller looked up on the machine: the home folder, the secret paths
/// (None: not looked up yet), the resolved workspace and the process folder (None when it no longer exists).
/// Returns (blocked, reason, root, fetches), or None when the secret paths are needed: call again with them.
/// Raises what Python raised (urlsplit's ValueError).
#[pyfunction]
#[pyo3(signature = (command, cwd, workspace, home, secrets, process_cwd))]
fn assess_command(
    command: &str,
    cwd: Option<&str>,
    workspace: Option<&str>,
    home: &str,
    secrets: Option<Vec<String>>,
    process_cwd: Option<&str>,
) -> PyResult<Option<(bool, String, bool, bool)>> {
    let machine = Machine { home, secrets: secrets.as_deref(), process_cwd };
    match command_risk::assess(command, cwd, workspace, &machine) {
        Ok(r) => Ok(Some((r.blocked, r.reason, r.root, r.fetches))),
        Err(Stop::NeedSecrets) => Ok(None),
        Err(Stop::Value(message)) => Err(PyValueError::new_err(message)),
        Err(Stop::NoCwd) => Err(PyFileNotFoundError::new_err((2, "No such file or directory"))),
    }
}

/// command_risk.second_look: (blocked, reason, uploads), run after assess_command allowed a command.
#[pyfunction]
#[pyo3(signature = (command, cwd, workspace, home, secrets, process_cwd))]
fn second_look(
    command: &str,
    cwd: Option<&str>,
    workspace: Option<&str>,
    home: &str,
    secrets: Vec<String>,
    process_cwd: Option<&str>,
) -> PyResult<(bool, String, bool)> {
    let machine = Machine { home, secrets: Some(&secrets), process_cwd };
    match command_risk::second_look(command, cwd, workspace, &machine) {
        Ok(look) => Ok((look.blocked, look.reason, look.uploads)),
        Err(Stop::Value(message)) => Err(PyValueError::new_err(message)),
        Err(_) => Err(PyFileNotFoundError::new_err((2, "No such file or directory"))),
    }
}

pub(super) fn module(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    let m = PyModule::new(py, "security")?;
    m.add_function(wrap_pyfunction!(scan_text, &m)?)?;
    m.add_function(wrap_pyfunction!(scan_tree, &m)?)?;
    m.add_function(wrap_pyfunction!(assess_command, &m)?)?;
    m.add_function(wrap_pyfunction!(second_look, &m)?)?;
    m.add("SEVERITIES", security::SEVERITIES)?;
    Ok(m)
}
