//! The `squidwings_core` Python module: thin wrappers that brain/utils/rust_core.py loads in-process.
//! Bump PROTOCOL whenever a wrapper's arguments or answers change, so Python never calls a library
//! built from other sources.

use crate::relevance;
use pyo3::prelude::*;
use pyo3::types::PyString;

const PROTOCOL: u32 = 2;

/// Text as Rust holds it. A lone surrogate (never valid text) becomes U+FFFD instead of an error.
fn text(value: &Bound<'_, PyAny>) -> PyResult<String> {
    if value.is_none() {
        return Ok(String::new());
    }
    Ok(value.cast::<PyString>()?.to_string_lossy().into_owned())
}

/// The (key, value) pairs of a mapping, or the items of a list of pairs.
fn pairs<'py>(value: &Bound<'py, PyAny>) -> PyResult<Vec<(Bound<'py, PyAny>, Bound<'py, PyAny>)>> {
    let items = if value.hasattr("items")? { value.call_method0("items")? } else { value.clone() };
    items.try_iter()?.map(|item| item?.extract()).collect()
}

/// Every item of an iterable, as text.
fn texts(value: &Bound<'_, PyAny>) -> PyResult<Vec<String>> {
    value.try_iter()?.map(|item| text(&item?)).collect()
}

#[pyclass(name = "Index", module = "squidwings_core", frozen)]
struct Index(relevance::Index);

#[pymethods]
impl Index {
    /// `docs`: {id: [(text, weight), ...]}. A word in a field of weight 3 counts as three.
    #[new]
    fn new(docs: &Bound<'_, PyAny>) -> PyResult<Self> {
        let mut out = Vec::new();
        for (id, fields) in pairs(docs)? {
            let mut parts = Vec::new();
            for field in fields.try_iter()? {
                let (body, weight): (Bound<'_, PyAny>, f64) = field?.extract()?;
                parts.push((text(&body)?, weight));
            }
            out.push((id.extract::<String>()?, parts));
        }
        Ok(Index(relevance::Index::new(out)))
    }

    fn __len__(&self) -> usize {
        self.0.len()
    }

    fn idf(&self, term: &str) -> f64 {
        self.0.idf(term)
    }

    fn score(&self, doc_id: &str, query_terms: &Bound<'_, PyAny>) -> PyResult<f64> {
        Ok(self.0.score(doc_id, &texts(query_terms)?))
    }

    #[pyo3(signature = (query, limit = 10, min_score = 0.0, only = None))]
    fn rank(
        &self,
        query: &Bound<'_, PyAny>,
        limit: i64,
        min_score: f64,
        only: Option<&Bound<'_, PyAny>>,
    ) -> PyResult<Vec<(String, f64)>> {
        let only = only.map(texts).transpose()?;
        Ok(self.0.rank(&text(query)?, limit, min_score, only))
    }
}

#[pyclass(name = "TriggerWeights", module = "squidwings_core", frozen)]
struct TriggerWeights(relevance::TriggerWeights);

#[pymethods]
impl TriggerWeights {
    /// `triggers`: {id: [phrase, ...]}; empty phrases are ignored.
    #[new]
    fn new(triggers: &Bound<'_, PyAny>) -> PyResult<Self> {
        let mut out = Vec::new();
        for (id, phrases) in pairs(triggers)? {
            out.push((id.extract::<String>()?, texts(&phrases)?));
        }
        Ok(TriggerWeights(relevance::TriggerWeights::new(out)))
    }

    fn __contains__(&self, doc_id: &str) -> bool {
        self.0.contains(doc_id)
    }

    fn weight(&self, phrase: &Bound<'_, PyAny>) -> PyResult<f64> {
        Ok(self.0.weight(&text(phrase)?))
    }

    fn score(&self, doc_id: &str, body: &Bound<'_, PyAny>) -> PyResult<f64> {
        Ok(self.0.score(doc_id, &text(body)?))
    }

    fn matched(&self, doc_id: &str, body: &Bound<'_, PyAny>) -> PyResult<Vec<String>> {
        Ok(self.0.matched(doc_id, &text(body)?))
    }
}

/// `[a-z0-9]+` runs of the lowercased text, longer than one letter.
#[pyfunction]
fn words(body: &Bound<'_, PyAny>) -> PyResult<Vec<String>> {
    Ok(relevance::words(&text(body)?))
}

/// The phrase, lowercased, stands as a whole word in the text (taken as is).
#[pyfunction]
fn has_phrase(phrase: &Bound<'_, PyAny>, body: &Bound<'_, PyAny>) -> PyResult<bool> {
    Ok(relevance::has_phrase(&text(phrase)?, &text(body)?))
}

#[pymodule]
fn squidwings_core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("PROTOCOL", PROTOCOL)?;
    m.add_class::<Index>()?;
    m.add_class::<TriggerWeights>()?;
    m.add_function(wrap_pyfunction!(words, m)?)?;
    m.add_function(wrap_pyfunction!(has_phrase, m)?)?;
    Ok(())
}
