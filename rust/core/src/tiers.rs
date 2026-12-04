//! brain/harness/tiers.py: model tiers, how much scaffolding a model gets from the harness.
//!
//! A model id is classified by patterns (IGNORECASE, Python `re`): frontier first, then lite, else
//! standard. The patterns come from `harness.tiers` in models_config.yaml when it has them, over the
//! defaults below. Each tier has fixed limits (`Scaffold`); AGENT_MAX_ROUNDS and AGENT_TURN_TOKEN_BUDGET
//! from the environment change the rounds per turn and the tokens per turn.

use crate::pyre::{self, IGNORECASE, Regex};
use crate::pytext;
use std::path::Path;
use std::sync::OnceLock;
use yaml_rust2::{Yaml, YamlLoader};

/// Ordered, so `advisor tier > worker tier` reads naturally.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum Tier {
    Lite = 0,
    Standard = 1,
    Frontier = 2,
}

impl Tier {
    pub const ALL: [Tier; 3] = [Tier::Lite, Tier::Standard, Tier::Frontier];
}

/// Per-tier limits (see tiers.py for what each one means). `max_tools` None = every tool.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Scaffold {
    pub tier: Tier,
    pub prompt_file: &'static str,
    pub max_tools: Option<i64>,
    pub max_iterations: i64,
    pub tool_result_chars: i64,
    pub context_chars: i64,
    pub stuck_after: i64,
    pub verify_rounds: i64,
    pub advisor_calls: i64,
    pub briefing_chars: i64,
    pub skill_chars: i64,
}

pub const DEFAULT_TURN_TOKEN_BUDGET: i64 = 3_000_000;
pub const BRIEFING_CHARS: i64 = 40_000;
pub const SKILL_CHARS: i64 = 400_000;
/// What AGENT_MAX_ROUNDS=0 means: no practical cap on tool rounds in one turn.
pub const UNLIMITED_ROUNDS: i64 = 1_000_000;

/// Used when models_config.yaml has no `harness.tiers` section.
pub const DEFAULT_PATTERNS: [(&str, &[&str]); 2] = [
    ("frontier", &[r"opus", r"gpt-6(?:\.\d+)?-sol", r"fable"]),
    ("lite", &[r"flash", r"haiku", r"\bmini\b", r"-mini", r"lite", r"nano", r"free", r"gemma", r"glm"]),
];

fn env(name: &str) -> Option<String> {
    std::env::var_os(name).map(|v| v.to_string_lossy().into_owned())
}

/// `max(1, int(os.getenv(name, "") or default))`, or `default` when the value is not a number.
pub fn env_int(raw: Option<&str>, default: i64) -> i64 {
    match raw {
        None | Some("") => default.max(1),
        Some(text) => pytext::parse_int(text).map(|v| v.max(1)).unwrap_or(default),
    }
}

/// (context chars, tool result chars): AGENT_CONTEXT_CHARS and AGENT_TOOL_RESULT_CHARS, read once.
/// Limits on cost, not on capability (the owner's rule, 2026-11-28): the history may use the provider's
/// whole window (1M tokens, about 3.6M characters), one tool result is clipped to 120k characters.
pub fn limits() -> (i64, i64) {
    static LIMITS: OnceLock<(i64, i64)> = OnceLock::new();
    *LIMITS.get_or_init(|| {
        (
            env_int(env("AGENT_CONTEXT_CHARS").as_deref(), 3_600_000),
            env_int(env("AGENT_TOOL_RESULT_CHARS").as_deref(), 120_000),
        )
    })
}

