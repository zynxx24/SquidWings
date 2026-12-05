//! JSON as models write it, read anyway: the arguments of a tool call and any JSON a model hands over.
//!
//! Cheap models get the syntax wrong in a handful of ways: a code fence or a sentence around the object,
//! a trailing comma, Python's quotes and `True`/`None`, keys without quotes, comments, a newline typed
//! inside a string instead of `\n`, a Windows path with single backslashes, a missing comma between two
//! fields, the object sent again as a JSON string. Each is read the way the model meant it and named in
//! the answer's `fixes`, so a tool can say what it changed.
//!
//! What is never guessed: JSON that stops before it is closed. That is a reply cut off by the output
//! limit, and closing it would write half a file as if it were whole, so it is refused with a message
//! that says so (`Problem::Cut`).
//!
//! brain/harness/guards.py `repair_json_arguments` ported for text (tests/eval_data/repair_golden.json.gz):
//! every object the Python code read, this reads to the same value. Where Python's answer was a mistake
//! this one differs on purpose, and only there: Python removed `,}` and `, ]` inside strings as well,
//! read `\x41` and other escapes that are not JSON's as Python escapes (a regex or Windows path in a
//! file then changed), and kept `\ud83d\ude00` as two lone surrogates; here the string keeps its
//! characters, those escapes stay as written, and a surrogate pair is one character, as JSON says.

use crate::json::{Json, py_str};
use crate::pyre::Regex;
use crate::pytext;
use std::collections::HashMap;
use std::sync::OnceLock;

/// Deeper nesting is refused rather than read: a tool's arguments are never this deep, and the reader
/// recurses, so the limit keeps it far from the end of a thread's stack.
pub const MAX_DEPTH: usize = 256;
/// Python's limit on the digits of an int read from text.
const MAX_INT_DIGITS: usize = 4300;

/// Something that was wrong and was read the way the model meant it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Fix {
    CodeFence,
    TextAround,
    StringInString,
    MissingBraces,
    TrailingComma,
    MissingComma,
    SingleQuotes,
    SmartQuotes,
    TripleQuotes,
    JoinedStrings,
    BareKeys,
    PythonLiterals,
    Comments,
    RawControl,
    LooseEscape,
    InnerQuotes,
    NumberFormat,
    Tuple,
}

impl Fix {
    pub fn name(self) -> &'static str {
        match self {
            Fix::CodeFence => "code_fence",
            Fix::TextAround => "text_around",
            Fix::StringInString => "string_in_string",
            Fix::MissingBraces => "missing_braces",
            Fix::TrailingComma => "trailing_comma",
            Fix::MissingComma => "missing_comma",
            Fix::SingleQuotes => "single_quotes",
            Fix::SmartQuotes => "smart_quotes",
            Fix::TripleQuotes => "triple_quotes",
            Fix::JoinedStrings => "joined_strings",
            Fix::BareKeys => "bare_keys",
            Fix::PythonLiterals => "python_literals",
            Fix::Comments => "comments",
            Fix::RawControl => "raw_control_characters",
            Fix::LooseEscape => "loose_escapes",
            Fix::InnerQuotes => "unescaped_quotes",
            Fix::NumberFormat => "number_format",
            Fix::Tuple => "tuple_as_list",
        }
    }
}

/// Why the text could not be read. `message` says it in words a model can act on.
#[derive(Clone, Debug, PartialEq)]
pub enum Problem {
    /// No `{` at all (arguments) or no JSON value (anything).
    Nothing,
    /// The text ends inside a string, object or list: a reply cut off by the output limit.
    Cut { at: usize },
    /// Something that is not JSON at character `at`.
    Invalid { at: usize, found: char, expected: &'static str },
    /// Two objects where one was expected.
    Many,
    /// Nested deeper than MAX_DEPTH.
    Deep,
}

impl Problem {
    pub fn message(&self, text: &str) -> String {
        match self {
            Problem::Nothing => {
                "no JSON object found; send the arguments as one object, for example {\"path\": \"app/x.php\"}".into()
            }
            Problem::Cut { at } => format!(
                "the JSON stops at character {at} before it is closed, so the reply was probably cut off by the \
                 output limit. Nothing was guessed. Send shorter arguments, for example a long file in several \
                 smaller writes."
            ),
            Problem::Invalid { at, found, expected } => {
                let (line, column) = line_column(text, *at);
                format!("unexpected {found:?} at line {line}, column {column} (character {at}); expected {expected}")
            }
            Problem::Many => "more than one JSON object; send one object per tool call".into(),
            Problem::Deep => format!("the JSON is nested deeper than {MAX_DEPTH} levels"),
        }
    }
}

/// 1-based line and column of character `at`.
fn line_column(text: &str, at: usize) -> (usize, usize) {
    let mut line = 1;
    let mut column = 1;
    for c in text.chars().take(at) {
        if c == '\n' {
            line += 1;
            column = 1;
        } else {
            column += 1;
        }
    }
    (line, column)
}

pub type Read = Result<(Json, Vec<Fix>), Problem>;

fn fence() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^```[a-zA-Z]*\s*|\s*```$", 0).expect("fence pattern"))
}

