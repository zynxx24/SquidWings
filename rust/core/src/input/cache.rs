//! Port of input/generate_efficient_token/prompt_cache.py: where to put prompt-cache breakpoints.
//!
//! Providers that cache prompts (Claude, Gemini, GPT families) skip re-reading a marked block. The
//! system messages are marked first, then history from newest to oldest, never the last two turns,
//! at most four marks, and only on content of at least 100 tokens (four characters a token).

const FAMILIES: [&str; 3] = ["claude", "gemini", "gpt"];
pub const MIN_TOKENS: i64 = 100;
pub const MAX_BREAKPOINTS: i64 = 4;

/// What the plan needs to know about one message.
#[derive(Clone, Debug, Default)]
pub struct Slot {
    pub system: bool,
    /// `str(content)` is this many characters long.
    pub repr_len: i64,
    /// The content is truthy.
    pub present: bool,
    /// The content can become content blocks (a string, or a non-empty list).
    pub blockable: bool,
}

pub fn supports(model_id: &str) -> bool {
    let lowered = model_id.to_lowercase();
    FAMILIES.iter().any(|f| lowered.contains(f))
}

/// Indices of the messages whose last content block gets `cache_control`, in the order marked.
pub fn breakpoints(slots: &[Slot], model_id: &str, min_tokens: i64, max_breakpoints: i64) -> Vec<usize> {
    let mut marked = Vec::new();
    if slots.is_empty() || !supports(model_id) {
        return marked;
    }
    let worth = |slot: &Slot| slot.repr_len.div_euclid(4) >= min_tokens && slot.blockable;
    for (i, slot) in slots.iter().enumerate() {
        if marked.len() as i64 >= max_breakpoints {
            break;
        }
        if slot.system && worth(slot) {
            marked.push(i);
        }
    }
    let history: Vec<usize> = (0..slots.len()).filter(|&i| !slots[i].system).collect();
    let older = if history.len() > 2 { &history[..history.len() - 2] } else { &[][..] };
    for &i in older.iter().rev() {
        if marked.len() as i64 >= max_breakpoints {
            break;
        }
        if slots[i].present && worth(&slots[i]) {
            marked.push(i);
        }
    }
    marked
}

#[cfg(test)]
mod tests {
    use super::*;

    fn slot(system: bool, chars: i64) -> Slot {
        Slot { system, repr_len: chars, present: chars > 0, blockable: true }
    }

    #[test]
    fn system_then_old_history() {
        let slots =
            [slot(true, 800), slot(false, 800), slot(false, 10), slot(false, 900), slot(false, 900), slot(false, 900)];
        assert_eq!(breakpoints(&slots, "claude-sonnet", MIN_TOKENS, MAX_BREAKPOINTS), [0, 3, 1]);
        assert!(breakpoints(&slots, "deepseek-chat", MIN_TOKENS, MAX_BREAKPOINTS).is_empty());
        assert_eq!(breakpoints(&slots, "gpt-5", MIN_TOKENS, 2), [0, 3]);
    }
}
