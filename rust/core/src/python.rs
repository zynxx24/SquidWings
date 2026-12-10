//! The `squidwings_core` Python module: thin wrappers that brain/utils/rust_core.py loads in-process.
//! Bump PROTOCOL whenever a wrapper's arguments or answers change, so Python never calls a library
//! built from other sources.

use crate::input::{Block, Content, Message, budget, cache, optimizer, ranker, think, tokens};
use crate::relevance;
use crate::skills::{adapters, book, sections, skill};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString, PyTuple};
use std::path::PathBuf;

mod classifier;
mod db;
mod finance;
mod guard;
mod harness;
mod maps;
mod markdown;
mod pyre;
mod recovery;
mod references;
mod repair;
mod security;
mod telegram;
mod terminal;
mod time;
mod toolcall;
mod units;

const PROTOCOL: u32 = 29;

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

// ── input/ ─────────────────────────────────────────────────────────────────────

/// `obj.get(key)` of a dict, None for anything else.
fn get<'py>(obj: &Bound<'py, PyAny>, key: &str) -> PyResult<Option<Bound<'py, PyAny>>> {
    match obj.cast::<PyDict>() {
        Ok(dict) => dict.get_item(key),
        Err(_) => Ok(None),
    }
}

fn get_str(obj: &Bound<'_, PyAny>, key: &str) -> PyResult<Option<String>> {
    Ok(match get(obj, key)? {
        Some(v) if v.is_instance_of::<PyString>() => Some(text(&v)?),
        _ => None,
    })
}

/// The counted parts of one API message dict.
fn message(obj: &Bound<'_, PyAny>) -> PyResult<Message> {
    let role = get_str(obj, "role")?;
    let content = match get(obj, "content")? {
        Some(c) if c.is_instance_of::<PyString>() => Content::Text(text(&c)?),
        Some(c) if c.is_instance_of::<PyList>() => {
            let mut blocks = Vec::new();
            for block in c.try_iter()? {
                let block = block?;
                if block.cast::<PyDict>().is_err() {
                    continue;
                }
                let body = get_str(&block, "text")?.filter(|t| !t.is_empty());
                let image = get_str(&block, "type")?.as_deref() == Some("image_url");
                blocks.push(Block { text: body, image });
            }
            Content::Blocks(blocks)
        }
        _ => Content::Other,
    };
    let mut tool_texts = Vec::new();
    if let Some(calls) = get(obj, "tool_calls")?.filter(|c| c.is_instance_of::<PyList>()) {
        for call in calls.try_iter()? {
            if let Some(function) = get(&call?, "function")? {
                for key in ["name", "arguments"] {
                    tool_texts.push(get_str(&function, key)?.unwrap_or_default());
                }
            }
        }
    }
    Ok(Message { role, content, tool_texts })
}

/// Counted texts by the str's own hash and length. A Python str keeps its hash once computed, so the
/// history counted again every turn costs no copy and no rehash: what lru_cache gave the Python
/// counter. Only exact str: a subclass may hash differently.
fn counted(value: &Bound<'_, PyAny>) -> PyResult<tokens::Counted> {
    static SEEN: std::sync::OnceLock<std::sync::Mutex<std::collections::HashMap<(isize, usize), tokens::Counted>>> =
        std::sync::OnceLock::new();
    if !value.is_exact_instance_of::<PyString>() {
        return Ok(tokens::measure(&text(value)?));
    }
    let key = (value.hash()?, value.len()?);
    let seen = SEEN.get_or_init(Default::default);
    if let Some(&known) = seen.lock().unwrap_or_else(|e| e.into_inner()).get(&key) {
        return Ok(known);
    }
    let found = tokens::measure_fresh(&text(value)?);
    let mut seen = seen.lock().unwrap_or_else(|e| e.into_inner());
    if seen.len() >= tokens::REMEMBER {
        seen.clear();
    }
    seen.insert(key, found);
    Ok(found)
}

/// Tokens of a str (or None, which counts nothing).
fn count_text(value: &Bound<'_, PyAny>, model: &str) -> PyResult<i64> {
    if value.is_none() {
        return Ok(0);
    }
    value.cast::<PyString>()?;
    Ok(counted(value)?.tokens(model))
}

