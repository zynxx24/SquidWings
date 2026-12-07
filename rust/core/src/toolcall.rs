//! Tool calls a model wrote in its reply text instead of the API's `tool_calls` field.
//!
//! Many cheap models do this: their provider has no native tool calling, or the model was trained on its
//! own format and falls back to it. Each family writes calls its own way, so each is read here:
//!
//! | Format | Who writes it |
//! |---|---|
//! | `<｜DSML｜invoke name=...>`, `<｜tool call begin｜>`, ```` ```tool:name ```` | DeepSeek's DSML, the formats the harness asks for |
//! | `<｜tool▁call▁begin｜>…<｜tool▁sep｜>…` | DeepSeek V3, R1, V3.1 |
//! | `<|tool_call_begin|>functions.name:0<|tool_call_argument_begin|>{…}` | Kimi K2 |
//! | `[TOOL_CALLS][{…}]`, `[TOOL_CALLS]name[ARGS]{…}` | Mistral, Devstral, Magistral |
//! | `<|python_tag|>{"name": …, "parameters": …}` | Llama 3.1 to 3.3 |
//! | `<tool_call>{"name": …, "arguments": …}</tool_call>` | Hermes, Qwen 2.5 and 3, many fine-tunes |
//! | `<tool_call><function=name><parameter=p>…` and `<function=name>{…}</function>` | Qwen3-Coder, Llama 3.1 |
//! | `<tool_call>name<arg_key>k</arg_key><arg_value>v</arg_value>` | GLM 4.5 and 4.6 |
//! | `<invoke name="…"><parameter name="…">` | models copying Claude's format |
//! | a JSON object or list naming a tool, alone or in a ```` ```json ```` block | small models of every family |
//! | `[name(a="x")]`, ```` ```tool_code ```` with `name(a="x")` | Llama 3.2 and 4, Gemma |
//!
//! The first three were read by brain/model/parser/tool_call_parser.py; that code is ported here exactly
//! (tests/eval_data/toolcall_golden.json.gz), and when it finds a call the newer formats are not tried, so
//! its answers stand. A JSON object or a Python-style call only counts when it names a tool the model was
//! offered (`known`): elsewhere it is an example in an answer, not a call. Calls inside a ```` ``` ````
//! code block that is not a tool block are examples too, and are left alone. Arguments are read with
//! repair.rs, so a broken object in a call is fixed the same way as one in the API field.

use crate::json::Json;
use crate::pyre::{DOTALL, Regex};
use crate::pytext;
use crate::repair;
use crate::telegram;
use std::sync::OnceLock;

/// One call found in the text. `arguments` is usually an object; a format that could not be read keeps
/// its text, as `{"_raw": text}` (or, from the ported formats, `{"input": text}` / `{"command": text}`).
#[derive(Clone, Debug, PartialEq)]
pub struct Call {
    pub id: String,
    pub name: String,
    pub arguments: Json,
    /// The text the call was read from.
    pub raw: String,
}

/// The calls, and the reply's text without them (only meaningful when there are calls).
#[derive(Clone, Debug, PartialEq)]
pub struct Found {
    pub calls: Vec<Call>,
    pub text: String,
}

fn regex(cell: &'static OnceLock<Regex>, pattern: &str, flags: u32) -> &'static Regex {
    cell.get_or_init(|| Regex::new(pattern, flags).expect("tool call pattern"))
}

/// One format's reader: the reply, its code blocks, the offered tools' names.
type Reader = fn(&str, &Fences, &[String]) -> Vec<Spanned>;

/// Every call in `text`. `known`: the names of the tools offered, which a bare JSON object or Python-style
/// call must use to count.
pub fn extract(text: &str, known: &[String]) -> Found {
    let calls = ported(text);
    if !calls.is_empty() {
        return Found { text: ported_clean(text), calls };
    }
    let fences = Fences::of(text);
    let readers: [Reader; 9] =
        [deepseek_tokens, kimi, mistral, python_tag, tool_call_tags, function_tags, invoke_tags, json_shapes, pythonic];
    for read in readers {
        let found = read(text, &fences, known);
        if found.is_empty() {
            continue;
        }
        let rest = cut(text, found.iter().map(|s| s.span.clone()).collect());
        let calls = found
            .into_iter()
            .enumerate()
            .map(|(n, s)| Call { id: format!("call_text_{}", n + 1), name: s.name, arguments: s.arguments, raw: s.raw })
            .collect();
        return Found { calls, text: rest };
    }
    Found { calls: Vec::new(), text: text.to_string() }
}

// ── The formats tool_call_parser.py read, as it read them ────────────────────────────────────────────

fn dsml() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    regex(
        &RE,
        r#"[<｜\s]*DSML[｜\s]*invoke\s+name=["']([^"']+)["'][^>]*>(.*?)(?:</[<｜\s]*DSML[｜\s]*invoke>|$)"#,
        DOTALL,
    )
}

