//! The router's web session and the forms its own pages send. One session at a time; the caller holds the
//! lock, so polls and changes never interleave on the router.
//!
//! Login safety: the router locks the account after 3 failed logins. A refused login is never retried by
//! itself: it waits for the owner ("Coba login lagi"), and no login is tried while the router reports an
//! earlier failure or a lock.

use crate::http::{self, Reply};
use crate::parse::{self, Wlan};
use std::time::Duration;

const LANG_COOKIE: &str = "Cookie=body:Language:english:id=-1";

#[derive(Clone)]
pub struct Account {
    pub host: String,
    pub username: String,
    pub password: String,
}

#[derive(Debug)]
pub enum Fail {
    /// The router did not answer (off, restarting, or the network is down).
    Network(String),
    /// Login refused or held back; holds the reason shown to the owner.
    Login(String),
    /// The router answered something unexpected.
    Router(String),
}

impl Fail {
    pub fn text(&self) -> String {
        match self {
            Fail::Network(m) => format!("Router tidak menjawab: {m}"),
            Fail::Login(m) | Fail::Router(m) => m.clone(),
        }
    }
}

pub struct Router {
    account: Account,
    cookie: Option<String>,
    /// Set after a refused login; cleared only by the owner's retry.
    pub login_held: Option<String>,
    pub logins: u64,
}

fn b64(data: &[u8]) -> String {
    const T: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::new();
    for chunk in data.chunks(3) {
        let n = (u32::from(chunk[0]) << 16)
            | (u32::from(*chunk.get(1).unwrap_or(&0)) << 8)
            | u32::from(*chunk.get(2).unwrap_or(&0));
        out.push(T[(n >> 18) as usize & 63] as char);
        out.push(T[(n >> 12) as usize & 63] as char);
        out.push(if chunk.len() > 1 {
            T[(n >> 6) as usize & 63] as char
        } else {
            '='
        });
        out.push(if chunk.len() > 2 {
            T[n as usize & 63] as char
        } else {
            '='
        });
    }
    out
}

/// The small page the router answers with when the session is gone: it sends the browser to "/".
pub fn session_gone(body: &str) -> bool {
    body.len() < 1500
        && body.contains("top.location.replace")
        && body.contains("var pageName = '/'")
}

impl Router {
    pub fn new(account: Account) -> Self {
        Router {
            account,
            cookie: None,
            login_held: None,
            logins: 0,
        }
    }

    pub fn logged_in(&self) -> bool {
        self.cookie.is_some()
    }

    fn raw(
        &self,
        method: &str,
        path: &str,
        cookie: Option<&str>,
        body: Option<&str>,
        wait: Duration,
    ) -> Result<Reply, Fail> {
        let reply = http::request(&self.account.host, method, path, cookie, body, wait)
            .map_err(|e| Fail::Network(e.to_string()))?;
        if reply.status >= 400 {
            return Err(Fail::Router(format!(
                "Router menjawab HTTP {} untuk {path}.",
                reply.status
            )));
        }
        Ok(reply)
    }

