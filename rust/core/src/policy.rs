//! Port of brain/security/policy_engine.py: allow / ask / deny rules for tool calls, highest priority first, first
//! match wins. A rule matches when its tool list covers the tool (empty or "*" covers all) and every argument
//! pattern is found (`re.search`) in `str(argument)`; a missing or None argument fails the rule.

use crate::pyre::Regex;
use crate::pytext;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Decision {
    Allow,
    Ask,
    Deny,
}

impl Decision {
    pub fn value(self) -> &'static str {
        match self {
            Decision::Allow => "allow",
            Decision::Ask => "ask",
            Decision::Deny => "deny",
        }
    }

    pub fn parse(value: &str) -> Option<Decision> {
        match value {
            "allow" => Some(Decision::Allow),
            "ask" => Some(Decision::Ask),
            "deny" => Some(Decision::Deny),
            _ => None,
        }
    }
}

pub struct Rule {
    pub name: String,
    pub action: Decision,
    pub tools: Vec<String>,
    /// (argument name, pattern text, compiled), in the order given.
    pub patterns: Vec<(String, String, Regex)>,
    pub reason: String,
    pub priority: i64,
}

impl Rule {
    /// A rule; a bad pattern fails here, with Python's message.
    pub fn new(
        name: &str,
        action: Decision,
        tools: Vec<String>,
        patterns: Vec<(String, String)>,
        reason: &str,
        priority: i64,
    ) -> Result<Rule, String> {
        let mut compiled = Vec::with_capacity(patterns.len());
        for (key, pattern) in patterns {
            let regex = Regex::new(&pattern, 0)
                .map_err(|e| format!("rule {}: invalid regex for {}: {e}", pytext::repr(name), pytext::repr(&key)))?;
            compiled.push((key, pattern, regex));
        }
        Ok(Rule { name: name.to_string(), action, tools, patterns: compiled, reason: reason.to_string(), priority })
    }

    fn applies_to(&self, tool_name: &str) -> bool {
        self.tools.is_empty() || self.tools.iter().any(|t| t == "*" || t == tool_name)
    }

    fn matches<E>(&self, tool_name: &str, args: &mut Args<'_, E>) -> Result<bool, E> {
        if !self.applies_to(tool_name) {
            return Ok(false);
        }
        for (key, _, regex) in &self.patterns {
            let Some(chars) = args.get(key)? else { return Ok(false) };
            if regex.search_at(chars, 0).is_none() {
                return Ok(false);
            }
        }
        Ok(true)
    }
}

/// Reads one argument as `str(value)`, None when it is missing or None.
type ReadArg<'a, E> = Box<dyn FnMut(&str) -> Result<Option<String>, E> + 'a>;

/// The arguments of one call, each read once and kept as characters for every rule after.
struct Args<'a, E> {
    read: ReadArg<'a, E>,
    seen: Vec<(String, Option<Vec<char>>)>,
}

impl<E> Args<'_, E> {
    fn get(&mut self, key: &str) -> Result<Option<&[char]>, E> {
        let at = match self.seen.iter().position(|(k, _)| k == key) {
            Some(at) => at,
            None => {
                let value = (self.read)(key)?.map(|v| v.chars().collect());
                self.seen.push((key.to_string(), value));
                self.seen.len() - 1
            }
        };
        Ok(self.seen[at].1.as_deref())
    }
}

/// What a call gets: the decision, the rule that gave it, and why.
#[derive(Debug, PartialEq)]
pub struct Verdict {
    pub decision: Decision,
    pub rule: String,
    pub reason: String,
}

pub struct Policy {
    pub rules: Vec<Rule>,
    pub default: Decision,
    pub strict: bool,
}

impl Policy {
    /// Rules are kept highest priority first; equal priorities keep their order.
    pub fn new(mut rules: Vec<Rule>, default: Decision, strict: bool) -> Policy {
        rules.sort_by_key(|r| std::cmp::Reverse(r.priority));
        Policy { rules, default, strict }
    }

    /// `arg(name)` gives `str(args[name])`, or None when the argument is missing or None.
    pub fn evaluate<'a, E>(
        &self,
        tool_name: &str,
        arg: impl FnMut(&str) -> Result<Option<String>, E> + 'a,
    ) -> Result<Verdict, E> {
        let mut args = Args { read: Box::new(arg), seen: Vec::new() };
        for rule in &self.rules {
            if rule.matches(tool_name, &mut args)? {
                return Ok(Verdict { decision: rule.action, rule: rule.name.clone(), reason: rule.reason.clone() });
            }
        }
        Ok(if self.strict {
            Verdict {
                decision: Decision::Deny,
                rule: "strict_default".into(),
                reason: format!("tool {} is not covered by any rule (strict mode)", pytext::repr(tool_name)),
            }
        } else {
            Verdict { decision: self.default, rule: "default".into(), reason: "no rule matched".into() }
        })
    }
}