fn dsml_parameter() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    regex(
        &RE,
        r#"[<｜\s]*DSML[｜\s]*parameter\s+name=["']([^"']+)["'][^>]*>(.*?)</[<｜\s]*DSML[｜\s]*parameter>"#,
        DOTALL,
    )
}

fn deepseek_spaced() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    regex(&RE, r"<[｜|]tool call begin[｜|]>(?:function:)?(\w+)\s*\n(.*?)(?:<[｜|]tool call end[｜|]>|$)", DOTALL)
}

fn tool_fence() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    regex(&RE, r"```tool:([a-zA-Z0-9_\-]+)\s*\n(.*?)```", DOTALL)
}

/// `json.loads(text)`, or the text kept under the key the old parser used.
fn loads_or_text(name: &str, text: &str) -> Json {
    telegram::loads(text).unwrap_or_else(|| {
        let key = if name == "execute_command" { "command" } else { "input" };
        Json::Dict(vec![(key.into(), Json::Str(text.into()))])
    })
}

fn set(items: &mut Vec<(String, Json)>, key: String, value: Json) {
    match items.iter_mut().find(|(k, _)| *k == key) {
        Some(slot) => slot.1 = value,
        None => items.push((key, value)),
    }
}

/// tool_call_parser.extract_text_tool_calls.
fn ported(text: &str) -> Vec<Call> {
    let mut calls = Vec::new();
    let chars: Vec<char> = text.chars().collect();
    if text.contains("DSML") {
        for m in dsml().matches(&chars, 0) {
            let name = pytext::strip(&m.group(&chars, 1).unwrap_or_default()).to_string();
            let body = m.group(&chars, 2).unwrap_or_default();
            let body_chars: Vec<char> = body.chars().collect();
            let mut args = Vec::new();
            for p in dsml_parameter().matches(&body_chars, 0) {
                let key = pytext::strip(&p.group(&body_chars, 1).unwrap_or_default()).to_string();
                let raw = p.group(&body_chars, 2).unwrap_or_default();
                let value = pytext::strip(&raw).to_string();
                let value = match pytext::lower(&value).as_str() {
                    "true" => Json::Bool(true),
                    "false" => Json::Bool(false),
                    _ => Json::Str(value),
                };
                set(&mut args, key, value);
            }
            calls.push(Call {
                id: format!("call_dsml_{}", calls.len() + 1),
                name,
                arguments: Json::Dict(args),
                raw: m.group(&chars, 0).unwrap_or_default(),
            });
        }
    }
    if text.contains("tool call begin") {
        for m in deepseek_spaced().matches(&chars, 0) {
            let name = pytext::strip(&m.group(&chars, 1).unwrap_or_default()).to_string();
            let args = pytext::strip(&m.group(&chars, 2).unwrap_or_default()).to_string();
            calls.push(Call {
                id: format!("call_ds_{}", calls.len() + 1),
                arguments: loads_or_text(&name, &args),
                name,
                raw: m.group(&chars, 0).unwrap_or_default(),
            });
        }
    }
    if text.contains("```tool:") {
        for m in tool_fence().matches(&chars, 0) {
            let name = pytext::strip(&m.group(&chars, 1).unwrap_or_default()).to_string();
            let args = pytext::strip(&m.group(&chars, 2).unwrap_or_default()).to_string();
            calls.push(Call {
                id: format!("call_md_{}", calls.len() + 1),
                arguments: loads_or_text(&name, &args),
                name,
                raw: m.group(&chars, 0).unwrap_or_default(),
            });
        }
    }
    calls
}

/// tool_call_parser.clean_text_tool_calls: the reply without the calls' markup.
fn ported_clean(text: &str) -> String {
    static BLOCKS: OnceLock<Regex> = OnceLock::new();
    static SPACED: OnceLock<Regex> = OnceLock::new();
    static FENCED: OnceLock<Regex> = OnceLock::new();
    static CALLS_END: OnceLock<Regex> = OnceLock::new();
    static CALLS_START: OnceLock<Regex> = OnceLock::new();
    let gone = |_: &[char], _: &crate::pyre::Match| String::new();
    let mut out = text.to_string();
    if out.contains("DSML") {
        out = regex(
            &BLOCKS,
            r"[<｜\s]*DSML[｜\s]*calls>.*?</[<｜\s]*DSML[｜\s]*calls>|[<｜\s]*DSML[｜\s]*invoke[^>]*>.*?</[<｜\s]*DSML[｜\s]*invoke>(?:\s*</[<｜\s]*DSML[｜\s]*calls>)??",
            DOTALL,
        )
        .sub_with(&out, 0, gone);
    }
    if out.contains("tool call begin") || out.contains("tool calls begin") {
        out = regex(
            &SPACED,
            r"<[｜|]tool call begin[｜|]>.*?<[｜|]tool call end[｜|]>|<[｜|]tool calls begin[｜|]>.*?<[｜|]tool calls end[｜|]>",
            DOTALL,
        )
        .sub_with(&out, 0, gone);
    }
    if out.contains("```tool:") {
        out = regex(&FENCED, r"```tool:[a-zA-Z0-9_\-]+\s*\n.*?```", DOTALL).sub_with(&out, 0, gone);
    }
    if out.contains("DSML") {
        out = regex(&CALLS_END, r"</[<｜\s]*DSML[｜\s]*calls>", 0).sub_with(&out, 0, gone);
        out = regex(&CALLS_START, r"[<｜\s]*DSML[｜\s]*calls>", 0).sub_with(&out, 0, gone);
    }
    pytext::strip(&out).to_string()
}

