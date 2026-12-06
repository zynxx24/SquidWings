//! `wifid tool <name>`: the chat agent's Wi-Fi tools. addons/native.py runs them with the arguments as a JSON
//! object on stdin, and each prints one JSON answer. They ask the running daemon on loopback with its key, the
//! same calls the Wi-Fi page makes, so the daemon's own checks and its read-back after a change still apply.
//!
//! A change that can cut devices off (block, Wi-Fi name or password, a band off, channel, width or power, the
//! channel optimiser, a router restart) answers first with `ask` (the question for the user) and `action`
//! (exactly what would change), and does nothing. The harness runs it for real, with `confirmed` true and
//! `approved` that same action, only after the user's yes in their next message (rust/core/src/taint.rs).

use crate::http;
use serde_json::{Map, Value, json};
use std::io::{BufReader, Read, Write};
use std::net::{TcpStream, ToSocketAddrs};
use std::path::PathBuf;
use std::time::Duration;

const DEFAULT_LISTEN: &str = "127.0.0.1:8766";
const NOT_RUNNING: &str = "Layanan Wi-Fi (wifid) belum jalan. Buka halaman Wi-Fi sekali, atau jalankan: systemctl --user start squidwings-wifi";
/// What the chat sees of a device: who it is, how it is connected, whether it is in use or blocked.
const DEVICE_KEYS: [&str; 15] = [
    "name",
    "mac",
    "ip",
    "online",
    "conn",
    "band",
    "activity",
    "signal",
    "rssi",
    "rx_mbps",
    "blocked",
    "block_until",
    "is_new",
    "this_server",
    "active_min_24h",
];
const SSID_KEYS: [&str; 13] = [
    "band",
    "ssid",
    "enabled",
    "visible",
    "radio_on",
    "clients",
    "security",
    "isolation",
    "max_clients",
    "channel",
    "auto_channel",
    "width",
    "power",
];
const LIST_CAP: usize = 20;
const OWN_SERVER: &str = "Ini perangkat yang menjalankan SquidWings. Memblokirnya memutus akses ke aplikasi ini \
                          dari jauh, jadi tidak dilakukan.";

pub fn run(name: &str) -> Value {
    let mut input = String::new();
    if let Err(e) = std::io::stdin().read_to_string(&mut input) {
        return fail(format!("argumen tidak terbaca: {e}"));
    }
    let arguments = match serde_json::from_str::<Value>(if input.trim().is_empty() {
        "{}"
    } else {
        &input
    }) {
        Ok(Value::Object(map)) => map,
        _ => return fail("argumen harus satu objek JSON"),
    };
    let call = Call::new(arguments);
    let daemon = match Daemon::find() {
        Ok(daemon) => daemon,
        Err(message) => return fail(message),
    };
    let answer = match name {
        "wifi_status" => status(&daemon, &call),
        "wifi_history" => history(&daemon),
        "wifi_scan" => scan(&daemon),
        "wifi_action" => action(&daemon, &call),
        _ => Err(format!("tool {name} tidak dikenal")),
    };
    answer.unwrap_or_else(fail)
}

fn fail(message: impl Into<String>) -> Value {
    json!({"ok": false, "error": message.into()})
}

// ── the daemon ──────────────────────────────────────────────────────────────

struct Daemon {
    listen: String,
    key: String,
}

impl Daemon {
    /// Where the daemon listens and its key, as the Wi-Fi page finds them (addons/wifi/web/wifi_api.py).
    fn find() -> Result<Daemon, String> {
        let folder = ["SQUIDWINGS_WIFI_DIR", "SQUIDWINGS_ADDON_DATA"]
            .iter()
            .filter_map(|k| std::env::var(k).ok())
            .find(|v| !v.trim().is_empty())
            .map(PathBuf::from)
            .unwrap_or_else(crate::state::data_dir);
        let configured = std::fs::read_to_string(folder.join("config.json"))
            .ok()
            .and_then(|t| serde_json::from_str::<Value>(&t).ok())
            .and_then(|c| c["listen"].as_str().map(str::to_string));
        let listen = std::env::var("WIFI_LISTEN")
            .ok()
            .filter(|v| !v.trim().is_empty())
            .or(configured)
            .unwrap_or_else(|| DEFAULT_LISTEN.to_string());
        let listen = listen.trim().to_string();
        if !["127.0.0.1:", "localhost:", "[::1]:"]
            .iter()
            .any(|p| listen.starts_with(p))
        {
            return Err("WIFI_LISTEN harus alamat komputer ini (127.0.0.1:port)".to_string());
        }
        let key = std::fs::read_to_string(folder.join("key"))
            .map(|k| k.trim().to_string())
            .unwrap_or_default();
        if key.is_empty() {
            return Err(NOT_RUNNING.to_string());
        }
        Ok(Daemon { listen, key })
    }