    pub fn login(&mut self) -> Result<(), Fail> {
        if let Some(why) = &self.login_held {
            return Err(Fail::Login(why.clone()));
        }
        self.cookie = None;
        let wait = Duration::from_secs(10);
        let page = self.raw("GET", "/", None, None, wait)?.body;
        let lock: u64 = crate::js::var(&page, "LockLeftTime")
            .and_then(|v| v.trim().parse().ok())
            .unwrap_or(0);
        if lock > 0 {
            return Err(Fail::Login(format!(
                "Router sedang mengunci login selama {lock} detik lagi karena ada login gagal. Ditunggu dulu."
            )));
        }
        let failed: u64 = crate::js::var(&page, "LoginTimes")
            .and_then(|v| v.trim().parse().ok())
            .unwrap_or(0);
        if failed >= 2 {
            let why = format!(
                "Router mencatat {failed} login gagal. Login otomatis berhenti supaya akun tidak terkunci. Login sekali di http://{}/ dengan akun yang benar, lalu tekan Coba login lagi.",
                self.account.host
            );
            self.login_held = Some(why.clone());
            return Err(Fail::Login(why));
        }
        let token = self
            .raw(
                "POST",
                "/asp/GetRandCount.asp",
                Some(LANG_COOKIE),
                Some(""),
                wait,
            )?
            .body;
        let token = token.trim().to_string();
        if token.is_empty() || !token.chars().all(|c| c.is_ascii_alphanumeric()) {
            return Err(Fail::Router("Router tidak memberi token login.".into()));
        }
        let body = http::form(&[
            ("UserName".into(), self.account.username.clone()),
            ("PassWord".into(), b64(self.account.password.as_bytes())),
            ("Language".into(), "english".into()),
            ("x.X_HW_Token".into(), token),
        ]);
        let reply = self.raw("POST", "/login.cgi", Some(LANG_COOKIE), Some(&body), wait)?;
        self.logins += 1;
        let sid = reply
            .header("set-cookie")
            .and_then(|c| c.split(';').next())
            .filter(|c| c.starts_with("Cookie=sid="))
            .map(str::to_string);
        match sid {
            Some(sid) if reply.body.contains("index.asp") => {
                self.cookie = Some(sid);
                Ok(())
            }
            _ => {
                let why = "Router menolak login: username atau password di config.json salah. Login otomatis berhenti supaya akun tidak terkunci (router mengunci setelah 3 kali gagal). Perbaiki config.json, lalu tekan Coba login lagi.".to_string();
                self.login_held = Some(why.clone());
                Err(Fail::Login(why))
            }
        }
    }

    /// The owner's "try again": lifts the hold after a refused login.
    pub fn release(&mut self, account: Account) {
        self.account = account;
        self.login_held = None;
        self.cookie = None;
    }

    /// A page read with the session, logging in again once when the session has expired.
    pub fn get(&mut self, path: &str, wait: Duration) -> Result<String, Fail> {
        if self.cookie.is_none() {
            self.login()?;
        }
        let body = self
            .raw("GET", path, self.cookie.clone().as_deref(), None, wait)?
            .body;
        if !session_gone(&body) {
            return Ok(body);
        }
        self.login()?;
        let body = self
            .raw("GET", path, self.cookie.clone().as_deref(), None, wait)?
            .body;
        if session_gone(&body) {
            self.cookie = None;
            return Err(Fail::Router("Router menolak sesi baru. Mungkin ada yang sedang login di halaman router; coba lagi sebentar.".into()));
        }
        Ok(body)
    }

    fn token(&mut self) -> Result<String, Fail> {
        let page = self.get("/html/ssmp/reset/reset.asp", Duration::from_secs(10))?;
        parse::page_token(&page)
            .ok_or_else(|| Fail::Router("Token perubahan dari router tidak ditemukan.".into()))
    }

    /// Send a change the way the router's own page does: a form post with the page token last. Never sent
    /// twice: an expired session is reported, not retried, so a change cannot land double.
    pub fn submit(
        &mut self,
        action: &str,
        mut params: Vec<(String, String)>,
    ) -> Result<String, Fail> {
        let token = self.token()?;
        params.push(("x.X_HW_Token".into(), token));
        let body = http::form(&params);
        let reply = self.raw(
            "POST",
            &format!("/{action}"),
            self.cookie.clone().as_deref(),
            Some(&body),
            Duration::from_secs(25),
        )?;
        if session_gone(&reply.body) {
            self.cookie = None;
            return Err(Fail::Router(
                "Sesi router habis saat menyimpan. Tidak ada yang diubah; coba lagi.".into(),
            ));
        }
        Ok(reply.body)
    }
}

fn p(k: &str, v: impl Into<String>) -> (String, String) {
    (k.to_string(), v.into())
}

pub const MACFILTER: &str = "InternetGatewayDevice.X_HW_Security.WLANMacFilter";
const MACFILTER_PAGE: &str = "RequestFile=html/bbsp/wlanmacfilter/wlanmacfilter.asp";
const WLAN_PAGE: &str = "RequestFile=html/amp/wlanbasic/WlanBasic.asp";

/// Refuse a device on one SSID (blacklist entry), as the Wi-Fi MAC filter page adds one.
pub fn block_form(mac: &str, ssid_index: u8, name: &str) -> (String, Vec<(String, String)>) {
    (
        format!("add.cgi?x={MACFILTER}&{MACFILTER_PAGE}"),
        vec![
            p("x.SourceMACAddress", mac),
            p("x.SSIDName", format!("SSID-{ssid_index}")),
            p("x.DeviceName", name),
            p("x.Enable", "1"),
        ],
    )
}

