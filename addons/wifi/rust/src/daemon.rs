//! The running daemon: the poll loop that keeps reading the router, the changes the owner asks for (each
//! one read back from the router afterwards), and the loopback API the SquidWings server talks to.

use crate::http;
use crate::parse;
use crate::router::{self, Account, AdvChange, Fail, Router, WifiChange};
use crate::state::{self, State, now};
use serde::Deserialize;
use serde_json::{Value, json};
use std::io::BufReader;
use std::net::{TcpListener, TcpStream};
use std::path::PathBuf;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};
use std::thread;
use std::time::{Duration, Instant};

const PAGE_WAN: &str = "/html/bbsp/common/wan_list.asp";
const PAGE_ASSOC: &str = "/html/amp/wlaninfo/getassociateddeviceinfo.asp";
const PAGE_DEVS: &str = "/html/bbsp/common/GetLanUserDevInfo.asp";
const PAGE_OPTIC: &str = "/html/amp/opticinfo/getOpticInfo.asp";
const PAGE_INFO: &str = "/html/ssmp/deviceinfo/deviceinfo.asp";
const PAGE_WLAN: &str = "/html/amp/wlanbasic/WlanBasic.asp?2G";
const PAGE_RADIOS: &str = "/html/amp/common/wlan_list.asp";
const PAGE_FILTERS: &str = "/html/bbsp/wlanmacfilter/wlanmacfilter.asp";
const PAGE_CHANNELS: &str = "/html/amp/wlaninfo/wlaninfo.asp";
const PAGE_NEIGHBOURS: &str = "/html/amp/wlaninfo/getneighbourAPinfo.asp";
const PAGE_ADVANCED: &str = "/html/amp/wlanadv/wlanadvance_com_api.asp?2G";

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Group {
    Wan,
    Assoc,
    Devs,
    Optic,
    Info,
    Wlan,
    Radios,
    Filters,
    Channels,
}

const GROUPS: [(Group, u64); 9] = [
    (Group::Wan, 3),
    (Group::Assoc, 5),
    (Group::Devs, 10),
    (Group::Optic, 15),
    (Group::Info, 30),
    (Group::Wlan, 60),
    (Group::Radios, 60),
    (Group::Filters, 60),
    (Group::Channels, 300),
];

pub struct Daemon {
    pub router: Mutex<Router>,
    pub state: Mutex<State>,
    pub dir: PathBuf,
    pub key: String,
    pub local_macs: Vec<String>,
    host: String,
    due: Mutex<Vec<(Group, f64)>>,
    busy: AtomicUsize,
}

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|p| p.into_inner())
}

pub fn read_account(dir: &std::path::Path) -> Result<(Account, String), String> {
    crate::settings::load(dir).map(|s| (s.account, s.listen))
}

impl Daemon {
    pub fn new(
        account: Account,
        state: State,
        dir: PathBuf,
        key: String,
        local_macs: Vec<String>,
    ) -> Daemon {
        let start = state::now_f();
        Daemon {
            host: account.host.clone(),
            router: Mutex::new(Router::new(account)),
            state: Mutex::new(state),
            dir,
            key,
            local_macs,
            due: Mutex::new(GROUPS.iter().map(|(g, _)| (*g, start)).collect()),
            busy: AtomicUsize::new(0),
        }
    }

    pub fn refresh(&self, groups: &[Group]) {
        let t = state::now_f();
        for (g, due) in lock(&self.due).iter_mut() {
            if groups.contains(g) {
                *due = t;
            }
        }
    }

    fn page(&self, path: &str, wait: u64) -> Result<(String, u64), Fail> {
        let started = Instant::now();
        let mut r = lock(&self.router);
        let body = r.get(path, Duration::from_secs(wait));
        let logins = r.logins;
        let logged_in = r.logged_in();
        let held = r.login_held.clone();
        drop(r);
        let mut s = lock(&self.state);
        s.health.logins = logins;
        s.health.logged_in = logged_in;
        s.health.login_held = held;
        body.map(|b| (b, started.elapsed().as_millis() as u64))
    }

    /// Read one group from the router into the state.
    pub fn poll(&self, group: Group) -> Result<(), Fail> {
        match group {
            Group::Wan => {
                let (text, ms) = self.page(PAGE_WAN, 12)?;
                let (internet, counters) = parse::wan(&text);
                let mut s = lock(&self.state);
                s.take_wan(internet, counters);
                s.ok("internet", ms);
            }
            Group::Assoc => {
                let (text, ms) = self.page(PAGE_ASSOC, 12)?;
                let mut s = lock(&self.state);
                s.take_assoc(parse::assoc(&text));
                s.ok("wifi_clients", ms);
            }
            Group::Devs => {
                let (text, ms) = self.page(PAGE_DEVS, 12)?;
                let mut s = lock(&self.state);
                s.take_userdevs(parse::userdevs(&text));
                s.ok("devices", ms);
            }
            Group::Optic => {
                let (text, ms) = self.page(PAGE_OPTIC, 10)?;
                let mut s = lock(&self.state);
                s.take_optic(parse::optic(&text));
                s.ok("optic", ms);
            }
            Group::Info => {
                let (text, ms) = self.page(PAGE_INFO, 12)?;
                let mut s = lock(&self.state);
                s.info = parse::router_info(&text);
                s.ok("router", ms);
            }
            Group::Wlan => {
                let (text, ms) = self.page(PAGE_WLAN, 20)?;
                let (wlans, cfgs) = (parse::wlans(&text), parse::radio_cfgs(&text));
                let mut s = lock(&self.state);
                if !wlans.is_empty() {
                    s.wlans = wlans;
                }
                if !cfgs.is_empty() {
                    s.radio_cfgs = cfgs;
                }
                s.ok("wifi_settings", ms);
            }
            Group::Radios => {
                let (text, ms) = self.page(PAGE_RADIOS, 12)?;
                let radios = parse::radios(&text);
                let mut s = lock(&self.state);
                if !radios.is_empty() {
                    s.radios = radios;
                }
                s.ok("radios", ms);
            }
            Group::Filters => {
                let (text, ms) = self.page(PAGE_FILTERS, 12)?;
                let mut s = lock(&self.state);
                s.filters = parse::filters(&text);
                s.filters_read = true;
                s.ok("blocklist", ms);
            }
            Group::Channels => {
                let (text, ms) = self.page(PAGE_CHANNELS, 25)?;
                let channels = parse::live_channels(&text);
                let mut s = lock(&self.state);
                if !channels.is_empty() {
                    s.live_channels = channels;
                }
                s.ok("channels", ms);
            }
        }
        Ok(())
    }