/// The reply without its DSML markup, when that markup holds no call `extract` could read (an empty
/// `name=""`, a block cut off before the name). `None`: no such markup, or only as an example in a code
/// block. Call it after `extract` found nothing: the markup is then neither a call nor an answer.
pub fn unreadable(text: &str) -> Option<String> {
    if !has_dsml_markup(text) {
        return None;
    }
    let mut out = ported_clean(text);
    // An invoke that never closed is not matched as a block: everything from it on is the broken call.
    if has_dsml_markup(&out) {
        let at = dsml_markup(&out).next().unwrap_or(out.len());
        out.truncate(out[..at].trim_end_matches(|c: char| c.is_whitespace() || matches!(c, '<' | '｜')).len());
    }
    Some(pytext::strip(&out).to_string())
}

/// Where `DSML calls` and `DSML invoke` markup starts outside code blocks (the byte of the `DSML`).
fn dsml_markup(text: &str) -> impl Iterator<Item = usize> + '_ {
    let fences = Fences::of(text);
    text.match_indices("DSML").map(|(at, _)| at).filter(move |at| {
        let after = text[at + "DSML".len()..].trim_start_matches(|c: char| c.is_whitespace() || c == '｜');
        let opened = text[..*at].ends_with('｜') || text[..*at].trim_end().ends_with('｜');
        opened && (after.starts_with("invoke") || after.starts_with("calls")) && !fences.inside(*at)
    })
}

fn has_dsml_markup(text: &str) -> bool {
    text.contains("DSML") && dsml_markup(text).next().is_some()
}

// ── The newer formats ────────────────────────────────────────────────────────────────────────────────

/// A call and the bytes of the reply it came from.
struct Spanned {
    name: String,
    arguments: Json,
    raw: String,
    span: std::ops::Range<usize>,
}

impl Spanned {
    fn new(text: &str, span: std::ops::Range<usize>, name: &str, arguments: Json) -> Option<Spanned> {
        let name = name.trim();
        if name.is_empty() || name.chars().any(|c| c.is_whitespace() || matches!(c, '<' | '>' | '{' | '"')) {
            return None;
        }
        Some(Spanned { name: name.to_string(), arguments, raw: text[span.clone()].to_string(), span })
    }
}

/// The byte ranges of ``` code blocks, so an example inside one is not taken for a call.
struct Fences(Vec<(usize, usize, String)>);

impl Fences {
    fn of(text: &str) -> Fences {
        let mut blocks = Vec::new();
        let mut open: Option<(usize, String)> = None;
        let mut offset = 0;
        for line in text.split_inclusive('\n') {
            let trimmed = line.trim_start();
            if let Some(rest) = trimmed.strip_prefix("```") {
                match open.take() {
                    Some((start, info)) => blocks.push((start, offset + line.len(), info)),
                    None => open = Some((offset, rest.trim().to_lowercase())),
                }
            }
            offset += line.len();
        }
        if let Some((start, info)) = open {
            blocks.push((start, text.len(), info));
        }
        Fences(blocks)
    }

    fn inside(&self, at: usize) -> bool {
        self.0.iter().any(|(start, end, _)| (*start..*end).contains(&at))
    }

    /// The bodies of blocks whose info string is one of `kinds`: (body range, whole block range).
    fn bodies<'a>(
        &'a self,
        text: &'a str,
        kinds: &'a [&str],
    ) -> impl Iterator<Item = (std::ops::Range<usize>, std::ops::Range<usize>)> + 'a {
        self.0.iter().filter(|(_, _, info)| kinds.contains(&info.as_str())).map(move |(start, end, _)| {
            let body_start = text[*start..*end].find('\n').map_or(*end, |n| start + n + 1);
            let body_end = text[body_start.min(*end)..*end].rfind("```").map_or(*end, |n| body_start + n);
            (body_start.min(body_end)..body_end, *start..*end)
        })
    }
}

/// `text` with the byte ranges removed, stripped.
fn cut(text: &str, mut spans: Vec<std::ops::Range<usize>>) -> String {
    spans.sort_by_key(|s| s.start);
    let mut out = String::new();
    let mut at = 0;
    for span in spans {
        if span.start >= at {
            out.push_str(&text[at..span.start]);
            at = span.end;
        }
    }
    out.push_str(&text[at.min(text.len())..]);
    for token in [
        "<function_calls>",
        "</function_calls>",
        "<|tool_calls_section_begin|>",
        "<|tool_calls_section_end|>",
        "<｜tool▁calls▁begin｜>",
        "<｜tool▁calls▁end｜>",
        "<|python_tag|>",
        "<|eom_id|>",
        "<|eot_id|>",
    ] {
        out = out.replace(token, "");
    }
    pytext::strip(&out).to_string()
}