/// The text without a code fence around it, stripped, as guards.py cut it.
fn unfenced(raw: &str, fixes: &mut Vec<Fix>) -> String {
    let stripped = pytext::strip(raw);
    if !stripped.contains("```") {
        return stripped.to_string();
    }
    let cut = fence().sub_with(stripped, 0, |_, _| String::new());
    if cut != stripped {
        note(fixes, Fix::CodeFence);
    }
    pytext::strip(&cut).to_string()
}

fn note(fixes: &mut Vec<Fix>, fix: Fix) {
    if !fixes.contains(&fix) {
        fixes.push(fix);
    }
}

/// A tool call's arguments: one object. An empty text is no arguments (`{}`).
pub fn arguments(raw: &str) -> Read {
    let mut fixes = Vec::new();
    let mut text = unfenced(raw, &mut fixes);
    // The object sent as a JSON string inside the JSON (`"{\"path\": ...}"`), possibly more than once.
    for _ in 0..8 {
        if !text.starts_with('"') {
            break;
        }
        let chars: Vec<char> = text.chars().collect();
        match strict_string(&chars) {
            Some(inner) => {
                note(&mut fixes, Fix::StringInString);
                text = unfenced(&inner, &mut fixes);
            }
            None => break,
        }
    }
    if text.is_empty() {
        return Ok((Json::Dict(Vec::new()), fixes));
    }
    let chars: Vec<char> = text.chars().collect();
    // Only the first `{`: a later one is usually inside the first object, and an inner object read as the
    // whole would be a wrong call made with confidence.
    let Some(start) = chars.iter().position(|c| *c == '{') else {
        return bare_members(&chars, fixes);
    };
    let mut parser = Parser { s: &chars, fixes, depth: 0 };
    let (value, end) = parser.value(start)?;
    let rest = &chars[end..];
    // Python read up to the last `}`: another object after this one made it fail.
    if let Some(open) = rest.iter().position(|c| *c == '{')
        && rest[open..].contains(&'}')
    {
        return Err(Problem::Many);
    }
    if start > 0 || rest.iter().any(|c| !pytext::is_space(*c)) {
        parser.fix(Fix::TextAround);
    }
    Ok((value, parser.fixes))
}

/// `"path": "x", "line": 3` with the braces left out.
fn bare_members(chars: &[char], fixes: Vec<Fix>) -> Read {
    let mut parser = Parser { s: chars, fixes, depth: 0 };
    let start = parser.skip(0);
    let looks_like_member = match chars.get(start) {
        Some('"' | '\'') => true,
        Some(c) if is_name_start(*c) => {
            let mut i = start;
            while chars.get(i).is_some_and(|c| is_name_char(*c)) {
                i += 1;
            }
            let colon = parser.skip(i);
            parser.at(colon) == Some(':')
        }
        _ => false,
    };
    if !looks_like_member {
        return Err(Problem::Nothing);
    }
    let (items, end) = parser.members(start, None)?;
    let end = parser.skip(end);
    if end < chars.len() {
        return Err(Problem::Invalid { at: end, found: chars[end], expected: "',' or the end" });
    }
    note(&mut parser.fixes, Fix::MissingBraces);
    Ok((Json::Dict(items), parser.fixes))
}

