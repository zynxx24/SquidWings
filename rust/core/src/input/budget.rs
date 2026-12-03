//! Port of input/generate_efficient_token/input_budget.py and input/max_token/: how a context window
//! is split between input and output, and the output limit of a request.

use std::collections::HashMap;
use std::path::Path;
use yaml_rust2::{Yaml, YamlLoader};

/// brain/config/constants.py TOKEN_BUFFER.
pub const TOKEN_BUFFER: i64 = 512;
/// Subtracted from the window before any split: max(TOKEN_BUFFER, 512).
pub const SAFETY_BUFFER: i64 = 512;
/// Used for a model or task with no limit of its own.
pub const DEFAULT_MAX: i64 = 8192;

/// (task, input ratio, minimum output, maximum output). Reasoning and maths keep input small, code and
/// school work keep more history, chat keeps the most (tuned 2026-10).
const TASKS: [(&str, f64, i64, i64); 7] = [
    ("code", 0.55, 4096, 16384),
    ("math", 0.35, 2048, 8192),
    ("activity", 0.60, 2048, 8192),
    ("school_task", 0.55, 2048, 16384),
    ("generate_img", 0.25, 512, 2048),
    ("reason", 0.40, 4096, 32768),
    ("multimodal", 0.45, 1024, 8192),
];

/// Default output limit per task when the config gives none.
const TASK_DEFAULT_MAX: [(&str, i64); 7] = [
    ("code", 16384),
    ("math", 4096),
    ("activity", 8192),
    ("school_task", 16384),
    ("generate_img", 4096),
    ("reason", 32768),
    ("multimodal", 8192),
];

#[derive(Clone, Debug, PartialEq)]
pub struct Plan {
    pub context_window: i64,
    /// The window less the safety buffer.
    pub usable_tokens: i64,
    /// Most the whole input (prompts and history) may take.
    pub input_budget: i64,
    /// What is left of it for history.
    pub history_budget: i64,
    /// The `max_tokens` to ask for.
    pub output_budget: i64,
    pub base_input_tokens: i64,
    pub task_type: String,
    pub ratio_used: f64,
}

/// The input/output split for one request. `base_input_tokens` is what is already committed (system
/// and think prompt, the new message); `override_output` is honoured up to what fits.
pub fn plan(
    context_window: i64,
    task_type: &str,
    model_max_output: i64,
    base_input_tokens: i64,
    override_output: Option<i64>,
) -> Plan {
    let usable = (context_window - SAFETY_BUFFER).max(1);
    let row = TASKS.iter().find(|(t, ..)| *t == task_type);
    let ratio = row.map_or(0.50, |r| r.1);
    let (task_min, task_max) = row.map_or((1024, 8192), |r| (r.2, r.3));
    let raw_input = (usable as f64 * ratio) as i64;
    let raw_output = usable - raw_input;
    let model_cap = if model_max_output > 0 { model_max_output } else { task_max };
    let hard_cap = model_cap.min(usable - base_input_tokens).max(1);
    let mut output = match override_output {
        Some(wanted) if wanted > 0 => wanted.min(hard_cap),
        _ => raw_output.min(task_max).min(hard_cap),
    };
    output = output.max(task_min.min(hard_cap));
    let input = base_input_tokens.max(usable - output);
    Plan {
        context_window,
        usable_tokens: usable,
        input_budget: input,
        history_budget: (input - base_input_tokens).max(0),
        output_budget: output,
        base_input_tokens,
        task_type: task_type.to_string(),
        ratio_used: ratio,
    }
}

/// Output limits per model and per task (input/max_token/max_token_config.py).
#[derive(Clone, Debug)]
pub struct MaxTokenConfig {
    models: HashMap<String, i64>,
    tasks: HashMap<String, i64>,
}

impl Default for MaxTokenConfig {
    fn default() -> Self {
        MaxTokenConfig {
            models: HashMap::new(),
            tasks: TASK_DEFAULT_MAX.iter().map(|&(t, n)| (t.to_string(), n)).collect(),
        }
    }
}