/// Arguments written as text: an object (repaired when broken), or the text kept as `{"_raw": ...}` so
/// the agent loop can say what is wrong with it.
fn arguments_text(text: &str) -> Json {
    match repair::arguments(text) {
        Ok((value, _)) => value,
        Err(_) => Json::Dict(vec![("_raw".into(), Json::Str(text.into()))]),
    }
}

fn get<'a>(fields: &'a [(String, Json)], keys: &[&str]) -> Option<&'a Json> {
    keys.iter().find_map(|key| fields.iter().find(|(k, _)| k == key).map(|(_, v)| v))
}

/// A JSON value shaped like a call: `{"name": ..., "arguments": {...}}` and the names families use for
/// the two keys, or OpenAI's `{"function": {"name", "arguments"}}`.
fn call_of(value: &Json) -> Option<(String, Json)> {
    let Json::Dict(fields) = value else { return None };
    if let Some(inner @ Json::Dict(_)) = get(fields, &["function"]) {
        return call_of(inner);
    }
    let Some(Json::Str(name)) = get(fields, &["name", "tool", "tool_name", "function", "recipient_name"]) else {
        return None;
    };
    let arguments = match get(fields, &["arguments", "parameters", "args", "input", "tool_input", "params"]) {
        Some(Json::Str(text)) => arguments_text(text),
        Some(value) => value.clone(),
        None => Json::Dict(Vec::new()),
    };
    Some((name.rsplit('.').next().unwrap_or(name).to_string(), arguments))
}

/// The calls in a JSON value: one call, a list of calls, or `{"tool_calls": [...]}`.
fn calls_of(value: &Json) -> Option<Vec<(String, Json)>> {
    match value {
        Json::List(items) if !items.is_empty() => items.iter().map(call_of).collect(),
        Json::Dict(fields) => match get(fields, &["tool_calls", "calls"]) {
            Some(list @ Json::List(_)) => calls_of(list),
            _ => call_of(value).map(|call| vec![call]),
        },
        _ => None,
    }
}

/// The value at the start of `text` and the bytes it took.
fn leading_value(text: &str) -> Option<(Json, usize)> {
    let chars: Vec<char> = text.chars().collect();
    let (value, used) = repair::leading(&chars).ok()?;
    Some((value, chars[..used].iter().map(|c| c.len_utf8()).sum()))
}

/// Every `open ... close` in `text` (a missing close runs to the next `open` or the end): (whole range,
/// body range).
fn tags(text: &str, open: &str, close: &str) -> Vec<(std::ops::Range<usize>, std::ops::Range<usize>)> {
    let mut out = Vec::new();
    let mut pos = 0;
    while let Some(found) = text[pos..].find(open) {
        let start = pos + found;
        let body = start + open.len();
        let (body_end, end) = match text[body..].find(close) {
            Some(n) => (body + n, body + n + close.len()),
            None => {
                let next = text[body..].find(open).map_or(text.len(), |n| body + n);
                (next, next)
            }
        };
        out.push((start..end, body..body_end));
        pos = end.max(body);
    }
    out
}

/// A parameter's value without the one newline the formats put after the opening tag and before the
/// closing one.
fn param_value(text: &str) -> Json {
    let text = text.strip_prefix("\r\n").or_else(|| text.strip_prefix('\n')).unwrap_or(text);
    let text = text.strip_suffix("\r\n").or_else(|| text.strip_suffix('\n')).unwrap_or(text);
    Json::Str(text.to_string())
}

/// DeepSeek V3 and R1: `function<｜tool▁sep｜>name` then a ```json block; V3.1: `name<｜tool▁sep｜>{...}`.
fn deepseek_tokens(text: &str, fences: &Fences, _: &[String]) -> Vec<Spanned> {
    const SEP: &str = "<｜tool▁sep｜>";
    let mut out = Vec::new();
    for (whole, body) in tags(text, "<｜tool▁call▁begin｜>", "<｜tool▁call▁end｜>") {
        if fences.inside(whole.start) {
            continue;
        }
        let inner = &text[body];
        let Some((head, rest)) = inner.split_once(SEP) else { continue };
        let (name, args) = if head.trim() == "function" {
            let (name, args) = rest.split_once('\n').unwrap_or((rest, ""));
            (name, args)
        } else {
            (head, rest)
        };
        out.extend(Spanned::new(text, whole, name, arguments_text(args)));
    }
    out
}

