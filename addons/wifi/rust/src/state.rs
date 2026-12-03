//! Everything the daemon knows: the latest router readings, traffic history, devices seen before, timed
//! blocks and the activity log. Kept in memory, saved to the data folder so a restart keeps the history.

use crate::parse::{
    self, Assoc, Counters, Filters, Internet, Optic, Radio, RadioCfg, RouterInfo, UserDev, Wlan,
};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet, HashMap, VecDeque};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

pub const LIVE_KEEP: usize = 1200; // 1 hour at one sample per 3 s
pub const MINUTES_KEEP: usize = 1440; // 24 hours
pub const EVENTS_KEEP: usize = 400;
pub const USAGE_DAYS: usize = 62;
pub const NEW_FOR_S: u64 = 24 * 3600;
pub const OPTIC_LOW_DBM: f64 = -27.0;

pub fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

pub fn now_f() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

/// The local calendar date (YYYY-MM-DD) of a Unix time, for the given offset from UTC.
pub fn local_date(epoch: u64, offset_s: i64) -> String {
    let days = (epoch as i64 + offset_s).div_euclid(86_400);
    // Howard Hinnant's civil_from_days.
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let y = yoe + era * 400 + i64::from(m <= 2);
    format!("{y:04}-{m:02}-{d:02}")
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct Known {
    pub first_seen: u64,
    pub last_seen: u64,
    pub name: String,
    pub ip: String,
    pub conn: String,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Event {
    pub id: u64,
    pub t: u64,
    pub kind: String,
    pub text: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub mac: Option<String>,
}

#[derive(Clone, Copy, Debug, Default, Serialize, Deserialize)]
pub struct Minute {
    pub t: u64,
    pub down: f64,
    pub up: f64,
    pub peak_down: f64,
    pub devices: u32,
}

#[derive(Clone, Debug, Default, Serialize)]
pub struct Health {
    pub logged_in: bool,
    pub last_ok: u64,
    pub last_error: String,
    pub error_at: u64,
    pub fetch_ms: BTreeMap<String, u64>,
    pub logins: u64,
    pub login_held: Option<String>,
    pub started: u64,
}

#[derive(Default)]
struct MinuteAcc {
    minute: u64,
    down: f64,
    up: f64,
    peak: f64,
    n: u32,
}

#[derive(Default)]
pub struct State {
    pub info: RouterInfo,
    pub internet: Option<Internet>,
    pub optic: Option<Optic>,
    pub wlans: Vec<Wlan>,
    pub radio_cfgs: Vec<RadioCfg>,
    pub radios: Vec<Radio>,
    pub live_channels: BTreeMap<u8, u32>,
    pub filters: Filters,
    pub filters_read: bool,
    pub userdevs: Vec<UserDev>,
    pub assoc: Vec<Assoc>,
    pub known: BTreeMap<String, Known>,
    pub timers: BTreeMap<String, u64>,
    pub activity: BTreeMap<String, Activity>,
    pub events: VecDeque<Event>,
    next_id: u64,
    pub live: VecDeque<[f64; 3]>,
    pub minutes: VecDeque<Minute>,
    pub usage: BTreeMap<String, [u64; 2]>,
    last_counter: Option<(f64, Counters)>,
    acc: MinuteAcc,
    absent: HashMap<String, u8>,
    online: BTreeSet<String>,
    devices_read: bool,
    pub health: Health,
    pub rebooting_until: u64,
    pub neighbours: Option<(u64, Vec<parse::Neighbour>)>,
    optic_low: bool,
    pub offset_s: i64,
    pub dirty: bool,
}

#[derive(Serialize, Deserialize, Default)]
struct Saved {
    #[serde(default)]
    known: BTreeMap<String, Known>,
    #[serde(default)]
    timers: BTreeMap<String, u64>,
    #[serde(default)]
    events: VecDeque<Event>,
    #[serde(default)]
    minutes: VecDeque<Minute>,
    #[serde(default)]
    usage: BTreeMap<String, [u64; 2]>,
    #[serde(default)]
    activity: BTreeMap<String, Activity>,
}

/// How long a Wi-Fi device still counts as in use after the last reading that showed it awake.
pub const AWAKE_FOR_S: u64 = 30;
pub const SLOT_S: u64 = 300;
pub const SLOTS: u64 = 288;

/// A Wi-Fi device's use over the last day. The radio reports each client's power-save state: a phone with its
/// screen off parks its Wi-Fi in power save, one in use stays awake. A reading counts as awake when the client
/// is out of power save or its receive rate moved since the last reading (traffic makes the rate adapt).
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct Activity {
    #[serde(default)]
    pub last_awake: u64,
    #[serde(default)]
    pub last_rx: u32,
    /// (5-minute slot number, 1 = connected but asleep, 2 = in use), oldest first, one day kept.
    #[serde(default)]
    pub slots: VecDeque<(u64, u8)>,
}

impl Activity {
    pub fn note(&mut self, t: u64, awake: bool) {
        if awake {
            self.last_awake = t;
        }
        let slot = t / SLOT_S;
        let level = if awake { 2 } else { 1 };
        match self.slots.back_mut() {
            Some((s, l)) if *s == slot => *l = (*l).max(level),
            _ => self.slots.push_back((slot, level)),
        }
        while self.slots.front().is_some_and(|(s, _)| *s + SLOTS <= slot) {
            self.slots.pop_front();
        }
    }

    /// One value per 5-minute slot of the last day, oldest first: 0 away, 1 asleep, 2 in use.
    pub fn day(&self, t: u64) -> Vec<u8> {
        let end = t / SLOT_S;
        let mut out = vec![0u8; SLOTS as usize];
        for (s, l) in &self.slots {
            if *s + SLOTS > end && *s <= end {
                out[(SLOTS - 1 - (end - s)) as usize] = *l;
            }
        }
        out
    }

    pub fn active_minutes(&self, t: u64) -> u64 {
        self.day(t).iter().filter(|l| **l == 2).count() as u64 * SLOT_S / 60
    }
}

pub fn write_private(path: &Path, text: &str) -> std::io::Result<()> {
    let tmp = path.with_extension("tmp");
    fs::write(&tmp, text)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(&tmp, fs::Permissions::from_mode(0o600))?;
    }
    fs::rename(&tmp, path)
}

impl State {
    pub fn load(dir: &Path, offset_s: i64) -> State {
        let saved: Saved = fs::read_to_string(dir.join("state.json"))
            .ok()
            .and_then(|t| serde_json::from_str(&t).ok())
            .unwrap_or_default();
        let next_id = saved.events.back().map(|e| e.id + 1).unwrap_or(1);
        State {
            known: saved.known,
            timers: saved.timers,
            activity: saved.activity,
            events: saved.events,
            minutes: saved.minutes,
            usage: saved.usage,
            next_id,
            offset_s,
            health: Health {
                started: now(),
                ..Default::default()
            },
            ..Default::default()
        }
    }

    pub fn save(&mut self, dir: &Path) -> std::io::Result<()> {
        let saved = Saved {
            known: self.known.clone(),
            timers: self.timers.clone(),
            events: self.events.clone(),
            minutes: self.minutes.clone(),
            usage: self.usage.clone(),
            activity: self.activity.clone(),
        };
        write_private(
            &dir.join("state.json"),
            &serde_json::to_string(&saved).unwrap_or_default(),
        )?;
        self.dirty = false;
        Ok(())
    }

    pub fn event(&mut self, kind: &str, text: String, mac: Option<String>) {
        let id = self.next_id;
        self.next_id += 1;
        self.events.push_back(Event {
            id,
            t: now(),
            kind: kind.into(),
            text,
            mac,
        });
        while self.events.len() > EVENTS_KEEP {
            self.events.pop_front();
        }
        self.dirty = true;
    }

    pub fn ok(&mut self, what: &str, ms: u64) {
        self.health.last_ok = now();
        self.health.fetch_ms.insert(what.to_string(), ms);
        if !self.health.last_error.is_empty() {
            self.health.last_error.clear();
        }
    }

    pub fn fail(&mut self, text: String) {
        if self.health.last_error != text {
            self.health.error_at = now();
        }
        self.health.last_error = text;
    }

    /// One reading of the internet connection and its byte counters: speed now, the day's use, the minute.
    pub fn take_wan(&mut self, internet: Option<Internet>, counters: Option<Counters>) {
        let t = now_f();
        if let (Some(old), Some(new)) = (&self.internet, &internet) {
            if old.connected && !new.connected {
                self.event("internet_down", format!("Internet putus ({}). Router masih menyala, sambungan ke ISP yang terputus.", plain_status(&new.status, &new.last_error)), None);
            } else if !old.connected && new.connected {
                self.event(
                    "internet_up",
                    format!("Internet tersambung lagi. IP publik {}.", new.ip),
                    None,
                );
            }
        }
        if internet.is_some() {
            self.internet = internet;
        }
        let Some(c) = counters else { return };
        if let Some((t0, c0)) = self.last_counter {
            let dt = t - t0;
            if dt > 0.5 && c.received >= c0.received && c.sent >= c0.sent {
                let (d_down, d_up) = (c.received - c0.received, c.sent - c0.sent);
                let (down, up) = (d_down as f64 * 8.0 / dt, d_up as f64 * 8.0 / dt);
                self.live.push_back([t, down, up]);
                while self.live.len() > LIVE_KEEP {
                    self.live.pop_front();
                }
                let day = local_date(t as u64, self.offset_s);
                let entry = self.usage.entry(day).or_insert([0, 0]);
                entry[0] += d_down;
                entry[1] += d_up;
                while self.usage.len() > USAGE_DAYS {
                    let first = self.usage.keys().next().cloned().unwrap_or_default();
                    self.usage.remove(&first);
                }
                self.add_minute(t as u64, down, up);
                self.dirty = true;
            }
        }
        self.last_counter = Some((t, c));
    }

    fn add_minute(&mut self, t: u64, down: f64, up: f64) {
        let minute = t - t % 60;
        if self.acc.minute != minute {
            if self.acc.n > 0 {
                let n = f64::from(self.acc.n);
                let devices = self.online.len() as u32;
                self.minutes.push_back(Minute {
                    t: self.acc.minute,
                    down: self.acc.down / n,
                    up: self.acc.up / n,
                    peak_down: self.acc.peak,
                    devices,
                });
                while self.minutes.len() > MINUTES_KEEP {
                    self.minutes.pop_front();
                }
            }
            self.acc = MinuteAcc {
                minute,
                ..Default::default()
            };
        }
        self.acc.down += down;
        self.acc.up += up;
        self.acc.peak = self.acc.peak.max(down);
        self.acc.n += 1;
    }

    pub fn take_optic(&mut self, optic: Option<Optic>) {
        if let Some(rx) = optic.as_ref().and_then(|o| o.rx_dbm) {
            let low = rx < OPTIC_LOW_DBM;
            if low && !self.optic_low {
                self.event("optic_low", format!("Sinyal fiber lemah: {rx:.1} dBm (normal di atas {OPTIC_LOW_DBM:.0} dBm). Kalau internet sering putus, minta teknisi ISP cek kabel fiber."), None);
            }
            self.optic_low = low;
        }
        if optic.is_some() {
            self.optic = optic;
        }
    }

    pub fn take_assoc(&mut self, assoc: Vec<Assoc>) {
        let t = now();
        for a in &assoc {
            let act = self.activity.entry(a.mac.clone()).or_default();
            let moved = act.last_rx != 0 && a.rx_mbps != act.last_rx && a.rx_mbps > 6;
            act.note(t, !a.power_save || moved);
            act.last_rx = a.rx_mbps;
        }
        self.activity.retain(|_, a| {
            a.slots
                .back()
                .is_some_and(|(s, _)| (s + 2 * SLOTS) * SLOT_S > t)
        });
        self.dirty = true;
        self.assoc = assoc;
        self.track();
    }

    pub fn take_userdevs(&mut self, devs: Vec<UserDev>) {
        self.userdevs = devs;
        self.devices_read = true;
        self.track();
    }

    /// New devices, devices coming and going. A device counts as gone after two readings without it, so a
    /// phone that sleeps its Wi-Fi for a moment does not fill the log.
    fn track(&mut self) {
        if !self.devices_read {
            return;
        }
        let t = now();
        let mut here: BTreeMap<String, (String, String, String)> = BTreeMap::new();
        for d in self.userdevs.iter().filter(|d| d.online) {
            let conn = if d.port.starts_with("SSID") {
                "wifi"
            } else {
                "lan"
            };
            here.insert(
                d.mac.clone(),
                (
                    pick_name(&d.alias, &d.hostname, &d.mac),
                    d.ip.clone(),
                    conn.into(),
                ),
            );
        }
        for a in &self.assoc {
            here.entry(a.mac.clone())
                .or_insert_with(|| (pick_name("", &a.name, &a.mac), a.ip.clone(), "wifi".into()));
        }
        let first_run = self.known.is_empty();
        for (mac, (name, ip, conn)) in &here {
            self.absent.remove(mac);
            match self.known.get_mut(mac) {
                Some(k) => {
                    k.last_seen = t;
                    if !name.is_empty() && name != mac {
                        k.name = name.clone();
                    }
                    if !ip.is_empty() {
                        k.ip = ip.clone();
                    }
                    k.conn = conn.clone();
                }
                None => {
                    self.known.insert(
                        mac.clone(),
                        Known {
                            first_seen: t,
                            last_seen: t,
                            name: name.clone(),
                            ip: ip.clone(),
                            conn: conn.clone(),
                        },
                    );
                    if !first_run {
                        let via = if conn == "wifi" { "Wi-Fi" } else { "kabel LAN" };
                        self.event(
                            "new_device",
                            format!("Perangkat baru tersambung: {name} ({ip}) lewat {via}."),
                            Some(mac.clone()),
                        );
                    }
                }
            }
            if !self.online.contains(mac) {
                self.online.insert(mac.clone());
                if !first_run && self.known.get(mac).is_some_and(|k| k.first_seen != t) {
                    self.event("online", format!("{name} tersambung."), Some(mac.clone()));
                }
            }
        }
        let gone: Vec<String> = self
            .online
            .iter()
            .filter(|m| !here.contains_key(*m))
            .cloned()
            .collect();
        for mac in gone {
            let misses = self.absent.entry(mac.clone()).or_insert(0);
            *misses += 1;
            if *misses >= 2 {
                self.absent.remove(&mac);
                self.online.remove(&mac);
                let name = self
                    .known
                    .get(&mac)
                    .map(|k| k.name.clone())
                    .unwrap_or_else(|| mac.clone());
                self.event("offline", format!("{name} terputus."), Some(mac));
            }
        }
        self.dirty = true;
    }
}

pub fn pick_name(alias: &str, hostname: &str, mac: &str) -> String {
    for n in [alias, hostname] {
        let n = n.trim();
        if !n.is_empty() && n != "--" && !n.eq_ignore_ascii_case("unknown") {
            return n.to_string();
        }
    }
    mac.to_string()
}

pub fn plain_status(status: &str, err: &str) -> String {
    let s = match status {
        "Connected" => "tersambung",
        "Connecting" => "sedang menyambung",
        "Disconnected" => "terputus",
        "Unconfigured" => "belum diatur",
        other => other,
    };
    if err.is_empty() || err == "ERROR_NONE" {
        s.to_string()
    } else {
        format!("{s}, kode {err}")
    }
}

/// A random (private) address: the locally administered bit is set. Phones use one per network.
pub fn random_mac(mac: &str) -> bool {
    u8::from_str_radix(mac.get(0..2).unwrap_or("00"), 16).is_ok_and(|b| b & 0x02 != 0)
}

pub fn signal_word(rssi: i32) -> &'static str {
    match rssi {
        r if r >= -55 => "sangat bagus",
        r if r >= -65 => "bagus",
        r if r >= -72 => "cukup",
        r if r >= -80 => "lemah",
        _ => "sangat lemah",
    }
}

