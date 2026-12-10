//! Python face of redactor.rs and prompt_shield.rs: secret scrubbing and prompt-injection scoring.

use crate::{prompt_shield, redactor};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes, PyDict, PyFloat, PyInt, PyList, PyMapping, PyString, PyTuple};

fn scrubbed(text: &str, mask: &str, max_string: usize, keep_code: bool) -> PyResult<String> {
    redactor::scrub_with(text, mask, max_string, keep_code).map_err(|e| PyValueError::new_err(e.msg))
}

#[pyfunction]
#[pyo3(signature = (text, mask, max_string, keep_code=false))]
fn redact_scrub(text: &str, mask: &str, max_string: usize, keep_code: bool) -> PyResult<String> {
    scrubbed(text, mask, max_string, keep_code)
}

#[pyfunction]
fn redact_contains(text: &str) -> bool {
    redactor::contains_secret(text)
}

#[pyfunction]
fn redact_find(text: &str) -> Vec<&'static str> {
    redactor::find(text)
}

#[pyfunction]
fn sensitive_key(key: &str) -> bool {
    redactor::is_sensitive_key(key)
}

struct Limits<'a> {
    mask: &'a str,
    max_depth: usize,
    max_items: usize,
    max_string: usize,
    keep_code: bool,
}

/// `Redactor.scrub_obj`, walking the Python value in the same order with the same rules: a Mapping first,
/// then a list or tuple, a str, bytes, None/bool/int/float, and anything else as `str(value)`. The exact
/// built-in types are recognised directly (none of them can be a Mapping); anything else takes the full check.
fn scrub_obj<'py>(value: &Bound<'py, PyAny>, depth: usize, limits: &Limits) -> PyResult<Bound<'py, PyAny>> {
    let py = value.py();
    if depth >= limits.max_depth {
        return Ok(PyString::new(py, "<max-depth>").into_any());
    }
    if value.is_exact_instance_of::<PyString>() {
        let s = value.cast::<PyString>()?;
        return Ok(
            PyString::new(py, &scrubbed(&s.to_cow()?, limits.mask, limits.max_string, limits.keep_code)?).into_any()
        );
    }
    if value.is_none()
        || value.is_exact_instance_of::<PyBool>()
        || value.is_exact_instance_of::<PyInt>()
        || value.is_exact_instance_of::<PyFloat>()
    {
        return Ok(value.clone());
    }
    let exact_seq = value.is_exact_instance_of::<PyList>() || value.is_exact_instance_of::<PyTuple>();
    if !exact_seq && (value.cast::<PyDict>().is_ok() || value.cast::<PyMapping>().is_ok()) {
        let out = PyDict::new(py);
        for item in value.call_method0("items")?.try_iter()? {
            let (k, v): (Bound<'py, PyAny>, Bound<'py, PyAny>) = item?.extract()?;
            let key = k.str()?.to_string();
            // "has_password: false" is not a password
            let flag = limits.keep_code && (v.is_none() || v.is_exact_instance_of::<PyBool>());
            let cleaned = if redactor::is_sensitive_key(&key) && !flag {
                PyString::new(py, limits.mask).into_any()
            } else {
                scrub_obj(&v, depth + 1, limits)?
            };
            out.set_item(key, cleaned)?;
        }
        return Ok(out.into_any());
    }
    if exact_seq || value.cast::<PyList>().is_ok() || value.cast::<PyTuple>().is_ok() {
        let mut items = Vec::new();
        for (i, item) in value.try_iter()?.enumerate() {
            if i >= limits.max_items {
                break;
            }
            items.push(scrub_obj(&item?, depth + 1, limits)?);
        }
        return Ok(PyList::new(py, items)?.into_any());
    }
    if let Ok(s) = value.cast::<PyString>() {
        return Ok(
            PyString::new(py, &scrubbed(&s.to_cow()?, limits.mask, limits.max_string, limits.keep_code)?).into_any()
        );
    }
    if let Ok(b) = value.cast::<PyBytes>() {
        let text = String::from_utf8_lossy(b.as_bytes()).into_owned();
        return Ok(PyString::new(py, &scrubbed(&text, limits.mask, limits.max_string, limits.keep_code)?).into_any());
    }
    if value.cast::<PyBool>().is_ok() || value.cast::<PyInt>().is_ok() || value.cast::<PyFloat>().is_ok() {
        return Ok(value.clone());
    }
    let text = value.str()?.to_string();
    Ok(PyString::new(py, &scrubbed(&text, limits.mask, limits.max_string, limits.keep_code)?).into_any())
}

