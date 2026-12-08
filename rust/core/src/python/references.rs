//! Python face of references.rs: the sources an answer claims, and how they compare with real works.

use crate::references::{self, Citation, Cite, Evidence, Verdict, Work};
use pyo3::prelude::*;

/// One reference as written (title, authors, year, DOI, link).
#[pyclass(name = "ReferenceEntry", frozen)]
struct Entry(references::Entry);

#[pymethods]
impl Entry {
    #[getter]
    fn raw(&self) -> &str {
        &self.0.raw
    }
    #[getter]
    fn title(&self) -> &str {
        &self.0.title
    }
    #[getter]
    fn authors(&self) -> Vec<String> {
        self.0.authors.clone()
    }
    #[getter]
    fn year(&self) -> &str {
        &self.0.year
    }
    #[getter]
    fn doi(&self) -> &str {
        &self.0.doi
    }
    #[getter]
    fn url(&self) -> &str {
        &self.0.url
    }
    /// (number, year) of a law or regulation.
    #[getter]
    fn law(&self) -> Option<(String, String)> {
        self.0.law.clone()
    }

    /// ("same" | "wrong" | "near" | "other", what is wrong) against a work an index knows.
    fn judge(&self, title: String, authors: Vec<String>, years: Vec<String>) -> (&'static str, Vec<String>) {
        match references::judge(&self.0, &Work { title, authors, years }) {
            Verdict::Same => ("same", Vec::new()),
            Verdict::Wrong(why) => ("wrong", why),
            Verdict::Near => ("near", Vec::new()),
            Verdict::Other => ("other", Vec::new()),
        }
    }
}

/// What the turn really had in front of it.
#[pyclass(name = "Evidence", frozen)]
struct Seen(Evidence);

#[pymethods]
impl Seen {
    #[new]
    fn new(py: Python<'_>, docs: Vec<String>) -> Self {
        Seen(py.detach(|| Evidence::new(&docs)))
    }
    fn __bool__(&self) -> bool {
        !self.0.is_empty()
    }
    fn has_link(&self, link: &str) -> bool {
        self.0.has_link(link)
    }
    fn has_entry(&self, entry: &Entry) -> bool {
        self.0.has_entry(&entry.0)
    }
    fn has_cite(&self, name: String, year: String) -> bool {
        self.0.has_cite(&Cite { name, year, strong: true })
    }
}

#[pyfunction]
fn request_kind(text: &str) -> &'static str {
    references::request_kind(text)
}

/// (name, year, strong) of a citation in the text.
type CiteRow = (String, String, bool);

/// (urls, dois, entries, cites, cites no entry explains, has a reference list).
#[pyfunction]
#[allow(clippy::type_complexity)]
fn extract(py: Python<'_>, text: String) -> (Vec<String>, Vec<String>, Vec<Entry>, Vec<CiteRow>, Vec<CiteRow>, bool) {
    let refs = py.detach(|| references::extract(&text));
    let row = |c: &Cite| (c.name.clone(), c.year.clone(), c.strong);
    let unlisted = references::unlisted(&refs).into_iter().map(row).collect();
    let cites = refs.cites.iter().map(row).collect();
    (refs.urls, refs.dois, refs.entries.into_iter().map(Entry).collect(), cites, unlisted, refs.has_list)
}

/// What keeps a paper from arguing from its sources. `kind`: the answer of `request_kind`.
#[pyfunction]
fn paper_findings(py: Python<'_>, text: String, kind: String) -> Vec<String> {
    py.detach(|| references::paper_findings(&text, &kind))
}

#[pyfunction]
fn title_likeness(a: &str, b: &str) -> f64 {
    references::title_likeness(a, b)
}

/// Lowercased words without accents, as titles are compared.
#[pyfunction]
fn tokens(text: &str) -> Vec<String> {
    references::tokens(text)
}

#[pyfunction]
#[pyo3(signature = (title, authors, year, *, container = "", volume = "", issue = "", pages = "", publisher = "", doi = "", url = ""))]
#[allow(clippy::too_many_arguments)]
fn apa(
    title: &str,
    authors: Vec<String>,
    year: &str,
    container: &str,
    volume: &str,
    issue: &str,
    pages: &str,
    publisher: &str,
    doi: &str,
    url: &str,
) -> String {
    let authors = &authors[..];
    references::apa(&Citation { title, authors, year, container, volume, issue, pages, publisher, doi, url })
}

pub(super) fn module(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    let m = PyModule::new(py, "references")?;
    m.add_class::<Entry>()?;
    m.add_class::<Seen>()?;
    m.add_function(wrap_pyfunction!(request_kind, &m)?)?;
    m.add_function(wrap_pyfunction!(extract, &m)?)?;
    m.add_function(wrap_pyfunction!(paper_findings, &m)?)?;
    m.add_function(wrap_pyfunction!(title_likeness, &m)?)?;
    m.add_function(wrap_pyfunction!(tokens, &m)?)?;
    m.add_function(wrap_pyfunction!(apa, &m)?)?;
    Ok(m)
}