/// The tools that run shell commands.
pub const SHELL_TOOLS: [&str; 4] = ["execute_command", "run_command", "shell", "terminal_run"];
const FILE_TOOLS: [&str; 4] = ["read_file", "upload_file", "edit_file", "discard_changes"];

/// The built-in rules (name, action, tools, argument, pattern, reason, priority), highest priority first.
#[rustfmt::skip]
pub fn baseline_rules() -> Vec<Rule> {
    let shell = || SHELL_TOOLS.iter().map(|s| s.to_string()).collect::<Vec<_>>();
    let files = || FILE_TOOLS.iter().map(|s| s.to_string()).collect::<Vec<_>>();
    let readonly = || ["read_file", "list_directory", "search", "grep", "glob"].iter().map(|s| s.to_string()).collect();
    let one = |key: &str, pattern: &str| vec![(key.to_string(), pattern.to_string())];
    type Spec<'s> = (&'s str, Decision, Vec<String>, Vec<(String, String)>, &'s str, i64);
    let specs: Vec<Spec> = vec![
        // sudo for one command is allowed (the owner's rule); command_risk refuses root shells.
        ("block_privilege_escalation", Decision::Deny, shell(), one("command", concat!(
            r"(?i)(?:^|[;&|]\s*)(?:su\s+-|su\s*$|pkexec\b)",
            r"|\bch", r"own\s+(?:-\S+\s+)*root\b|\bchmod\s+(?:-\S+\s+)*[ugo]*\+s\b")),
         "privilege escalation is not permitted", 100),
        ("block_destructive_root", Decision::Deny, shell(), one("command", concat!(
            r"(?i)(?:r", r"m\s+-[a-z]*r[a-z]*f?\s+/(?:\s|$)", r"|r", r"m\s+-[a-z]*f[a-z]*r?\s+/(?:\s|$)",
            r"|mkfs\.|dd\s+if=.*of=/dev/|>\s*/dev/sd)")),
         "destructive operation on system root or block device", 100),
        ("block_fork_bomb", Decision::Deny, shell(), one("command", r":\(\)\s*\{.*\};\s*:"), "fork bomb detected", 100),
        // Piping fetched text into a shell is judged by command_risk (known installers pass).
        ("block_network_exfil", Decision::Deny, shell(), one("command", concat!(
            r"(?i)(?:cu", r"rl|wget)\b.*(?:--data|-d|--upload-file|-T|-F)\s+.*(?:\.env|id_rsa|id_ed25519|\.ssh)")),
         "uploading secrets", 95),
        ("block_secret_file_access", Decision::Deny, files(), one("file_path", concat!(
            r"(?i)(?:^|/)(?:\.env(?:\..*)?|id_rsa|id_ed25519|\.netrc",
            r"|\.pgpass|credentials(?:\.json)?|.*\.(?:pem|key|p12|pfx))$")),
         "access to credential material is blocked", 90),
        ("block_git_force_push", Decision::Deny, shell(), one("command", r"(?i)\bgit\s+push\b.*(?:--force|-f)\b"),
         "force push requires explicit human approval", 80),
        ("ask_package_install", Decision::Ask, shell(), one("command", concat!(
            r"(?i)\b(?:pip3?\s+install|npm\s+(?:i|install)",
            r"|apt(?:-get)?\s+install|brew\s+install", r"|cargo\s+install|gem\s+install)\b")),
         "installing dependencies modifies the environment", 60),
        ("allow_readonly_tools", Decision::Allow, readonly(), Vec::new(), "read-only operation", 10),
    ];
    let mut rules: Vec<Rule> = specs
        .into_iter()
        .map(|(name, action, tools, patterns, reason, priority)| {
            Rule::new(name, action, tools, patterns, reason, priority).expect("baseline rule")
        })
        .collect();
    rules.sort_by_key(|r| std::cmp::Reverse(r.priority));
    rules
}

#[cfg(test)]
mod tests {
    use super::*;

    fn check(policy: &Policy, tool: &str, command: &str) -> (Decision, String) {
        let v = policy.evaluate::<()>(tool, |key| Ok((key == "command").then(|| command.to_string()))).unwrap();
        (v.decision, v.rule)
    }

    #[test]
    fn baseline_blocks_and_asks_like_python() {
        let p = Policy::new(baseline_rules(), Decision::Allow, false);
        assert_eq!(
            check(&p, "execute_command", "chmod u+s /bin/bash"),
            (Decision::Deny, "block_privilege_escalation".into())
        );
        assert_eq!(check(&p, "terminal_run", "pip install requests"), (Decision::Ask, "ask_package_install".into()));
        assert_eq!(check(&p, "execute_command", "ls -la"), (Decision::Allow, "default".into()));
        assert_eq!(check(&p, "grep", "x"), (Decision::Allow, "allow_readonly_tools".into()));
        let strict = Policy::new(Vec::new(), Decision::Allow, true);
        let v = strict.evaluate::<()>("it's", |_| Ok(None)).unwrap();
        assert_eq!(v.reason, "tool \"it's\" is not covered by any rule (strict mode)");
    }
}