/// Remove filter entries (their domains), as the page's delete button does.
pub fn unblock_form(domains: &[String]) -> (String, Vec<(String, String)>) {
    (
        format!("del.cgi?x={MACFILTER}&{MACFILTER_PAGE}"),
        domains.iter().map(|d| p(d, "")).collect(),
    )
}

/// Switch the MAC filter on (blacklist mode keeps everyone else in).
pub fn filter_on_form() -> (String, Vec<(String, String)>) {
    (
        format!("set.cgi?x=InternetGatewayDevice.X_HW_Security&{MACFILTER_PAGE}"),
        vec![p("x.WlanMacFilterRight", "1")],
    )
}

pub fn rename_form(
    domain: &str,
    alias: &str,
    kind: Option<&str>,
) -> (String, Vec<(String, String)>) {
    let mut params = vec![p("x.UserDevAlias", alias)];
    if let Some(kind) = kind {
        params.push(p("x.UserSpecifiedDeviceType", kind));
    }
    (
        format!("set.cgi?x={domain}&RequestFile=html/bbsp/userdevinfo/userdetdevinfo.asp"),
        params,
    )
}

pub fn reboot_form() -> (String, Vec<(String, String)>) {
    ("set.cgi?x=InternetGatewayDevice.X_HW_DEBUG.SMP.DM.ResetBoard&RequestFile=html/ssmp/reset/reset.asp".into(), Vec::new())
}

/// A radio on or off (1 = 2.4 GHz, 2 = 5 GHz), as the Wi-Fi basic page's band switch.
pub fn radio_form(radio: u8, on: bool) -> (String, Vec<(String, String)>) {
    let v = if on { "1" } else { "0" };
    (
        format!(
            "set.cgi?x=InternetGatewayDevice.X_HW_DEBUG.AMP.SetWifiCoverEnable&y=InternetGatewayDevice.LANDevice.1.WiFi.Radio.{radio}&{WLAN_PAGE}"
        ),
        vec![
            p("x.Enable", v),
            p("x.RadioInst", radio.to_string()),
            p("y.Enable", v),
        ],
    )
}

/// A change on the advanced Wi-Fi page: channel (0 = automatic), width code, transmit power, standard.
#[derive(Clone, Debug, Default)]
pub struct AdvChange {
    pub channel: Option<u32>,
    pub width: Option<u8>,
    pub power: Option<u32>,
    pub standard: Option<String>,
}

pub const CHANNELS_2G: [u32; 13] = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13];
/// Indonesia's 5 GHz channels without radar checks (DFS); 52 to 64 stay with the router's automatic choice.
pub const CHANNELS_5G: [u32; 9] = [36, 40, 44, 48, 149, 153, 157, 161, 165];
pub const POWERS: [u32; 5] = [100, 80, 60, 40, 20];
pub const STANDARDS_2G: [&str; 6] = ["11b", "11g", "11n", "11bg", "11gn", "11bgn"];
pub const STANDARDS_5G: [&str; 3] = ["11a", "11na", "11ac"];

pub fn adv_problem(band: &str, standard_now: &str, c: &AdvChange) -> Option<String> {
    let five = band == "5g";
    if let Some(ch) = c.channel
        && ch != 0
        && !(if five {
            CHANNELS_5G.contains(&ch)
        } else {
            CHANNELS_2G.contains(&ch)
        })
    {
        return Some(format!(
            "Channel {ch} tidak tersedia di sini. Pilih otomatis atau salah satu dari daftar."
        ));
    }
    let standard = c.standard.as_deref().unwrap_or(standard_now);
    if let Some(s) = &c.standard
        && !(if five {
            STANDARDS_5G.contains(&s.as_str())
        } else {
            STANDARDS_2G.contains(&s.as_str())
        })
    {
        return Some(format!("Standar {s} tidak cocok untuk band ini."));
    }
    if let Some(w) = c.width {
        if w > 3 || (!five && w == 3) {
            return Some("Lebar kanal ini tidak tersedia untuk band ini.".into());
        }
        if w == 3 && standard != "11ac" {
            return Some("Lebar 80 MHz butuh standar 802.11ac.".into());
        }
        if w != 1 && ["11b", "11g", "11bg", "11a"].contains(&standard) {
            return Some("Standar lama ini hanya bisa 20 MHz.".into());
        }
    }
    if let Some(pw) = c.power
        && !POWERS.contains(&pw)
    {
        return Some("Daya pancar harus 100, 80, 60, 40, atau 20 persen.".into());
    }
    None
}