    /// The poll loop: each group on its own period; a router that does not answer is asked again later
    /// instead of every second, and a held login waits for the owner.
    pub fn run_poller(self: &Arc<Self>) {
        let mut last_save = Instant::now();
        loop {
            let t = state::now_f();
            let rebooting = lock(&self.state).rebooting_until > now();
            let due: Vec<Group> = if rebooting {
                Vec::new()
            } else {
                lock(&self.due)
                    .iter()
                    .filter(|(_, d)| *d <= t)
                    .map(|(g, _)| *g)
                    .collect()
            };
            for group in due {
                let period = GROUPS
                    .iter()
                    .find(|(g, _)| *g == group)
                    .map(|(_, p)| *p)
                    .unwrap_or(30) as f64;
                let result = self.poll(group);
                let next = match &result {
                    Ok(()) => state::now_f() + period,
                    Err(Fail::Network(_)) => state::now_f() + period.max(10.0),
                    Err(Fail::Login(_)) => state::now_f() + period.max(30.0),
                    Err(Fail::Router(_)) => state::now_f() + period.max(15.0),
                };
                if let Some(slot) = lock(&self.due).iter_mut().find(|(g, _)| *g == group) {
                    slot.1 = next;
                }
                if let Err(e) = result {
                    lock(&self.state).fail(e.text());
                    if !matches!(e, Fail::Router(_)) {
                        break; // the rest would fail the same way; try them on their next turn
                    }
                }
            }
            self.expire_blocks();
            if last_save.elapsed() > Duration::from_secs(60) {
                let mut s = lock(&self.state);
                if s.dirty
                    && let Err(e) = s.save(&self.dir)
                {
                    eprintln!("wifid: menyimpan state gagal: {e}");
                }
                last_save = Instant::now();
            }
            thread::sleep(Duration::from_millis(500));
        }
    }

    fn expire_blocks(&self) {
        let t = now();
        let ended: Vec<String> = lock(&self.state)
            .timers
            .iter()
            .filter(|(_, until)| **until <= t)
            .map(|(m, _)| m.clone())
            .collect();
        for mac in ended {
            let outcome = self.unblock(&mac, true);
            let mut s = lock(&self.state);
            if outcome.ok {
                s.timers.remove(&mac);
                s.dirty = true;
            } else {
                // Try again in a minute rather than every half second.
                s.timers.insert(mac, t + 60);
            }
        }
    }

    fn submit(&self, form: (String, Vec<(String, String)>)) -> Result<String, String> {
        lock(&self.router)
            .submit(&form.0, form.1)
            .map_err(|e| e.text())
    }

    fn name_of(&self, mac: &str) -> String {
        let devices = lock(&self.state).devices(&self.local_macs);
        devices
            .into_iter()
            .find(|d| d.mac == mac)
            .map(|d| d.name)
            .unwrap_or_else(|| mac.to_string())
    }

    fn ssid_indexes(&self) -> Vec<u8> {
        let s = lock(&self.state);
        let mut list: Vec<u8> = s.wlans.iter().map(|w| w.index).collect();
        if list.is_empty() {
            list = vec![1, 5];
        }
        list
    }

    pub fn block(&self, mac: &str, minutes: Option<u64>) -> Outcome {
        if !parse::valid_mac(mac) {
            return Outcome::fail("Alamat MAC tidak valid.");
        }
        if self.local_macs.iter().any(|m| m == mac) {
            return Outcome::fail(
                "Ini perangkat yang menjalankan SquidWings. Memblokirnya memutus akses ke halaman ini dari jauh, jadi tidak dilakukan.",
            );
        }
        if let Err(e) = self.poll(Group::Filters) {
            return Outcome::fail(&e.text());
        }
        let name = self.name_of(mac);
        let (enabled, mode, have) = {
            let s = lock(&self.state);
            (
                s.filters.enabled,
                s.filters.mode,
                s.filters
                    .list
                    .iter()
                    .filter(|f| f.mac == mac)
                    .map(|f| f.ssid_index)
                    .collect::<Vec<_>>(),
            )
        };
        if mode == 1 {
            return Outcome::fail(
                "Filter MAC router sedang mode daftar putih (hanya yang terdaftar boleh masuk). Memblokir dari sini malah mengizinkan perangkat itu, jadi tidak dilakukan. Ubah mode ke daftar hitam di halaman router.",
            );
        }
        if !enabled && let Err(e) = self.submit(router::filter_on_form()) {
            return Outcome::fail(&format!("Filter MAC router tidak bisa dinyalakan: {e}"));
        }
        let label: String = name
            .chars()
            .filter(|c| c.is_ascii_alphanumeric() || matches!(c, '-' | '_' | ' '))
            .take(31)
            .collect();
        for index in self.ssid_indexes() {
            if have.contains(&index) {
                continue;
            }
            if let Err(e) = self.submit(router::block_form(mac, index, label.trim())) {
                return Outcome::fail(&format!("Router menolak blokir: {e}"));
            }
        }
        thread::sleep(Duration::from_millis(800));
        if let Err(e) = self.poll(Group::Filters) {
            return Outcome::fail(&format!(
                "Blokir terkirim, tapi daftar blokir tidak bisa dibaca ulang: {}",
                e.text()
            ));
        }
        let (verified, on) = {
            let s = lock(&self.state);
            (
                s.filters.list.iter().any(|f| f.mac == mac),
                s.filters.enabled,
            )
        };
        if !verified || !on {
            return Outcome::fail(
                "Router menerima permintaan, tapi perangkat belum muncul di daftar blokir. Coba lagi atau cek halaman router.",
            );
        }
        let mut s = lock(&self.state);
        let until = minutes.filter(|m| *m > 0).map(|m| now() + m * 60);
        match until {
            Some(u) => s.timers.insert(mac.to_string(), u),
            None => s.timers.remove(mac),
        };
        let how = match minutes.filter(|m| *m > 0) {
            Some(m) => format!("selama {}", human_minutes(m)),
            None => "sampai diizinkan lagi".to_string(),
        };
        s.event(
            "action",
            format!("{name} diblokir dari Wi-Fi {how}."),
            Some(mac.to_string()),
        );
        drop(s);
        self.refresh(&[Group::Assoc, Group::Devs]);
        Outcome::done(&format!(
            "{name} diblokir {how}. Perangkat itu terputus dan tidak bisa tersambung ke Wi-Fi."
        ))
    }

