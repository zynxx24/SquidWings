//! Where wifid finds the router and its login. Each setting is looked up in order: the process environment,
//! the SquidWings `.env` file (path in SQUIDWINGS_ENV_FILE; only the WIFI_* lines are read), then
//! config.json in the data folder (the older way, still honoured).
//!
//!     WIFI_ROUTER_TYPE=huawei-ont     the only type so far (see SUPPORTED)
//!     WIFI_ROUTER_HOST=192.168.1.1
//!     WIFI_ROUTER_USER=...
//!     WIFI_ROUTER_PASSWORD=...
//!     WIFI_LISTEN=127.0.0.1:8766      wifid's loopback API
//!     WIFI_UTC_OFFSET_MINUTES=480     optional; the system clock's offset otherwise

use crate::router::Account;
use serde_json::Value;
use std::collections::HashMap;
use std::path::Path;

/// Router types wifid can talk to, with the models they were checked on.
pub const SUPPORTED: [(&str, &str); 1] = [(
    "huawei-ont",
    "Huawei ONT dengan halaman web .asp: diuji di EG8145V5 (firmware V5R020C10S212)",
)];

pub struct Settings {
    pub account: Account,
    pub listen: String,
    pub utc_offset_minutes: Option<i64>,
}

/// KEY=VALUE lines of a .env file, WIFI_* keys only. Quotes around a value are removed; `#` starts a comment
/// line. Nothing else from the file is kept in memory.
pub fn parse_env(text: &str) -> HashMap<String, String> {
    text.lines()
        .filter_map(|line| {
            let line = line.trim();
            let line = line.strip_prefix("export ").unwrap_or(line);
            if line.starts_with('#') {
                return None;
            }
            let (k, v) = line.split_once('=')?;
            let k = k.trim();
            if !k.starts_with("WIFI_") {
                return None;
            }
            let v = v.trim();
            let v = if v.len() >= 2
                && ((v.starts_with('"') && v.ends_with('"'))
                    || (v.starts_with('\'') && v.ends_with('\'')))
            {
                &v[1..v.len() - 1]
            } else {
                v
            };
            Some((k.to_string(), v.to_string()))
        })
        .collect()
}

pub fn resolve(
    env: &dyn Fn(&str) -> Option<String>,
    dotenv: &HashMap<String, String>,
    config: &Value,
) -> Result<Settings, String> {
    let get = |key: &str, json_key: &str| -> String {
        env(key)
            .filter(|v| !v.trim().is_empty())
            .or_else(|| dotenv.get(key).cloned().filter(|v| !v.trim().is_empty()))
            .or_else(|| {
                config
                    .get(json_key)
                    .and_then(Value::as_str)
                    .map(String::from)
            })
            .unwrap_or_default()
            .trim()
            .to_string()
    };
    let kind = get("WIFI_ROUTER_TYPE", "type");
    let kind = if kind.is_empty() {
        "huawei-ont".to_string()
    } else {
        kind.to_lowercase()
    };
    if !SUPPORTED.iter().any(|(k, _)| *k == kind) {
        let list: Vec<String> = SUPPORTED
            .iter()
            .map(|(k, what)| format!("{k} ({what})"))
            .collect();
        return Err(format!(
            "Router tipe \"{kind}\" belum didukung. Yang didukung: {}.",
            list.join("; ")
        ));
    }
    let host = get("WIFI_ROUTER_HOST", "host");
    let host = host
        .trim_start_matches("http://")
        .trim_end_matches('/')
        .to_string();
    let account = Account {
        host,
        username: get("WIFI_ROUTER_USER", "username"),
        password: get("WIFI_ROUTER_PASSWORD", "password"),
    };
    if account.host.is_empty() || account.username.is_empty() || account.password.is_empty() {
        return Err("Alamat, username, atau password router belum diisi. Isi WIFI_ROUTER_HOST, WIFI_ROUTER_USER, dan WIFI_ROUTER_PASSWORD di .env, lalu restart layanan squidwings-wifi.".into());
    }
    if account.host.starts_with("https://") || account.host.contains(['/', ' ']) {
        return Err("WIFI_ROUTER_HOST harus alamat saja, misalnya 192.168.1.1 (tanpa https atau garis miring).".into());
    }
    let listen = get("WIFI_LISTEN", "listen");
    let listen = if listen.is_empty() {
        "127.0.0.1:8766".to_string()
    } else {
        listen
    };
    if !(listen.starts_with("127.")
        || listen.starts_with("[::1]")
        || listen.starts_with("localhost:"))
    {
        return Err("WIFI_LISTEN harus alamat loopback (127.0.0.1:port), supaya API wifid tidak terbuka ke jaringan.".into());
    }
    let offset = env("WIFI_UTC_OFFSET_MINUTES")
        .or_else(|| dotenv.get("WIFI_UTC_OFFSET_MINUTES").cloned())
        .and_then(|v| v.trim().parse().ok())
        .or_else(|| config.get("utc_offset_minutes").and_then(Value::as_i64));
    Ok(Settings {
        account,
        listen,
        utc_offset_minutes: offset,
    })
}