/// `Message::cost` read straight from the dict, every text counted through `counted`.
fn message_cost(obj: &Bound<'_, PyAny>, model: &str) -> PyResult<i64> {
    let text_of = |v: Option<Bound<'_, PyAny>>| -> PyResult<i64> {
        match v {
            Some(v) if v.is_instance_of::<PyString>() => Ok(counted(&v)?.tokens(model)),
            _ => Ok(0),
        }
    };
    let mut total = tokens::PER_MESSAGE;
    match get(obj, "content")? {
        Some(c) if c.is_instance_of::<PyString>() => total += text_of(Some(c))?,
        Some(c) if c.is_instance_of::<PyList>() => {
            for block in c.try_iter()? {
                let block = block?;
                if block.cast::<PyDict>().is_err() {
                    continue;
                }
                total += text_of(get(&block, "text")?)?;
                if get_str(&block, "type")?.as_deref() == Some("image_url") {
                    total += tokens::IMAGE;
                }
            }
        }
        _ => {}
    }
    if let Some(calls) = get(obj, "tool_calls")?.filter(|c| c.is_instance_of::<PyList>()) {
        for call in calls.try_iter()? {
            if let Some(function) = get(&call?, "function")? {
                for key in ["name", "arguments"] {
                    total += text_of(get(&function, key)?)?;
                }
            }
        }
    }
    Ok(total)
}

fn messages_cost(list: &Bound<'_, PyAny>, model: &str) -> PyResult<i64> {
    let mut total = 0;
    for m in list.try_iter()? {
        total += message_cost(&m?, model)?;
    }
    Ok(total)
}

fn messages(list: &Bound<'_, PyAny>) -> PyResult<Vec<Message>> {
    list.try_iter()?.map(|m| message(&m?)).collect()
}

/// input/generate_efficient_token/token_counter.py
#[pyclass(name = "TokenCounter", module = "squidwings_core", frozen)]
struct TokenCounter;

#[pymethods]
impl TokenCounter {
    #[new]
    fn new() -> Self {
        TokenCounter
    }

    #[pyo3(signature = (text, model = ""))]
    fn count(&self, text: &Bound<'_, PyAny>, model: &str) -> PyResult<i64> {
        count_text(text, model)
    }

    #[pyo3(signature = (messages, model = ""))]
    fn count_messages(&self, messages: &Bound<'_, PyAny>, model: &str) -> PyResult<i64> {
        Ok(messages_cost(messages, model)? + tokens::PRIMING)
    }

    #[pyo3(signature = (system_prompt, history, user_input, model = ""))]
    fn count_conversation_tokens(
        &self,
        system_prompt: &Bound<'_, PyAny>,
        history: &Bound<'_, PyAny>,
        user_input: &Bound<'_, PyAny>,
        model: &str,
    ) -> PyResult<i64> {
        let mut total = tokens::PRIMING + messages_cost(history, model)?;
        for part in [system_prompt, user_input] {
            let n = count_text(part, model)?;
            if !part.is_none() && part.len()? > 0 {
                total += tokens::PER_MESSAGE + n;
            }
        }
        Ok(total)
    }
}

/// input/generate_efficient_token/token_optimizer.py
#[pyclass(name = "TokenOptimizer", module = "squidwings_core", frozen)]
struct TokenOptimizer;

#[pymethods]
impl TokenOptimizer {
    #[new]
    #[pyo3(signature = (token_counter = None))]
    fn new(token_counter: Option<&Bound<'_, PyAny>>) -> Self {
        let _ = token_counter; // one counter for everything; kept for the old signature
        TokenOptimizer
    }

    /// The list itself when it fits, else a new list of the kept message dicts (a cut one is a copy
    /// with the shorter "content").
    #[pyo3(signature = (messages, max_tokens, model = "", preserve_last_n = 4))]
    fn optimize<'py>(
        &self,
        messages: &Bound<'py, PyAny>,
        max_tokens: i64,
        model: &str,
        preserve_last_n: i64,
    ) -> PyResult<Bound<'py, PyAny>> {
        let py = messages.py();
        let originals: Vec<Bound<'py, PyAny>> = messages.try_iter()?.collect::<PyResult<_>>()?;
        let parsed: Vec<Message> = originals.iter().map(message).collect::<PyResult<_>>()?;
        match optimizer::optimize(&parsed, max_tokens, model, preserve_last_n) {
            optimizer::Plan::Unchanged => Ok(messages.clone()),
            optimizer::Plan::Keep(kept) => {
                let out = PyList::empty(py);
                for (i, new_text) in kept {
                    match new_text {
                        None => out.append(&originals[i])?,
                        Some(body) => {
                            let copy = originals[i].cast::<PyDict>()?.copy()?;
                            copy.set_item("content", body)?;
                            out.append(copy)?;
                        }
                    }
                }
                Ok(out.into_any())
            }
        }
    }

    #[pyo3(signature = (messages, context_window, model = "", output_buffer = 512))]
    fn estimate_remaining_budget(
        &self,
        messages: &Bound<'_, PyAny>,
        context_window: i64,
        model: &str,
        output_buffer: i64,
    ) -> PyResult<i64> {
        Ok(optimizer::remaining_budget(&self::messages(messages)?, context_window, model, output_buffer))
    }
}