/// Any JSON value a model wrote, with text around it allowed.
pub fn value(raw: &str) -> Read {
    let mut fixes = Vec::new();
    let text = unfenced(raw, &mut fixes);
    let chars: Vec<char> = text.chars().collect();
    if chars.is_empty() {
        return Err(Problem::Nothing);
    }
    // The whole text as one value first (a bare number or string is JSON too).
    let mut parser = Parser { s: &chars, fixes: fixes.clone(), depth: 0 };
    let begin = parser.skip(0);
    let first_try = parser.value(begin).and_then(|(found, end)| {
        let end = parser.skip(end);
        if end == chars.len() {
            Ok(found)
        } else {
            Err(Problem::Invalid { at: end, found: chars[end], expected: "the end of the JSON" })
        }
    });
    match first_try {
        Ok(found) => return Ok((found, parser.fixes)),
        Err(problem @ (Problem::Deep | Problem::Cut { .. }))
            if chars.first().is_some_and(|c| matches!(c, '{' | '[')) =>
        {
            return Err(problem);
        }
        Err(_) => {}
    }
    // Otherwise the first object or list in the text (only the first, as for arguments).
    let Some(start) = chars.iter().position(|c| matches!(c, '{' | '[')) else {
        return Err(Problem::Nothing);
    };
    let mut parser = Parser { s: &chars, fixes, depth: 0 };
    let (found, end) = parser.value(start)?;
    if start > 0 || chars[end..].iter().any(|c| !pytext::is_space(*c)) {
        parser.fix(Fix::TextAround);
    }
    Ok((found, parser.fixes))
}

/// The whole text as one JSON string (`json.loads` rules), or None.
fn strict_string(chars: &[char]) -> Option<String> {
    let mut out = String::new();
    let mut i = 1;
    loop {
        let c = *chars.get(i)?;
        match c {
            '"' => return (i + 1 == chars.len()).then_some(out),
            '\\' => {
                let e = *chars.get(i + 1)?;
                i += 2;
                match e {
                    '"' | '\\' | '/' => out.push(e),
                    'b' => out.push('\u{8}'),
                    'f' => out.push('\u{c}'),
                    'n' => out.push('\n'),
                    'r' => out.push('\r'),
                    't' => out.push('\t'),
                    'u' => {
                        let (c, used) = unicode_escape(chars, i)?;
                        out.push(c);
                        i += used;
                    }
                    _ => return None,
                }
            }
            c if (c as u32) < 0x20 => return None,
            c => {
                out.push(c);
                i += 1;
            }
        }
    }
}

fn hex4(chars: &[char], i: usize) -> Option<u32> {
    let mut value = 0;
    for k in 0..4 {
        value = value * 16 + chars.get(i + k)?.to_digit(16)?;
    }
    Some(value)
}

/// The character of `\uXXXX` whose hex starts at `i`, joined with a following `\uXXXX` low surrogate, and
/// the characters used after the `u`. A lone surrogate becomes U+FFFD (Rust text cannot hold one).
fn unicode_escape(chars: &[char], i: usize) -> Option<(char, usize)> {
    let high = hex4(chars, i)?;
    if (0xD800..0xDC00).contains(&high)
        && chars.get(i + 4) == Some(&'\\')
        && chars.get(i + 5) == Some(&'u')
        && let Some(low) = hex4(chars, i + 6)
        && (0xDC00..0xE000).contains(&low)
    {
        let joined = 0x10000 + ((high - 0xD800) << 10) + (low - 0xDC00);
        return Some((char::from_u32(joined).unwrap_or('\u{FFFD}'), 10));
    }
    Some((char::from_u32(high).unwrap_or('\u{FFFD}'), 4))
}

fn is_name_start(c: char) -> bool {
    c == '_' || c == '$' || c.is_alphabetic()
}

fn is_name_char(c: char) -> bool {
    is_name_start(c) || c.is_alphanumeric() || c == '-'
}

fn is_quote(c: char) -> bool {
    matches!(c, '"' | '\'' | '\u{201C}' | '\u{201D}')
}

struct Parser<'a> {
    s: &'a [char],
    fixes: Vec<Fix>,
    depth: usize,
}

type Step<T> = Result<(T, usize), Problem>;