    pub fn unblock(&self, mac: &str, by_timer: bool) -> Outcome {
        if !parse::valid_mac(mac) {
            return Outcome::fail("Alamat MAC tidak valid.");
        }
        if let Err(e) = self.poll(Group::Filters) {
            return Outcome::fail(&e.text());
        }
        let domains: Vec<String> = lock(&self.state)
            .filters
            .list
            .iter()
            .filter(|f| f.mac == mac)
            .map(|f| f.domain.clone())
            .collect();
        let name = self.name_of(mac);
        if !domains.is_empty() {
            if let Err(e) = self.submit(router::unblock_form(&domains)) {
                return Outcome::fail(&format!("Router menolak membuka blokir: {e}"));
            }
            thread::sleep(Duration::from_millis(800));
            if let Err(e) = self.poll(Group::Filters) {
                return Outcome::fail(&format!(
                    "Permintaan terkirim, tapi daftar blokir tidak bisa dibaca ulang: {}",
                    e.text()
                ));
            }
            if lock(&self.state).filters.list.iter().any(|f| f.mac == mac) {
                return Outcome::fail("Router belum menghapus blokirnya. Coba lagi.");
            }
        }
        let mut s = lock(&self.state);
        s.timers.remove(mac);
        let text = if by_timer {
            format!("Blokir sementara {name} selesai; boleh tersambung lagi.")
        } else {
            format!("{name} diizinkan tersambung lagi.")
        };
        s.event("action", text.clone(), Some(mac.to_string()));
        Outcome::done(&text)
    }

    pub fn rename(&self, mac: &str, name: &str) -> Outcome {
        let name = name.trim();
        if name.chars().count() > 32 {
            return Outcome::fail("Nama perangkat paling panjang 32 karakter.");
        }
        if name
            .chars()
            .any(|c| c.is_control() || matches!(c, '"' | '\\' | '<' | '>' | '&' | '\'' | '%'))
        {
            return Outcome::fail("Nama perangkat tidak boleh memuat \" \\ < > & ' atau %.");
        }
        if let Err(e) = self.poll(Group::Devs) {
            return Outcome::fail(&e.text());
        }
        let dev = lock(&self.state)
            .userdevs
            .iter()
            .find(|d| d.mac == mac)
            .cloned();
        let Some(dev) = dev else {
            return Outcome::fail(
                "Router belum mengenal perangkat ini (belum pernah tersambung sejak router menyala), jadi namanya belum bisa diganti.",
            );
        };
        let kind = [dev.user_type.as_str(), dev.device_type.as_str()]
            .into_iter()
            .find(|k| !k.is_empty() && *k != "0")
            .map(str::to_string);
        if let Err(e) = self.submit(router::rename_form(&dev.domain, name, kind.as_deref())) {
            return Outcome::fail(&format!("Router menolak nama baru: {e}"));
        }
        thread::sleep(Duration::from_millis(600));
        if let Err(e) = self.poll(Group::Devs) {
            return Outcome::fail(&format!(
                "Nama terkirim, tapi tidak bisa dibaca ulang: {}",
                e.text()
            ));
        }
        let now_alias = lock(&self.state)
            .userdevs
            .iter()
            .find(|d| d.mac == mac)
            .map(|d| d.alias.clone())
            .unwrap_or_default();
        if now_alias != name {
            return Outcome::fail(
                "Router menerima permintaan, tapi namanya belum berubah. Coba nama lain (huruf, angka, spasi, tanda hubung).",
            );
        }
        let mut s = lock(&self.state);
        if let Some(k) = s.known.get_mut(mac)
            && !name.is_empty()
        {
            k.name = name.to_string();
        }
        let shown = if name.is_empty() {
            "nama bawaannya".to_string()
        } else {
            format!("\"{name}\"")
        };
        s.event(
            "action",
            format!("Perangkat {mac} sekarang bernama {shown}."),
            Some(mac.to_string()),
        );
        Outcome::done(&format!("Nama diganti jadi {shown}."))
    }