/// input/generate_efficient_token/input_budget.py BudgetPlan
#[pyclass(name = "BudgetPlan", module = "squidwings_core", frozen, get_all)]
struct BudgetPlan {
    context_window: i64,
    usable_tokens: i64,
    input_budget: i64,
    history_budget: i64,
    output_budget: i64,
    base_input_tokens: i64,
    task_type: String,
    ratio_used: f64,
}

#[pymethods]
impl BudgetPlan {
    fn __repr__(&self) -> String {
        format!(
            "BudgetPlan(task={}, ctx={}, input={}, history={}, output={}, ratio={:.0}%)",
            self.task_type,
            self.context_window,
            self.input_budget,
            self.history_budget,
            self.output_budget,
            self.ratio_used * 100.0
        )
    }
}

/// input/generate_efficient_token/input_budget.py
#[pyclass(name = "InputBudget", module = "squidwings_core", frozen)]
struct InputBudget;

#[pymethods]
impl InputBudget {
    #[new]
    fn new() -> Self {
        InputBudget
    }

    #[pyo3(signature = (context_window, task_type = "activity".to_string(), model_max_output = 8192, base_input_tokens = 0, override_output = None))]
    fn plan(
        &self,
        context_window: i64,
        task_type: String,
        model_max_output: i64,
        base_input_tokens: i64,
        override_output: Option<i64>,
    ) -> BudgetPlan {
        let p = budget::plan(context_window, &task_type, model_max_output, base_input_tokens, override_output);
        BudgetPlan {
            context_window: p.context_window,
            usable_tokens: p.usable_tokens,
            input_budget: p.input_budget,
            history_budget: p.history_budget,
            output_budget: p.output_budget,
            base_input_tokens: p.base_input_tokens,
            task_type: p.task_type,
            ratio_used: p.ratio_used,
        }
    }
}

/// input/max_token/max_token_config.py
#[pyclass(name = "MaxTokenConfig", module = "squidwings_core")]
#[derive(Clone)]
struct MaxTokenConfig(budget::MaxTokenConfig);

#[pymethods]
impl MaxTokenConfig {
    #[new]
    #[pyo3(signature = (config_path = None))]
    fn new(config_path: Option<PathBuf>) -> PyResult<Self> {
        budget::MaxTokenConfig::load(config_path.as_deref())
            .map(MaxTokenConfig)
            .map_err(pyo3::exceptions::PyValueError::new_err)
    }

    fn load_config(&mut self, config_path: PathBuf) -> PyResult<()> {
        if let Ok(text) = std::fs::read_to_string(&config_path) {
            self.0.read_yaml(&text).map_err(pyo3::exceptions::PyValueError::new_err)?;
        }
        Ok(())
    }

    fn get_model_max(&self, model_id: &str) -> i64 {
        self.0.model_max(model_id)
    }

    fn get_task_default_max(&self, task_type: &str) -> i64 {
        self.0.task_default_max(task_type)
    }

    #[pyo3(signature = (model_id, task_type, override_output = None))]
    fn get_effective_max(&self, model_id: &str, task_type: &str, override_output: Option<i64>) -> i64 {
        self.0.effective_max(model_id, task_type, override_output)
    }
}

/// input/max_token/max_token_calculator.py
#[pyclass(name = "MaxTokenCalculator", module = "squidwings_core", frozen)]
struct MaxTokenCalculator {
    #[pyo3(get)]
    config: Py<MaxTokenConfig>,
}

#[pymethods]
impl MaxTokenCalculator {
    #[new]
    #[pyo3(signature = (config = None))]
    fn new(py: Python<'_>, config: Option<Py<MaxTokenConfig>>) -> PyResult<Self> {
        let config = match config {
            Some(c) => c,
            None => Py::new(py, MaxTokenConfig(budget::MaxTokenConfig::default()))?,
        };
        Ok(MaxTokenCalculator { config })
    }

