//! Python face of classifier.rs: the rule-based intent classifier, difficulty and "lanjut" detection.

use crate::classifier::{self, Classification};
use pyo3::prelude::*;

type Result4 = (&'static str, f64, Vec<(&'static str, f64)>, Vec<String>);

fn out(c: Classification) -> Result4 {
    (c.task, c.confidence, c.all_scores, c.matched_rules)
}

/// (task, confidence, [(task, score)], matched_rules).
#[pyfunction]
fn classify(text: &str) -> Result4 {
    out(classifier::classify(text))
}

/// `_second_choice` for a result the model gave: the best other task, or activity.
#[pyfunction]
fn second_choice(task: &str, confidence: f64, all_scores: Vec<(String, f64)>, matched_rules: Vec<String>) -> Result4 {
    let known = |t: &str| -> &'static str {
        [
            classifier::CODE,
            classifier::MATH,
            classifier::ACTIVITY,
            classifier::SCHOOL_TASK,
            classifier::GENERATE_IMG,
            classifier::REASON,
            classifier::MULTIMODAL,
        ]
        .into_iter()
        .find(|k| *k == t)
        .unwrap_or(classifier::ACTIVITY)
    };
    let c = Classification {
        task: known(task),
        confidence,
        all_scores: all_scores.iter().map(|(t, v)| (known(t), *v)).collect(),
        matched_rules,
    };
    out(classifier::second_choice(&c))
}

#[pyfunction]
fn keyword_matches(text: &str) -> Vec<(&'static str, f64)> {
    classifier::keyword_matches(text)
}

#[pyfunction]
fn pattern_matches(text: &str) -> Vec<(&'static str, f64)> {
    classifier::pattern_matches(text)
}

#[pyfunction]
fn not_a_new_picture(text: &str) -> bool {
    classifier::not_a_new_picture(text)
}

#[pyfunction]
fn estimate_difficulty(text: &str) -> &'static str {
    classifier::estimate_difficulty(text)
}

#[pyfunction]
fn normalize_input(text: &str) -> String {
    classifier::normalize_input(text)
}

#[pyfunction]
fn is_continuation(text: &str) -> bool {
    classifier::is_continuation(text)
}

pub(super) fn module(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    let m = PyModule::new(py, "classifier")?;
    m.add_function(wrap_pyfunction!(classify, &m)?)?;
    m.add_function(wrap_pyfunction!(second_choice, &m)?)?;
    m.add_function(wrap_pyfunction!(keyword_matches, &m)?)?;
    m.add_function(wrap_pyfunction!(pattern_matches, &m)?)?;
    m.add_function(wrap_pyfunction!(not_a_new_picture, &m)?)?;
    m.add_function(wrap_pyfunction!(estimate_difficulty, &m)?)?;
    m.add_function(wrap_pyfunction!(normalize_input, &m)?)?;
    m.add_function(wrap_pyfunction!(is_continuation, &m)?)?;
    m.add("CONTINUATION_HINT", classifier::CONTINUATION_HINT)?;
    Ok(m)
}