    pub fn wifi(&self, band: &str, change: WifiChange) -> Outcome {
        if let Some(problem) = change.ssid.as_deref().and_then(router::ssid_problem) {
            return Outcome::fail(problem);
        }
        if let Some(problem) = change
            .password
            .as_deref()
            .and_then(router::password_problem)
        {
            return Outcome::fail(problem);
        }
        if let Err(e) = self.poll(Group::Wlan) {
            return Outcome::fail(&e.text());
        }
        let (wlan, standard) = {
            let s = lock(&self.state);
            let wlan = s
                .wlans
                .iter()
                .filter(|w| w.band == band)
                .min_by_key(|w| w.index)
                .cloned();
            let standard = wlan
                .as_ref()
                .and_then(|w| s.radio_cfgs.iter().find(|r| r.ssid_index == w.index))
                .map(|r| r.standard.clone());
            (wlan, standard)
        };
        let Some(wlan) = wlan else {
            return Outcome::fail("SSID untuk band ini tidak ditemukan di router.");
        };
        let standard = standard.unwrap_or_else(|| {
            if band == "5g" {
                "11ac".into()
            } else {
                "11bgn".into()
            }
        });
        let form = match router::wifi_form(&wlan, &standard, &change) {
            Ok(f) => f,
            Err(e) => return Outcome::fail(&e),
        };
        if let Err(e) = self.submit(form) {
            return Outcome::fail(&format!("Router menolak pengaturan Wi-Fi: {e}"));
        }
        thread::sleep(Duration::from_secs(3));
        if let Err(e) = self.poll_retry(Group::Wlan, 60) {
            return Outcome::fail(&format!(
                "Pengaturan terkirim, tapi tidak bisa dibaca ulang (router mungkin sedang memuat ulang Wi-Fi): {}",
                e.text()
            ));
        }
        let after = lock(&self.state)
            .wlans
            .iter()
            .find(|w| w.index == wlan.index)
            .cloned();
        let Some(after) = after else {
            return Outcome::fail("SSID tidak terbaca setelah disimpan.");
        };
        let mut wrong = Vec::new();
        if change.ssid.as_ref().is_some_and(|s| *s != after.ssid) {
            wrong.push("nama");
        }
        if change.enabled.is_some_and(|e| e != after.enabled) {
            wrong.push("nyala/mati");
        }
        if change.visible.is_some_and(|v| v != after.visible) {
            wrong.push("tampil/sembunyi");
        }
        if change.isolation.is_some_and(|v| v != after.isolation) {
            wrong.push("isolasi");
        }
        if change.max_clients.is_some_and(|v| v != after.max_clients) {
            wrong.push("batas perangkat");
        }
        if change
            .security
            .as_deref()
            .is_some_and(|m| m != parse::auth_mode(&after.fields))
        {
            wrong.push("keamanan");
        }
        if !wrong.is_empty() {
            return Outcome::fail(&format!(
                "Router belum menerapkan: {}. Coba lagi.",
                wrong.join(", ")
            ));
        }
        let band_name = if band == "5g" { "5 GHz" } else { "2,4 GHz" };
        let mut done = vec![];
        if let Some(s) = &change.ssid {
            done.push(format!("nama jadi \"{s}\""));
        }
        if change.password.is_some() {
            done.push("password baru".to_string());
        }
        if let Some(e) = change.enabled {
            done.push(if e { "dinyalakan" } else { "dimatikan" }.to_string());
        }
        if let Some(v) = change.visible {
            done.push(if v { "terlihat" } else { "disembunyikan" }.to_string());
        }
        if change.security.is_some() {
            done.push(format!("keamanan {}", after.security));
        }
        if let Some(v) = change.isolation {
            done.push(
                if v {
                    "isolasi antarperangkat nyala"
                } else {
                    "isolasi antarperangkat mati"
                }
                .to_string(),
            );
        }
        if let Some(v) = change.max_clients {
            done.push(format!("maksimal {v} perangkat"));
        }
        let summary = if done.is_empty() {
            "disimpan tanpa perubahan".to_string()
        } else {
            done.join(", ")
        };
        lock(&self.state).event(
            "action",
            format!("Wi-Fi {band_name} ({}): {summary}.", after.ssid),
            None,
        );
        self.refresh(&[Group::Assoc, Group::Devs, Group::Radios]);
        let mut message = format!("Wi-Fi {band_name} disimpan: {summary}.");
        if change.password.is_some() || change.ssid.is_some() {
            message.push_str(
                " Perangkat yang tadi tersambung perlu disambungkan ulang dengan data baru.",
            );
        } else if change.security.is_some() {
            message.push_str(
                " Password tetap sama; perangkat tersambung lagi sendiri dalam beberapa detik.",
            );
        }
        if change.password.is_some() {
            message.push_str(" Router tidak pernah menampilkan password, jadi cek dengan menyambung satu perangkat.");
        }
        Outcome {
            ok: true,
            message,
            verified: true,
        }
    }

    /// Read a group again until the router answers: a Wi-Fi change reloads the radio, and when this laptop is
    /// on that band it is off the network for a few seconds too.
    fn poll_retry(&self, group: Group, secs: u64) -> Result<(), Fail> {
        let deadline = Instant::now() + Duration::from_secs(secs);
        loop {
            match self.poll(group) {
                Ok(()) => return Ok(()),
                Err(Fail::Login(e)) => return Err(Fail::Login(e)),
                Err(e) if Instant::now() >= deadline => return Err(e),
                Err(_) => thread::sleep(Duration::from_secs(3)),
            }
        }
    }

    /// Channel, channel width, transmit power and standard of one band, read back afterwards.
    pub fn advanced(&self, band: &str, change: AdvChange) -> Outcome {
        if let Err(e) = self.poll(Group::Wlan) {
            return Outcome::fail(&e.text());
        }
        let cfg = {
            let s = lock(&self.state);
            let index = s
                .wlans
                .iter()
                .filter(|w| w.band == band)
                .map(|w| w.index)
                .min();
            index.and_then(|i| s.radio_cfgs.iter().find(|r| r.ssid_index == i).cloned())
        };
        let Some(cfg) = cfg else {
            return Outcome::fail("Pengaturan band ini belum terbaca dari router.");
        };
        if let Some(problem) = router::adv_problem(band, &cfg.standard, &change) {
            return Outcome::fail(&problem);
        }
        let adv = match self.page(PAGE_ADVANCED, 20) {
            Ok((text, _)) => parse::wlan_advs(&text)
                .into_iter()
                .find(|a| a.ssid_index == cfg.ssid_index),
            Err(e) => return Outcome::fail(&e.text()),
        };
        let Some(adv) = adv else {
            return Outcome::fail("Pengaturan lanjutan band ini tidak terbaca dari router.");
        };
        let steering = match self.page(PAGE_RADIOS, 12) {
            Ok((text, _)) => parse::band_steering(&text).unwrap_or_else(|| "0".into()),
            Err(e) => return Outcome::fail(&e.text()),
        };
        let form = match router::adv_form(band, &cfg, &adv, &steering, &change) {
            Ok(f) => f,
            Err(e) => return Outcome::fail(&e),
        };
        if let Err(e) = self.submit(form) {
            return Outcome::fail(&format!("Router menolak pengaturan lanjutan: {e}"));
        }
        thread::sleep(Duration::from_secs(4));
        if let Err(e) = self.poll_retry(Group::Wlan, 60) {
            return Outcome::fail(&format!(
                "Pengaturan terkirim, tapi tidak bisa dibaca ulang: {}",
                e.text()
            ));
        }
        let after = lock(&self.state)
            .radio_cfgs
            .iter()
            .find(|r| r.ssid_index == cfg.ssid_index)
            .cloned();
        let Some(after) = after else {
            return Outcome::fail("Pengaturan tidak terbaca setelah disimpan.");
        };
        let mut wrong = Vec::new();
        let mut done = Vec::new();
        if let Some(ch) = change.channel {
            if (ch == 0) != after.auto_channel || (ch != 0 && after.channel != ch) {
                wrong.push("channel");
            }
            done.push(if ch == 0 {
                "channel otomatis".to_string()
            } else {
                format!("channel {ch}")
            });
        }
        if let Some(w) = change.width {
            if after.width_code != w {
                wrong.push("lebar kanal");
            }
            done.push(format!("lebar kanal {}", parse::width_label(w)));
        }
        if let Some(pw) = change.power {
            if after.power != pw {
                wrong.push("daya pancar");
            }
            done.push(format!("daya pancar {pw}%"));
        }
        if let Some(st) = &change.standard {
            if after.standard != *st {
                wrong.push("standar");
            }
            done.push(format!("standar {}", standard_label(st)));
        }
        if !wrong.is_empty() {
            return Outcome::fail(&format!(
                "Router belum menerapkan: {}. Coba lagi.",
                wrong.join(", ")
            ));
        }
        let band_name = if band == "5g" { "5 GHz" } else { "2,4 GHz" };
        let summary = if done.is_empty() {
            "disimpan tanpa perubahan".to_string()
        } else {
            done.join(", ")
        };
        lock(&self.state).event("action", format!("Wi-Fi {band_name}: {summary}."), None);
        self.refresh(&[Group::Assoc, Group::Devs, Group::Channels]);
        Outcome::done(&format!(
            "Wi-Fi {band_name} disimpan: {summary}. Perangkat tersambung lagi sendiri dalam beberapa detik."
        ))
    }

