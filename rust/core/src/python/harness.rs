//! Python face of the harness modules: tiers.rs (model tiers and their limits), design_check.rs (does a
//! page follow its design direction).

use crate::design_check::{self, PyError};
use crate::tiers::{self, Scaffold, Tier};
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use serde_json::Value;
use std::path::Path;

type ScaffoldRow = (u8, &'static str, Option<i64>, i64, i64, i64, i64, i64, i64, i64, i64);

fn row(s: Scaffold) -> ScaffoldRow {
    (
        s.tier as u8,
        s.prompt_file,
        s.max_tools,
        s.max_iterations,
        s.tool_result_chars,
        s.context_chars,
        s.stuck_after,
        s.verify_rounds,
        s.advisor_calls,
        s.briefing_chars,
        s.skill_chars,
    )
}

fn tier_of(value: u8) -> PyResult<Tier> {
    Tier::ALL
        .get(usize::from(value))
        .copied()
        .ok_or_else(|| PyValueError::new_err(format!("{value} is not a valid Tier")))
}

/// The tier patterns from models_config.yaml (or the defaults), compiled.
#[pyclass(name = "Tiers", frozen)]
struct Tiers {
    tiers: tiers::Tiers,
    /// Why the config could not be read, when it could not.
    #[pyo3(get)]
    warning: Option<String>,
}

#[pymethods]
impl Tiers {
    #[new]
    fn new(config: &str) -> PyResult<Self> {
        let (patterns, warning) = tiers::patterns(Path::new(config));
        let tiers = tiers::Tiers::new(&patterns).map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(Tiers { tiers, warning })
    }

    /// 0 lite, 1 standard, 2 frontier.
    fn tier_for(&self, model_id: &str) -> u8 {
        self.tiers.tier_for(model_id) as u8
    }
}

/// The scaffold of `tier` with AGENT_MAX_ROUNDS applied (`rounds`, from `rounds_override`).
#[pyfunction]
#[pyo3(signature = (tier, rounds = None))]
fn tier_scaffold(tier: u8, rounds: Option<i64>) -> PyResult<ScaffoldRow> {
    Ok(row(tiers::scaffold_for(tier_of(tier)?, rounds)))
}

/// AGENT_TURN_TOKEN_BUDGET as tokens per turn (0 = none).
#[pyfunction]
fn turn_token_budget() -> i64 {
    tiers::turn_token_budget(
        std::env::var_os("AGENT_TURN_TOKEN_BUDGET").map(|v| v.to_string_lossy().into_owned()).as_deref(),
    )
}

/// AGENT_MAX_ROUNDS as tool rounds per turn, or None for the tier's own.
#[pyfunction]
fn rounds_override() -> PyResult<Option<i64>> {
    let raw = std::env::var_os("AGENT_MAX_ROUNDS").map(|v| v.to_string_lossy().into_owned());
    tiers::rounds_override(raw.as_deref()).map_err(PyValueError::new_err)
}

/// `max(1, int(raw or default))`, or `default` when `raw` is not a number: how AGENT_CONTEXT_CHARS and
/// AGENT_TOOL_RESULT_CHARS are read.
#[pyfunction]
#[pyo3(signature = (raw, default))]
fn env_int(raw: Option<&str>, default: i64) -> i64 {
    tiers::env_int(raw, default)
}

/// (text, warning) of the tier's operating protocol in `folder`.
#[pyfunction]
fn protocol_text(folder: &str, prompt_file: &str) -> (String, Option<String>) {
    tiers::protocol_text(Path::new(folder), prompt_file)
}

fn raise(error: PyError) -> PyErr {
    match error.kind {
        "TypeError" => PyTypeError::new_err(error.message),
        _ => PyValueError::new_err(error.message),
    }
}

fn now() -> f64 {
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0.0, |d| d.as_secs_f64())
}

fn json_to_py<'py>(py: Python<'py>, value: &Value) -> PyResult<Bound<'py, PyAny>> {
    Ok(match value {
        Value::Null => py.None().into_bound(py),
        Value::Bool(b) => b.into_pyobject(py)?.to_owned().into_any(),
        Value::Number(n) => match (n.as_i64(), n.as_u64()) {
            (Some(i), _) => i.into_pyobject(py)?.into_any(),
            (_, Some(u)) => u.into_pyobject(py)?.into_any(),
            _ => n.as_f64().unwrap_or(0.0).into_pyobject(py)?.into_any(),
        },
        Value::String(s) => s.into_pyobject(py)?.into_any(),
        Value::Array(items) => {
            let list = PyList::empty(py);
            for item in items {
                list.append(json_to_py(py, item)?)?;
            }
            list.into_any()
        }
        Value::Object(map) => {
            let dict = PyDict::new(py);
            for (k, v) in map {
                dict.set_item(k, json_to_py(py, v)?)?;
            }
            dict.into_any()
        }
    })
}

/// What to fix in the look of the pages this turn changed (`changed`: their paths). `now`: Unix time.
#[pyfunction]
#[pyo3(signature = (workspace, changed, now = None))]
fn design_findings(py: Python<'_>, workspace: &str, changed: Vec<String>, now: Option<f64>) -> PyResult<Vec<String>> {
    let at = now.unwrap_or_else(self::now);
    let workspace = workspace.to_string();
    py.detach(|| design_check::findings(&workspace, &changed, at)).map_err(raise)
}

/// The design direction noted in `workspace` in the last 12 hours, or None.
#[pyfunction]
#[pyo3(signature = (workspace, now = None))]
fn design_direction<'py>(py: Python<'py>, workspace: &str, now: Option<f64>) -> PyResult<Option<Bound<'py, PyAny>>> {
    let at = now.unwrap_or_else(self::now);
    match design_check::direction(std::path::Path::new(workspace), at).map_err(raise)? {
        Some(value) => Ok(Some(json_to_py(py, &value)?)),
        None => Ok(None),
    }
}

#[pyfunction]
fn design_is_ui(path: &str) -> bool {
    design_check::is_ui(path)
}

pub(super) fn module(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    let m = PyModule::new(py, "harness")?;
    m.add_class::<Tiers>()?;
    m.add_function(wrap_pyfunction!(tier_scaffold, &m)?)?;
    m.add_function(wrap_pyfunction!(turn_token_budget, &m)?)?;
    m.add_function(wrap_pyfunction!(rounds_override, &m)?)?;
    m.add_function(wrap_pyfunction!(protocol_text, &m)?)?;
    m.add_function(wrap_pyfunction!(env_int, &m)?)?;
    m.add_function(wrap_pyfunction!(design_findings, &m)?)?;
    m.add_function(wrap_pyfunction!(design_direction, &m)?)?;
    m.add_function(wrap_pyfunction!(design_is_ui, &m)?)?;
    m.add("DESIGN_DIRECTION_AGE", design_check::DIRECTION_AGE)?;
    let (context_chars, tool_result_chars) = tiers::limits();
    m.add("PROVIDER_CONTEXT_CHARS", context_chars)?;
    m.add("TOOL_RESULT_CHARS", tool_result_chars)?;
    m.add("DEFAULT_TURN_TOKEN_BUDGET", tiers::DEFAULT_TURN_TOKEN_BUDGET)?;
    m.add("BRIEFING_CHARS", tiers::BRIEFING_CHARS)?;
    m.add("SKILL_CHARS", tiers::SKILL_CHARS)?;
    m.add("UNLIMITED_ROUNDS", tiers::UNLIMITED_ROUNDS)?;
    Ok(m)
}