    fn call(
        &self,
        method: &str,
        path: &str,
        body: Option<&Value>,
        timeout_s: u64,
    ) -> Result<(u16, Value), String> {
        let sock = self
            .listen
            .to_socket_addrs()
            .map_err(|e| format!("alamat layanan Wi-Fi tidak dikenal: {e}"))?
            .next()
            .ok_or_else(|| NOT_RUNNING.to_string())?;
        let stream = TcpStream::connect_timeout(&sock, Duration::from_secs(2))
            .map_err(|_| NOT_RUNNING.to_string())?;
        let timeout = Some(Duration::from_secs(timeout_s));
        stream
            .set_read_timeout(timeout)
            .and_then(|()| stream.set_write_timeout(timeout))
            .map_err(|e| e.to_string())?;
        let text = body.map(Value::to_string).unwrap_or_default();
        let head = format!(
            "{method} {path} HTTP/1.1\r\nHost: {}\r\nX-Wifi-Key: {}\r\nConnection: close\r\nContent-Type: \
             application/json\r\nContent-Length: {}\r\n\r\n{text}",
            self.listen,
            self.key,
            text.len()
        );
        (&stream)
            .write_all(head.as_bytes())
            .map_err(|e| format!("layanan Wi-Fi tidak bisa dihubungi: {e}"))?;
        let reply = http::read_reply(&mut BufReader::new(stream)).map_err(|e| match e.kind() {
            std::io::ErrorKind::WouldBlock | std::io::ErrorKind::TimedOut => {
                format!("Router tidak menjawab dalam {timeout_s} detik. Coba lagi sebentar.")
            }
            _ => format!("layanan Wi-Fi tidak bisa dihubungi: {e}"),
        })?;
        if reply.status == 401 {
            return Err("Kunci layanan Wi-Fi tidak cocok. Restart layanannya: systemctl --user restart squidwings-wifi"
                .to_string());
        }
        let value = serde_json::from_str(&reply.body)
            .map_err(|_| "Layanan Wi-Fi menjawab sesuatu yang tidak bisa dibaca.")?;
        Ok((reply.status, value))
    }

    fn get(&self, path: &str) -> Result<Value, String> {
        Ok(self.call("GET", path, None, 15)?.1)
    }
}

// ── the tools ───────────────────────────────────────────────────────────────

fn status(daemon: &Daemon, call: &Call) -> Result<Value, String> {
    let all = call.text("devices").eq_ignore_ascii_case("semua");
    let s = daemon.get("/status")?;
    let devices: Vec<Value> = s["devices"]
        .as_array()
        .map(|list| {
            list.iter()
                .filter(|d| all || d["online"].as_bool() == Some(true))
                .map(|d| pick(d, &DEVICE_KEYS))
                .collect()
        })
        .unwrap_or_default();
    let ssids: Vec<Value> = s["ssids"]
        .as_array()
        .map(|list| list.iter().map(|w| pick(w, &SSID_KEYS)).collect())
        .unwrap_or_default();
    Ok(json!({
        "ok": true, "router": pick(&s["router"], &["model", "software", "uptime_s"]), "internet": s["internet"],
        "fiber": s["optic"], "speed": s["speed"], "today": s["today"], "counts": s["counts"], "ssids": ssids,
        "devices": devices, "health": s["health"], "rebooting_until": s["rebooting_until"],
        "note": "Perangkat: hanya yang online, kecuali devices=\"semua\". Untuk mengubah sesuatu pakai wifi_action.",
    }))
}