    /// What would make each band run at its best, from the settings the router has now.
    pub fn plan(&self) -> Value {
        let s = lock(&self.state);
        let bands: Vec<Value> = ["2g", "5g"].iter().filter_map(|band| {
            let w = s.wlans.iter().filter(|w| w.band == *band).min_by_key(|w| w.index)?;
            let cfg = s.radio_cfgs.iter().find(|r| r.ssid_index == w.index)?;
            let (security, adv, steps) = plan_for(band, parse::auth_mode(&w.fields), cfg);
            Some(json!({ "band": band, "ssid": w.ssid, "steps": steps, "security": security,
                         "advanced": { "width": adv.width, "power": adv.power, "standard": adv.standard } }))
        }).collect();
        let pending = bands
            .iter()
            .map(|b| b["steps"].as_array().map_or(0, Vec::len))
            .sum::<usize>();
        json!({ "bands": bands, "pending": pending, "read": !s.radio_cfgs.is_empty() })
    }

    /// Apply the plan: 2.4 GHz first, then 5 GHz (often the band this laptop is on), each change read back.
    pub fn optimize(&self) -> Outcome {
        if let Err(e) = self.poll(Group::Wlan) {
            return Outcome::fail(&e.text());
        }
        let mut done = Vec::new();
        for band in ["2g", "5g"] {
            let job = {
                let s = lock(&self.state);
                s.wlans
                    .iter()
                    .filter(|w| w.band == band)
                    .min_by_key(|w| w.index)
                    .and_then(|w| {
                        s.radio_cfgs
                            .iter()
                            .find(|r| r.ssid_index == w.index)
                            .map(|cfg| plan_for(band, parse::auth_mode(&w.fields), cfg))
                    })
            };
            let Some((security, adv, steps)) = job else {
                continue;
            };
            if steps.is_empty() {
                continue;
            }
            if let Some(mode) = security {
                let out = self.wifi(
                    band,
                    WifiChange {
                        security: Some(mode),
                        ..Default::default()
                    },
                );
                if !out.ok {
                    return Outcome::fail(&format!(
                        "{} Yang sudah selesai: {}.",
                        out.message,
                        if done.is_empty() {
                            "belum ada".into()
                        } else {
                            done.join(" ")
                        }
                    ));
                }
                done.push(out.message);
            }
            if adv.width.is_some() || adv.power.is_some() || adv.standard.is_some() {
                let out = self.advanced(band, adv);
                if !out.ok {
                    return Outcome::fail(&format!(
                        "{} Yang sudah selesai: {}.",
                        out.message,
                        if done.is_empty() {
                            "belum ada".into()
                        } else {
                            done.join(" ")
                        }
                    ));
                }
                done.push(out.message);
            }
        }
        if done.is_empty() {
            return Outcome::done("Wi-Fi sudah di pengaturan terbaiknya. Tidak ada yang diubah.");
        }
        Outcome::done(&done.join(" "))
    }

    pub fn radio(&self, band: &str, enabled: bool) -> Outcome {
        let index = if band == "5g" { 2 } else { 1 };
        if let Err(e) = self.submit(router::radio_form(index, enabled)) {
            return Outcome::fail(&format!("Router menolak: {e}"));
        }
        thread::sleep(Duration::from_secs(3));
        if let Err(e) = self.poll_retry(Group::Radios, 30) {
            return Outcome::fail(&format!(
                "Perintah terkirim, tapi status radio tidak bisa dibaca ulang: {}",
                e.text()
            ));
        }
        let now_on = lock(&self.state)
            .radios
            .iter()
            .find(|r| r.index == index)
            .map(|r| r.enabled);
        if now_on != Some(enabled) {
            return Outcome::fail("Router belum mengubah radio ini. Coba lagi.");
        }
        let band_name = if band == "5g" { "5 GHz" } else { "2,4 GHz" };
        let word = if enabled { "dinyalakan" } else { "dimatikan" };
        lock(&self.state).event("action", format!("Radio Wi-Fi {band_name} {word}."), None);
        self.refresh(&[Group::Assoc, Group::Devs, Group::Wlan]);
        Outcome::done(&format!("Wi-Fi {band_name} {word}."))
    }