/// The advanced Wi-Fi page's save (WlanAdvance.asp) for this router's flags: everything the page sends, with
/// the values not being changed sent as they are now. The 5 GHz page also carries the band steering switch.
pub fn adv_form(
    band: &str,
    cfg: &parse::RadioCfg,
    adv: &parse::WlanAdv,
    steering: &str,
    c: &AdvChange,
) -> Result<(String, Vec<(String, String)>), String> {
    let dom = format!(
        "InternetGatewayDevice.LANDevice.1.WLANConfiguration.{}",
        cfg.ssid_index
    );
    let radio = format!(
        "InternetGatewayDevice.LANDevice.1.WiFi.Radio.{}",
        if band == "5g" { 2 } else { 1 }
    );
    let page = "RequestFile=html/amp/wlanadv/WlanAdvance.asp";
    let action = if band == "5g" {
        format!(
            "set.cgi?z=InternetGatewayDevice.LANDevice.1.WiFi.X_HW_GlobalConfig&x={dom}.X_HW_AdvanceConf&y={dom}&r={radio}&{page}"
        )
    } else {
        format!("set.cgi?x={dom}.X_HW_AdvanceConf&y={dom}&r={radio}&{page}")
    };
    let channel = c
        .channel
        .unwrap_or(if cfg.auto_channel { 0 } else { cfg.channel });
    let standard = c.standard.clone().unwrap_or_else(|| cfg.standard.clone());
    let mut width = c.width.unwrap_or(cfg.width_code);
    if c.width.is_none() && width == 3 && standard != "11ac" {
        width = 0;
    }
    if ["11b", "11g", "11bg", "11a"].contains(&standard.as_str()) {
        width = 1;
    }
    let country = if cfg.country.is_empty() {
        "ID".to_string()
    } else {
        cfg.country.clone()
    };
    let params = vec![
        p("y.Channel", channel.to_string()),
        p("y.AutoChannelEnable", if channel == 0 { "1" } else { "0" }),
        p("y.X_HW_HT20", width.to_string()),
        p("y.RegulatoryDomain", country),
        p("y.TransmitPower", c.power.unwrap_or(cfg.power).to_string()),
        p("y.X_HW_Standard", standard),
        p("x.DtimPeriod", adv.dtim.clone()),
        p("x.BeaconPeriod", adv.beacon.clone()),
        p("x.RTSThreshold", adv.rts.clone()),
        p("x.FragThreshold", adv.frag.clone()),
        p("z.BandSteeringPolicy", steering),
    ];
    Ok((action, params))
}

#[derive(Clone, Debug, Default)]
pub struct WifiChange {
    pub ssid: Option<String>,
    pub password: Option<String>,
    pub enabled: Option<bool>,
    pub visible: Option<bool>,
    /// "wpa2-psk", "wpa/wpa2-psk" or "wpa2/wpa3-psk".
    pub security: Option<String>,
    pub isolation: Option<bool>,
    pub max_clients: Option<u32>,
}

pub const SECURITY_CHOICES: [&str; 3] = ["wpa2-psk", "wpa/wpa2-psk", "wpa2/wpa3-psk"];