/// A guess at what the device is, from its names and DHCP vendor class, for the icon.
pub fn kind_of(names: &[&str]) -> &'static str {
    let text = names.join(" ").to_ascii_lowercase();
    let has = |words: &[&str]| words.iter().any(|w| text.contains(w));
    if has(&[
        "tv",
        "chromecast",
        "roku",
        "firetv",
        "bravia",
        "androidtv",
        "stb",
    ]) {
        "tv"
    } else if has(&["ideapad", "thinkpad", "macbook", "laptop", "notebook"]) {
        "laptop"
    } else if has(&["ipad", "tab", "pad"]) {
        "tablet"
    } else if has(&[
        "iphone", "android", "galaxy", "redmi", "xiaomi", "oppo", "vivo", "realme", "poco",
        "infinix", "samsung", "huawei", "phone", "a07", "a12", "a14", "a15", "a05",
    ]) {
        "phone"
    } else if has(&[
        "laptop", "ideapad", "thinkpad", "macbook", "desktop", "pc", "msft", "windows", "ubuntu",
        "linux", "asus", "acer", "dell", "hp-", "lenovo",
    ]) {
        "laptop"
    } else if has(&["printer", "epson", "canon", "brother"]) {
        "printer"
    } else if has(&["cam", "ezviz", "imou", "tapo", "yi-"]) {
        "camera"
    } else {
        "other"
    }
}