    pub fn reboot(&self) -> Outcome {
        if let Err(e) = self.submit(router::reboot_form()) {
            return Outcome::fail(&format!("Router menolak restart: {e}"));
        }
        let mut s = lock(&self.state);
        s.rebooting_until = now() + 150;
        s.event(
            "action",
            "Router direstart dari SquidWings. Internet dan Wi-Fi mati sekitar 2 sampai 3 menit."
                .into(),
            None,
        );
        drop(s);
        lock(&self.router).release(read_account(&self.dir).map(|(a, _)| a).unwrap_or_else(|_| {
            Account {
                host: String::new(),
                username: String::new(),
                password: String::new(),
            }
        }));
        Outcome { ok: true, message: "Router sedang restart. Internet dan Wi-Fi mati sekitar 2 sampai 3 menit; halaman ini tersambung lagi sendiri.".into(), verified: false }
    }

    pub fn relogin(&self) -> Outcome {
        let account = match read_account(&self.dir) {
            Ok((a, _)) => a,
            Err(e) => return Outcome::fail(&e),
        };
        let mut r = lock(&self.router);
        r.release(account);
        let result = r.login();
        let held = r.login_held.clone();
        drop(r);
        let mut s = lock(&self.state);
        s.health.login_held = held;
        match result {
            Ok(()) => {
                s.health.logged_in = true;
                s.event("action", "Login ke router berhasil.".into(), None);
                drop(s);
                self.refresh(&GROUPS.map(|(g, _)| g));
                Outcome::done("Login ke router berhasil. Data diperbarui sekarang.")
            }
            Err(e) => Outcome::fail(&e.text()),
        }
    }

    pub fn scan(&self) -> Value {
        let result = self.page(PAGE_NEIGHBOURS, 30);
        let (list, error) = match result {
            Ok((text, _)) => (parse::neighbours(&text), None),
            Err(e) => (Vec::new(), Some(e.text())),
        };
        let mut s = lock(&self.state);
        if error.is_none() {
            s.neighbours = Some((now(), list.clone()));
        }
        let channels: Vec<Value> = ["2g", "5g"]
            .iter()
            .map(|band| {
                let index = if *band == "5g" { 5 } else { 1 };
                let current = s.live_channels.get(&index).copied().unwrap_or(0);
                suggest(band, current, &list)
            })
            .collect();
        json!({ "ok": error.is_none(), "error": error, "networks": list, "channels": channels, "t": now() })
    }

    pub fn status(&self) -> Value {
        let s = lock(&self.state);
        let devices = s.devices(&self.local_macs);
        let t = now();
        let today = state::local_date(t, s.offset_s);
        let used = s.usage.get(&today).copied().unwrap_or([0, 0]);
        let speed = s
            .live
            .back()
            .copied()
            .filter(|v| (state::now_f() - v[0]) < 15.0);
        let ssids: Vec<Value> = s.wlans.iter().map(|w| {
            let cfg = s.radio_cfgs.iter().find(|r| r.ssid_index == w.index);
            let radio_index = if w.band == "5g" { 2 } else { 1 };
            json!({
                "index": w.index, "band": w.band, "ssid": w.ssid, "enabled": w.enabled, "visible": w.visible,
                "max_clients": w.max_clients, "security": w.security, "security_mode": parse::auth_mode(&w.fields),
                "isolation": w.isolation,
                "clients": devices.iter().filter(|d| d.online && d.ssid_index == Some(w.index)).count(),
                "radio_on": s.radios.iter().find(|r| r.index == radio_index).map(|r| r.enabled),
                "standard": cfg.map(|c| c.standard.clone()), "auto_channel": cfg.map(|c| c.auto_channel),
                "channel": s.live_channels.get(&w.index).copied().or(cfg.map(|c| c.channel)),
                "width": cfg.map(|c| c.width.clone()), "width_code": cfg.map(|c| c.width_code), "power": cfg.map(|c| c.power),
            })
        }).collect();
        let online = devices.iter().filter(|d| d.online).count();
        json!({
            "t": t,
            "router": s.info,
            "host": self.host,
            "internet": s.internet,
            "optic": s.optic,
            "speed": speed.map(|v| json!({"down_bps": v[1], "up_bps": v[2], "t": v[0]})),
            "today": {"down": used[0], "up": used[1], "date": today},
            "ssids": ssids,
            "radios": s.radios,
            "filter": {"enabled": s.filters.enabled, "mode": s.filters.mode, "read": s.filters_read},
            "counts": {
                "online": online,
                "wifi_2g": devices.iter().filter(|d| d.online && d.band.as_deref() == Some("2g")).count(),
                "wifi_5g": devices.iter().filter(|d| d.online && d.band.as_deref() == Some("5g")).count(),
                "lan": devices.iter().filter(|d| d.online && d.conn == "lan").count(),
                "blocked": devices.iter().filter(|d| d.blocked).count(),
                "new": devices.iter().filter(|d| d.is_new).count(),
                "active": devices.iter().filter(|d| d.activity == "aktif").count(),
                "asleep": devices.iter().filter(|d| d.activity == "tidur").count(),
            },
            "devices": devices,
            "health": s.health,
            "rebooting_until": (s.rebooting_until > t).then_some(s.rebooting_until),
            "last_event": s.events.back().map(|e| e.id),
        })
    }

    pub fn history(&self) -> Value {
        let s = lock(&self.state);
        let live: Vec<[f64; 3]> = s
            .live
            .iter()
            .map(|v| [v[0].round(), v[1].round(), v[2].round()])
            .collect();
        let usage: Vec<Value> = s
            .usage
            .iter()
            .rev()
            .take(31)
            .map(|(d, v)| json!({"date": d, "down": v[0], "up": v[1]}))
            .collect();
        let t = now();
        let activity: serde_json::Map<String, Value> = s
            .activity
            .iter()
            .map(|(mac, a)| (mac.clone(), json!(a.day(t))))
            .collect();
        json!({ "live": live, "minutes": s.minutes, "usage": usage, "activity": activity, "slot_s": state::SLOT_S, "t": t })
    }

    pub fn events(&self, after: u64) -> Value {
        let s = lock(&self.state);
        let list: Vec<&state::Event> = s.events.iter().filter(|e| e.id > after).collect();
        json!({ "events": list, "last": s.events.back().map(|e| e.id).unwrap_or(0) })
    }

