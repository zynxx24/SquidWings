//! brain/harness/divergence.py: think wider, keep the model from handing over the same first idea every time.
//!
//! A turn with room for choice gets one block that names the autopilot answers of that kind of work, draws
//! three axes and three lenses (skipping lenses used lately in any chat, `style_history`), and asks for a
//! few genuinely different approaches and a proof that fits the work. The catalog is
//! `input/think/lenses.yaml`, read again when it changes.

use crate::pyrandom::Random;
use crate::pyre::{IGNORECASE, Regex};
use crate::{pytext, style_history};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::SystemTime;
use yaml_rust2::{Yaml, YamlLoader};

pub const AXES_PER_TURN: usize = 3;
pub const LENSES_PER_TURN: usize = 3;
/// Requests this short with no "something different" word are chat, not work with room for choice.
const MIN_WORDS: usize = 4;

fn again_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"\b(beda|lain|lainnya|jangan sama|jangan yang sama|variasi|alternatif|alternative|different|another|other|kreatif|creative|inovatif|innovative|unik|unique|out of the box|ganti|fresh|baru lagi|itu itu aja|monoton)\b",
            IGNORECASE,
        )
        .expect("again pattern")
    })
}

fn plain_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"^\s*(halo|hai|hi|hello|thanks|terima kasih|makasih|ok|oke|sip|lanjut|lanjutkan|continue|ya|tidak|yes|no)\b[\s.!?]*$",
            IGNORECASE,
        )
        .expect("plain pattern")
    })
}

/// A value from lenses.yaml as Python sees it after `yaml.safe_load`.
pub type Entry = Vec<(String, Yaml)>;

/// One kind of work: its name and its keys (words, autopilot, axes, lenses, proof, ...), in file order.
pub struct Domain {
    pub name: String,
    pub entry: Entry,
    words: Vec<Word>,
}

impl Domain {
    pub fn get(&self, key: &str) -> Option<&Yaml> {
        self.entry.iter().find(|(k, _)| k == key).map(|(_, v)| v)
    }
}

/// An error Python would raise, by type name and message.
#[derive(Debug, PartialEq, Eq)]
pub struct PyError {
    pub kind: &'static str,
    pub message: String,
}

fn type_name(value: &Yaml) -> &'static str {
    match value {
        Yaml::Integer(_) => "int",
        Yaml::Real(_) => "float",
        Yaml::Boolean(_) => "bool",
        Yaml::Null | Yaml::BadValue => "NoneType",
        Yaml::String(_) => "str",
        Yaml::Array(_) => "list",
        Yaml::Hash(_) => "dict",
        Yaml::Alias(_) => "alias",
    }
}

/// `str(value)` of a YAML value as Python prints it.
pub fn py_str(value: &Yaml) -> String {
    match value {
        Yaml::String(s) => s.clone(),
        other => py_repr(other),
    }
}

fn py_repr(value: &Yaml) -> String {
    match value {
        Yaml::Integer(i) => i.to_string(),
        Yaml::Real(r) => pytext::float_repr(value.as_f64().unwrap_or_else(|| r.parse().unwrap_or(f64::NAN))),
        Yaml::Boolean(b) => if *b { "True" } else { "False" }.into(),
        Yaml::Null | Yaml::BadValue | Yaml::Alias(_) => "None".into(),
        Yaml::String(s) => pytext::repr(s),
        Yaml::Array(items) => format!("[{}]", items.iter().map(py_repr).collect::<Vec<_>>().join(", ")),
        Yaml::Hash(map) => format!(
            "{{{}}}",
            map.iter().map(|(k, v)| format!("{}: {}", py_repr(k), py_repr(v))).collect::<Vec<_>>().join(", ")
        ),
    }
}