fn history(daemon: &Daemon) -> Result<Value, String> {
    let usage = daemon.get("/history")?;
    let mut events = daemon.get("/events?after=0")?["events"]
        .as_array()
        .cloned()
        .unwrap_or_default();
    let extra = events.len().saturating_sub(LIST_CAP);
    events.drain(..extra);
    Ok(json!({"ok": true, "usage": cut(usage), "events": events}))
}

fn scan(daemon: &Daemon) -> Result<Value, String> {
    let found = daemon.call("POST", "/scan", Some(&json!({})), 45)?.1;
    if let Some(error) = found["error"].as_str() {
        return Err(format!("Pindai Wi-Fi gagal: {error}"));
    }
    Ok(
        json!({"ok": true, "networks": cut(found["networks"].clone()), "channels": found["channels"]}),
    )
}

/// Kinds that can cut a device or the whole house off: they wait for the user's yes.
const ASKS_FIRST: [&str; 6] = ["block", "wifi", "radio", "advanced", "optimize", "reboot"];

fn action(daemon: &Daemon, call: &Call) -> Result<Value, String> {
    let kind = call.word(
        "kind",
        &[
            "block", "unblock", "rename", "wifi", "radio", "advanced", "optimize", "reboot",
            "relogin", "refresh",
        ],
    )?;
    let mut body = Map::new();
    body.insert("kind".into(), json!(kind));
    let mut said: Vec<String> = Vec::new(); // what the action changes, for the approval and the question
    let device = if matches!(kind.as_str(), "block" | "unblock" | "rename") {
        let mac = call.mac()?;
        body.insert("mac".into(), json!(mac));
        said.push(mac.clone());
        let found = find_device(daemon, &mac)?;
        if kind == "block" && found["this_server"].as_bool() == Some(true) {
            // wifid refuses it too: asking first would only end in a refusal after the user's yes.
            return Err(OWN_SERVER.to_string());
        }
        Some(found)
    } else {
        None
    };
    if matches!(kind.as_str(), "wifi" | "radio" | "advanced") {
        let band = call.word("band", &["2g", "5g"])?;
        body.insert("band".into(), json!(band));
        said.push(band);
    }
    match kind.as_str() {
        "block" => {
            if let Some(minutes) = call.whole("minutes", 0, 60 * 24 * 30)? {
                body.insert("minutes".into(), json!(minutes));
                said.push(format!("{minutes} menit"));
            }
        }
        "rename" => {
            let name = call.text("name");
            if name.is_empty() || name.chars().count() > 32 {
                return Err("name (nama perangkat) wajib, paling panjang 32 huruf".to_string());
            }
            said.push(format!("nama {name}"));
            body.insert("name".into(), json!(name));
        }
        "radio" => {
            let enabled = call
                .flag("enabled")
                .ok_or("enabled (true untuk nyala, false untuk mati) wajib diisi")?;
            body.insert("enabled".into(), json!(enabled));
            said.push(if enabled { "nyala" } else { "mati" }.to_string());
        }
        "wifi" => {
            if call.has("ssid") {
                let ssid = call.text("ssid");
                if ssid.chars().count() > 32 {
                    return Err("ssid paling panjang 32 huruf".to_string());
                }
                said.push(format!("nama {ssid}"));
                body.insert("ssid".into(), json!(ssid));
            }
            if call.has("password") {
                let password = call.text("password");
                if !(8..=64).contains(&password.chars().count()) {
                    return Err("password Wi-Fi harus 8 sampai 64 huruf".to_string());
                }
                said.push(format!("password baru #{:06x}", fingerprint(&password)));
                body.insert("password".into(), json!(password));
            }
            for flag in ["enabled", "visible", "isolation"] {
                if let Some(on) = call.flag(flag) {
                    said.push(format!("{flag} {on}"));
                    body.insert(flag.into(), json!(on));
                }
            }
            if call.has("security") {
                let security =
                    call.word("security", &["wpa2-psk", "wpa/wpa2-psk", "wpa2/wpa3-psk"])?;
                said.push(format!("keamanan {security}"));
                body.insert("security".into(), json!(security));
            }
            if let Some(n) = call.whole("max_clients", 1, 64)? {
                said.push(format!("maks {n} perangkat"));
                body.insert("max_clients".into(), json!(n));
            }
        }
        "advanced" => {
            for (field, low, high) in [("channel", 0, 165), ("width", 0, 3), ("power", 20, 100)] {
                if let Some(v) = call.whole(field, low, high)? {
                    if field == "power" && v % 20 != 0 {
                        return Err("power harus 20, 40, 60, 80, atau 100".to_string());
                    }
                    said.push(format!("{field} {v}"));
                    body.insert(field.into(), json!(v));
                }
            }
            if call.has("standard") {
                let standard = call.word(
                    "standard",
                    &[
                        "11b", "11g", "11n", "11bg", "11gn", "11bgn", "11a", "11na", "11ac",
                    ],
                )?;
                said.push(format!("standar {standard}"));
                body.insert("standard".into(), json!(standard));
            }
        }
        _ => {}
    }
    if matches!(kind.as_str(), "wifi" | "advanced") && body.len() <= 2 {
        return Err("Tidak ada yang diubah: isi setelan yang mau diganti.".to_string());
    }
    let action = format!("{kind} {}", said.join(", ")).trim().to_string();
    if ASKS_FIRST.contains(&kind.as_str()) && !call.confirmed {
        let ask = question(&kind, &body, device.as_ref());
        return Ok(json!({"ok": true, "ask": ask, "action": action}));
    }
    if ASKS_FIRST.contains(&kind.as_str()) && call.approved != action {
        return Err(format!(
            "Yang disetujui ({}) tidak sama dengan yang akan diubah ({action}). Tanyakan lagi.",
            call.approved
        ));
    }
    if kind == "reboot" {
        body.insert("confirm".into(), json!("RESTART"));
    }
    let timeout = if kind == "optimize" { 300 } else { 120 };
    let (code, outcome) = daemon.call("POST", "/action", Some(&Value::Object(body)), timeout)?;
    let message = outcome["message"].as_str().unwrap_or("").to_string();
    if code != 200 || outcome["ok"].as_bool() != Some(true) {
        return Err(if message.is_empty() {
            "Perubahan gagal.".to_string()
        } else {
            message
        });
    }
    Ok(json!({"ok": true, "done": message, "verified": outcome["verified"]}))
}