    pub fn act(&self, body: &[u8]) -> Outcome {
        let action: Action = match serde_json::from_slice(body) {
            Ok(a) => a,
            Err(e) => return Outcome::fail(&format!("Permintaan tidak dikenali: {e}")),
        };
        let mac = |m: &str| parse::norm_mac(m);
        match action {
            Action::Block { mac: m, minutes } => self.block(&mac(&m), minutes),
            Action::Unblock { mac: m } => self.unblock(&mac(&m), false),
            Action::Rename { mac: m, name } => self.rename(&mac(&m), &name),
            Action::Wifi {
                band,
                ssid,
                password,
                enabled,
                visible,
                security,
                isolation,
                max_clients,
            } => {
                if band != "2g" && band != "5g" {
                    return Outcome::fail("Band harus 2g atau 5g.");
                }
                if max_clients.is_some_and(|n| !(1..=64).contains(&n)) {
                    return Outcome::fail("Batas perangkat harus 1 sampai 64.");
                }
                self.wifi(
                    &band,
                    WifiChange {
                        ssid,
                        password,
                        enabled,
                        visible,
                        security,
                        isolation,
                        max_clients,
                    },
                )
            }
            Action::Radio { band, enabled } => {
                if band != "2g" && band != "5g" {
                    return Outcome::fail("Band harus 2g atau 5g.");
                }
                self.radio(&band, enabled)
            }
            Action::Reboot { confirm } => {
                if confirm != "RESTART" {
                    return Outcome::fail("Ketik RESTART untuk memastikan.");
                }
                self.reboot()
            }
            Action::Advanced {
                band,
                channel,
                width,
                power,
                standard,
            } => {
                if band != "2g" && band != "5g" {
                    return Outcome::fail("Band harus 2g atau 5g.");
                }
                if channel.is_none() && width.is_none() && power.is_none() && standard.is_none() {
                    return Outcome::fail("Tidak ada yang diubah.");
                }
                self.advanced(
                    &band,
                    AdvChange {
                        channel,
                        width,
                        power,
                        standard,
                    },
                )
            }
            Action::Optimize => self.optimize(),
            Action::Relogin => self.relogin(),
            Action::Refresh => {
                self.refresh(&GROUPS.map(|(g, _)| g));
                Outcome::done("Data diperbarui.")
            }
        }
    }

    pub fn serve(self: &Arc<Self>, listen: &str) -> std::io::Result<()> {
        let listener = TcpListener::bind(listen)?;
        eprintln!("wifid: API di http://{listen}");
        for stream in listener.incoming().flatten() {
            if self.busy.load(Ordering::SeqCst) >= 16 {
                continue; // dropped: the SquidWings server is the only caller and retries
            }
            let me = Arc::clone(self);
            me.busy.fetch_add(1, Ordering::SeqCst);
            thread::spawn(move || {
                let _ = me.handle(stream);
                me.busy.fetch_sub(1, Ordering::SeqCst);
            });
        }
        Ok(())
    }