/// A YAML value as `json.dumps` writes the Python value: keys made text the way json does it.
fn json_of(value: &Yaml) -> serde_json::Value {
    use serde_json::Value;
    match value {
        Yaml::String(s) => Value::String(s.clone()),
        Yaml::Integer(i) => Value::from(*i),
        Yaml::Real(_) => value.as_f64().and_then(serde_json::Number::from_f64).map_or(Value::Null, Value::Number),
        Yaml::Boolean(b) => Value::Bool(*b),
        Yaml::Null | Yaml::BadValue | Yaml::Alias(_) => Value::Null,
        Yaml::Array(items) => Value::Array(items.iter().map(json_of).collect()),
        Yaml::Hash(map) => Value::Object(
            map.iter()
                .map(|(k, v)| {
                    let key = match k {
                        Yaml::Boolean(b) => if *b { "true" } else { "false" }.to_string(),
                        Yaml::Null => "null".to_string(),
                        other => py_str(other),
                    };
                    (key, json_of(v))
                })
                .collect(),
        ),
    }
}

fn truthy(value: &Yaml) -> bool {
    match value {
        Yaml::Integer(i) => *i != 0,
        Yaml::Real(_) => value.as_f64().is_some_and(|f| f != 0.0),
        Yaml::Boolean(b) => *b,
        Yaml::Null | Yaml::BadValue | Yaml::Alias(_) => false,
        Yaml::String(s) => !s.is_empty(),
        Yaml::Array(a) => !a.is_empty(),
        Yaml::Hash(h) => !h.is_empty(),
    }
}

/// `list(value or [])`: a list's items, a text's characters, a mapping's keys; anything else fails as
/// iterating it fails.
pub fn items(value: Option<&Yaml>) -> Result<Vec<Yaml>, PyError> {
    let Some(value) = value.filter(|v| truthy(v)) else { return Ok(Vec::new()) };
    match value {
        Yaml::Array(items) => Ok(items.clone()),
        Yaml::String(s) => Ok(s.chars().map(|c| Yaml::String(c.to_string())).collect()),
        Yaml::Hash(map) => Ok(map.keys().cloned().collect()),
        other => Err(PyError { kind: "TypeError", message: format!("'{}' object is not iterable", type_name(other)) }),
    }
}

/// The catalog: every domain whose value is a mapping, in file order.
pub struct Catalog {
    pub domains: Vec<Domain>,
}

impl Catalog {
    /// Read lenses.yaml; a file that is missing or not YAML is an empty catalog.
    pub fn load(path: &Path) -> Result<Catalog, PyError> {
        let Ok(text) = std::fs::read_to_string(path) else { return Ok(Catalog { domains: Vec::new() }) };
        let Ok(docs) = YamlLoader::load_from_str(&text) else { return Ok(Catalog { domains: Vec::new() }) };
        let mut domains = Vec::new();
        if let Some(Yaml::Hash(map)) = docs.into_iter().next() {
            for (key, value) in map {
                let Yaml::Hash(fields) = value else { continue };
                let entry: Entry = fields.into_iter().map(|(k, v)| (py_str(&k), v)).collect();
                let mut domain = Domain { name: py_str(&key), entry, words: Vec::new() };
                domain.words =
                    items(domain.get("words"))?.iter().map(|w| Word::new(pytext::lower(&py_str(w)))).collect();
                domains.push(domain);
            }
        }
        Ok(Catalog { domains })
    }

    pub fn get(&self, name: &str) -> Option<&Domain> {
        self.domains.iter().find(|d| d.name == name)
    }
}

type Stamp = (PathBuf, Option<SystemTime>, u64);