impl MaxTokenConfig {
    /// The defaults, then `models.<id>.max_output` and `token_limits.<task>.default_max_output` from
    /// models_config.yaml when the file exists.
    pub fn load(path: Option<&Path>) -> Result<Self, String> {
        let mut config = MaxTokenConfig::default();
        let Some(path) = path else { return Ok(config) };
        let Ok(text) = std::fs::read_to_string(path) else { return Ok(config) };
        config.read_yaml(&text)?;
        Ok(config)
    }

    pub fn read_yaml(&mut self, text: &str) -> Result<(), String> {
        let docs = YamlLoader::load_from_str(text).map_err(|e| format!("models_config.yaml: {e}"))?;
        let Some(doc) = docs.first() else { return Ok(()) };
        let positive = |value: &Yaml| value.as_i64().filter(|&n| n != 0);
        if let Some(models) = doc["models"].as_hash() {
            for (id, settings) in models {
                if let (Some(id), Some(n)) = (id.as_str(), positive(&settings["max_output"])) {
                    self.models.insert(id.to_string(), n);
                }
            }
        }
        if let Some(limits) = doc["token_limits"].as_hash() {
            for (task, settings) in limits {
                if let (Some(task), Some(n)) = (task.as_str(), positive(&settings["default_max_output"])) {
                    self.tasks.insert(task.to_string(), n);
                }
            }
        }
        Ok(())
    }

    pub fn model_max(&self, model_id: &str) -> i64 {
        self.models.get(model_id).copied().unwrap_or(DEFAULT_MAX)
    }

    pub fn task_default_max(&self, task_type: &str) -> i64 {
        self.tasks.get(task_type).copied().unwrap_or(DEFAULT_MAX)
    }

    /// The smaller of the model's limit and the task default (or a positive override).
    pub fn effective_max(&self, model_id: &str, task_type: &str, override_output: Option<i64>) -> i64 {
        let requested = override_output.filter(|&n| n > 0).unwrap_or_else(|| self.task_default_max(task_type));
        self.model_max(model_id).min(requested).max(1)
    }

    /// A positive output limit that fits the model, the task and the room left in the window
    /// (input/max_token/max_token_calculator.py).
    pub fn calculate(
        &self,
        model_id: &str,
        context_window: i64,
        input_tokens: i64,
        task_type: &str,
        buffer: i64,
        override_output: Option<i64>,
    ) -> i64 {
        let requested = override_output.filter(|&n| n > 0).unwrap_or_else(|| self.task_default_max(task_type));
        let available = context_window - input_tokens.max(0) - buffer.max(0);
        self.model_max(model_id).min(requested).min(available.max(1)).max(1)
    }
}

/// Whether the input leaves room for at least `min_output` tokens.
pub fn can_fit_request(context_window: i64, input_tokens: i64, min_output: i64, buffer: i64) -> bool {
    context_window - input_tokens.max(0) - buffer.max(0) >= min_output.max(1)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn plan_keeps_the_minimum_and_the_window() {
        let p = plan(1_000_000, "reason", 128_000, 2048, None);
        assert_eq!(p.usable_tokens, 999_488);
        assert_eq!(p.output_budget, 32768);
        assert_eq!(p.input_budget, 999_488 - 32768);
        let tight = plan(3000, "code", 0, 2800, None);
        assert_eq!(tight.output_budget, 1); // only 1 token of room is left after the base input
        assert_eq!(plan(100_000, "code", 0, 0, Some(50_000)).output_budget, 16384);
    }

    #[test]
    fn config_reads_yaml() {
        let mut c = MaxTokenConfig::default();
        c.read_yaml(
            "models:\n  m1:\n    max_output: 4000\n  m2: {}\ntoken_limits:\n  code:\n    default_max_output: 9000\n",
        )
        .unwrap();
        assert_eq!((c.model_max("m1"), c.model_max("m2"), c.task_default_max("code")), (4000, 8192, 9000));
        assert_eq!(c.calculate("m1", 10_000, 9_000, "code", 512, None), 488);
        assert!(!can_fit_request(1000, 900, 100, 512));
    }
}