/// Kimi K2: `<|tool_call_begin|>functions.name:0<|tool_call_argument_begin|>{...}<|tool_call_end|>`.
fn kimi(text: &str, fences: &Fences, _: &[String]) -> Vec<Spanned> {
    let mut out = Vec::new();
    for (whole, body) in tags(text, "<|tool_call_begin|>", "<|tool_call_end|>") {
        if fences.inside(whole.start) {
            continue;
        }
        let Some((head, args)) = text[body].split_once("<|tool_call_argument_begin|>") else { continue };
        let head = head.trim();
        let head = head.split(':').next().unwrap_or(head);
        let name = head.strip_prefix("functions.").unwrap_or(head);
        out.extend(Spanned::new(text, whole, name, arguments_text(args)));
    }
    out
}

/// Mistral: `[TOOL_CALLS][{"name": ..., "arguments": {...}}]` or `[TOOL_CALLS]name[ARGS]{...}` (with
/// `[CALL_ID]id` between them in some versions).
fn mistral(text: &str, fences: &Fences, _: &[String]) -> Vec<Spanned> {
    const MARK: &str = "[TOOL_CALLS]";
    let mut out = Vec::new();
    let mut pos = 0;
    while let Some(found) = text[pos..].find(MARK) {
        let start = pos + found;
        let mut at = start + MARK.len();
        pos = at;
        if fences.inside(start) {
            continue;
        }
        let rest = &text[at..];
        let skipped = rest.len() - rest.trim_start().len();
        at += skipped;
        let rest = &text[at..];
        if rest.starts_with('[') || rest.starts_with('{') {
            let Some((value, used)) = leading_value(rest) else { continue };
            let end = at + used;
            pos = end;
            for (name, arguments) in calls_of(&value).unwrap_or_default() {
                out.extend(Spanned::new(text, start..end, &name, arguments));
            }
            continue;
        }
        let name_len =
            rest.find(|c: char| !(c.is_alphanumeric() || matches!(c, '_' | '-' | '.'))).unwrap_or(rest.len());
        let name = &rest[..name_len];
        let mut after = &rest[name_len..];
        let mut used = name_len;
        if let Some(id_part) = after.strip_prefix("[CALL_ID]") {
            let id_len = id_part.find('[').unwrap_or(id_part.len());
            used += "[CALL_ID]".len() + id_len;
            after = &id_part[id_len..];
        }
        let Some(args) = after.strip_prefix("[ARGS]") else { continue };
        used += "[ARGS]".len();
        // Arguments that do not read (cut off by the output limit) are kept as text, up to the next call.
        let (arguments, taken) = leading_value(args).unwrap_or_else(|| {
            let until = args.find(MARK).unwrap_or(args.len());
            (Json::Dict(vec![("_raw".into(), Json::Str(args[..until].trim().into()))]), until)
        });
        let end = at + used + taken;
        pos = end;
        out.extend(Spanned::new(text, start..end, name, arguments));
    }
    out
}

/// Llama 3.1 to 3.3: `<|python_tag|>` then one or more `{"name": ..., "parameters": {...}}`, split by `;`.
fn python_tag(text: &str, fences: &Fences, known: &[String]) -> Vec<Spanned> {
    const MARK: &str = "<|python_tag|>";
    let Some(found) = text.find(MARK) else { return Vec::new() };
    if fences.inside(found) {
        return Vec::new();
    }
    let body_start = found + MARK.len();
    let body_end = ["<|eom_id|>", "<|eot_id|>"]
        .iter()
        .filter_map(|end| text[body_start..].find(end))
        .min()
        .map_or(text.len(), |n| body_start + n);
    let mut out = Vec::new();
    let mut at = body_start;
    loop {
        let rest = &text[at..body_end];
        let lead = rest.len() - rest.trim_start_matches(|c: char| c.is_whitespace() || c == ';').len();
        at += lead;
        if at >= body_end {
            break;
        }
        let Some((value, used)) = leading_value(&text[at..body_end]) else { break };
        let Some((name, arguments)) = call_of(&value) else { break };
        out.extend(Spanned::new(text, at..at + used, &name, arguments));
        at += used;
    }
    if out.is_empty() {
        return pythonic_body(text, body_start..body_end, known);
    }
    if let Some(first) = out.first_mut() {
        first.span.start = found;
    }
    out
}