impl Parser<'_> {
    fn at(&self, i: usize) -> Option<char> {
        self.s.get(i).copied()
    }

    fn fix(&mut self, fix: Fix) {
        note(&mut self.fixes, fix);
    }

    fn invalid(&self, at: usize, expected: &'static str) -> Problem {
        match self.at(at) {
            Some(found) => Problem::Invalid { at, found, expected },
            None => Problem::Cut { at },
        }
    }

    /// Past whitespace and comments (`#`, `//`, `/* */`).
    fn skip(&mut self, mut i: usize) -> usize {
        loop {
            match self.at(i) {
                Some(c) if pytext::is_space(c) => i += 1,
                Some('#') => {
                    self.fix(Fix::Comments);
                    while self.at(i).is_some_and(|c| c != '\n') {
                        i += 1;
                    }
                }
                Some('/') if self.at(i + 1) == Some('/') => {
                    self.fix(Fix::Comments);
                    while self.at(i).is_some_and(|c| c != '\n') {
                        i += 1;
                    }
                }
                Some('/') if self.at(i + 1) == Some('*') => {
                    self.fix(Fix::Comments);
                    i += 2;
                    while i < self.s.len() && !(self.at(i) == Some('*') && self.at(i + 1) == Some('/')) {
                        i += 1;
                    }
                    i = (i + 2).min(self.s.len());
                }
                _ => return i,
            }
        }
    }

    fn enter(&mut self) -> Result<(), Problem> {
        self.depth += 1;
        if self.depth > MAX_DEPTH { Err(Problem::Deep) } else { Ok(()) }
    }

    fn value(&mut self, i: usize) -> Step<Json> {
        match self.at(i) {
            None => Err(Problem::Cut { at: i }),
            Some('{') => {
                self.enter()?;
                let (items, end) = self.members(i + 1, Some('}'))?;
                self.depth -= 1;
                Ok((Json::Dict(items), end))
            }
            Some('[') => {
                self.enter()?;
                let (items, end, _) = self.items(i + 1, ']')?;
                self.depth -= 1;
                Ok((Json::List(items), end))
            }
            Some('(') => {
                self.enter()?;
                let (mut items, end, commas) = self.items(i + 1, ')')?;
                self.depth -= 1;
                // `(x)` is x itself; `(x,)` and `()` are tuples, which JSON writes as lists.
                if items.len() == 1 && commas == 0 {
                    return Ok((items.pop().expect("one item"), end));
                }
                self.fix(Fix::Tuple);
                Ok((Json::List(items), end))
            }
            Some(c) if is_quote(c) => self.strings(i, false).map(|(s, end)| (Json::Str(s), end)),
            Some(c) if c.is_ascii_digit() || matches!(c, '-' | '+' | '.') => self.number(i),
            Some(c) if is_name_start(c) => self.word(i),
            Some(_) => Err(self.invalid(i, "a value")),
        }
    }

    fn word(&mut self, i: usize) -> Step<Json> {
        let mut end = i;
        while self.at(end).is_some_and(is_name_char) {
            end += 1;
        }
        let word: String = self.s[i..end].iter().collect();
        let value = match word.as_str() {
            "true" => Json::Bool(true),
            "false" => Json::Bool(false),
            "null" => Json::Null,
            "NaN" => Json::Float(f64::NAN),
            "Infinity" => Json::Float(f64::INFINITY),
            "True" | "False" | "None" => {
                self.fix(Fix::PythonLiterals);
                match word.as_str() {
                    "True" => Json::Bool(true),
                    "False" => Json::Bool(false),
                    _ => Json::Null,
                }
            }
            _ => return Err(Problem::Invalid { at: i, found: self.s[i], expected: "a value" }),
        };
        Ok((value, end))
    }

    /// `{` already read: the fields up to `close` (None: up to the end of the text), and the index after it.
    fn members(&mut self, start: usize, close: Option<char>) -> Step<Vec<(String, Json)>> {
        let mut items: Vec<(String, Json)> = Vec::new();
        let mut places: HashMap<String, usize> = HashMap::new();
        let mut i = self.skip(start);
        let mut after_comma = false;
        loop {
            match self.at(i) {
                None if close.is_none() => {
                    if after_comma {
                        self.fix(Fix::TrailingComma);
                    }
                    return Ok((items, i));
                }
                None => return Err(Problem::Cut { at: i }),
                Some(c) if Some(c) == close => {
                    if after_comma {
                        self.fix(Fix::TrailingComma);
                    }
                    return Ok((items, i + 1));
                }
                Some(_) if !items.is_empty() && !after_comma => {
                    // A key straight after a value: the comma between them was left out.
                    if !self.at(i).is_some_and(|c| is_quote(c) || is_name_start(c)) {
                        return Err(self.invalid(i, "',' or '}'"));
                    }
                    self.fix(Fix::MissingComma);
                }
                Some(_) => {}
            }
            let (key, next) = self.key(i)?;
            let colon = self.skip(next);
            if self.at(colon) != Some(':') {
                return Err(self.invalid(colon, "':' after the key"));
            }
            let at = self.skip(colon + 1);
            let (value, end) = self.value(at)?;
            // The last of two equal keys wins, in the first one's place (Python's dict).
            match places.get(&key) {
                Some(&slot) => items[slot].1 = value,
                None => {
                    places.insert(key.clone(), items.len());
                    items.push((key, value));
                }
            }
            i = self.skip(end);
            after_comma = self.at(i) == Some(',');
            if after_comma {
                i = self.skip(i + 1);
            }
        }
    }

    fn key(&mut self, i: usize) -> Step<String> {
        match self.at(i) {
            Some(c) if is_quote(c) => self.strings(i, true),
            Some(c) if c.is_ascii_digit() || c == '-' => {
                let (number, end) = self.number(i)?;
                Ok((py_str(&number), end))
            }
            Some(c) if is_name_start(c) => {
                let mut end = i;
                while self.at(end).is_some_and(is_name_char) {
                    end += 1;
                }
                self.fix(Fix::BareKeys);
                Ok((self.s[i..end].iter().collect(), end))
            }
            _ => Err(self.invalid(i, "a key in quotes")),
        }
    }

    /// The items of a list or tuple up to `close`, the index after it, and how many commas were seen.
    fn items(&mut self, start: usize, close: char) -> Result<(Vec<Json>, usize, usize), Problem> {
        let mut items = Vec::new();
        let mut i = self.skip(start);
        let mut commas = 0;
        let mut after_comma = false;
        loop {
            match self.at(i) {
                None => return Err(Problem::Cut { at: i }),
                Some(c) if c == close => {
                    if after_comma {
                        self.fix(Fix::TrailingComma);
                    }
                    return Ok((items, i + 1, commas));
                }
                Some(_) if !items.is_empty() && !after_comma => {
                    let starts_value = self.at(i).is_some_and(|c| {
                        is_quote(c)
                            || is_name_start(c)
                            || c.is_ascii_digit()
                            || matches!(c, '{' | '[' | '(' | '-' | '+' | '.')
                    });
                    if !starts_value {
                        return Err(self.invalid(i, if close == ']' { "',' or ']'" } else { "',' or ')'" }));
                    }
                    self.fix(Fix::MissingComma);
                }
                Some(_) => {}
            }
            let (value, end) = self.value(i)?;
            items.push(value);
            i = self.skip(end);
            after_comma = self.at(i) == Some(',');
            if after_comma {
                commas += 1;
                i = self.skip(i + 1);
            }
        }
    }

    /// A string and the ones written right after it (`"a" "b"` is `"ab"`, as Python reads it). For a
    /// value inside an object, a following string that is the next key (a `:` after it) is not joined.
    fn strings(&mut self, i: usize, is_key: bool) -> Step<String> {
        let (mut text, mut end) = self.string(i)?;
        loop {
            let next = self.skip(end);
            if !self.at(next).is_some_and(is_quote) {
                return Ok((text, end));
            }
            let (more, after) = self.string(next)?;
            let follower = self.skip(after);
            if !is_key && self.at(follower) == Some(':') {
                return Ok((text, end));
            }
            self.fix(Fix::JoinedStrings);
            text.push_str(&more);
            end = after;
        }
    }

    /// One string literal starting at its quote.
    fn string(&mut self, start: usize) -> Step<String> {
        let open = self.s[start];
        let (closers, triple): (&[char], bool) = match open {
            '"' if self.at(start + 1) == Some('"') && self.at(start + 2) == Some('"') => (&['"'], true),
            '\'' if self.at(start + 1) == Some('\'') && self.at(start + 2) == Some('\'') => (&['\''], true),
            '"' => (&['"'], false),
            '\'' => (&['\''], false),
            _ => (&['\u{201C}', '\u{201D}'], false),
        };
        match open {
            '\'' => self.fix(Fix::SingleQuotes),
            '"' => {}
            _ => self.fix(Fix::SmartQuotes),
        }
        if triple {
            self.fix(Fix::TripleQuotes);
        }
        let mut i = start + if triple { 3 } else { 1 };
        let mut out = String::new();
        // The first quote taken as part of the text: if the string then never ends, that guess was wrong.
        let mut inner_quote = None;
        // Where `\b` and `\f` were read as control characters, and whether the string has a backslash that is
        // no escape: then the model did not escape its backslashes (`C:\Users\budi`), and those two stay text.
        let mut controls: Vec<(usize, char)> = Vec::new();
        let mut loose = false;
        let unescaped = |out: String, controls: &[(usize, char)], loose: bool| {
            if !loose || controls.is_empty() {
                return out;
            }
            let mut fixed = String::with_capacity(out.len() + controls.len());
            let mut at = 0;
            for &(pos, letter) in controls {
                fixed.push_str(&out[at..pos]);
                fixed.push('\\');
                fixed.push(letter);
                at = pos + 1;
            }
            fixed.push_str(&out[at..]);
            fixed
        };
        loop {
            let Some(c) = self.at(i) else {
                return Err(match inner_quote {
                    Some(at) => Problem::Invalid { at, found: open, expected: "',' or '}' after the string" },
                    None => Problem::Cut { at: i },
                });
            };
            if closers.contains(&c) {
                if triple {
                    if self.at(i + 1) == Some(c) && self.at(i + 2) == Some(c) {
                        return Ok((unescaped(out, &controls, loose), i + 3));
                    }
                } else if matches!(open, '"' | '\'') && !self.ends_string(i + 1) {
                    // `"<div class="x">"`: a quote followed by text cannot end the string.
                    self.fix(Fix::InnerQuotes);
                    inner_quote.get_or_insert(i);
                    out.push(c);
                    i += 1;
                    continue;
                } else {
                    return Ok((unescaped(out, &controls, loose), i + 1));
                }
            }
            if c != '\\' {
                if (c as u32) < 0x20 && !triple {
                    self.fix(Fix::RawControl);
                }
                out.push(c);
                i += 1;
                continue;
            }
            let Some(e) = self.at(i + 1) else {
                return Err(Problem::Cut { at: i + 1 });
            };
            i += 2;
            match e {
                '"' | '\\' | '/' | '\'' => out.push(e),
                'b' | 'f' => {
                    controls.push((out.len(), e));
                    out.push(if e == 'b' { '\u{8}' } else { '\u{c}' });
                }
                'n' => out.push('\n'),
                'r' => out.push('\r'),
                't' => out.push('\t'),
                // A backslash at the end of a line continues the string on the next one (Python).
                '\n' => {}
                'u' => match unicode_escape(self.s, i) {
                    Some((c, used)) => {
                        out.push(c);
                        i += used;
                    }
                    None => {
                        self.fix(Fix::LooseEscape);
                        loose = true;
                        out.push_str("\\u");
                    }
                },
                other => {
                    // `C:\path`, `\d+`: not an escape, so the backslash is part of the text.
                    self.fix(Fix::LooseEscape);
                    loose = true;
                    out.push('\\');
                    out.push(other);
                }
            }
        }
    }

    /// Whether what follows a quote at `i - 1` lets it end a string: punctuation that comes after a value
    /// or a key, another string, a comment, or the end. Anything else means the quote is inside the text.
    fn ends_string(&self, mut i: usize) -> bool {
        while self.at(i).is_some_and(pytext::is_space) {
            i += 1;
        }
        match self.at(i) {
            None => true,
            Some(c) if is_quote(c) => true,
            Some(',' | '}' | ']' | ')' | ':' | '#') => true,
            Some('/') => matches!(self.at(i + 1), Some('/' | '*')),
            Some(_) => false,
        }
    }

    fn number(&mut self, start: usize) -> Step<Json> {
        let digit = |p: &Self, i: usize| p.at(i).is_some_and(|c| c.is_ascii_digit());
        let mut i = start;
        let mut negative = false;
        match self.at(i) {
            Some('-') => {
                negative = true;
                i += 1;
            }
            Some('+') => {
                self.fix(Fix::NumberFormat);
                i += 1;
            }
            _ => {}
        }
        if self.at(i) == Some('I') && self.s[i..].starts_with(&['I', 'n', 'f', 'i', 'n', 'i', 't', 'y']) {
            let end = i + 8;
            return Ok((Json::Float(if negative { f64::NEG_INFINITY } else { f64::INFINITY }), end));
        }
        if self.at(i) == Some('0') && matches!(self.at(i + 1), Some('x' | 'X' | 'o' | 'O' | 'b' | 'B')) {
            return self.radix_int(i, negative);
        }
        let mut text = String::from(if negative { "-" } else { "" });
        let mut is_float = false;
        let mut odd = false;
        let digits = |p: &Self, mut i: usize, text: &mut String, odd: &mut bool| {
            while p.at(i).is_some_and(|c| c.is_ascii_digit() || c == '_') {
                if p.at(i) == Some('_') {
                    *odd = true;
                } else {
                    text.push(p.s[i]);
                }
                i += 1;
            }
            i
        };
        let int_start = i;
        i = digits(self, i, &mut text, &mut odd);
        let int_digits = i - int_start;
        if int_digits > 1 && self.at(int_start) == Some('0') {
            odd = true; // leading zeros: JSON and Python both refuse, a model meant the number
        }
        if self.at(i) == Some('.') && (digit(self, i + 1) || int_digits > 0) {
            is_float = true;
            if !digit(self, i + 1) || int_digits == 0 {
                odd = true; // `5.` and `.5`
            }
            text.push('.');
            i = digits(self, i + 1, &mut text, &mut odd);
            if text.ends_with('.') {
                text.push('0');
            }
            if int_digits == 0 {
                text.insert(usize::from(negative), '0');
            }
        } else if int_digits == 0 {
            return Err(self.invalid(i, "a number"));
        }
        if matches!(self.at(i), Some('e' | 'E')) {
            let mut j = i + 1;
            let mut exponent = String::from("e");
            if let Some(sign @ ('-' | '+')) = self.at(j) {
                exponent.push(sign);
                j += 1;
            }
            if digit(self, j) {
                is_float = true;
                i = digits(self, j, &mut exponent, &mut odd);
                text.push_str(&exponent);
            }
        }
        if self.at(i).is_some_and(|c| c.is_alphanumeric() || c == '_') {
            return Err(Problem::Invalid { at: i, found: self.s[i], expected: "a number" });
        }
        if odd {
            self.fix(Fix::NumberFormat);
        }
        if is_float {
            return text.parse::<f64>().map(|f| (Json::Float(f), i)).map_err(|_| Problem::Invalid {
                at: start,
                found: self.s[start],
                expected: "a number",
            });
        }
        if text.trim_start_matches('-').len() > MAX_INT_DIGITS {
            return Err(Problem::Invalid { at: start, found: self.s[start], expected: "a number under 4300 digits" });
        }
        Ok((Json::int(&text), i))
    }

    /// `0x1F`, `0o17`, `0b101`: an int written in another base.
    fn radix_int(&mut self, i: usize, negative: bool) -> Step<Json> {
        let radix = match self.at(i + 1) {
            Some('x' | 'X') => 16,
            Some('o' | 'O') => 8,
            _ => 2,
        };
        let mut j = i + 2;
        let mut value: u128 = 0;
        let mut any = false;
        while let Some(c) = self.at(j) {
            if c == '_' {
                j += 1;
                continue;
            }
            let Some(d) = c.to_digit(radix) else { break };
            value = value
                .checked_mul(u128::from(radix))
                .and_then(|v| v.checked_add(u128::from(d)))
                .ok_or(Problem::Invalid { at: i, found: '0', expected: "a smaller number" })?;
            any = true;
            j += 1;
        }
        if !any || self.at(j).is_some_and(|c| c.is_alphanumeric()) {
            return Err(self.invalid(j, "a number"));
        }
        self.fix(Fix::NumberFormat);
        Ok((Json::int(&format!("{}{value}", if negative { "-" } else { "" })), j))
    }
}

