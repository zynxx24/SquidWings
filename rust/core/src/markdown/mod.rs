//! markdown-it-py 4.3.0 (a port of markdown-it 14.1.0) with the "commonmark" preset plus tables and
//! strikethrough, the only parser SquidWings used, ported rule by rule so that every token (type, tag,
//! nesting, attrs, map, level, children, content, markup, info, block, hidden) and every rendered page is
//! the one Python made. The source is held as characters, so every position is Python's string index.
//!
//! Options that the preset leaves off (linkify, typographer, alerts, task lists, stored labels, inline
//! definitions) are not ported; `html` is the one switch the callers set, and `breaks` only changes the
//! HTML renderer.

mod block;
mod common;
pub mod compact;
mod inline;
mod render;
mod tables;
mod url;

use rayon::prelude::*;
pub use render::render_html;
use std::collections::HashMap;

/// From this much inline text (in bytes) on, the inline tokens are parsed on every core: each one is
/// parsed on its own once the block rules have read the link references, as in markdown-it. Below it,
/// waking the threads costs about what it saves when calls come now and then, as they do in the app
/// (measured: docs/RUST_MIGRATION.md).
pub(crate) const PARALLEL_FROM_BYTES: usize = 32_000;

thread_local! {
    /// The characters of the inline token being parsed, reused from one token to the next.
    static CHARS: std::cell::RefCell<Vec<char>> = const { std::cell::RefCell::new(Vec::new()) };
}

/// Room kept in `CHARS` after a token: a huge paragraph's buffer is given back.
const KEEP_CHARS: usize = 1 << 16;

/// An attribute value: text, or the number of an ordered list's first item.
#[derive(Clone, Debug, PartialEq)]
pub enum Attr {
    Text(String),
    Int(i64),
}

impl Attr {
    /// `str(value)`.
    pub fn text(&self) -> String {
        match self {
            Attr::Text(s) => s.clone(),
            Attr::Int(n) => n.to_string(),
        }
    }
}

/// markdown-it's `Token`.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Token {
    pub kind: &'static str,
    pub tag: &'static str,
    pub nesting: i8,
    pub attrs: Vec<(&'static str, Attr)>,
    pub map: Option<[usize; 2]>,
    pub level: i64,
    pub children: Option<Vec<Token>>,
    pub content: String,
    pub markup: String,
    pub info: String,
    pub block: bool,
    pub hidden: bool,
}

impl Token {
    fn new(kind: &'static str, tag: &'static str, nesting: i8) -> Token {
        Token { kind, tag, nesting, ..Token::default() }
    }

    /// `attrGet`.
    pub fn attr(&self, name: &str) -> Option<&Attr> {
        self.attrs.iter().find(|(k, _)| *k == name).map(|(_, v)| v)
    }

    /// `attrSet`: replaced in place, or added at the end.
    pub fn set_attr(&mut self, name: &'static str, value: Attr) {
        match self.attrs.iter_mut().find(|(k, _)| *k == name) {
            Some(slot) => slot.1 = value,
            None => self.attrs.push((name, value)),
        }
    }
}

/// A link reference definition (`env["references"][label]`).
pub(crate) struct Reference {
    href: String,
    title: String,
}

pub(crate) struct Env {
    references: Option<HashMap<String, Reference>>,
}

pub(crate) const MAX_NESTING: i64 = 20;

/// `MarkdownIt("commonmark", {"html": html}).enable(["table", "strikethrough"]).parse(src)`.
pub fn parse(src: &str, html: bool) -> Vec<Token> {
    // core rule "normalize", straight into characters
    let mut chars = src.chars().peekable();
    let mut src: Vec<char> = Vec::with_capacity(src.len());
    while let Some(c) = chars.next() {
        match c {
            '\r' => {
                if chars.peek() == Some(&'\n') {
                    chars.next();
                }
                src.push('\n');
            }
            '\0' => src.push('\u{FFFD}'),
            c => src.push(c),
        }
    }
    let mut env = Env { references: None };
    // core rule "block"
    let mut tokens = if src.is_empty() { Vec::new() } else { block::parse(&src, html, &mut env) };
    // core rules "inline" and "text_join", which touch each inline token alone
    let inline_one = |token: &mut Token| {
        if token.kind != "inline" {
            return;
        }
        let mut children = CHARS.with_borrow_mut(|content| {
            content.clear();
            content.extend(token.content.chars());
            let children = inline::parse(content, html, &env);
            if content.capacity() > KEEP_CHARS {
                *content = Vec::new();
            }
            children
        });
        for child in children.iter_mut() {
            if let Some(grand) = child.children.take() {
                child.children = Some(if grand.is_empty() { grand } else { join_text(grand) });
            }
        }
        token.children = Some(join_text(children));
    };
    if inline_bytes(&tokens) >= PARALLEL_FROM_BYTES {
        tokens.par_iter_mut().for_each(inline_one);
    } else {
        tokens.iter_mut().for_each(inline_one);
    }
    tokens
}

/// The length of every inline token's text.
pub(crate) fn inline_bytes(tokens: &[Token]) -> usize {
    tokens.iter().filter(|t| t.kind == "inline").map(|t| t.content.len()).sum()
}

/// `text_join`'s `_join_text_tokens`: escapes and entities become text, and runs of text are one token
/// (the first of the run, holding the run's text), merged in place.
fn join_text(mut tokens: Vec<Token>) -> Vec<Token> {
    for token in tokens.iter_mut() {
        if token.kind == "text_special" {
            token.kind = "text";
        }
    }
    tokens.dedup_by(|next, first| {
        let merge = next.kind == "text" && first.kind == "text";
        if merge {
            first.content.push_str(&next.content);
        }
        merge
    });
    tokens
}

/// `MarkdownIt(...).render(src)` with `xhtmlOut` on (the commonmark preset).
pub fn render(src: &str, html: bool, breaks: bool) -> String {
    render_html(&parse(src, html), breaks)
}