/// `<tool_call>...</tool_call>`: JSON inside (Hermes, Qwen), `<function=...>` inside (Qwen3-Coder), or a
/// name and `<arg_key>`/`<arg_value>` pairs (GLM).
fn tool_call_tags(text: &str, fences: &Fences, _: &[String]) -> Vec<Spanned> {
    let mut out = Vec::new();
    for (whole, body) in tags(text, "<tool_call>", "</tool_call>") {
        if fences.inside(whole.start) {
            continue;
        }
        let inner = text[body].trim();
        if inner.starts_with('{') || inner.starts_with('[') {
            let value = repair::value(inner).map(|(v, _)| v).ok();
            for (name, arguments) in value.as_ref().and_then(calls_of).unwrap_or_default() {
                out.extend(Spanned::new(text, whole.clone(), &name, arguments));
            }
        } else if inner.contains("<function=") {
            out.extend(
                function_tags(text, &Fences(Vec::new()), &[])
                    .into_iter()
                    .filter(|s| whole.start <= s.span.start && s.span.end <= whole.end)
                    .map(|mut s| {
                        s.span = whole.clone();
                        s.raw = text[whole.clone()].to_string();
                        s
                    }),
            );
        } else {
            let name_end = inner.find(['<', '\n']).unwrap_or(inner.len());
            let mut args = Vec::new();
            for (_, key) in tags(inner, "<arg_key>", "</arg_key>") {
                let after = &inner[key.end..];
                let Some(open) = after.find("<arg_value>") else { continue };
                let value_start = open + "<arg_value>".len();
                let value_end = after[value_start..].find("</arg_value>").map_or(after.len(), |n| value_start + n);
                set(&mut args, inner[key].trim().to_string(), Json::Str(after[value_start..value_end].to_string()));
            }
            out.extend(Spanned::new(text, whole, &inner[..name_end], Json::Dict(args)));
        }
    }
    out
}

/// `<function=name>` with `{...}` (Llama 3.1) or `<parameter=p>value</parameter>` (Qwen3-Coder) inside.
fn function_tags(text: &str, fences: &Fences, _: &[String]) -> Vec<Spanned> {
    let mut out = Vec::new();
    for (whole, body) in tags(text, "<function=", "</function>") {
        if fences.inside(whole.start) {
            continue;
        }
        let inner = &text[body];
        let Some(name_end) = inner.find('>') else { continue };
        let name = &inner[..name_end];
        let rest = &inner[name_end + 1..];
        let arguments = if rest.trim_start().starts_with('{') {
            arguments_text(rest)
        } else {
            let mut args = Vec::new();
            for (_, param) in tags(rest, "<parameter=", "</parameter>") {
                let piece = &rest[param];
                let Some(key_end) = piece.find('>') else { continue };
                set(&mut args, piece[..key_end].trim().to_string(), param_value(&piece[key_end + 1..]));
            }
            Json::Dict(args)
        };
        out.extend(Spanned::new(text, whole, name, arguments));
    }
    out
}

fn invoke() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    regex(&RE, r#"<(?:[A-Za-z_]+:)?invoke\s+name=["']([^"']+)["']\s*>(.*?)(?:</(?:[A-Za-z_]+:)?invoke>|$)"#, DOTALL)
}

fn invoke_parameter() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    regex(&RE, r#"<(?:[A-Za-z_]+:)?parameter\s+name=["']([^"']+)["']\s*>(.*?)</(?:[A-Za-z_]+:)?parameter>"#, DOTALL)
}

/// `<invoke name="tool"><parameter name="p">value</parameter></invoke>`.
fn invoke_tags(text: &str, fences: &Fences, _: &[String]) -> Vec<Spanned> {
    if !text.contains("invoke") {
        return Vec::new();
    }
    let chars: Vec<char> = text.chars().collect();
    let mut bytes = Vec::with_capacity(chars.len() + 1);
    let mut offset = 0;
    for c in &chars {
        bytes.push(offset);
        offset += c.len_utf8();
    }
    bytes.push(offset);
    let mut out = Vec::new();
    for m in invoke().matches(&chars, 0) {
        let whole = bytes[m.start()]..bytes[m.end()];
        if fences.inside(whole.start) {
            continue;
        }
        let body: Vec<char> = m.group(&chars, 2).unwrap_or_default().chars().collect();
        let mut args = Vec::new();
        for p in invoke_parameter().matches(&body, 0) {
            let key = p.group(&body, 1).unwrap_or_default();
            set(&mut args, key.trim().to_string(), param_value(&p.group(&body, 2).unwrap_or_default()));
        }
        out.extend(Spanned::new(text, whole, &m.group(&chars, 1).unwrap_or_default(), Json::Dict(args)));
    }
    out
}

/// Where the last lines of a reply start (outside code blocks), last first: a call written after a sentence
/// ("Saya cari dulu." then the call) starts at one of them.
fn line_starts(text: &str, fences: &Fences, first: impl Fn(char) -> bool) -> Vec<usize> {
    let mut starts = Vec::new();
    let mut at = 0;
    for line in text.split_inclusive('\n') {
        let lead = line.len() - line.trim_start().len();
        if line.trim_start().chars().next().is_some_and(&first) && !fences.inside(at + lead) {
            starts.push(at + lead);
        }
        at += line.len();
    }
    starts.reverse();
    starts.truncate(TAIL_LINES);
    starts
}

/// How many line starts are tried for a call at the end of a reply.
const TAIL_LINES: usize = 16;