fn find_device(daemon: &Daemon, mac: &str) -> Result<Value, String> {
    let s = daemon.get("/status")?;
    let found = s["devices"]
        .as_array()
        .and_then(|list| list.iter().find(|d| d["mac"].as_str() == Some(mac)));
    found.map(|d| pick(d, &DEVICE_KEYS)).ok_or_else(|| {
        format!("Perangkat {mac} tidak dikenal router. Lihat daftar dengan wifi_status devices=\"semua\".")
    })
}

fn question(kind: &str, body: &Map<String, Value>, device: Option<&Value>) -> String {
    let band = match body.get("band").and_then(Value::as_str) {
        Some("5g") => "5 GHz",
        _ => "2,4 GHz",
    };
    match kind {
        "block" => {
            let d = device.cloned().unwrap_or(Value::Null);
            let mac = body["mac"].as_str().unwrap_or("");
            // A device the router has no name for is listed under its MAC: say it once.
            let who = match d["name"].as_str().filter(|n| !n.is_empty() && !n.eq_ignore_ascii_case(mac)) {
                Some(name) => format!("{name} ({mac})"),
                None => format!("perangkat {mac}"),
            };
            let until = match body.get("minutes").and_then(Value::as_u64) {
                Some(m) if m > 0 => format!("selama {}", crate::daemon::human_minutes(m)),
                _ => "sampai dibuka lagi".to_string(),
            };
            format!("Blokir {who} {until}? Perangkat itu langsung putus dari internet. Jawab ya untuk memblokir.")
        }
        "wifi" => {
            let mut parts = Vec::new();
            if let Some(ssid) = body.get("ssid").and_then(Value::as_str) {
                parts.push(format!("nama jadi \"{ssid}\""));
            }
            if body.contains_key("password") {
                parts.push("password diganti".to_string());
            }
            for (key, on, off) in [("enabled", "dinyalakan", "dimatikan"), ("visible", "terlihat", "disembunyikan"),
                                   ("isolation", "isolasi nyala", "isolasi mati")] {
                if let Some(v) = body.get(key).and_then(Value::as_bool) {
                    parts.push((if v { on } else { off }).to_string());
                }
            }
            if let Some(s) = body.get("security").and_then(Value::as_str) {
                parts.push(format!("keamanan {s}"));
            }
            if let Some(n) = body.get("max_clients") {
                parts.push(format!("maksimal {n} perangkat"));
            }
            format!("Ubah Wi-Fi {band}: {}? Perangkat di band ini akan putus dan harus sambung ulang. Jawab ya untuk \
                     mengubah.", parts.join(", "))
        }
        "radio" => {
            if body.get("enabled").and_then(Value::as_bool) == Some(true) {
                format!("Nyalakan radio {band}? Jawab ya untuk menyalakan.")
            } else {
                format!("Matikan radio {band}? Semua perangkat di {band} putus sampai dinyalakan lagi. Jawab ya untuk \
                         mematikan.")
            }
        }
        "advanced" => {
            let parts: Vec<String> = ["channel", "width", "power", "standard"]
                .iter()
                .filter_map(|k| body.get(*k).map(|v| format!("{k} {}", v.to_string().trim_matches('"'))))
                .collect();
            format!("Ubah radio {band}: {}? Wi-Fi {band} putus sebentar saat radio dimuat ulang. Jawab ya untuk \
                     mengubah.", parts.join(", "))
        }
        "optimize" => "Pindahkan kedua band ke channel paling sepi dari hasil pindai? Wi-Fi putus sebentar saat radio \
                       dimuat ulang. Jawab ya untuk lanjut."
            .to_string(),
        _ => "Restart router? Internet dan Wi-Fi mati sekitar 2 sampai 3 menit. Jawab ya untuk restart.".to_string(),
    }
}