/// The Wi-Fi basic page's save for a WPA-PSK SSID (this router has HiLinkRoll = 1, so it goes through
/// WifiCoverSetWlanBasic with the w.* copy). Values not being changed are sent as they are now, and the
/// password is sent only when it changes, as the page does when its field still shows ********.
pub fn wifi_form(
    w: &Wlan,
    standard: &str,
    change: &WifiChange,
) -> Result<(String, Vec<(String, String)>), String> {
    let f = |k: &str| w.fields.get(k).cloned().unwrap_or_default();
    let current = parse::auth_mode(&w.fields);
    let mode = change
        .security
        .clone()
        .unwrap_or_else(|| current.to_string());
    if !SECURITY_CHOICES.contains(&mode.as_str()) {
        return Err(format!(
            "Keamanan Wi-Fi ini ({}) tidak bisa diubah dari sini. Pilih WPA2, WPA/WPA2, atau WPA2/WPA3.",
            parse::security_label(current)
        ));
    }
    // The router keeps the stored key when the type changes and no new key is sent, as its own page does.
    let mode_changed = mode != current;
    let enc = match mode.as_str() {
        "wpa2-psk" | "wpa2/wpa3-psk" => "AESEncryption".to_string(),
        _ => {
            let now = f("X_HW_WPAand11iEncryptionModes");
            if !mode_changed && !now.is_empty() {
                now
            } else {
                "TKIPandAESEncryption".to_string()
            }
        }
    };
    let ssid = change.ssid.clone().unwrap_or_else(|| w.ssid.clone());
    let one = |b: bool| if b { "1" } else { "0" }.to_string();
    let enabled = one(change.enabled.unwrap_or(w.enabled));
    let visible = one(change.visible.unwrap_or(w.visible));
    let isolation = one(change.isolation.unwrap_or(w.isolation));
    let max_clients = change.max_clients.unwrap_or(w.max_clients).to_string();
    let wmm = f("wmmEnable");
    let dom = &w.domain;

    let mut y = vec![
        p("y.Enable", enabled.clone()),
        p("y.SSIDAdvertisementEnabled", visible.clone()),
        p("y.IsolationEnable", isolation),
        p("y.SSID", ssid.clone()),
        p("y.X_HW_AssociateNum", max_clients.clone()),
    ];
    let (beacon, auth_key, enc_key, auth) = match mode.as_str() {
        "wpa2-psk" => (
            "11i",
            "y.IEEE11iAuthenticationMode",
            "y.IEEE11iEncryptionModes",
            "PSKAuthentication",
        ),
        "wpa2/wpa3-psk" => (
            "WPA2/WPA3",
            "y.X_HW_WPAand11iAuthenticationMode",
            "y.X_HW_WPAand11iEncryptionModes",
            "PSKandSAEAuthentication",
        ),
        _ => (
            "WPAand11i",
            "y.X_HW_WPAand11iAuthenticationMode",
            "y.X_HW_WPAand11iEncryptionModes",
            "PSKAuthentication",
        ),
    };
    y.extend([
        p("y.BeaconType", beacon),
        p(auth_key, auth),
        p(enc_key, enc.clone()),
    ]);
    if let Some(pw) = &change.password {
        y.push(p("k.PreSharedKey", pw.clone()));
    }

    let index = w.index.to_string();
    let mut cover = vec![
        p("w.SsidInst", index),
        p("w.SSID", ssid),
        p("w.Enable", enabled),
        p("w.Standard", standard),
        p("w.BasicAuthenticationMode", "None"),
        p("w.BasicEncryptionModes", enc.clone()),
        p("w.WPAAuthenticationMode", "EAPAuthentication"),
        p("w.WPAEncryptionModes", enc.clone()),
        p("w.IEEE11iAuthenticationMode", "EAPAuthentication"),
        p("w.IEEE11iEncryptionModes", enc.clone()),
        p("w.MixAuthenticationMode", "EAPAuthentication"),
        p("w.MixEncryptionModes", enc.clone()),
        p("w.SSIDAdvertisementEnabled", visible),
        p("w.WMMEnable", if wmm.is_empty() { "1".into() } else { wmm }),
        p("w.MaxAssociateNum", max_clients),
    ];
    match mode.as_str() {
        "wpa2-psk" => cover.extend([
            p("w.BeaconType", "11i"),
            p("w.IEEE11iAuthenticationMode", "PSKAuthentication"),
            p("w.IEEE11iEncryptionModes", enc.clone()),
        ]),
        "wpa2/wpa3-psk" => cover.extend([
            p("w.BeaconType", "WPA2/WPA3"),
            p("w.MixAuthenticationMode", "PSKandSAEAuthentication"),
            p("w.MixEncryptionModes", enc.clone()),
        ]),
        _ => cover.extend([
            p("w.BeaconType", "WPAand11i"),
            p("w.MixAuthenticationMode", "PSKAuthentication"),
            p("w.MixEncryptionModes", enc.clone()),
        ]),
    }
    let level = f("EncryptionLevel");
    cover.push(p(
        "w.WEPEncryptionLevel",
        if level.is_empty() {
            "104-bit".into()
        } else {
            level
        },
    ));
    let key_index = f("KeyIndex");
    cover.push(p(
        "w.WEPKeyIndex",
        if key_index.is_empty() {
            "1".into()
        } else {
            key_index
        },
    ));
    if let Some(pw) = &change.password {
        cover.push(p("w.Key", pw.clone()));
    }

    let mut url =
        format!("set.cgi?w=InternetGatewayDevice.X_HW_DEBUG.AMP.WifiCoverSetWlanBasic&y={dom}");
    if change.password.is_some() {
        url.push_str(&format!("&k={dom}.PreSharedKey.1"));
    }
    url.push('&');
    url.push_str(WLAN_PAGE);
    y.extend(cover);
    Ok((url, y))
}