/// The catalog at `path`, read again when the file changes (its time or size).
pub fn catalog(path: &Path) -> Result<Arc<Catalog>, PyError> {
    static CACHE: Mutex<Option<(Stamp, Arc<Catalog>)>> = Mutex::new(None);
    let meta = std::fs::metadata(path).ok();
    let stamp: Stamp = (path.to_path_buf(), meta.as_ref().and_then(|m| m.modified().ok()), meta.map_or(0, |m| m.len()));
    let mut cache = CACHE.lock().unwrap_or_else(|e| e.into_inner());
    if let Some((seen, found)) = cache.as_ref()
        && *seen == stamp
    {
        return Ok(found.clone());
    }
    let found = Arc::new(Catalog::load(path)?);
    *cache = Some((stamp, found.clone()));
    Ok(found)
}

/// Whether `word` stands in `text` on its own: `(?<![\w])word(?![\w])`. Every occurrence is tried,
/// overlapping ones too, as the regex tries every position.
fn hit(text: &str, word: &Word) -> bool {
    let bounded = |i: usize| {
        text[..i].chars().next_back().is_none_or(|c| !pytext::is_word(c))
            && text[i + word.text.len()..].chars().next().is_none_or(|c| !pytext::is_word(c))
    };
    let Some(finder) = &word.finder else {
        return text.char_indices().map(|(i, _)| i).chain(std::iter::once(text.len())).any(bounded);
    };
    let step = word.text.chars().next().map_or(1, char::len_utf8);
    let mut start = 0;
    while let Some(found) = finder.find(&text.as_bytes()[start..]) {
        let at = start + found;
        if bounded(at) {
            return true;
        }
        start = at + step;
    }
    false
}

/// A request word, lowercased, with its searcher (none for the empty word).
struct Word {
    text: String,
    finder: Option<memchr::memmem::Finder<'static>>,
}

impl Word {
    fn new(text: String) -> Word {
        let finder = (!text.is_empty()).then(|| memchr::memmem::Finder::new(text.as_bytes()).into_owned());
        Word { text, finder }
    }
}

/// The domain the task type leans to.
fn by_task(task_type: Option<&str>) -> Option<&'static str> {
    match task_type? {
        "code" => Some("code"),
        "math" => Some("math"),
        "generate_img" => Some("design"),
        "reason" => Some("reason"),
        _ => None,
    }
}

/// The kinds of work a request is, most fitting first (at most two). Words weigh more than the task type.
pub fn domains_for(catalog: &Catalog, task_type: Option<&str>, text: &str) -> Vec<String> {
    let lowered = pytext::lower(text);
    let mut scores: Vec<(&str, i64)> = catalog
        .domains
        .iter()
        .map(|d| (d.name.as_str(), d.words.iter().filter(|w| hit(&lowered, w)).count() as i64))
        .collect();
    if let Some(preferred) = by_task(task_type)
        && let Some(slot) = scores.iter_mut().find(|(n, _)| *n == preferred)
    {
        slot.1 += 2;
    }
    scores.sort_by_key(|(_, s)| -s);
    scores.into_iter().filter(|(_, s)| *s > 0).take(2).map(|(n, _)| n.to_string()).collect()
}

/// A turn with room for choice: not a greeting, a yes, or a short reply.
pub fn worth_it(text: &str, domains: &[String]) -> bool {
    let chars: Vec<char> = text.chars().collect();
    if domains.is_empty() || plain_re().match_at(&chars, 0).is_some() {
        return false;
    }
    pytext::split(text).count() >= MIN_WORDS || again_re().search_at(&chars, 0).is_some()
}

/// `THINK_WIDER` off switches the block off.
pub fn enabled(raw: Option<&str>) -> bool {
    !["0", "off", "false", "no"].contains(&pytext::lower(pytext::strip(raw.unwrap_or("on"))).as_str())
}

fn draw(options: &[Yaml], count: usize, recent: &[String], rng: &mut Random) -> Vec<Yaml> {
    let fresh: Vec<Yaml> =
        options.iter().filter(|o| !matches!(o, Yaml::String(s) if recent.contains(s))).cloned().collect();
    let pool = if fresh.len() >= count { &fresh } else { options };
    rng.sample(pool.len(), count.min(pool.len())).into_iter().map(|i| pool[i].clone()).collect()
}