    #[allow(clippy::too_many_arguments)]
    #[pyo3(signature = (model_id, context_window, input_tokens, task_type = "activity".to_string(), buffer = budget::TOKEN_BUFFER, r#override = None))]
    fn calculate(
        &self,
        py: Python<'_>,
        model_id: &str,
        context_window: i64,
        input_tokens: i64,
        task_type: String,
        buffer: i64,
        r#override: Option<i64>,
    ) -> PyResult<i64> {
        let config = self.config.bind(py).try_borrow()?;
        Ok(config.0.calculate(model_id, context_window, input_tokens, &task_type, buffer, r#override))
    }

    #[pyo3(signature = (context_window, input_tokens, min_output = 100, buffer = budget::TOKEN_BUFFER))]
    fn can_fit_request(&self, context_window: i64, input_tokens: i64, min_output: i64, buffer: i64) -> bool {
        budget::can_fit_request(context_window, input_tokens, min_output, buffer)
    }
}

/// input/context/context_ranker.py
#[pyclass(name = "ContextRanker", module = "squidwings_core", frozen)]
struct ContextRanker;

#[pymethods]
impl ContextRanker {
    #[new]
    #[pyo3(signature = (token_counter = None))]
    fn new(token_counter: Option<&Bound<'_, PyAny>>) -> Self {
        let _ = token_counter;
        ContextRanker
    }

    /// (original index, score, tokens) of every message with text, best first.
    #[pyo3(signature = (context_pieces, query = "", model = ""))]
    fn rank(&self, context_pieces: &Bound<'_, PyAny>, query: &str, model: &str) -> PyResult<Vec<(usize, f64, i64)>> {
        Ok(ranker::rank(&messages(context_pieces)?, query, model)
            .into_iter()
            .map(|r| (r.index, r.score, r.tokens))
            .collect())
    }

    /// The message dicts kept within `token_budget`, in their original order.
    #[pyo3(signature = (context_pieces, token_budget, query = "", model = ""))]
    fn select_top<'py>(
        &self,
        context_pieces: &Bound<'py, PyAny>,
        token_budget: i64,
        query: &str,
        model: &str,
    ) -> PyResult<Bound<'py, PyList>> {
        let originals: Vec<Bound<'py, PyAny>> = context_pieces.try_iter()?.collect::<PyResult<_>>()?;
        let parsed: Vec<Message> = originals.iter().map(message).collect::<PyResult<_>>()?;
        let kept = ranker::select_top(&parsed, token_budget, query, model);
        PyList::new(context_pieces.py(), kept.into_iter().map(|i| originals[i].clone()))
    }
}

/// input/prompt_must_think/base_think_prompt.py
#[pyclass(name = "ThinkPromptManager", module = "squidwings_core", frozen)]
struct ThinkPromptManager(think::ThinkPrompts);

#[pymethods]
impl ThinkPromptManager {
    /// `look_every_s`: how often the folder's .txt files are looked at again for edits.
    #[new]
    #[pyo3(signature = (prompts_dir, look_every_s = think::LOOK_EVERY.as_secs_f64()))]
    fn new(prompts_dir: PathBuf, look_every_s: f64) -> Self {
        let every = std::time::Duration::from_secs_f64(look_every_s.max(0.0));
        ThinkPromptManager(think::ThinkPrompts::watching(prompts_dir, every))
    }

    fn get_think_prompt(&self, task_type: &str) -> String {
        self.0.get(task_type)
    }

    fn reload(&self) {
        self.0.reload()
    }
}

/// A content as blocks: a string becomes one text block, a list is copied block by block.
fn to_blocks<'py>(content: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyList>> {
    let py = content.py();
    if content.is_instance_of::<PyString>() {
        let block = PyDict::new(py);
        block.set_item("type", "text")?;
        block.set_item("text", content)?;
        return PyList::new(py, [block]);
    }
    let out = PyList::empty(py);
    for block in content.try_iter()? {
        let block = block?;
        match block.cast::<PyDict>() {
            Ok(dict) => out.append(dict.copy()?)?,
            Err(_) => out.append(block)?,
        }
    }
    Ok(out)
}

/// input/generate_efficient_token/prompt_cache.py: a deep copy of the messages with `cache_control`
/// on the last block of the messages worth caching.
#[pyfunction]
#[pyo3(signature = (messages, model_id = "", min_tokens_to_cache = cache::MIN_TOKENS, max_breakpoints = cache::MAX_BREAKPOINTS))]
fn apply_cache_control<'py>(
    messages: &Bound<'py, PyAny>,
    model_id: &str,
    min_tokens_to_cache: i64,
    max_breakpoints: i64,
) -> PyResult<Bound<'py, PyAny>> {
    let py = messages.py();
    if !messages.is_truthy()? {
        return Ok(messages.clone());
    }
    let copied = py.import("copy")?.getattr("deepcopy")?.call1((messages,))?;
    let items: Vec<Bound<'py, PyAny>> = copied.try_iter()?.collect::<PyResult<_>>()?;
    let mut slots = Vec::with_capacity(items.len());
    for msg in &items {
        let content = get(msg, "content")?;
        let (repr_len, present, blockable) = match &content {
            Some(c) => (
                c.str()?.len()? as i64,
                c.is_truthy()?,
                c.is_instance_of::<PyString>() || (c.is_instance_of::<PyList>() && c.len()? > 0),
            ),
            None => (0, false, true), // a missing content is "": a string
        };
        slots.push(cache::Slot {
            system: get_str(msg, "role")?.as_deref() == Some("system"),
            repr_len,
            present,
            blockable,
        });
    }
    for i in cache::breakpoints(&slots, model_id, min_tokens_to_cache, max_breakpoints) {
        let msg = items[i].cast::<PyDict>()?;
        let content = msg.get_item("content")?.unwrap_or_else(|| PyString::new(py, "").into_any());
        let blocks = to_blocks(&content)?;
        let last = blocks.get_item(blocks.len() - 1)?;
        let marked = match last.cast::<PyDict>() {
            Ok(dict) => dict.copy()?,
            Err(_) => PyDict::from_sequence(&last)?,
        };
        let control = PyDict::new(py);
        control.set_item("type", "ephemeral")?;
        marked.set_item("cache_control", control)?;
        blocks.set_item(blocks.len() - 1, marked)?;
        msg.set_item("content", blocks)?;
    }
    Ok(copied)
}