/// Settings from the real environment, the .env file and config.json in `dir`.
pub fn load(dir: &Path) -> Result<Settings, String> {
    let dotenv = std::env::var("SQUIDWINGS_ENV_FILE")
        .ok()
        .and_then(|p| std::fs::read_to_string(p).ok())
        .map(|t| parse_env(&t))
        .unwrap_or_default();
    let config = std::fs::read_to_string(dir.join("config.json"))
        .ok()
        .and_then(|t| serde_json::from_str(&t).ok())
        .unwrap_or(Value::Null);
    resolve(&|k| std::env::var(k).ok(), &dotenv, &config)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn env_file_keeps_only_wifi_lines() {
        let env = parse_env(
            "# komentar\nOPENAI_API_KEY=sk-x\nWIFI_ROUTER_HOST=\"192.168.1.1\"\nexport WIFI_ROUTER_USER='admin'\nWIFI_ROUTER_PASSWORD=a=b#c\n",
        );
        assert_eq!(env.len(), 3);
        assert_eq!(env["WIFI_ROUTER_HOST"], "192.168.1.1");
        assert_eq!(env["WIFI_ROUTER_USER"], "admin");
        assert_eq!(env["WIFI_ROUTER_PASSWORD"], "a=b#c");
    }

    #[test]
    fn order_env_then_dotenv_then_config() {
        let dotenv = parse_env("WIFI_ROUTER_HOST=10.0.0.1\nWIFI_ROUTER_USER=dari-env\n");
        let config = json!({"host": "192.168.1.1", "username": "lama", "password": "rahasia1"});
        let s = resolve(
            &|k| (k == "WIFI_ROUTER_HOST").then(|| "http://172.16.0.1/".to_string()),
            &dotenv,
            &config,
        )
        .unwrap();
        assert_eq!(
            (
                s.account.host.as_str(),
                s.account.username.as_str(),
                s.account.password.as_str()
            ),
            ("172.16.0.1", "dari-env", "rahasia1")
        );
        assert_eq!(s.listen, "127.0.0.1:8766");
    }

    #[test]
    fn refuses_unknown_type_missing_login_and_open_listen() {
        let none = |_: &str| None;
        let base = json!({"host": "192.168.1.1", "username": "u", "password": "p"});
        assert!(
            resolve(&none, &parse_env("WIFI_ROUTER_TYPE=zte"), &base)
                .err()
                .unwrap_or_default()
                .contains("belum didukung")
        );
        assert!(resolve(&none, &HashMap::new(), &json!({"host": "192.168.1.1"})).is_err());
        assert!(resolve(&none, &parse_env("WIFI_LISTEN=0.0.0.0:8766"), &base).is_err());
        assert!(resolve(&none, &parse_env("WIFI_ROUTER_TYPE=Huawei-ONT"), &base).is_ok());
    }
}