/// Where the block draws and notes its lenses.
pub struct Turn<'a> {
    pub catalog: &'a Catalog,
    pub history: &'a Path,
    pub enabled: bool,
    pub remember: bool,
}

/// The "think wider" block for this turn, or "" when the turn has nothing to choose.
pub fn block(turn: &Turn, task_type: Option<&str>, text: &str, rng: &mut Random) -> Result<String, PyError> {
    if !turn.enabled {
        return Ok(String::new());
    }
    let domains = domains_for(turn.catalog, task_type, text);
    if !worth_it(text, &domains) {
        return Ok(String::new());
    }
    let main = &domains[0];
    let entry = turn.catalog.get(main).expect("ranked domains come from the catalog");
    let axes = items(entry.get("axes"))?;
    let lenses = items(entry.get("lenses"))?;
    let extra: Vec<Yaml> = match domains.get(1) {
        Some(second) => {
            let second = turn.catalog.get(second).expect("ranked");
            items(second.get("lenses"))?.iter().map(|x| Yaml::String(py_str(x))).collect()
        }
        None => Vec::new(),
    };
    let recent = style_history::recent(turn.history, &format!("think-lens-{main}"));
    let picked_axes = draw(&axes, AXES_PER_TURN, &[], rng);
    let mut picked_lenses = draw(&lenses, LENSES_PER_TURN - usize::from(!extra.is_empty()), &recent, rng);
    if !extra.is_empty() {
        let recent2 = style_history::recent(turn.history, &format!("think-lens-{}", domains[1]));
        picked_lenses.extend(draw(&extra, 1, &recent2, rng));
    }
    if turn.remember {
        for lens in &picked_lenses {
            style_history::remember_value(turn.history, &format!("think-lens-{main}"), json_of(lens));
        }
    }
    let autopilot = items(entry.get("autopilot"))?.iter().map(py_str).collect::<Vec<_>>().join("; ");
    let again = again_re().search(text).is_some();
    let label = if domains.len() == 1 { main.clone() } else { format!("{main} + {}", domains[1]) };
    let proof = entry.get("proof").map_or_else(|| "check the result against the request".to_string(), py_str);
    let mut lines = vec![
        format!("\n\n[THINK WIDER · {label}]"),
        "Your first idea is what every model would hand over. Before you answer or build, go past it:".to_string(),
        format!("1. Autopilot to beat (do not ship these unless they are truly best here): {autopilot}."),
        "2. Sketch three genuinely different approaches that differ on these axes; one of them should feel risky:"
            .to_string(),
    ];
    lines.extend(picked_axes.iter().map(|a| format!("   - {}", py_str(a))));
    lines.push("3. Look at them through these lenses:".to_string());
    lines.extend(picked_lenses.iter().map(|l| format!("   - {}", py_str(l))));
    lines.push(
        "4. Pick the strongest or combine two, and say in one line why it beats the obvious answer. Then build it \
         fully, not as a sketch."
            .to_string(),
    );
    lines.push(format!("5. Prove it: {proof}"));
    lines.push(
        "Do the exploring briefly, in your head or your plan; the user gets the finished result and one line on the \
         choice, not the brainstorm. When the request has exactly one right answer, just give it, correctly."
            .to_string(),
    );
    if again {
        lines.push(
            "The user is asking for something different: do not reuse the structure, method or look of what you \
             made earlier in this conversation. Change at least two of the axes above."
                .to_string(),
        );
    }
    Ok(lines.join("\n"))
}

/// Creative work samples a little wider; code and maths keep their precision.
pub fn temperature_for(domains: &[String], current: f64) -> f64 {
    // max(current, 0.8) as Python takes it: the first unless the second is greater (a NaN stays).
    match domains.first().map(String::as_str) {
        Some("design" | "writing") if 0.8 > current => 0.8,
        _ => current,
    }
}