/// The fixed limits of `tier`, with `context_chars` and `tool_result_chars` from `limits()`.
pub fn scaffold(tier: Tier, context_chars: i64, tool_result_chars: i64) -> Scaffold {
    let row = |prompt_file, max_iterations, stuck_after, verify_rounds, advisor_calls, skill_chars| Scaffold {
        tier,
        prompt_file,
        max_tools: None,
        max_iterations,
        tool_result_chars,
        context_chars,
        stuck_after,
        verify_rounds,
        advisor_calls,
        briefing_chars: BRIEFING_CHARS,
        skill_chars,
    };
    match tier {
        Tier::Lite => row("harness_lite.txt", 20, 2, 2, 2, SKILL_CHARS),
        Tier::Standard => row("harness_standard.txt", 30, 3, 2, 1, SKILL_CHARS),
        // Frontier models get the skill index and load a guide when they want it (0 = index only).
        Tier::Frontier => row("", 40, 4, 1, 0, 0),
    }
}

/// Tokens one user turn may spend in all its model calls together (AGENT_TURN_TOKEN_BUDGET; 0/off = none).
pub fn turn_token_budget(raw: Option<&str>) -> i64 {
    let raw = pytext::lower(pytext::strip(raw.unwrap_or("")));
    if ["0", "off", "none", "unlimited", "tanpa batas"].contains(&raw.as_str()) {
        return 0;
    }
    if raw.is_empty() {
        return DEFAULT_TURN_TOKEN_BUDGET;
    }
    pytext::parse_int(&raw.replace('_', "")).map(|v| v.max(10_000)).unwrap_or(DEFAULT_TURN_TOKEN_BUDGET)
}

/// Tool rounds per turn set by the owner (AGENT_MAX_ROUNDS), or None for the tier's own. 0, "unlimited",
/// "none" or "off" lift the cap. A digit that is not a decimal ("²") fails as `int()` does.
pub fn rounds_override(raw: Option<&str>) -> Result<Option<i64>, String> {
    let raw = pytext::lower(pytext::strip(raw.unwrap_or("")));
    if ["0", "unlimited", "none", "off", "tanpa batas"].contains(&raw.as_str()) {
        return Ok(Some(UNLIMITED_ROUNDS));
    }
    if !raw.is_empty() && raw.chars().all(pytext::is_digit) {
        return pytext::parse_int(&raw).map(Some);
    }
    Ok(None)
}

/// The tier's scaffold, with AGENT_MAX_ROUNDS applied (a value of 0 rounds keeps the tier's own).
pub fn scaffold_for(tier: Tier, rounds: Option<i64>) -> Scaffold {
    let (context_chars, tool_result_chars) = limits();
    let mut out = scaffold(tier, context_chars, tool_result_chars);
    if let Some(rounds) = rounds.filter(|r| *r != 0) {
        out.max_iterations = rounds;
    }
    out
}

/// The compiled tier patterns.
pub struct Tiers {
    frontier: Vec<Regex>,
    lite: Vec<Regex>,
}

impl Tiers {
    /// Compile every pattern list (all of them, as tiers.py does, so a bad one fails here); only
    /// "frontier" and "lite" are used.
    pub fn new(patterns: &[(String, Vec<String>)]) -> Result<Tiers, pyre::Error> {
        let mut tiers = Tiers { frontier: Vec::new(), lite: Vec::new() };
        for (name, items) in patterns {
            let compiled = items.iter().map(|p| Regex::new(p, IGNORECASE)).collect::<Result<Vec<_>, _>>()?;
            match name.as_str() {
                "frontier" => tiers.frontier = compiled,
                "lite" => tiers.lite = compiled,
                _ => {}
            }
        }
        Ok(tiers)
    }

    /// Classify a model by its id. Unknown models get the middle tier.
    pub fn tier_for(&self, model_id: &str) -> Tier {
        let chars: Vec<char> = model_id.chars().collect();
        let hit = |list: &[Regex]| list.iter().any(|r| r.search_at(&chars, 0).is_some());
        if hit(&self.frontier) {
            Tier::Frontier
        } else if hit(&self.lite) {
            Tier::Lite
        } else {
            Tier::Standard
        }
    }
}