    fn handle(&self, stream: TcpStream) -> std::io::Result<()> {
        stream.set_read_timeout(Some(Duration::from_secs(10)))?;
        let mut reader = BufReader::new(stream.try_clone()?);
        let mut out = stream;
        let req = match http::read_request(&mut reader, 16 * 1024) {
            Ok(r) => r,
            Err(e) => {
                return http::respond(
                    &mut out,
                    400,
                    &json!({"ok": false, "message": e.to_string()}).to_string(),
                );
            }
        };
        if req.path == "/health" {
            return http::respond(&mut out, 200, r#"{"ok":true}"#);
        }
        if !same(&req.key, &self.key) {
            return http::respond(&mut out, 401, r#"{"ok":false,"message":"kunci salah"}"#);
        }
        let (status, body) = match (req.method.as_str(), req.path.as_str()) {
            ("GET", "/status") => (200, self.status()),
            ("GET", "/history") => (200, self.history()),
            ("GET", "/events") => {
                let after = req
                    .query
                    .split('&')
                    .find_map(|kv| kv.strip_prefix("after="))
                    .and_then(|v| v.parse().ok())
                    .unwrap_or(0);
                (200, self.events(after))
            }
            ("POST", "/scan") => (200, self.scan()),
            ("GET", "/plan") => (200, self.plan()),
            ("POST", "/action") => {
                let outcome = self.act(&req.body);
                (
                    if outcome.ok { 200 } else { 409 },
                    serde_json::to_value(&outcome).unwrap_or_default(),
                )
            }
            _ => (404, json!({"ok": false, "message": "tidak ada"})),
        };
        http::respond(&mut out, status, &body.to_string())
    }
}

fn same(a: &str, b: &str) -> bool {
    a.len() == b.len()
        && a.bytes()
            .zip(b.bytes())
            .fold(0u8, |acc, (x, y)| acc | (x ^ y))
            == 0
}

pub fn human_minutes(m: u64) -> String {
    match m {
        m if m % 1440 == 0 => format!("{} hari", m / 1440),
        m if m % 60 == 0 => format!("{} jam", m / 60),
        m => format!("{m} menit"),
    }
}

/// The least crowded channel nearby: 1, 6 or 11 on 2.4 GHz (the only ones that do not overlap), and the
/// common 5 GHz channels. Each neighbour weighs by how loud it is here.
pub fn suggest(band: &str, current: u32, nets: &[parse::Neighbour]) -> Value {
    let weight = |rssi: i32| f64::from((rssi + 100).max(0));
    let (candidates, spread): (Vec<u32>, i64) = if band == "5g" {
        (vec![36, 40, 44, 48, 149, 153, 157, 161], 3)
    } else {
        (vec![1, 6, 11], 4)
    };
    let score = |ch: u32| -> f64 {
        nets.iter()
            .filter(|n| n.band == band && n.channel > 0)
            .map(|n| {
                let d = (i64::from(n.channel) - i64::from(ch)).abs();
                if d > spread {
                    0.0
                } else {
                    weight(n.rssi) * (1.0 - d as f64 / (spread + 1) as f64)
                }
            })
            .sum()
    };
    let scores: Vec<Value> = candidates
        .iter()
        .map(|c| json!({"channel": c, "load": score(*c).round()}))
        .collect();
    let best = candidates
        .iter()
        .copied()
        .min_by(|a, b| score(*a).total_cmp(&score(*b)))
        .unwrap_or(0);
    let count = nets.iter().filter(|n| n.band == band).count();
    json!({"band": band, "current": current, "best": best, "current_load": if current > 0 { score(current).round() } else { 0.0 }, "best_load": score(best).round(), "networks": count, "scores": scores})
}

#[derive(serde::Serialize)]
pub struct Outcome {
    pub ok: bool,
    pub message: String,
    pub verified: bool,
}

impl Outcome {
    fn fail(message: &str) -> Outcome {
        Outcome {
            ok: false,
            message: message.to_string(),
            verified: false,
        }
    }
    fn done(message: &str) -> Outcome {
        Outcome {
            ok: true,
            message: message.to_string(),
            verified: true,
        }
    }
}

pub fn standard_label(code: &str) -> String {
    match code {
        "11bgn" => "802.11b/g/n (Wi-Fi 4)".into(),
        "11ac" => "802.11a/n/ac (Wi-Fi 5)".into(),
        "11na" => "802.11a/n".into(),
        "11gn" => "802.11g/n".into(),
        "11n" => "802.11n saja".into(),
        other => other.replace("11", "802.11"),
    }
}

/// The best settings this router can run a band at: WPA2 with AES only (TKIP holds 802.11n back to 54 Mbps
/// and slows every client), the newest standard with the older ones still allowed, the widest channel the
/// router picks by itself (on 2.4 GHz it falls back to 20 MHz when neighbours need it), full power. The
/// channel stays as it is: automatic re-picks the quietest one, a fixed one was chosen on purpose.
pub fn plan_for(
    band: &str,
    security: &str,
    cfg: &parse::RadioCfg,
) -> (Option<String>, AdvChange, Vec<Value>) {
    let five = band == "5g";
    let mut steps = Vec::new();
    let mut adv = AdvChange::default();
    let mut new_security = None;
    if security == "wpa/wpa2-psk" {
        new_security = Some("wpa2-psk".to_string());
        steps.push(json!({"what": "Keamanan", "now": "WPA/WPA2 campuran (TKIP dan AES)", "to": "WPA2 (AES)",
            "why": "TKIP membatasi Wi-Fi 4 ke 54 Mbps dan memperlambat semua perangkat. Password tetap sama."}));
    }
    let best_standard = if five { "11ac" } else { "11bgn" };
    if cfg.standard != best_standard {
        adv.standard = Some(best_standard.into());
        steps.push(json!({"what": "Standar", "now": standard_label(&cfg.standard), "to": standard_label(best_standard),
            "why": "Standar terbaru router ini, perangkat lama tetap bisa tersambung."}));
    }
    let best_width = if five { 3 } else { 0 };
    if cfg.width_code != best_width {
        adv.width = Some(best_width);
        steps.push(json!({"what": "Lebar kanal", "now": parse::width_label(cfg.width_code), "to": parse::width_label(best_width),
            "why": if five { "Kanal 80 MHz kira-kira dua kali lebih cepat dari 40 MHz." } else { "Router memakai 40 MHz kalau sekitar sepi dan turun ke 20 MHz kalau ramai." }}));
    }
    if cfg.power != 100 {
        adv.power = Some(100);
        steps.push(
            json!({"what": "Daya pancar", "now": format!("{}%", cfg.power), "to": "100%",
            "why": "Jangkauan dan sinyal penuh ke seluruh rumah."}),
        );
    }
    (new_security, adv, steps)
}

#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
enum Action {
    Block {
        mac: String,
        minutes: Option<u64>,
    },
    Unblock {
        mac: String,
    },
    Rename {
        mac: String,
        name: String,
    },
    Wifi {
        band: String,
        ssid: Option<String>,
        password: Option<String>,
        enabled: Option<bool>,
        visible: Option<bool>,
        security: Option<String>,
        isolation: Option<bool>,
        max_clients: Option<u32>,
    },
    Radio {
        band: String,
        enabled: bool,
    },
    Advanced {
        band: String,
        channel: Option<u32>,
        width: Option<u8>,
        power: Option<u32>,
        standard: Option<String>,
    },
    Optimize,
    Reboot {
        confirm: String,
    },
    Relogin,
    Refresh,
}

#[cfg(test)]
mod tests {
    use super::*;

    fn net(band: &str, channel: u32, rssi: i32) -> parse::Neighbour {
        parse::Neighbour {
            band: band.into(),
            channel,
            rssi,
            ..Default::default()
        }
    }

    #[test]
    fn picks_the_quiet_channel() {
        let nets = vec![
            net("2g", 1, -50),
            net("2g", 3, -60),
            net("2g", 6, -55),
            net("2g", 11, -90),
        ];
        let s = suggest("2g", 6, &nets);
        assert_eq!(s["best"], 11);
        let s = suggest("5g", 36, &[net("5g", 36, -60), net("5g", 149, -85)]);
        assert_ne!(s["best"], 36);
    }

    #[test]
    fn keys_compare_in_full() {
        assert!(same("abc", "abc"));
        assert!(!same("abc", "abd") && !same("abc", "ab"));
    }

    #[test]
    fn minutes_in_words() {
        assert_eq!(human_minutes(30), "30 menit");
        assert_eq!(human_minutes(120), "2 jam");
        assert_eq!(human_minutes(2880), "2 hari");
    }

    #[test]
    fn plan_moves_to_the_best_settings() {
        let cfg = |standard: &str, width: u8, power: u32| parse::RadioCfg {
            ssid_index: 5,
            standard: standard.into(),
            power,
            width_code: width,
            auto_channel: true,
            ..Default::default()
        };
        let (security, adv, steps) = plan_for("5g", "wpa/wpa2-psk", &cfg("11na", 0, 60));
        assert_eq!(security.as_deref(), Some("wpa2-psk"));
        assert_eq!(
            (adv.standard.as_deref(), adv.width, adv.power, adv.channel),
            (Some("11ac"), Some(3), Some(100), None)
        );
        assert_eq!(steps.len(), 4);
        let (security, adv, steps) = plan_for("2g", "wpa2-psk", &cfg("11bgn", 0, 100));
        assert!(
            security.is_none() && adv.width.is_none() && steps.is_empty(),
            "already at its best"
        );
    }
}