/// One value (Python's literals included) at the start of `chars`, after spaces and comments: the value
/// and the number of characters it took. For text that holds a value and goes on (a call's arguments).
pub fn leading(chars: &[char]) -> Result<(Json, usize), Problem> {
    let mut parser = Parser { s: chars, fixes: Vec::new(), depth: 0 };
    let start = parser.skip(0);
    parser.value(start)
}

/// The value as JSON text: `json.dumps(value, ensure_ascii=False)`, indented when asked.
pub fn dumps(value: &Json, indent: Option<usize>) -> String {
    crate::json::dumps(value, indent)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn obj(text: &str) -> (String, Vec<&'static str>) {
        let (value, fixes) = arguments(text).unwrap_or_else(|p| panic!("{text:?}: {}", p.message(text)));
        (dumps(&value, None), fixes.iter().map(|f| f.name()).collect())
    }

    #[test]
    fn reads_what_models_write() {
        assert_eq!(obj(r#"{"path": "a.py",}"#), (r#"{"path": "a.py"}"#.into(), vec!["trailing_comma"]));
        assert_eq!(obj("```json\n{'a': True, 'b': None}\n```").0, r#"{"a": true, "b": null}"#);
        assert_eq!(obj("{path: \"x\", line: 3}").0, r#"{"path": "x", "line": 3}"#);
        assert_eq!(obj("{\"content\": \"a\nb\"}").0, r#"{"content": "a\nb"}"#);
        assert_eq!(obj(r#"{"path": "C:\Users\x.txt"}"#).0, r#"{"path": "C:\\Users\\x.txt"}"#);
        assert_eq!(obj(r#"{"path": "C:\Users\budi\file.txt"}"#).0, r#"{"path": "C:\\Users\\budi\\file.txt"}"#);
        assert_eq!(obj(r#"{"a": "\b\f"}"#).0, r#"{"a": "\b\f"}"#, "valid JSON keeps its meaning");
        assert_eq!(obj("{\"a\": 1\n \"b\": 2}").0, r#"{"a": 1, "b": 2}"#);
        assert_eq!(obj(r#""{\"a\": 1}""#).0, r#"{"a": 1}"#);
        assert_eq!(obj("Sure! {\"a\": 1} done").1, vec!["text_around"]);
        assert_eq!(obj(r#""path": "x", "n": 2"#).0, r#"{"path": "x", "n": 2}"#);
        assert_eq!(obj("{\"a\": 1, // why\n \"b\": [1, 2,]}").0, r#"{"a": 1, "b": [1, 2]}"#);
        assert_eq!(obj("{'a': 'x' 'y', 'b': (1, 2), 'c': (3)}").0, r#"{"a": "xy", "b": [1, 2], "c": 3}"#);
        assert_eq!(
            obj("{\"a\": +5, \"b\": .5, \"c\": 0x1F, \"d\": 1_000}").0,
            r#"{"a": 5, "b": 0.5, "c": 31, "d": 1000}"#
        );
        assert_eq!(obj("{\u{201C}a\u{201D}: \u{201C}b\u{201D}}").0, r#"{"a": "b"}"#);
        assert_eq!(obj(r#"{"a": "\ud83d\ude00", "a": 2}"#).0, r#"{"a": 2}"#);
        assert_eq!(obj("").0, "{}");
        assert_eq!(obj(r#"{"content": "<div class="x">hi</div>"}"#).0, r#"{"content": "<div class=\"x\">hi</div>"}"#);
        assert_eq!(obj("{'msg': 'don't stop'}").0, r#"{"msg": "don't stop"}"#);
    }

    #[test]
    fn never_closes_what_was_cut_off() {
        for text in [r#"{"path": "a.py", "content": "def f():\n    return"#, r#"{"a": [1, 2"#, "{\"a\": "] {
            assert!(matches!(arguments(text), Err(Problem::Cut { .. })), "{text:?}");
        }
        assert!(arguments(r#"{"a": 1} and {"b": 2}"#) == Err(Problem::Many));
        assert!(matches!(arguments("{\"a\": 1 2}"), Err(Problem::Invalid { .. })));
        // A quote guessed to be text, then no end: reported where the guess was made, not as cut off.
        assert!(matches!(arguments(r#"{"a": "x" b: 1}"#), Err(Problem::Invalid { .. })));
        let deep = "[".repeat(300) + &"]".repeat(300);
        assert_eq!(value(&deep), Err(Problem::Deep));
    }
}