#[pyfunction]
#[pyo3(signature = (value, mask, max_depth, max_items, max_string, keep_code=false))]
fn redact_obj<'py>(
    value: &Bound<'py, PyAny>,
    mask: &str,
    max_depth: usize,
    max_items: usize,
    max_string: usize,
    keep_code: bool,
) -> PyResult<Bound<'py, PyAny>> {
    scrub_obj(value, 0, &Limits { mask, max_depth, max_items, max_string, keep_code })
}

#[pyfunction]
fn shield_inspect(text: &str) -> (f64, Vec<&'static str>) {
    prompt_shield::inspect(text)
}

#[pyfunction]
fn shield_normalise(text: &str) -> String {
    prompt_shield::normalise(text)
}

/// The Unicode version of the Rust text tables, to compare with `unicodedata.unidata_version`.
#[pyfunction]
fn unicode_version() -> (u8, u8, u8) {
    unicode_normalization::UNICODE_VERSION
}

pub(super) fn module(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    let m = PyModule::new(py, "guard")?;
    m.add_function(wrap_pyfunction!(redact_scrub, &m)?)?;
    m.add_function(wrap_pyfunction!(redact_contains, &m)?)?;
    m.add_function(wrap_pyfunction!(redact_find, &m)?)?;
    m.add_function(wrap_pyfunction!(redact_obj, &m)?)?;
    m.add_function(wrap_pyfunction!(sensitive_key, &m)?)?;
    m.add_function(wrap_pyfunction!(shield_inspect, &m)?)?;
    m.add_function(wrap_pyfunction!(shield_normalise, &m)?)?;
    m.add_function(wrap_pyfunction!(unicode_version, &m)?)?;
    m.add_function(wrap_pyfunction!(taint_label, &m)?)?;
    m.add_class::<TaintChat>()?;
    m.add_class::<Policy>()?;
    m.add_function(wrap_pyfunction!(policy_baseline, &m)?)?;
    m.add_function(wrap_pyfunction!(policy_check_rule, &m)?)?;
    m.add("SHELL_TOOLS", pyo3::types::PyTuple::new(py, crate::policy::SHELL_TOOLS)?)?;
    m.add("UNTRUSTED_TOOLS", pyo3::types::PyFrozenSet::new(py, crate::taint::UNTRUSTED_TOOLS)?)?;
    m.add("TAINT_TURNS", crate::taint::TURNS)?;
    m.add("MASK", redactor::MASK)?;
    Ok(m)
}

/// One chat's taint (taint.rs), kept by the Python side in its per-chat cache.
#[pyclass(name = "TaintChat", module = "squidwings_core.guard", frozen)]
pub(super) struct TaintChat(std::sync::Mutex<crate::taint::Chat>);

impl TaintChat {
    fn chat(&self) -> std::sync::MutexGuard<'_, crate::taint::Chat> {
        self.0.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
    }
}

#[pymethods]
impl TaintChat {
    #[new]
    fn new() -> Self {
        TaintChat(std::sync::Mutex::new(crate::taint::Chat::default()))
    }

    fn mark(&self, tool_name: &str) {
        self.chat().mark(tool_name);
    }

    #[pyo3(signature = (user_text, number=None))]
    fn new_turn(&self, user_text: &Bound<'_, PyString>, number: Option<i64>) {
        match number {
            Some(n) => self.chat().new_turn_at(&user_text.to_string_lossy(), n),
            None => self.chat().new_turn(&user_text.to_string_lossy()),
        }
    }