/// The defaults updated with `harness.tiers` from `config` (dict.update: a name in the file replaces the
/// default list). A file that cannot be read or parsed leaves the defaults, with the reason.
pub fn patterns(config: &Path) -> (Vec<(String, Vec<String>)>, Option<String>) {
    let mut out: Vec<(String, Vec<String>)> = DEFAULT_PATTERNS
        .iter()
        .map(|(name, items)| (name.to_string(), items.iter().map(|s| s.to_string()).collect()))
        .collect();
    let text = match std::fs::read_to_string(config) {
        Ok(text) => text,
        Err(e) => return (out, Some(format!("{e}: '{}'", config.display()))),
    };
    let docs = match YamlLoader::load_from_str(&text) {
        Ok(docs) => docs,
        Err(e) => return (out, Some(e.to_string())),
    };
    let tiers = docs.first().map(|d| &d["harness"]["tiers"]);
    if let Some(Yaml::Hash(map)) = tiers {
        for (key, value) in map {
            let (Yaml::String(name), Yaml::Array(items)) = (key, value) else { continue };
            let items: Vec<String> = items.iter().filter_map(|i| i.as_str().map(str::to_string)).collect();
            match out.iter_mut().find(|(n, _)| n == name) {
                Some(slot) => slot.1 = items,
                None => out.push((name.clone(), items)),
            }
        }
    }
    (out, None)
}

/// The operating protocol in `dir/prompt_file`, stripped, or "" when the tier needs none. A missing file
/// gives "" and the reason.
pub fn protocol_text(dir: &Path, prompt_file: &str) -> (String, Option<String>) {
    if prompt_file.is_empty() {
        return (String::new(), None);
    }
    let path = dir.join(prompt_file);
    match std::fs::read_to_string(&path) {
        Ok(text) => (pytext::strip(&text).to_string(), None),
        Err(e) => (String::new(), Some(format!("{e}: '{}'", path.display()))),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn default_patterns_classify() {
        let (raw, _) = patterns(Path::new("/nonexistent/models_config.yaml"));
        let tiers = Tiers::new(&raw).unwrap();
        assert_eq!(tiers.tier_for("claude-opus-5-5"), Tier::Frontier);
        assert_eq!(tiers.tier_for("gpt-6.1-sol"), Tier::Frontier);
        assert_eq!(tiers.tier_for("deepseek-v4.1-flash"), Tier::Lite);
        assert_eq!(tiers.tier_for("o4-mini"), Tier::Lite);
        assert_eq!(tiers.tier_for("minimax-m2"), Tier::Standard);
        assert_eq!(tiers.tier_for("claude-sonnet-5-5"), Tier::Standard);
    }

    #[test]
    fn config_replaces_only_the_lists_it_names() {
        let dir = std::env::temp_dir().join(format!("sq-tiers-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let config = dir.join("models_config.yaml");
        std::fs::write(&config, "harness:\n  tiers:\n    lite: [\"sonnet\"]\n").unwrap();
        let (raw, warning) = patterns(&config);
        std::fs::remove_dir_all(&dir).unwrap();
        assert!(warning.is_none());
        let tiers = Tiers::new(&raw).unwrap();
        assert_eq!(tiers.tier_for("claude-sonnet-5-5"), Tier::Lite);
        assert_eq!(tiers.tier_for("claude-opus-5-5"), Tier::Frontier, "the default frontier list stays");
        assert_eq!(tiers.tier_for("x-flash"), Tier::Standard, "the default lite list was replaced");
    }

    #[test]
    fn env_values() {
        assert_eq!(turn_token_budget(Some(" OFF ")), 0);
        assert_eq!(turn_token_budget(Some("1_000")), 10_000);
        assert_eq!(turn_token_budget(Some("abc")), DEFAULT_TURN_TOKEN_BUDGET);
        assert_eq!(rounds_override(Some("0")), Ok(Some(UNLIMITED_ROUNDS)));
        assert_eq!(rounds_override(Some("00")), Ok(Some(0)));
        assert_eq!(rounds_override(Some("-5")), Ok(None));
        assert!(rounds_override(Some("²")).is_err());
        assert_eq!(env_int(Some("-3"), 9), 1);
        assert_eq!(env_int(Some("x"), 9), 9);
    }
}