// ── small helpers ───────────────────────────────────────────────────────────

/// A short, stable mark for a new password, so the approval names it without showing it (FNV-1a).
fn fingerprint(text: &str) -> u32 {
    text.bytes().fold(0x811c_9dc5u32, |h, b| {
        (h ^ u32::from(b)).wrapping_mul(0x0100_0193)
    }) & 0x00ff_ffff
}

fn pick(value: &Value, keys: &[&str]) -> Value {
    Value::Object(
        keys.iter()
            .filter_map(|k| value.get(*k).map(|v| (k.to_string(), v.clone())))
            .collect(),
    )
}

/// A report with every long list cut to its newest items.
fn cut(mut value: Value) -> Value {
    fn walk(value: &mut Value) {
        match value {
            Value::Array(items) => {
                let extra = items.len().saturating_sub(LIST_CAP);
                items.drain(..extra);
                items.iter_mut().for_each(walk);
            }
            Value::Object(map) => map.values_mut().for_each(walk),
            _ => {}
        }
    }
    walk(&mut value);
    value
}

/// The arguments: what the model sent, plus `confirmed` and `approved`, which only the harness sets.
struct Call {
    map: Map<String, Value>,
    confirmed: bool,
    approved: String,
}

impl Call {
    fn new(mut map: Map<String, Value>) -> Call {
        let confirmed = matches!(map.remove("confirmed"), Some(Value::Bool(true)));
        let approved = match map.remove("approved") {
            Some(Value::String(action)) => action,
            _ => String::new(),
        };
        Call {
            map,
            confirmed,
            approved,
        }
    }

    fn has(&self, name: &str) -> bool {
        match self.map.get(name) {
            None | Some(Value::Null) => false,
            Some(Value::String(s)) => !s.trim().is_empty(),
            Some(_) => true,
        }
    }

    fn text(&self, name: &str) -> String {
        match self.map.get(name) {
            None | Some(Value::Null) => String::new(),
            Some(Value::String(s)) => s.trim().to_string(),
            Some(other) => other.to_string(),
        }
    }