/// A JSON object or list naming offered tools: in a ```json / ```tool_call block, or at the end of the reply,
/// alone or after a sentence.
fn json_shapes(text: &str, fences: &Fences, known: &[String]) -> Vec<Spanned> {
    let mut candidates: Vec<(std::ops::Range<usize>, std::ops::Range<usize>)> =
        fences.bodies(text, &["json", "tool_call", "tool_calls", "tool", "function_call"]).collect();
    let end = text.trim_end().len();
    for start in line_starts(text, fences, |c| c == '{' || c == '[') {
        if start < end {
            candidates.push((start..end, start..text.len()));
        }
    }
    for (body, whole) in candidates {
        let Ok((value, fixes)) = repair::value(&text[body]) else { continue };
        if fixes.contains(&repair::Fix::TextAround) {
            continue; // something follows the value: not a call at the end of the reply
        }
        let Some(calls) = calls_of(&value) else { continue };
        if calls.iter().all(|(name, _)| known.iter().any(|k| k == name)) {
            return calls
                .into_iter()
                .filter_map(|(name, arguments)| Spanned::new(text, whole.clone(), &name, arguments))
                .collect();
        }
    }
    Vec::new()
}

/// `[name(a="x"), other(b=2)]` as the whole reply (Llama 3.2 and 4) or `name(a="x")` in a ```tool_code
/// block (Gemma, also wrapped in `print(default_api.name(...))`), for offered tools only.
fn pythonic(text: &str, fences: &Fences, known: &[String]) -> Vec<Spanned> {
    if known.is_empty() {
        return Vec::new();
    }
    let blocks: Vec<_> = fences.bodies(text, &["tool_code", "tool_call", "python_tag"]).collect();
    for (body, whole) in blocks {
        let found = pythonic_body(text, body, known);
        if !found.is_empty() {
            return found
                .into_iter()
                .map(|mut s| {
                    s.span = whole.clone();
                    s.raw = text[whole.clone()].to_string();
                    s
                })
                .collect();
        }
    }
    let end = text.trim_end().len();
    for start in line_starts(text, fences, |c| c == '[' || c.is_alphabetic() || c == '_') {
        if start < end {
            let found = pythonic_body(text, start..end, known);
            if !found.is_empty() {
                return found;
            }
        }
    }
    Vec::new()
}

/// The calls in `range` when it holds nothing but Python-style calls to offered tools.
fn pythonic_body(text: &str, range: std::ops::Range<usize>, known: &[String]) -> Vec<Spanned> {
    let body = text[range.clone()].trim();
    let offset = range.start + (text[range.clone()].len() - text[range.clone()].trim_start().len());
    let inner = body.strip_prefix('[').and_then(|b| b.strip_suffix(']')).unwrap_or(body);
    let chars: Vec<char> = inner.chars().collect();
    let mut calls = Vec::new();
    let mut i = 0;
    loop {
        while chars.get(i).is_some_and(|c| c.is_whitespace() || *c == ',' || *c == ';') {
            i += 1;
        }
        if i >= chars.len() {
            break;
        }
        let Some((name, arguments, end)) = python_call(&chars, i) else { return Vec::new() };
        if !known.contains(&name) {
            return Vec::new();
        }
        calls.push((name, arguments));
        i = end;
    }
    let whole = offset..offset + body.len();
    calls.into_iter().filter_map(|(name, arguments)| Spanned::new(text, whole.clone(), &name, arguments)).collect()
}