#[derive(Serialize)]
pub struct DeviceView {
    pub mac: String,
    pub name: String,
    pub hostname: String,
    pub alias: String,
    pub ip: String,
    pub online: bool,
    pub conn: String,
    pub band: Option<String>,
    pub ssid_index: Option<u8>,
    pub port: String,
    pub rssi: Option<i32>,
    pub signal: Option<&'static str>,
    pub snr: Option<i32>,
    pub rx_mbps: Option<u32>,
    pub tx_mbps: Option<u32>,
    pub standard: String,
    pub connected_s: Option<u64>,
    pub kind: &'static str,
    pub vendor_class: String,
    pub random_mac: bool,
    pub blocked: bool,
    pub block_until: Option<u64>,
    pub first_seen: Option<u64>,
    pub last_seen: Option<u64>,
    pub is_new: bool,
    pub lease_s: Option<u64>,
    pub this_server: bool,
    /// "aktif" (in use), "tidur" (connected, power save), "kabel" (on a LAN port), "mati" (not connected).
    pub activity: &'static str,
    pub last_awake: Option<u64>,
    pub active_min_24h: u64,
}

impl State {
    pub fn devices(&self, local_macs: &[String]) -> Vec<DeviceView> {
        let t = now();
        let mut macs: BTreeSet<String> = self.userdevs.iter().map(|d| d.mac.clone()).collect();
        macs.extend(self.assoc.iter().map(|a| a.mac.clone()));
        macs.extend(self.filters.list.iter().map(|f| f.mac.clone()));
        macs.extend(
            self.known
                .iter()
                .filter(|(_, k)| t.saturating_sub(k.last_seen) < 30 * 86_400)
                .map(|(m, _)| m.clone()),
        );
        let mut out: Vec<DeviceView> = macs
            .into_iter()
            .map(|mac| {
                let dev = self.userdevs.iter().find(|d| d.mac == mac);
                let air = self.assoc.iter().find(|a| a.mac == mac);
                let known = self.known.get(&mac);
                let filter = self.filters.list.iter().find(|f| f.mac == mac);
                let alias = dev.map(|d| d.alias.clone()).unwrap_or_default();
                let hostname = dev
                    .map(|d| d.hostname.clone())
                    .filter(|h| !h.is_empty() && h != "--")
                    .or_else(|| air.map(|a| a.name.clone()).filter(|n| !n.is_empty()))
                    .unwrap_or_default();
                let mut name = pick_name(&alias, &hostname, &mac);
                if name == mac {
                    if let Some(k) = known.filter(|k| k.name != mac && !k.name.is_empty()) {
                        name = k.name.clone();
                    } else if let Some(f) = filter.filter(|f| !f.name.is_empty()) {
                        name = f.name.clone();
                    }
                }
                let online = air.is_some() || dev.is_some_and(|d| d.online);
                let port = dev.map(|d| d.port.clone()).unwrap_or_default();
                let ssid_index = air
                    .map(|a| a.ssid_index)
                    .or_else(|| port.strip_prefix("SSID").and_then(|n| n.parse().ok()));
                let conn = if air.is_some() || port.starts_with("SSID") {
                    "wifi"
                } else if port.starts_with("LAN") {
                    "lan"
                } else {
                    known.map(|k| k.conn.as_str()).unwrap_or("wifi")
                };
                let vendor_class = dev.map(|d| d.dhcp_vendor.clone()).unwrap_or_default();
                let act = self.activity.get(&mac);
                let activity = if !online {
                    "mati"
                } else if air.is_none() && conn == "lan" {
                    "kabel"
                } else if act.is_some_and(|a| t.saturating_sub(a.last_awake) <= AWAKE_FOR_S) {
                    "aktif"
                } else {
                    "tidur"
                };
                DeviceView {
                    activity,
                    last_awake: act.map(|a| a.last_awake).filter(|v| *v > 0),
                    active_min_24h: act.map(|a| a.active_minutes(t)).unwrap_or(0),
                    kind: kind_of(&[&name, &hostname, &vendor_class]),
                    ip: dev
                        .map(|d| d.ip.clone())
                        .filter(|ip| !ip.is_empty() && ip != "--")
                        .or_else(|| air.map(|a| a.ip.clone()))
                        .or_else(|| known.map(|k| k.ip.clone()))
                        .unwrap_or_default(),
                    online,
                    conn: conn.into(),
                    band: ssid_index.map(|i| parse::band_of_ssid(i).to_string()),
                    ssid_index,
                    rssi: air.map(|a| a.rssi),
                    signal: air.map(|a| signal_word(a.rssi)),
                    snr: air.map(|a| a.snr),
                    rx_mbps: air.map(|a| a.rx_mbps),
                    tx_mbps: air.map(|a| a.tx_mbps),
                    standard: air.map(|a| a.standard.clone()).unwrap_or_default(),
                    connected_s: air.map(|a| a.uptime_s).or_else(|| {
                        dev.filter(|d| d.online)
                            .and_then(|d| parse::hours_minutes(&d.online_for))
                    }),
                    random_mac: random_mac(&mac),
                    blocked: filter.is_some(),
                    block_until: self.timers.get(&mac).copied(),
                    first_seen: known.map(|k| k.first_seen),
                    last_seen: known.map(|k| k.last_seen),
                    is_new: known.is_some_and(|k| t.saturating_sub(k.first_seen) < NEW_FOR_S),
                    lease_s: dev.and_then(|d| d.lease_s),
                    this_server: local_macs.contains(&mac),
                    vendor_class,
                    port,
                    alias,
                    hostname,
                    name,
                    mac,
                }
            })
            .collect();
        out.sort_by(|a, b| {
            b.online
                .cmp(&a.online)
                .then(a.blocked.cmp(&b.blocked))
                .then(a.name.to_lowercase().cmp(&b.name.to_lowercase()))
        });
        out
    }
}