/// Tokens in cache-marked blocks, four characters a token.
#[pyfunction]
fn estimate_cached_tokens(messages: &Bound<'_, PyAny>) -> PyResult<i64> {
    let mut cached = 0;
    for msg in messages.try_iter()? {
        let Some(content) = get(&msg?, "content")?.filter(|c| c.is_instance_of::<PyList>()) else { continue };
        for block in content.try_iter()? {
            let block = block?;
            if get(&block, "cache_control")?.is_some_and(|c| c.is_truthy().unwrap_or(false)) {
                let length = match get(&block, "text")? {
                    Some(t) => t.len()? as i64,
                    None => 0,
                };
                cached += (length / 4).max(1);
            }
        }
    }
    Ok(cached)
}

// ── skills/ ────────────────────────────────────────────────────────────────────

/// skills/sections.py `headings`: titles of the `##` sections.
#[pyfunction]
fn section_headings(body: &Bound<'_, PyAny>) -> PyResult<Vec<String>> {
    Ok(sections::headings(&text(body)?))
}

/// skills/sections.py `outline`: the guide, or its introduction and sections when it is long.
#[pyfunction]
fn section_outline(name: &Bound<'_, PyAny>, body: &Bound<'_, PyAny>) -> PyResult<String> {
    Ok(sections::outline(&text(name)?, &text(body)?))
}

/// skills/sections.py `section`: one `##` section by the start of its title.
#[pyfunction]
fn section_of(body: &Bound<'_, PyAny>, wanted: &Bound<'_, PyAny>) -> PyResult<Option<String>> {
    Ok(sections::section(&text(body)?, &text(wanted)?))
}

/// skills/loader.py `Skill`: one guide, read-only.
#[pyclass(name = "Skill", module = "squidwings_core", frozen)]
struct Skill(skill::Skill);

fn tuple<'py>(py: Python<'py>, items: &[String]) -> PyResult<Bound<'py, PyTuple>> {
    PyTuple::new(py, items)
}