/// Why an SSID name is not accepted (the router's page checks the same: 1 to 32 bytes, printable).
pub fn ssid_problem(ssid: &str) -> Option<&'static str> {
    if ssid.trim().is_empty() {
        return Some("Nama Wi-Fi tidak boleh kosong.");
    }
    if ssid.len() > 32 {
        return Some("Nama Wi-Fi paling panjang 32 karakter.");
    }
    if ssid != ssid.trim() {
        return Some("Nama Wi-Fi tidak boleh diawali atau diakhiri spasi.");
    }
    if ssid
        .chars()
        .any(|c| c.is_control() || matches!(c, '"' | '\\' | '<' | '>' | '&' | '\'' | '%'))
    {
        return Some("Nama Wi-Fi tidak boleh memuat \" \\ < > & ' atau %.");
    }
    None
}

/// Why a WPA password is not accepted: 8 to 63 printable ASCII characters (or 64 hex digits).
pub fn password_problem(pw: &str) -> Option<&'static str> {
    if pw.len() == 64 && pw.chars().all(|c| c.is_ascii_hexdigit()) {
        return None;
    }
    if pw.len() < 8 {
        return Some("Password Wi-Fi minimal 8 karakter.");
    }
    if pw.len() > 63 {
        return Some("Password Wi-Fi paling panjang 63 karakter.");
    }
    if !pw.chars().all(|c| c.is_ascii_graphic() || c == ' ') {
        return Some(
            "Password Wi-Fi hanya boleh huruf, angka, spasi, dan simbol biasa (tanpa emoji atau huruf beraksen).",
        );
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeMap;

    fn wlan() -> Wlan {
        let mut fields = BTreeMap::new();
        for (k, v) in [
            ("BeaconType", "WPAand11i"),
            ("X_HW_WPAand11iAuthenticationMode", "PSKAuthentication"),
            ("X_HW_WPAand11iEncryptionModes", "TKIPandAESEncryption"),
            ("wmmEnable", "1"),
            ("EncryptionLevel", "104-bit"),
            ("KeyIndex", "1"),
        ] {
            fields.insert(k.to_string(), v.to_string());
        }
        Wlan {
            index: 1,
            band: "2g".into(),
            domain: "InternetGatewayDevice.LANDevice.1.WLANConfiguration.1".into(),
            ssid: "Rumah".into(),
            enabled: true,
            visible: true,
            max_clients: 32,
            security: String::new(),
            isolation: false,
            fields,
        }
    }

    fn get<'a>(params: &'a [(String, String)], k: &str) -> Vec<&'a str> {
        params
            .iter()
            .filter(|(n, _)| n == k)
            .map(|(_, v)| v.as_str())
            .collect()
    }

    #[test]
    fn base64_like_the_login_page() {
        assert_eq!(b64(b"rahasia1"), "cmFoYXNpYTE=");
        assert_eq!(b64(b"ab"), "YWI=");
        assert_eq!(b64(b"abc"), "YWJj");
    }

    #[test]
    fn expired_session_page() {
        assert!(session_gone(
            "<script>var pageName = '/';\ntop.location.replace(pageName);</script>"
        ));
        assert!(!session_gone(
            "<script>var pageName = 'index.asp';\ntop.location.replace(pageName);</script>"
        ));
        assert!(!session_gone("new Array(new stX(\"a\"),null);"));
    }

    #[test]
    fn rename_only_sends_no_password() {
        let (url, params) = wifi_form(
            &wlan(),
            "11bgn",
            &WifiChange {
                ssid: Some("Rumah".into()),
                ..Default::default()
            },
        )
        .unwrap();
        assert!(url.starts_with("set.cgi?w=InternetGatewayDevice.X_HW_DEBUG.AMP.WifiCoverSetWlanBasic&y=InternetGatewayDevice.LANDevice.1.WLANConfiguration.1&RequestFile="));
        assert!(!url.contains("&k="));
        assert_eq!(get(&params, "y.SSID"), ["Rumah"]);
        assert_eq!(get(&params, "w.SSID"), ["Rumah"]);
        assert!(get(&params, "k.PreSharedKey").is_empty() && get(&params, "w.Key").is_empty());
        assert_eq!(get(&params, "y.BeaconType"), ["WPAand11i"]);
        assert_eq!(
            get(&params, "y.X_HW_WPAand11iEncryptionModes"),
            ["TKIPandAESEncryption"]
        );
        assert_eq!(
            get(&params, "w.MixAuthenticationMode"),
            ["EAPAuthentication", "PSKAuthentication"],
            "same order as the page"
        );
        assert_eq!(get(&params, "w.SsidInst"), ["1"]);
    }

    #[test]
    fn new_password_goes_to_both_places() {
        let change = WifiChange {
            password: Some("rahasia123".into()),
            security: Some("wpa2-psk".into()),
            ..Default::default()
        };
        let (url, params) = wifi_form(&wlan(), "11bgn", &change).unwrap();
        assert!(
            url.contains(
                "&k=InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.PreSharedKey.1&"
            )
        );
        assert_eq!(get(&params, "k.PreSharedKey"), ["rahasia123"]);
        assert_eq!(get(&params, "w.Key"), ["rahasia123"]);
        assert_eq!(get(&params, "y.BeaconType"), ["11i"]);
        assert_eq!(get(&params, "y.IEEE11iEncryptionModes"), ["AESEncryption"]);
    }

    #[test]
    fn security_change_keeps_the_stored_key() {
        let (_, params) = wifi_form(
            &wlan(),
            "11bgn",
            &WifiChange {
                security: Some("wpa2-psk".into()),
                ..Default::default()
            },
        )
        .unwrap();
        assert_eq!(get(&params, "y.BeaconType"), ["11i"]);
        assert!(
            get(&params, "k.PreSharedKey").is_empty(),
            "no key sent: the router keeps the one it has"
        );
        assert!(
            wifi_form(
                &wlan(),
                "11bgn",
                &WifiChange {
                    security: Some("open".into()),
                    password: Some("x".repeat(9)),
                    ..Default::default()
                }
            )
            .is_err()
        );
    }

    fn cfg(index: u8, standard: &str, width: u8) -> parse::RadioCfg {
        parse::RadioCfg {
            ssid_index: index,
            standard: standard.into(),
            channel: 0,
            power: 100,
            country: "ID".into(),
            auto_channel: true,
            width: String::new(),
            width_code: width,
        }
    }

    fn adv(index: u8) -> parse::WlanAdv {
        parse::WlanAdv {
            ssid_index: index,
            dtim: "3".into(),
            beacon: "100".into(),
            rts: "2346".into(),
            frag: "2346".into(),
        }
    }

    #[test]
    fn advanced_form_matches_the_router_page() {
        let change = AdvChange {
            channel: Some(36),
            width: Some(3),
            power: None,
            standard: None,
        };
        let (action, params) = adv_form("5g", &cfg(5, "11ac", 0), &adv(5), "1", &change).unwrap();
        assert!(action.starts_with("set.cgi?z=InternetGatewayDevice.LANDevice.1.WiFi.X_HW_GlobalConfig&x=InternetGatewayDevice.LANDevice.1.WLANConfiguration.5.X_HW_AdvanceConf&y=InternetGatewayDevice.LANDevice.1.WLANConfiguration.5&r=InternetGatewayDevice.LANDevice.1.WiFi.Radio.2&"));
        let keys: Vec<&str> = params.iter().map(|(k, _)| k.as_str()).collect();
        assert_eq!(
            keys,
            [
                "y.Channel",
                "y.AutoChannelEnable",
                "y.X_HW_HT20",
                "y.RegulatoryDomain",
                "y.TransmitPower",
                "y.X_HW_Standard",
                "x.DtimPeriod",
                "x.BeaconPeriod",
                "x.RTSThreshold",
                "x.FragThreshold",
                "z.BandSteeringPolicy"
            ]
        );
        assert_eq!(get(&params, "y.Channel"), ["36"]);
        assert_eq!(get(&params, "y.AutoChannelEnable"), ["0"]);
        assert_eq!(get(&params, "y.TransmitPower"), ["100"]);
        let (action, params) = adv_form(
            "2g",
            &cfg(1, "11bgn", 1),
            &adv(1),
            "1",
            &AdvChange {
                channel: Some(0),
                ..Default::default()
            },
        )
        .unwrap();
        assert!(action.starts_with(
            "set.cgi?x=InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.X_HW_AdvanceConf&y="
        ));
        assert_eq!(get(&params, "y.AutoChannelEnable"), ["1"]);
        assert_eq!(get(&params, "y.X_HW_HT20"), ["1"]);
    }

    #[test]
    fn advanced_checks() {
        let c = |channel, width, power, standard: Option<&str>| AdvChange {
            channel,
            width,
            power,
            standard: standard.map(String::from),
        };
        assert!(adv_problem("2g", "11bgn", &c(Some(14), None, None, None)).is_some());
        assert!(
            adv_problem("5g", "11ac", &c(Some(52), None, None, None)).is_some(),
            "radar (DFS) channels stay automatic"
        );
        assert!(adv_problem("5g", "11ac", &c(Some(149), Some(3), Some(100), None)).is_none());
        assert!(
            adv_problem("2g", "11bgn", &c(None, Some(3), None, None)).is_some(),
            "80 MHz is 5 GHz only"
        );
        assert!(
            adv_problem("5g", "11na", &c(None, Some(3), None, None)).is_some(),
            "80 MHz needs 802.11ac"
        );
        assert!(adv_problem("2g", "11bgn", &c(None, None, Some(70), None)).is_some());
        assert!(adv_problem("2g", "11bgn", &c(None, None, None, Some("11ac"))).is_some());
    }

    #[test]
    fn input_checks() {
        assert!(ssid_problem("Rumah 5G").is_none());
        assert!(
            ssid_problem("").is_some()
                && ssid_problem(&"a".repeat(33)).is_some()
                && ssid_problem("a<b").is_some()
                && ssid_problem(" a").is_some()
        );
        assert!(
            password_problem("12345678").is_none() && password_problem(&"z".repeat(64)).is_some()
        );
        assert!(
            password_problem(&"ab".repeat(32)).is_none(),
            "64 hex digits are a raw key"
        );
        assert!(password_problem("1234567").is_some() && password_problem("pässwort1").is_some());
    }

    #[test]
    fn filter_forms() {
        let (url, params) = block_form("AA:BB:CC:DD:EE:FF", 5, "hp");
        assert_eq!(
            url,
            "add.cgi?x=InternetGatewayDevice.X_HW_Security.WLANMacFilter&RequestFile=html/bbsp/wlanmacfilter/wlanmacfilter.asp"
        );
        assert_eq!(get(&params, "x.SSIDName"), ["SSID-5"]);
        let (url, params) =
            unblock_form(&["InternetGatewayDevice.X_HW_Security.WLANMacFilter.2".into()]);
        assert!(url.starts_with("del.cgi?x=InternetGatewayDevice.X_HW_Security.WLANMacFilter&"));
        assert_eq!(
            params,
            vec![(
                "InternetGatewayDevice.X_HW_Security.WLANMacFilter.2".to_string(),
                String::new()
            )]
        );
        let (url, params) = radio_form(2, false);
        assert!(url.contains("y=InternetGatewayDevice.LANDevice.1.WiFi.Radio.2&"));
        assert_eq!(get(&params, "y.Enable"), ["0"]);
    }
}