/// The data folder: SQUIDWINGS_WIFI_DIR, else the user's data folder like the rest of SquidWings.
pub fn data_dir() -> PathBuf {
    if let Ok(d) = std::env::var("SQUIDWINGS_WIFI_DIR")
        && !d.trim().is_empty()
    {
        return PathBuf::from(d);
    }
    let base = std::env::var("XDG_DATA_HOME")
        .ok()
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
        .or_else(|| {
            std::env::var("HOME")
                .ok()
                .map(|h| PathBuf::from(h).join(".local/share"))
        })
        .or_else(|| std::env::var("LOCALAPPDATA").ok().map(PathBuf::from))
        .unwrap_or_else(|| PathBuf::from("."));
    base.join("squidwings").join("addons").join("wifi")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dates() {
        assert_eq!(local_date(0, 0), "1970-01-01");
        assert_eq!(local_date(1_764_720_000, 8 * 3600), "2025-12-03");
        assert_eq!(local_date(1_764_720_000 - 1, 0), "2025-12-02");
    }

    #[test]
    fn traffic_and_daily_use() {
        let mut s = State::default();
        s.take_wan(
            None,
            Some(Counters {
                sent: 1_000,
                received: 10_000,
            }),
        );
        s.last_counter = s.last_counter.map(|(t, c)| (t - 2.0, c));
        s.take_wan(
            None,
            Some(Counters {
                sent: 2_000,
                received: 30_000,
            }),
        );
        let [_, down, up] = *s.live.back().unwrap();
        assert!((down - 80_000.0).abs() < 2_000.0, "{down}");
        assert!((up - 4_000.0).abs() < 200.0, "{up}");
        assert_eq!(s.usage.values().next().copied(), Some([20_000, 1_000]));
        // A counter that went back (router restarted) adds nothing.
        s.take_wan(
            None,
            Some(Counters {
                sent: 5,
                received: 5,
            }),
        );
        assert_eq!(s.usage.values().next().copied(), Some([20_000, 1_000]));
    }

    fn dev(mac: &str, online: bool) -> UserDev {
        UserDev {
            mac: mac.into(),
            online,
            port: "SSID1".into(),
            hostname: format!("hp-{mac}"),
            ip: "192.168.1.9".into(),
            ..Default::default()
        }
    }

    #[test]
    fn devices_come_and_go_without_noise() {
        let mut s = State::default();
        s.take_userdevs(vec![dev("AA:00:00:00:00:01", true)]);
        assert!(
            s.events.is_empty(),
            "the first reading is the baseline, not news"
        );
        s.take_userdevs(vec![
            dev("AA:00:00:00:00:01", true),
            dev("AA:00:00:00:00:02", true),
        ]);
        assert_eq!(s.events.back().unwrap().kind, "new_device");
        s.take_userdevs(vec![dev("AA:00:00:00:00:02", true)]);
        assert_eq!(
            s.events.back().unwrap().kind,
            "new_device",
            "one missed reading is not offline yet"
        );
        s.take_userdevs(vec![dev("AA:00:00:00:00:02", true)]);
        assert_eq!(s.events.back().unwrap().kind, "offline");
    }

    #[test]
    fn internet_events() {
        let mut s = State::default();
        let up = Internet {
            connected: true,
            status: "Connected".into(),
            ip: "10.0.0.1".into(),
            ..Default::default()
        };
        let down = Internet {
            connected: false,
            status: "Disconnected".into(),
            ..Default::default()
        };
        s.take_wan(Some(up.clone()), None);
        s.take_wan(Some(down), None);
        assert_eq!(s.events.back().unwrap().kind, "internet_down");
        s.take_wan(Some(up), None);
        assert_eq!(s.events.back().unwrap().kind, "internet_up");
    }

    #[test]
    fn device_view_merges_sources() {
        let mut s = State::default();
        s.take_userdevs(vec![UserDev {
            mac: "8C:00:00:00:00:06".into(),
            online: true,
            port: "SSID5".into(),
            hostname: "laptop-ideapad".into(),
            ip: "192.168.1.7".into(),
            ..Default::default()
        }]);
        s.assoc = vec![Assoc {
            mac: "8C:00:00:00:00:06".into(),
            ssid_index: 5,
            rssi: -58,
            rx_mbps: 325,
            uptime_s: 99,
            ..Default::default()
        }];
        s.filters.list = vec![parse::Filter {
            domain: "d".into(),
            ssid_index: 1,
            name: "tamu".into(),
            mac: "02:00:00:00:00:01".into(),
        }];
        let list = s.devices(&["8C:00:00:00:00:06".to_string()]);
        let me = list.iter().find(|d| d.mac == "8C:00:00:00:00:06").unwrap();
        assert_eq!(
            (
                me.band.as_deref(),
                me.signal,
                me.kind,
                me.this_server,
                me.online
            ),
            (Some("5g"), Some("bagus"), "laptop", true, true)
        );
        let guest = list.iter().find(|d| d.mac == "02:00:00:00:00:01").unwrap();
        assert!(guest.blocked && guest.random_mac && !guest.online);
        assert_eq!(guest.name, "tamu");
    }

    #[test]
    fn activity_follows_power_save_and_traffic() {
        let mut a = Activity::default();
        let t0 = 1_000_000 * SLOT_S;
        a.note(t0, false);
        a.note(t0 + 5, true);
        assert_eq!(a.last_awake, t0 + 5);
        assert_eq!(
            *a.day(t0 + 5).last().unwrap(),
            2,
            "a slot keeps its busiest reading"
        );
        a.note(t0 + SLOT_S, false);
        let day = a.day(t0 + SLOT_S);
        assert_eq!(day.len(), SLOTS as usize);
        assert_eq!(&day[day.len() - 2..], &[2, 1]);
        assert_eq!(a.active_minutes(t0 + SLOT_S), 5);
        a.note(t0 + SLOT_S * (SLOTS + 2), false);
        assert_eq!(a.slots.len(), 1, "older than a day is dropped");
    }
}
