//! Python face of db/ (the harness database): one JSON request in, one JSON answer out, the GIL released while
//! SQLite works. brain/utils/harness_db.py builds the requests.

use crate::db;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use std::path::PathBuf;

/// `call(root, system_json, request_json) -> answer_json`. `system_json` lists the harness stores shown read-only:
/// `[{"name", "path", "note"}]`. A refused request raises ValueError with the reason, in Indonesian.
#[pyfunction]
fn call(py: Python<'_>, root: PathBuf, system_json: &str, request_json: &str) -> PyResult<String> {
    let system: serde_json::Value =
        serde_json::from_str(system_json).map_err(|e| PyValueError::new_err(e.to_string()))?;
    let request: serde_json::Value =
        serde_json::from_str(request_json).map_err(|e| PyValueError::new_err(e.to_string()))?;
    let system = system
        .as_array()
        .map(|items| {
            items
                .iter()
                .map(|s| db::SystemDb {
                    name: s["name"].as_str().unwrap_or_default().to_string(),
                    path: PathBuf::from(s["path"].as_str().unwrap_or_default()),
                    note: s["note"].as_str().unwrap_or_default().to_string(),
                })
                .collect()
        })
        .unwrap_or_default();
    let ctx = db::Ctx { root, system };
    py.detach(|| db::call(&ctx, &request)).map(|v| v.to_string()).map_err(PyValueError::new_err)
}

pub(super) fn module(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    let m = PyModule::new(py, "db")?;
    m.add_function(wrap_pyfunction!(call, &m)?)?;
    Ok(m)
}
