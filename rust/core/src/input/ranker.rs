//! Port of input/context/context_ranker.py: which history messages to keep when the window is tight.
//!
//! Each message with text gets a score from recency (up to 0.4), role (system 0.3, user 0.15,
//! assistant 0.1, others 0.05), words shared with the new message (up to 0.3), less up to 0.1 for very
//! long text. The best are taken while the whole selection, counted as a request, stays in budget.

use super::tokens::{self, Content, Message};
use crate::pytext;
use std::collections::HashSet;

#[derive(Clone, Debug, PartialEq)]
pub struct Ranked {
    pub index: usize,
    pub score: f64,
    pub tokens: i64,
}

fn role_score(role: Option<&str>) -> f64 {
    match role.unwrap_or("unknown") {
        "system" => 0.3,
        "user" => 0.15,
        "assistant" => 0.1,
        _ => 0.05,
    }
}

/// Python's `set(text.lower().split())`.
fn terms(text: &str) -> HashSet<String> {
    pytext::split(&text.to_lowercase()).map(String::from).collect()
}

fn score(content: &str, role: Option<&str>, position: usize, total: usize, query: &HashSet<String>) -> f64 {
    let mut score = 0.0;
    if total > 1 {
        score += position as f64 / (total - 1) as f64 * 0.4;
    }
    score += role_score(role);
    if !query.is_empty() {
        let overlap = query.intersection(&terms(content)).count();
        if overlap > 0 {
            score += overlap as f64 / query.len() as f64 * 0.3;
        }
    }
    let length = content.chars().count();
    if length > 2000 {
        score -= 0.1f64.min((length - 2000) as f64 / 20000.0);
    }
    score.max(0.0)
}

/// Messages with text, best first (ties keep their order).
pub fn rank(messages: &[Message], query: &str, model: &str) -> Vec<Ranked> {
    let query_terms = if query.is_empty() { HashSet::new() } else { terms(query) };
    let mut ranked: Vec<Ranked> = messages
        .iter()
        .enumerate()
        .filter_map(|(i, m)| match &m.content {
            Content::Text(text) if !pytext::strip(text).is_empty() => Some(Ranked {
                index: i,
                score: score(text, m.role.as_deref(), i, messages.len(), &query_terms),
                tokens: tokens::count(text, model),
            }),
            _ => None,
        })
        .collect();
    ranked.sort_by(|a, b| b.score.partial_cmp(&a.score).unwrap_or(std::cmp::Ordering::Equal));
    ranked
}

/// Indices of the messages to keep, in their original order.
pub fn select_top(messages: &[Message], budget: i64, query: &str, model: &str) -> Vec<usize> {
    if budget <= 0 || messages.is_empty() {
        return Vec::new();
    }
    let costs = tokens::costs(messages, model);
    let mut chosen = vec![false; messages.len()];
    let mut used = tokens::PRIMING;
    for candidate in rank(messages, query, model) {
        let proposed = used + costs[candidate.index];
        if !chosen[candidate.index] && proposed <= budget {
            chosen[candidate.index] = true;
            used = proposed;
        }
    }
    (0..messages.len()).filter(|&i| chosen[i]).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn newest_and_matching_first() {
        let history = vec![
            Message::text("user", "resep nasi goreng"),
            Message::text("assistant", "   "),
            Message::text("user", "cuaca hari ini"),
            Message::text("assistant", "nasi goreng pakai telur"),
        ];
        let ranked = rank(&history, "nasi goreng", "");
        assert_eq!(ranked.iter().map(|r| r.index).collect::<Vec<_>>(), [3, 0, 2]);
        let one = history[3].cost("") + tokens::PRIMING;
        assert_eq!(select_top(&history, one, "nasi goreng", ""), [3]);
        assert!(select_top(&history, 0, "", "").is_empty());
    }
}
