//! Python face of markdown/ (markdown-it-py ported): the tokens as JSON, for the checks against the
//! recorded Python answers, the HTML page, and markdown_compact (Markdown in fewer tokens).

use crate::markdown::{self, Attr, Token};
use pyo3::prelude::*;
use serde_json::{Value, json};

/// A token as `Token.as_dict()` writes it (attrs as `[[name, value]]` or None, meta left out).
fn token_json(token: &Token) -> Value {
    let attrs = if token.attrs.is_empty() {
        Value::Null
    } else {
        Value::Array(
            token
                .attrs
                .iter()
                .map(|(k, v)| match v {
                    Attr::Text(s) => json!([k, s]),
                    Attr::Int(n) => json!([k, n]),
                })
                .collect(),
        )
    };
    json!([
        token.kind,
        token.tag,
        token.nesting,
        attrs,
        token.map,
        token.level,
        token.children.as_ref().map(|c| c.iter().map(token_json).collect::<Vec<_>>()),
        token.content,
        token.markup,
        token.info,
        token.block,
        token.hidden,
    ])
}

/// `MarkdownIt("commonmark", {"html": html}).enable(["table", "strikethrough"]).parse(text)` as JSON.
#[pyfunction]
fn tokens_json(py: Python<'_>, text: &str, html: bool) -> String {
    py.detach(|| Value::Array(markdown::parse(text, html).iter().map(token_json).collect()).to_string())
}

/// The same parser's HTML (`breaks`: soft breaks as `<br />`).
#[pyfunction]
#[pyo3(signature = (text, html=false, breaks=false))]
fn render(py: Python<'_>, text: &str, html: bool, breaks: bool) -> String {
    py.detach(|| markdown::render(text, html, breaks))
}

/// brain/utils/markdown_compact.py's `compact_markdown`: `(text, reason)`, the reason set when the
/// renderer gave up and the text came back unchanged (Python logged it).
#[pyfunction]
fn compact(py: Python<'_>, text: &str) -> (String, Option<String>) {
    py.detach(|| markdown::compact::compact_markdown(text))
}

/// `fit_markdown(text, limit, query)`, with the same reason.
#[pyfunction]
#[pyo3(signature = (text, limit, query=""))]
fn fit(py: Python<'_>, text: &str, limit: i64, query: &str) -> (String, Option<String>) {
    py.detach(|| markdown::compact::fit_markdown(text, limit, query))
}

pub(super) fn module(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    let m = PyModule::new(py, "markdown")?;
    m.add_function(wrap_pyfunction!(tokens_json, &m)?)?;
    m.add_function(wrap_pyfunction!(render, &m)?)?;
    m.add_function(wrap_pyfunction!(compact, &m)?)?;
    m.add_function(wrap_pyfunction!(fit, &m)?)?;
    Ok(m)
}