/// One `name(k=v, ...)` at `i` (inside an optional `print(...)`, with `default_api.` or `functions.` before
/// the name): the name, the arguments (one positional value stays bare, for a tool with one parameter),
/// and the index after it.
fn python_call(chars: &[char], mut i: usize) -> Option<(String, Json, usize)> {
    let word = |i: usize| {
        let mut end = i;
        while chars.get(end).is_some_and(|c| c.is_alphanumeric() || *c == '_' || *c == '.') {
            end += 1;
        }
        (chars[i..end].iter().collect::<String>(), end)
    };
    let (mut name, mut end) = word(i);
    let mut printed = false;
    if name == "print" && chars.get(end) == Some(&'(') {
        printed = true;
        i = end + 1;
        (name, end) = word(i);
    }
    let name = name.rsplit('.').next().unwrap_or(&name).to_string();
    if name.is_empty() || chars.get(end) != Some(&'(') {
        return None;
    }
    let mut at = end + 1;
    let mut named = Vec::new();
    let mut positional = Vec::new();
    loop {
        while chars.get(at).is_some_and(|c| c.is_whitespace() || *c == ',') {
            at += 1;
        }
        match chars.get(at) {
            None => return None,
            Some(')') => {
                at += 1;
                break;
            }
            Some(_) => {}
        }
        let (key, after_key) = word(at);
        let mut eq = after_key;
        while chars.get(eq).is_some_and(|c| c.is_whitespace()) {
            eq += 1;
        }
        if !key.is_empty() && chars.get(eq) == Some(&'=') && chars.get(eq + 1) != Some(&'=') {
            let (value, used) = repair::leading(&chars[eq + 1..]).ok()?;
            set(&mut named, key, value);
            at = eq + 1 + used;
        } else {
            let (value, used) = repair::leading(&chars[at..]).ok()?;
            positional.push(value);
            at += used;
        }
    }
    if printed {
        while chars.get(at).is_some_and(|c| c.is_whitespace()) {
            at += 1;
        }
        if chars.get(at) != Some(&')') {
            return None;
        }
        at += 1;
    }
    let arguments = match (named.is_empty(), positional.len()) {
        (_, 0) => Json::Dict(named),
        (true, 1) => positional.pop().expect("one value"),
        _ => return None,
    };
    Some((name, arguments, at))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::json::dumps;

    fn names(found: &Found) -> Vec<(String, String)> {
        found.calls.iter().map(|c| (c.name.clone(), dumps(&c.arguments, None))).collect()
    }

    fn one(text: &str) -> (String, String) {
        let found = extract(text, &["web_search".into(), "read_file".into()]);
        assert_eq!(found.calls.len(), 1, "{text:?}: {:?}", found.calls);
        names(&found).remove(0)
    }

    #[test]
    fn reads_every_family() {
        let want = ("web_search".to_string(), r#"{"query": "cuaca"}"#.to_string());
        for text in [
            "<tool_call>\n{\"name\": \"web_search\", \"arguments\": {\"query\": \"cuaca\"}}\n</tool_call>",
            "<tool_call>\n<function=web_search>\n<parameter=query>\ncuaca\n</parameter>\n</function>\n</tool_call>",
            "<tool_call>web_search\n<arg_key>query</arg_key>\n<arg_value>cuaca</arg_value>\n</tool_call>",
            "[TOOL_CALLS][{\"name\": \"web_search\", \"arguments\": {\"query\": \"cuaca\"}}]",
            "[TOOL_CALLS]web_search[ARGS]{\"query\": \"cuaca\"}",
            "<|python_tag|>{\"name\": \"web_search\", \"parameters\": {\"query\": \"cuaca\"}}<|eom_id|>",
            "<function=web_search>{\"query\": \"cuaca\"}</function>",
            "<function_calls><invoke name=\"web_search\"><parameter name=\"query\">cuaca</parameter></invoke></function_calls>",
            "<|tool_calls_section_begin|><|tool_call_begin|>functions.web_search:0<|tool_call_argument_begin|>{\"query\": \"cuaca\"}<|tool_call_end|><|tool_calls_section_end|>",
            "<｜tool▁calls▁begin｜><｜tool▁call▁begin｜>function<｜tool▁sep｜>web_search\n```json\n{\"query\": \"cuaca\"}\n```<｜tool▁call▁end｜><｜tool▁calls▁end｜>",
            "<｜tool▁call▁begin｜>web_search<｜tool▁sep｜>{\"query\": \"cuaca\"}<｜tool▁call▁end｜>",
            "```json\n{\"name\": \"web_search\", \"arguments\": {\"query\": \"cuaca\"}}\n```",
            "{\"tool\": \"web_search\", \"tool_input\": {\"query\": \"cuaca\"}}",
            "[web_search(query=\"cuaca\")]",
            "```tool_code\nprint(default_api.web_search(query='cuaca'))\n```",
        ] {
            assert_eq!(one(text), want, "{text:?}");
        }
    }

    #[test]
    fn leaves_examples_and_prose_alone() {
        let known = vec!["web_search".to_string()];
        for text in [
            "Contoh format:\n```\n<tool_call>{\"name\": \"x\", \"arguments\": {}}</tool_call>\n```",
            "{\"name\": \"Budi\", \"arguments\": {\"umur\": 3}}",
            "Panggil print(web_search(query='x')) di kode kamu.",
            "Jawabannya 42.",
        ] {
            assert!(extract(text, &known).calls.is_empty(), "{text:?}");
        }
        let found = extract(
            "Saya cari dulu.\n<tool_call>{\"name\": \"web_search\", \"arguments\": {\"query\": \"x\"}}</tool_call>",
            &known,
        );
        assert_eq!(found.text, "Saya cari dulu.");
    }

    #[test]
    fn broken_arguments_are_repaired_or_kept() {
        let (_, args) = one("<tool_call>{\"name\": \"read_file\", \"arguments\": {\"path\": \"a.py\",}}</tool_call>");
        assert_eq!(args, r#"{"path": "a.py"}"#);
        let (_, args) = one("[TOOL_CALLS]read_file[ARGS]{\"path\": \"a.py\"");
        assert_eq!(args, r#"{"_raw": "{\"path\": \"a.py\""}"#);
        let (_, args) = one("<function=read_file>{\"path\": \"a.py</function>");
        assert_eq!(args, r#"{"_raw": "{\"path\": \"a.py"}"#);
    }

    #[test]
    fn ported_formats_win() {
        let found = extract(
            "```tool:read_file\n{\"path\": \"x\"}\n```\n<tool_call>{\"name\": \"web_search\"}</tool_call>",
            &[],
        );
        assert_eq!(names(&found), vec![("read_file".into(), r#"{"path": "x"}"#.into())]);
        assert_eq!(found.calls[0].id, "call_md_1");
    }
}
