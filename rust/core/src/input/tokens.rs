//! Port of input/generate_efficient_token/token_counter.py: tokens of a text and of a message list.
//!
//! Texts are counted with OpenAI's cl100k_base encoding, as tiktoken did. A text holding one of the
//! encoding's special tokens (tiktoken refused those) is estimated from its length instead, with the
//! characters-per-token ratio of the model family.

use std::collections::HashMap;
use std::hash::{DefaultHasher, Hash, Hasher};
use std::sync::{Mutex, OnceLock};
use tiktoken_rs::CoreBPE;

const SPECIAL: [&str; 5] = ["<|endoftext|>", "<|fim_prefix|>", "<|fim_middle|>", "<|fim_suffix|>", "<|endofprompt|>"];
/// Characters per token by model family, looked up in this order.
const RATIOS: [(&str, f64); 5] =
    [("openai", 4.0), ("claude", 3.5), ("gemini", 4.0), ("deepseek", 3.8), ("default", 4.0)];
/// <im_start>, role, \n, <im_end> around every message.
pub const PER_MESSAGE: i64 = 4;
/// Priming tokens at the end of a request.
pub const PRIMING: i64 = 2;
/// What an image block is counted as.
pub const IMAGE: i64 = 85;

fn encoder() -> Option<&'static CoreBPE> {
    static BPE: OnceLock<Option<CoreBPE>> = OnceLock::new();
    BPE.get_or_init(|| tiktoken_rs::cl100k_base().ok()).as_ref()
}

/// Counted texts, by hash and length: the history is counted again on every turn and is mostly the
/// same. Emptied when it reaches this many entries.
pub const REMEMBER: usize = 8192;

fn remembered() -> &'static Mutex<HashMap<(u64, usize), Counted>> {
    static SEEN: OnceLock<Mutex<HashMap<(u64, usize), Counted>>> = OnceLock::new();
    SEEN.get_or_init(|| Mutex::new(HashMap::new()))
}

/// Characters per token for a model id.
pub fn ratio(model: &str) -> f64 {
    let lowered = model.to_lowercase();
    RATIOS.iter().find(|(family, _)| lowered.contains(family)).map_or(4.0, |&(_, r)| r)
}

/// What counting a text found, before the model is known: its tokens, or (a text holding a special
/// token) its characters, which the model's ratio turns into an estimate.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Counted {
    Tokens(i64),
    Chars(usize),
}

impl Counted {
    pub fn tokens(self, model: &str) -> i64 {
        match self {
            Counted::Tokens(n) => n,
            Counted::Chars(chars) => ((chars as f64 / ratio(model)) as i64).max(1),
        }
    }
}

/// Count `text` without looking in the cache: for callers that keep their own (the Python binding
/// keys by the str's stored hash, which costs nothing).
pub fn measure_fresh(text: &str) -> Counted {
    if text.is_empty() {
        return Counted::Tokens(0);
    }
    match encoder() {
        Some(bpe) if !SPECIAL.iter().any(|s| text.contains(s)) => {
            Counted::Tokens(bpe.encode_ordinary(text).len() as i64)
        }
        _ => Counted::Chars(text.chars().count()),
    }
}

/// Count `text`, remembering the answer by hash and length.
pub fn measure(text: &str) -> Counted {
    if text.is_empty() {
        return Counted::Tokens(0);
    }
    let mut hasher = DefaultHasher::new();
    text.hash(&mut hasher);
    let key = (hasher.finish(), text.len());
    if let Some(&n) = remembered().lock().unwrap_or_else(|e| e.into_inner()).get(&key) {
        return n;
    }
    let counted = measure_fresh(text);
    let mut seen = remembered().lock().unwrap_or_else(|e| e.into_inner());
    if seen.len() >= REMEMBER {
        seen.clear();
    }
    seen.insert(key, counted);
    counted
}

/// Tokens in `text`.
pub fn count(text: &str, model: &str) -> i64 {
    measure(text).tokens(model)
}

/// One block of a list content.
#[derive(Clone, Debug, Default)]
pub struct Block {
    /// Its "text", when that is a non-empty string.
    pub text: Option<String>,
    /// Its "type" is "image_url".
    pub image: bool,
}

#[derive(Clone, Debug, Default)]
pub enum Content {
    Text(String),
    Blocks(Vec<Block>),
    /// Missing, None, or anything else: counts nothing.
    #[default]
    Other,
}

/// The parts of an API message that are counted or ranked.
#[derive(Clone, Debug, Default)]
pub struct Message {
    pub role: Option<String>,
    pub content: Content,
    /// The name and arguments of each tool call, in order.
    pub tool_texts: Vec<String>,
}

impl Message {
    pub fn text(role: &str, content: &str) -> Self {
        Message { role: Some(role.into()), content: Content::Text(content.into()), tool_texts: Vec::new() }
    }

    /// Tokens of this message without the request's priming tokens.
    pub fn cost(&self, model: &str) -> i64 {
        let mut total = PER_MESSAGE;
        match &self.content {
            Content::Text(text) => total += count(text, model),
            Content::Blocks(blocks) => {
                for block in blocks {
                    if let Some(text) = &block.text {
                        total += count(text, model);
                    }
                    if block.image {
                        total += IMAGE;
                    }
                }
            }
            Content::Other => {}
        }
        total + self.tool_texts.iter().map(|t| count(t, model)).sum::<i64>()
    }
}

/// Tokens of a whole request.
pub fn count_messages(messages: &[Message], model: &str) -> i64 {
    messages.iter().map(|m| m.cost(model)).sum::<i64>() + PRIMING
}

/// Message costs computed once, for code that weighs many subsets of the same list.
pub fn costs(messages: &[Message], model: &str) -> Vec<i64> {
    messages.iter().map(|m| m.cost(model)).collect()
}

/// Tokens of system prompt + history + user input as one request.
pub fn count_conversation(system: &str, history: &[Message], user: &str, model: &str) -> i64 {
    let mut total = PRIMING + history.iter().map(|m| m.cost(model)).sum::<i64>();
    if !system.is_empty() {
        total += Message::text("system", system).cost(model);
    }
    if !user.is_empty() {
        total += Message::text("user", user).cost(model);
    }
    total
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn counts_like_tiktoken() {
        assert_eq!(count("", ""), 0);
        assert_eq!(count("hello world", ""), 2);
        // A special token is estimated from the length: 25 characters / 3.5 for a claude model.
        assert_eq!(count("say <|endoftext|> please.", "claude-x"), 7);
        assert_eq!(ratio("DeepSeek-V3"), 3.8);
        assert_eq!(count_messages(&[Message::text("user", "hello world")], ""), 8);
    }
}