    fn word(&self, name: &str, allowed: &[&str]) -> Result<String, String> {
        let value = self.text(name).to_lowercase();
        if allowed.contains(&value.as_str()) {
            Ok(value)
        } else {
            Err(format!(
                "{name} harus salah satu dari: {}",
                allowed.join(", ")
            ))
        }
    }

    fn mac(&self) -> Result<String, String> {
        let mac = self.text("mac").to_uppercase().replace('-', ":");
        let parts: Vec<&str> = mac.split(':').collect();
        if parts.len() == 6
            && parts
                .iter()
                .all(|p| p.len() == 2 && p.chars().all(|c| c.is_ascii_hexdigit()))
        {
            Ok(mac)
        } else {
            Err(
                "mac harus alamat MAC perangkat, misalnya A4:5E:60:12:34:56 (lihat wifi_status)"
                    .to_string(),
            )
        }
    }

    /// A whole number in `low..=high`, or None when not given.
    fn whole(&self, name: &str, low: i64, high: i64) -> Result<Option<i64>, String> {
        let value = match self.map.get(name) {
            None | Some(Value::Null) => return Ok(None),
            Some(Value::String(s)) if s.trim().is_empty() => return Ok(None),
            Some(Value::String(s)) => s.trim().parse::<f64>().ok(),
            Some(Value::Number(n)) => n.as_f64(),
            Some(_) => None,
        };
        match value {
            Some(v) if v.fract() == 0.0 && (low as f64..=high as f64).contains(&v) => {
                Ok(Some(v as i64))
            }
            _ => Err(format!("{name} harus angka bulat {low} sampai {high}")),
        }
    }

    fn flag(&self, name: &str) -> Option<bool> {
        match self.map.get(name) {
            Some(Value::Bool(b)) => Some(*b),
            Some(Value::String(s)) => match s.trim().to_lowercase().as_str() {
                "true" | "ya" | "yes" | "1" | "on" | "nyala" => Some(true),
                "false" | "tidak" | "no" | "0" | "off" | "mati" => Some(false),
                _ => None,
            },
            Some(Value::Number(n)) => n.as_f64().map(|v| v != 0.0),
            _ => None,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn call(value: Value) -> Call {
        match value {
            Value::Object(map) => Call::new(map),
            _ => unreachable!(),
        }
    }

    #[test]
    fn a_new_password_is_named_without_being_shown() {
        assert_eq!(fingerprint("rahasia123"), fingerprint("rahasia123"));
        assert_ne!(fingerprint("rahasia123"), fingerprint("rahasia124"));
        assert!(fingerprint("rahasia123") <= 0x00ff_ffff);
    }

    #[test]
    fn arguments_are_read_as_meant_and_only_the_harness_confirms() {
        let c = call(
            json!({"mac": "a4-5e-60-12-34-56", "minutes": "30", "enabled": "mati", "confirmed": "true"}),
        );
        assert_eq!(c.mac(), Ok("A4:5E:60:12:34:56".to_string()));
        assert_eq!(c.whole("minutes", 0, 100), Ok(Some(30)));
        assert_eq!(c.flag("enabled"), Some(false));
        assert!(!c.confirmed, "only a real true from the harness");
        assert!(call(json!({"mac": "nope"})).mac().is_err());
        assert!(call(json!({"power": 70})).whole("power", 20, 100).is_ok());
    }

    #[test]
    fn the_question_says_what_the_user_loses() {
        let mut body = Map::new();
        body.insert("band".into(), json!("5g"));
        body.insert("password".into(), json!("rahasia123"));
        let ask = question("wifi", &body, None);
        assert!(
            ask.contains("5 GHz")
                && ask.contains("password diganti")
                && !ask.contains("rahasia123")
        );
        assert!(question("reboot", &Map::new(), None).contains("2 sampai 3 menit"));
        let mut block = Map::new();
        block.insert("mac".into(), json!("A4:5E:60:12:34:56"));
        let unnamed = json!({"name": "A4:5E:60:12:34:56"});
        assert!(
            question("block", &block, Some(&unnamed))
                .starts_with("Blokir perangkat A4:5E:60:12:34:56 sampai")
        );
    }
}
