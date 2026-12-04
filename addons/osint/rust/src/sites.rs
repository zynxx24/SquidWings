//! Maigret's site database (`maigret/resources/data.json`, MIT, pinned in addons/osint/data): every
//! site with its engine template merged in, as `MaigretSite.update_from_engine` does, and the ranking
//! `ranked_sites_dict` makes.

use serde_json::{Map, Value};
use std::io::Read;
use std::path::Path;

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Site {
    pub name: String,
    pub url: String,
    pub url_main: String,
    pub url_subpath: String,
    pub url_probe: Option<String>,
    pub check_type: String,
    pub presense: Vec<String>,
    pub absence: Vec<String>,
    pub errors: Vec<(String, String)>,
    pub headers: Vec<(String, String)>,
    pub regex_check: Option<String>,
    /// Alexa rank; sites without one come last, as `sys.maxsize` puts them.
    pub rank: u64,
    pub tags: Vec<String>,
    pub engine: Option<String>,
    pub disabled: bool,
    pub protocol: Option<String>,
    pub id_type: String,
    pub method: Option<String>,
    pub payload: Option<Value>,
    pub head_only: bool,
    pub ignore403: bool,
}

/// Read the database: plain JSON, or gzip when the name ends in `.gz`.
pub fn load(path: &Path) -> Result<Vec<Site>, String> {
    let raw = std::fs::read(path).map_err(|err| format!("database situs tidak terbaca ({}): {err}", path.display()))?;
    let text = if path.extension().is_some_and(|e| e == "gz") {
        let mut out = String::new();
        flate2::read::GzDecoder::new(raw.as_slice())
            .read_to_string(&mut out)
            .map_err(|err| format!("database situs rusak: {err}"))?;
        out
    } else {
        String::from_utf8(raw).map_err(|err| format!("database situs bukan UTF-8: {err}"))?
    };
    parse(&text)
}

pub fn parse(text: &str) -> Result<Vec<Site>, String> {
    let data: Value = serde_json::from_str(text).map_err(|err| format!("database situs bukan JSON: {err}"))?;
    let engines = data.get("engines").and_then(Value::as_object).cloned().unwrap_or_default();
    let sites = data.get("sites").and_then(Value::as_object).ok_or("database situs tanpa bagian \"sites\"")?;
    Ok(sites
        .iter()
        .filter_map(|(name, entry)| {
            let mut entry = entry.as_object()?.clone();
            if let Some(engine) = entry.get("engine").and_then(Value::as_str).and_then(|e| engines.get(e))
                && let Some(template) = engine.get("site").and_then(Value::as_object)
            {
                merge_engine(&mut entry, template);
            }
            Some(site(name, &entry))
        })
        .collect())
}

/// `update_from_engine`: an engine's dicts update the site's (the engine's keys win), its lists come
/// after the site's, and its plain values fill only what the site did not state.
fn merge_engine(entry: &mut Map<String, Value>, template: &Map<String, Value>) {
    for (key, value) in template {
        match value {
            Value::Object(items) => {
                let target = entry.entry(key.clone()).or_insert_with(|| Value::Object(Map::new()));
                if let Value::Object(target) = target {
                    for (k, v) in items {
                        target.insert(k.clone(), v.clone());
                    }
                }
            }
            Value::Array(items) => {
                let mut joined = entry.get(key).and_then(Value::as_array).cloned().unwrap_or_default();
                joined.extend(items.iter().cloned());
                entry.insert(key.clone(), Value::Array(joined));
            }
            _ => {
                entry.entry(key.clone()).or_insert_with(|| value.clone());
            }
        }
    }
}

fn text(entry: &Map<String, Value>, key: &str) -> Option<String> {
    entry.get(key).and_then(Value::as_str).map(str::to_string)
}

fn texts(entry: &Map<String, Value>, key: &str) -> Vec<String> {
    entry
        .get(key)
        .and_then(Value::as_array)
        .map(|items| items.iter().filter_map(Value::as_str).map(str::to_string).collect())
        .unwrap_or_default()
}

fn pairs(entry: &Map<String, Value>, key: &str) -> Vec<(String, String)> {
    entry
        .get(key)
        .and_then(Value::as_object)
        .map(|items| items.iter().filter_map(|(k, v)| Some((k.clone(), v.as_str()?.to_string()))).collect())
        .unwrap_or_default()
}

fn flag(entry: &Map<String, Value>, key: &str) -> bool {
    entry.get(key).and_then(Value::as_bool).unwrap_or(false)
}