#[pymethods]
impl Skill {
    #[new]
    #[pyo3(signature = (*, name, description, triggers, body, requires = Vec::new(), scope = "core".to_string(),
        context = Vec::new(), tasks = Vec::new(), tools = Vec::new(), companion = Vec::new(), pool = String::new(),
        wants = Vec::new(), root = None, guides = Vec::new(), origin = String::new(), upstream_file = None,
        adapted = false, leads = Vec::new(), solo = false))]
    #[allow(clippy::too_many_arguments)]
    fn new(
        name: String,
        description: String,
        triggers: Vec<String>,
        body: String,
        requires: Vec<String>,
        scope: String,
        context: Vec<String>,
        tasks: Vec<String>,
        tools: Vec<String>,
        companion: Vec<String>,
        pool: String,
        wants: Vec<String>,
        root: Option<PathBuf>,
        guides: Vec<String>,
        origin: String,
        upstream_file: Option<PathBuf>,
        adapted: bool,
        leads: Vec<String>,
        solo: bool,
    ) -> Self {
        Skill(skill::Skill {
            name,
            description,
            triggers,
            body,
            requires,
            scope,
            context,
            tasks,
            tools,
            companion,
            pool,
            wants,
            root,
            guides,
            origin,
            upstream_file,
            adapted,
            leads,
            solo,
        })
    }

    #[getter]
    fn name(&self) -> &str {
        &self.0.name
    }
    #[getter]
    fn description(&self) -> &str {
        &self.0.description
    }
    #[getter]
    fn body(&self) -> &str {
        &self.0.body
    }
    #[getter]
    fn scope(&self) -> &str {
        &self.0.scope
    }
    #[getter]
    fn pool(&self) -> &str {
        &self.0.pool
    }
    #[getter]
    fn origin(&self) -> &str {
        &self.0.origin
    }
    #[getter]
    fn adapted(&self) -> bool {
        self.0.adapted
    }
    #[getter]
    fn root(&self) -> Option<PathBuf> {
        self.0.root.clone()
    }
    #[getter]
    fn upstream_file(&self) -> Option<PathBuf> {
        self.0.upstream_file.clone()
    }
    #[getter]
    fn triggers<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyTuple>> {
        tuple(py, &self.0.triggers)
    }
    #[getter]
    fn requires<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyTuple>> {
        tuple(py, &self.0.requires)
    }
    #[getter]
    fn context<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyTuple>> {
        tuple(py, &self.0.context)
    }
    #[getter]
    fn tasks<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyTuple>> {
        tuple(py, &self.0.tasks)
    }
    #[getter]
    fn tools<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyTuple>> {
        tuple(py, &self.0.tools)
    }
    #[getter]
    fn companion<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyTuple>> {
        tuple(py, &self.0.companion)
    }
    #[getter]
    fn wants<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyTuple>> {
        tuple(py, &self.0.wants)
    }
    #[getter]
    fn leads<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyTuple>> {
        tuple(py, &self.0.leads)
    }
    #[getter]
    fn solo(&self) -> bool {
        self.0.solo
    }
    #[getter]
    fn guides<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyTuple>> {
        tuple(py, &self.0.guides)
    }

    /// Programs the skill needs that are not on PATH.
    fn missing(&self) -> Vec<String> {
        self.0.missing()
    }

    /// A companion guide by its listed name, or None.
    fn guide(&self, name: &str) -> PyResult<Option<String>> {
        Ok(self.0.guide(name)?)
    }

    /// The same skill with another scope.
    fn with_scope(&self, scope: String) -> Skill {
        Skill(skill::Skill { scope, ..self.0.clone() })
    }

    fn __eq__(&self, other: &Bound<'_, PyAny>) -> bool {
        other.cast::<Skill>().is_ok_and(|o| o.get().0 == self.0)
    }

    fn __repr__(&self) -> String {
        format!("Skill(name={:?}, scope={:?}, origin={:?})", self.0.name, self.0.scope, self.0.origin)
    }
}

/// skills/loader.py `_parse`: the skill in a SKILL.md or *.md file, or None. OSError when the file cannot
/// be read as UTF-8 text.
#[pyfunction]
fn parse_skill(path: PathBuf, trading_enabled: bool) -> PyResult<Option<Skill>> {
    Ok(skill::Skill::from_file(&path, trading_enabled)?.map(Skill))
}

/// skills/loader.py `_guides`: the companion guides below a folder skill's root.
#[pyfunction]
fn skill_guides<'py>(py: Python<'py>, root: PathBuf) -> PyResult<Bound<'py, PyTuple>> {
    tuple(py, &skill::guides(&root))
}

/// skills/selection.py and design.py: every loaded skill, in load order, and the choices over them.
#[pyclass(name = "SkillBook", module = "squidwings_core", frozen)]
struct SkillBook {
    objects: Vec<Py<Skill>>,
    book: book::Book,
}

/// Calls the history callable once; no history (None, or it fails) only costs the rotation.
fn read_history(history: Option<&Bound<'_, PyAny>>) -> Vec<String> {
    history.and_then(|f| f.call0().ok()).and_then(|v| texts(&v).ok()).unwrap_or_default()
}

impl SkillBook {
    fn pick(&self, py: Python<'_>, indices: Vec<usize>) -> Vec<Py<Skill>> {
        indices.into_iter().map(|i| self.objects[i].clone_ref(py)).collect()
    }
}

#[pymethods]
impl SkillBook {
    #[new]
    fn new(skills: &Bound<'_, PyAny>) -> PyResult<Self> {
        let mut objects = Vec::new();
        let mut records = Vec::new();
        for item in skills.try_iter()? {
            let item = item?;
            let skill = item.cast::<Skill>()?;
            records.push(skill.get().0.clone());
            objects.push(skill.clone().unbind());
        }
        Ok(SkillBook { objects, book: book::Book::new(records) })
    }

    fn __len__(&self) -> usize {
        self.objects.len()
    }

    /// How strongly a lowercased request calls for the named skill (0 when it is not here).
    fn score(&self, name: &str, text: &Bound<'_, PyAny>) -> PyResult<f64> {
        let text = self::text(text)?;
        Ok(self.book.get(name).map_or(0.0, |i| self.book.score(&self.book.skills()[i], &text)))
    }

