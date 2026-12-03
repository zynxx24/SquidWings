//! Port of input/generate_efficient_token/token_optimizer.py: fit a message list into a token budget.
//!
//! First the oldest history goes (the system message and the last `preserve_last_n` stay); if that is
//! not enough, every text over 2,000 tokens is cut to about 2,000 tokens. The answer is a plan of which
//! messages stay and which get a shorter text, so the caller keeps its own message objects.

use super::tokens::{self, Content, Message};

pub const MAX_MESSAGE_TOKENS: i64 = 2000;
pub const TRUNCATED: &str = "\n\n[... truncated ...]";

#[derive(Clone, Debug, PartialEq)]
pub enum Plan {
    /// Everything fits: the list as it is.
    Unchanged,
    /// The messages at these indices, in this order, some with a shorter text.
    Keep(Vec<(usize, Option<String>)>),
}

/// Python's `rest[-n:]` and `rest[:-n]` for a list of `len` items, as index ranges.
fn tail_and_middle(len: usize, n: i64) -> (std::ops::Range<usize>, std::ops::Range<usize>) {
    let cut = if n == 0 {
        0 // rest[-0:] is the whole list and rest[:-0] is empty
    } else if n > 0 {
        len.saturating_sub(n as usize)
    } else {
        (n.unsigned_abs() as usize).min(len)
    };
    if n == 0 { (0..len, 0..0) } else { (cut..len, 0..cut) }
}

/// The messages that survive dropping old history, as indices into `messages`.
fn truncate_old(messages: &[Message], costs: &[i64], max_tokens: i64, preserve_last_n: i64) -> Vec<usize> {
    let all: Vec<usize> = (0..messages.len()).collect();
    if preserve_last_n >= 0 && messages.len() as i64 <= preserve_last_n + 1 {
        return all;
    }
    let has_system = messages.first().is_some_and(|m| m.role.as_deref() == Some("system"));
    let (system, rest): (Vec<usize>, Vec<usize>) =
        if has_system { (vec![0], all[1..].to_vec()) } else { (Vec::new(), all) };
    let (tail_range, middle_range) = tail_and_middle(rest.len(), preserve_last_n);
    let tail = &rest[tail_range];
    let mut middle = rest[middle_range].to_vec();
    let fixed: i64 = tokens::PRIMING + system.iter().chain(tail).map(|&i| costs[i]).sum::<i64>();
    let mut middle_cost: i64 = middle.iter().map(|&i| costs[i]).sum();
    let mut start = 0;
    while start < middle.len() {
        if fixed + middle_cost <= max_tokens {
            break;
        }
        middle_cost -= costs[middle[start]];
        start += 1;
    }
    middle.drain(..start);
    system.into_iter().chain(middle).chain(tail.iter().copied()).collect()
}

/// A text cut to about `MAX_MESSAGE_TOKENS` tokens, or None when it is short enough.
fn trimmed(text: &str, model: &str) -> Option<String> {
    let used = tokens::count(text, model);
    if used <= MAX_MESSAGE_TOKENS {
        return None;
    }
    let keep = (text.chars().count() as f64 * (MAX_MESSAGE_TOKENS as f64 / used as f64)) as usize;
    let mut out: String = text.chars().take(keep).collect();
    out.push_str(TRUNCATED);
    Some(out)
}

pub fn optimize(messages: &[Message], max_tokens: i64, model: &str, preserve_last_n: i64) -> Plan {
    let costs = tokens::costs(messages, model);
    let total = |indices: &[usize]| tokens::PRIMING + indices.iter().map(|&i| costs[i]).sum::<i64>();
    let all: Vec<usize> = (0..messages.len()).collect();
    if total(&all) <= max_tokens {
        return Plan::Unchanged;
    }
    let kept = truncate_old(messages, &costs, max_tokens, preserve_last_n);
    if total(&kept) <= max_tokens {
        return Plan::Keep(kept.into_iter().map(|i| (i, None)).collect());
    }
    Plan::Keep(
        kept.into_iter()
            .map(|i| match &messages[i].content {
                Content::Text(text) => (i, trimmed(text, model)),
                _ => (i, None),
            })
            .collect(),
    )
}

/// Tokens left for output after the input and a buffer, never below 0.
pub fn remaining_budget(messages: &[Message], context_window: i64, model: &str, output_buffer: i64) -> i64 {
    (context_window - tokens::count_messages(messages, model) - output_buffer).max(0)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn drops_oldest_then_trims() {
        let mut list = vec![Message::text("system", "aturan")];
        for i in 0..10 {
            list.push(Message::text("user", &format!("pesan nomor {i}")));
        }
        assert_eq!(optimize(&list, 10_000, "", 4), Plan::Unchanged);
        let keep_four = tokens::count_messages(
            &[list[0].clone(), list[7].clone(), list[8].clone(), list[9].clone(), list[10].clone()],
            "",
        );
        match optimize(&list, keep_four, "", 4) {
            Plan::Keep(kept) => assert_eq!(kept.iter().map(|k| k.0).collect::<Vec<_>>(), [0, 7, 8, 9, 10]),
            other => panic!("{other:?}"),
        }
        let long = Message::text("user", &"kata ".repeat(5000));
        match optimize(&[long], 100, "", 4) {
            Plan::Keep(kept) => assert!(kept[0].1.as_ref().unwrap().ends_with(TRUNCATED)),
            other => panic!("{other:?}"),
        }
    }

    #[test]
    fn python_slices() {
        assert_eq!(tail_and_middle(10, 4), (6..10, 0..6));
        assert_eq!(tail_and_middle(10, 0), (0..10, 0..0));
        assert_eq!(tail_and_middle(3, 4), (0..3, 0..0));
        assert_eq!(tail_and_middle(10, -2), (2..10, 0..2));
    }
}