fn site(name: &str, entry: &Map<String, Value>) -> Site {
    Site {
        name: name.to_string(),
        url: text(entry, "url").unwrap_or_default(),
        url_main: text(entry, "urlMain").unwrap_or_default(),
        url_subpath: text(entry, "urlSubpath").unwrap_or_default(),
        url_probe: text(entry, "urlProbe"),
        check_type: text(entry, "checkType").unwrap_or_default(),
        presense: texts(entry, "presenseStrs"),
        absence: texts(entry, "absenceStrs"),
        errors: pairs(entry, "errors"),
        headers: pairs(entry, "headers"),
        regex_check: text(entry, "regexCheck"),
        rank: entry.get("alexaRank").and_then(Value::as_u64).unwrap_or(u64::MAX),
        tags: texts(entry, "tags"),
        engine: text(entry, "engine"),
        disabled: flag(entry, "disabled"),
        protocol: text(entry, "protocol"),
        id_type: text(entry, "type").unwrap_or_else(|| "username".into()),
        method: text(entry, "requestMethod"),
        payload: entry.get("requestPayload").cloned(),
        head_only: flag(entry, "requestHeadOnly"),
        ignore403: flag(entry, "ignore403"),
    }
}

/// `ranked_sites_dict(top, tags)` without disabled sites: the sites for usernames, a tag (or engine
/// name) from `tags` when any are given, by rank, the first `top`.
pub fn ranked(sites: &[Site], top: usize, tags: &[String]) -> Vec<Site> {
    let wanted: Vec<String> = tags.iter().map(|t| t.to_lowercase()).collect();
    let mut chosen: Vec<&Site> = sites
        .iter()
        .filter(|s| !s.disabled && s.id_type == "username")
        .filter(|s| {
            wanted.is_empty()
                || s.tags.iter().any(|t| wanted.contains(&t.to_lowercase()))
                || s.engine.as_ref().is_some_and(|e| wanted.contains(&e.to_lowercase()))
        })
        .collect();
    chosen.sort_by_key(|s| s.rank);
    chosen.into_iter().take(top).cloned().collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    const DB: &str = r#"{
      "engines": {"Forum": {"name": "Forum", "site": {"checkType": "message", "absenceStrs": ["engine-missing"],
        "errors": {"Banned": "engine error"}, "url": "{urlMain}/members/{username}", "presenseStrs": ["profile"]}}},
      "sites": {
        "Big": {"url": "https://big.example/{username}", "urlMain": "https://big.example", "checkType": "status_code",
                "alexaRank": 5, "tags": ["social"]},
        "Small": {"engine": "Forum", "urlMain": "https://forum.example", "absenceStrs": ["site-missing"],
                  "errors": {"Banned": "site error", "Wait": "slow down"}, "checkType": "status_code", "tags": ["id"]},
        "Off": {"url": "https://off.example/{username}", "disabled": true, "alexaRank": 1},
        "Steam": {"url": "https://s.example/{username}", "type": "steam_id", "alexaRank": 2}
      }}"#;

    #[test]
    fn an_engine_fills_what_the_site_left_out() {
        let sites = parse(DB).expect("db");
        let small = sites.iter().find(|s| s.name == "Small").expect("Small");
        assert_eq!(small.url, "{urlMain}/members/{username}");
        assert_eq!(small.check_type, "status_code", "the site's own value wins");
        assert_eq!(small.absence, ["site-missing", "engine-missing"]);
        assert_eq!(small.errors, [("Banned".into(), "engine error".into()), ("Wait".into(), "slow down".into())]);
        assert_eq!(small.rank, u64::MAX);
    }

    #[test]
    fn ranking_leaves_out_disabled_and_other_id_types() {
        let sites = parse(DB).expect("db");
        let names = |v: Vec<Site>| v.into_iter().map(|s| s.name).collect::<Vec<_>>();
        assert_eq!(names(ranked(&sites, 10, &[])), ["Big", "Small"]);
        assert_eq!(names(ranked(&sites, 1, &[])), ["Big"]);
        assert_eq!(names(ranked(&sites, 10, &["ID".into()])), ["Small"]);
        assert_eq!(names(ranked(&sites, 10, &["forum".into()])), ["Small"]);
    }

    #[test]
    fn the_pinned_database_loads() {
        let path = Path::new(env!("CARGO_MANIFEST_DIR")).join("../data/maigret_sites.json.gz");
        let sites = load(&path).expect("pinned database");
        assert!(sites.len() > 10_000, "{}", sites.len());
        let github = sites.iter().find(|s| s.name == "GitHub").expect("GitHub");
        assert_eq!(github.url, "https://github.com/{username}");
        assert!(ranked(&sites, 500, &[]).len() == 500);
    }
}