    /// How many of `words` appear in `text` as whole phrases.
    #[staticmethod]
    fn hits(words: &Bound<'_, PyAny>, text: &Bound<'_, PyAny>) -> PyResult<usize> {
        Ok(book::Book::hits(&texts(words)?, &self::text(text)?))
    }

    #[pyo3(signature = (user_input, task = ""))]
    fn woken(&self, user_input: &Bound<'_, PyAny>, task: &str) -> PyResult<Vec<String>> {
        let found = self.book.woken(&text(user_input)?, task);
        Ok(found.into_iter().map(|i| self.book.skills()[i].name.clone()).collect())
    }

    #[pyo3(signature = (user_input, limit = 2, active = None, task = "", history = None))]
    fn select(
        &self,
        py: Python<'_>,
        user_input: &Bound<'_, PyAny>,
        limit: i64,
        active: Option<&Bound<'_, PyAny>>,
        task: &str,
        history: Option<&Bound<'_, PyAny>>,
    ) -> PyResult<Vec<Py<Skill>>> {
        let active = active.map(texts).transpose()?.unwrap_or_default();
        let found = self.book.select(&text(user_input)?, limit, &active, task, || read_history(history));
        Ok(self.pick(py, found))
    }

    fn companions(
        &self,
        py: Python<'_>,
        text: &Bound<'_, PyAny>,
        picked: &Bound<'_, PyAny>,
    ) -> PyResult<Vec<Py<Skill>>> {
        let found = self.book.companions(&self::text(text)?, &texts(picked)?);
        Ok(self.pick(py, found))
    }

    /// The guide that leads these picked guides (names in relevance order), or None.
    fn lead(&self, py: Python<'_>, picked: &Bound<'_, PyAny>) -> PyResult<Option<Py<Skill>>> {
        let at: Vec<usize> = texts(picked)?.iter().filter_map(|name| self.book.get(name)).collect();
        Ok(self.book.lead(&at).map(|i| self.objects[i].clone_ref(py)))
    }

    #[pyo3(signature = (pool, task = ""))]
    fn pool_members(&self, py: Python<'_>, pool: &str, task: &str) -> Vec<Py<Skill>> {
        self.pick(py, self.book.pool_members(pool, task))
    }

    #[pyo3(signature = (user_input, task = "", active = None, history = None))]
    fn design_partner(
        &self,
        py: Python<'_>,
        user_input: &Bound<'_, PyAny>,
        task: &str,
        active: Option<&Bound<'_, PyAny>>,
        history: Option<&Bound<'_, PyAny>>,
    ) -> PyResult<Option<Py<Skill>>> {
        let active: std::collections::HashSet<String> =
            active.map(texts).transpose()?.unwrap_or_default().into_iter().collect();
        let found = self.book.design_partner(&text(user_input)?, task, &active, || read_history(history));
        Ok(found.map(|i| self.objects[i].clone_ref(py)))
    }

    #[pyo3(signature = (active = None, task = ""))]
    fn visible(&self, py: Python<'_>, active: Option<&Bound<'_, PyAny>>, task: &str) -> PyResult<Vec<Py<Skill>>> {
        let active = active.map(texts).transpose()?.unwrap_or_default();
        Ok(self.pick(py, self.book.visible(&active, task)))
    }

    fn tools_for(&self, active: &Bound<'_, PyAny>) -> PyResult<Vec<String>> {
        Ok(self.book.tools_for(&texts(active)?))
    }

    /// The prompt's skill index; `ranked` is the BM25 order for the query, `limit` 0 lists all.
    #[pyo3(signature = (active, task, query, ranked, limit, stored))]
    fn index_text(
        &self,
        active: &Bound<'_, PyAny>,
        task: &str,
        query: &Bound<'_, PyAny>,
        ranked: std::collections::HashMap<String, f64>,
        limit: usize,
        stored: usize,
    ) -> PyResult<String> {
        Ok(self.book.index_text(&texts(active)?, task, &text(query)?, &ranked, limit, stored))
    }
}

/// skills/adapters.py `Adapter`: our note on top of a GitHub skill.
#[pyclass(name = "Adapter", module = "squidwings_core", frozen, get_all)]
struct Adapter {
    skill: String,
    body: String,
    upstream: String,
    fallback: bool,
    path: PathBuf,
}

impl Adapter {
    fn record(&self) -> adapters::Adapter {
        adapters::Adapter {
            skill: self.skill.clone(),
            body: self.body.clone(),
            upstream: self.upstream.clone(),
            fallback: self.fallback,
            path: self.path.clone(),
        }
    }
}

fn adapter(a: adapters::Adapter) -> Adapter {
    Adapter { skill: a.skill, body: a.body, upstream: a.upstream, fallback: a.fallback, path: a.path }
}