    fn wait_for_yes(&self, action: &Bound<'_, PyString>) {
        self.chat().wait_for_yes(&action.to_string_lossy());
    }

    fn take_yes(&self, action: &Bound<'_, PyString>) -> bool {
        self.chat().take_yes(&action.to_string_lossy())
    }

    fn tainted(&self) -> Vec<String> {
        self.chat().tainted()
    }

    #[pyo3(signature = (command, root, fetches, uploads = false))]
    fn needs_yes(&self, command: &Bound<'_, PyString>, root: bool, fetches: bool, uploads: bool) -> String {
        self.chat().needs_yes(&command.to_string_lossy(), root, fetches, uploads)
    }
}

#[pyfunction]
fn taint_label(tool_name: &Bound<'_, PyString>, text: &Bound<'_, PyString>) -> String {
    crate::taint::label(&tool_name.to_string_lossy(), &text.to_string_lossy())
}

/// A rule as Python hands it over: (name, action, tools, [(argument, pattern)], reason, priority).
type RuleSpec = (String, String, Vec<String>, Vec<(String, String)>, String, i64);

fn rule_from(spec: RuleSpec) -> PyResult<crate::policy::Rule> {
    let (name, action, tools, patterns, reason, priority) = spec;
    let action = crate::policy::Decision::parse(&action)
        .ok_or_else(|| PyValueError::new_err(format!("unknown decision {}", crate::pytext::repr(&action))))?;
    crate::policy::Rule::new(&name, action, tools, patterns, &reason, priority).map_err(PyValueError::new_err)
}

/// The rule engine (policy.rs) over a fixed rule set.
#[pyclass(name = "Policy", module = "squidwings_core.guard", frozen)]
pub(super) struct Policy(crate::policy::Policy);

#[pymethods]
impl Policy {
    #[new]
    fn new(rules: Vec<RuleSpec>, default: &str, strict: bool) -> PyResult<Self> {
        let rules = rules.into_iter().map(rule_from).collect::<PyResult<Vec<_>>>()?;
        let default = crate::policy::Decision::parse(default)
            .ok_or_else(|| PyValueError::new_err(format!("unknown decision {}", crate::pytext::repr(default))))?;
        Ok(Policy(crate::policy::Policy::new(rules, default, strict)))
    }

    /// (decision, rule, reason) for a call; an argument is read as `str(args[name])` when present and not None.
    fn evaluate(
        &self,
        tool_name: &Bound<'_, PyString>,
        args: &Bound<'_, PyDict>,
    ) -> PyResult<(&'static str, String, String)> {
        let verdict = self.0.evaluate(&tool_name.to_string_lossy(), |key| -> PyResult<Option<String>> {
            match args.get_item(key)? {
                Some(value) if !value.is_none() => Ok(Some(value.str()?.to_string_lossy().into_owned())),
                _ => Ok(None),
            }
        })?;
        Ok((verdict.decision.value(), verdict.rule, verdict.reason))
    }

    fn __len__(&self) -> usize {
        self.0.rules.len()
    }
}

/// The built-in rules, highest priority first, as rule specs.
#[pyfunction]
fn policy_baseline() -> Vec<RuleSpec> {
    crate::policy::baseline_rules()
        .into_iter()
        .map(|r| {
            let patterns = r.patterns.into_iter().map(|(key, pattern, _)| (key, pattern)).collect();
            (r.name, r.action.value().to_string(), r.tools, patterns, r.reason, r.priority)
        })
        .collect()
}

/// Checks a rule's patterns compile; raises ValueError with Python's message when one does not.
#[pyfunction]
fn policy_check_rule(name: &str, patterns: Vec<(String, String)>) -> PyResult<()> {
    crate::policy::Rule::new(name, crate::policy::Decision::Allow, Vec::new(), patterns, "", 0)
        .map(|_| ())
        .map_err(PyValueError::new_err)
}
