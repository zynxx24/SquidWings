//! Port of input/prompt_must_think/base_think_prompt.py: the think prompt of each task type, read from
//! input/prompt_must_think/for_*.txt. An edited file applies on the next request: the folder's .txt
//! files are looked at again at most every three seconds, and a change empties the cache.

use crate::pytext;
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::{Duration, Instant, SystemTime};

const FILES: [(&str, &str); 7] = [
    ("code", "for_code.txt"),
    ("math", "for_math.txt"),
    ("activity", "for_activity.txt"),
    ("reason", "for_reason.txt"),
    ("school_task", "for_solve_school_task.txt"),
    ("generate_img", "for_generate_img.txt"),
    ("multimodal", "for_multimodal.txt"),
];
pub const LOOK_EVERY: Duration = Duration::from_secs(3);

type Stamp = Vec<(PathBuf, Option<SystemTime>, u64)>;

struct State {
    cache: HashMap<&'static str, String>,
    stamp: Option<Stamp>,
    looked: Option<Instant>,
}

pub struct ThinkPrompts {
    dir: PathBuf,
    look_every: Duration,
    state: Mutex<State>,
}

fn stamp(dir: &Path) -> Stamp {
    let mut files: Stamp = std::fs::read_dir(dir)
        .into_iter()
        .flatten()
        .flatten()
        .map(|e| e.path())
        .filter(|p| p.extension().is_some_and(|x| x == "txt"))
        .map(|p| {
            let meta = std::fs::metadata(&p).ok();
            let modified = meta.as_ref().and_then(|m| m.modified().ok());
            (p, modified, meta.map_or(0, |m| m.len()))
        })
        .collect();
    files.sort();
    files
}

impl ThinkPrompts {
    pub fn new(dir: impl Into<PathBuf>) -> Self {
        Self::watching(dir, LOOK_EVERY)
    }

    /// Like `new`, looking at the files again at most every `look_every`.
    pub fn watching(dir: impl Into<PathBuf>, look_every: Duration) -> Self {
        ThinkPrompts {
            dir: dir.into(),
            look_every,
            state: Mutex::new(State { cache: HashMap::new(), stamp: None, looked: None }),
        }
    }

    /// The think prompt for a task type, trimmed; "" when the task has none or its file is missing.
    pub fn get(&self, task_type: &str) -> String {
        let Some(&(_, file)) = FILES.iter().find(|(t, _)| *t == task_type) else { return String::new() };
        let mut state = self.state.lock().unwrap_or_else(|e| e.into_inner());
        if state.looked.is_none_or(|t| t.elapsed() >= self.look_every) {
            let now = stamp(&self.dir);
            if state.stamp.as_ref() != Some(&now) {
                state.cache.clear();
                state.stamp = Some(now);
            }
            state.looked = Some(Instant::now());
        }
        state
            .cache
            .entry(file)
            .or_insert_with(|| {
                std::fs::read_to_string(self.dir.join(file)).map(|t| pytext::strip(&t).to_string()).unwrap_or_default()
            })
            .clone()
    }

    /// Forget what was read; the next request reads the files again.
    pub fn reload(&self) {
        let mut state = self.state.lock().unwrap_or_else(|e| e.into_inner());
        state.cache.clear();
        state.stamp = None;
        state.looked = None;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_and_rereads() {
        let dir = tempfile::tempdir().unwrap();
        std::fs::write(dir.path().join("for_code.txt"), "  pikir dulu \n").unwrap();
        let prompts = ThinkPrompts::new(dir.path());
        assert_eq!(prompts.get("code"), "pikir dulu");
        assert_eq!(prompts.get("math"), "");
        assert_eq!(prompts.get("lain"), "");
        std::fs::write(dir.path().join("for_code.txt"), "baru, lebih panjang").unwrap();
        prompts.reload();
        assert_eq!(prompts.get("code"), "baru, lebih panjang");
    }
}