/// Every adapter in a folder by skill name (a later file wins on a clash).
#[pyfunction]
fn load_adapters(py: Python<'_>, folder: PathBuf) -> PyResult<Bound<'_, PyDict>> {
    let out = PyDict::new(py);
    for a in adapters::load_folder(&folder)? {
        out.set_item(a.skill.clone(), Py::new(py, adapter(a))?)?;
    }
    Ok(out)
}

/// One adapter file.
#[pyfunction]
fn parse_adapter(path: PathBuf) -> PyResult<Adapter> {
    Ok(adapter(adapters::Adapter::from_file(&path)?))
}

/// The text a GitHub skill carries with its adapter (or None).
#[pyfunction]
fn adapter_combine(
    adapter: Option<&Bound<'_, Adapter>>,
    upstream_body: &Bound<'_, PyAny>,
    origin: &str,
) -> PyResult<String> {
    let record = adapter.map(|a| a.get().record());
    Ok(adapters::combine(record.as_ref(), &text(upstream_body)?, origin))
}

/// skills/runtime.py `_has_code`: the folder ships a script outside node_modules.
#[pyfunction]
fn skill_has_code(root: PathBuf) -> bool {
    adapters::has_code(&root)
}

/// skills/runtime.py `install`: the chat's own copy of a folder skill in the project. OSError when a
/// copy fails, ValueError when the skill has no folder.
#[pyfunction]
fn skill_install(skill: &Bound<'_, Skill>, workspace: PathBuf, session_id: &str) -> PyResult<PathBuf> {
    let record = &skill.get().0;
    if record.root.is_none() {
        return Err(pyo3::exceptions::PyValueError::new_err(format!("{} has no files to install", record.name)));
    }
    Ok(adapters::install(record, &workspace, session_id)?)
}

#[pymodule]
fn squidwings_core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("PROTOCOL", PROTOCOL)?;
    m.add("TOKEN_BUFFER", budget::TOKEN_BUFFER)?;
    m.add_class::<TokenCounter>()?;
    m.add_class::<TokenOptimizer>()?;
    m.add_class::<InputBudget>()?;
    m.add_class::<BudgetPlan>()?;
    m.add_class::<MaxTokenConfig>()?;
    m.add_class::<MaxTokenCalculator>()?;
    m.add_class::<ContextRanker>()?;
    m.add_class::<ThinkPromptManager>()?;
    m.add_function(wrap_pyfunction!(apply_cache_control, m)?)?;
    m.add_submodule(&db::module(m.py())?)?;
    m.add_submodule(&finance::module(m.py())?)?;
    m.add_submodule(&classifier::module(m.py())?)?;
    m.add_submodule(&guard::module(m.py())?)?;
    m.add_submodule(&maps::module(m.py())?)?;
    m.add_submodule(&markdown::module(m.py())?)?;
    m.add_submodule(&pyre::module(m.py())?)?;
    m.add_submodule(&recovery::module(m.py())?)?;
    m.add_submodule(&references::module(m.py())?)?;
    m.add_submodule(&harness::module(m.py())?)?;
    m.add_submodule(&security::module(m.py())?)?;
    m.add_submodule(&telegram::module(m.py())?)?;
    m.add_submodule(&terminal::module(m.py())?)?;
    m.add_submodule(&repair::module(m.py())?)?;
    m.add_submodule(&toolcall::module(m.py())?)?;
    m.add_submodule(&time::module(m.py())?)?;
    m.add_submodule(&units::module(m.py())?)?;
    m.add_class::<Skill>()?;
    m.add_class::<SkillBook>()?;
    m.add_class::<Adapter>()?;
    m.add_function(wrap_pyfunction!(load_adapters, m)?)?;
    m.add_function(wrap_pyfunction!(parse_adapter, m)?)?;
    m.add_function(wrap_pyfunction!(adapter_combine, m)?)?;
    m.add_function(wrap_pyfunction!(skill_has_code, m)?)?;
    m.add_function(wrap_pyfunction!(skill_install, m)?)?;
    m.add_function(wrap_pyfunction!(parse_skill, m)?)?;
    m.add_function(wrap_pyfunction!(skill_guides, m)?)?;
    m.add_function(wrap_pyfunction!(section_headings, m)?)?;
    m.add_function(wrap_pyfunction!(section_outline, m)?)?;
    m.add_function(wrap_pyfunction!(section_of, m)?)?;
    m.add_function(wrap_pyfunction!(estimate_cached_tokens, m)?)?;
    m.add_class::<Index>()?;
    m.add_class::<TriggerWeights>()?;
    m.add_function(wrap_pyfunction!(words, m)?)?;
    m.add_function(wrap_pyfunction!(has_phrase, m)?)?;
    Ok(())
}
