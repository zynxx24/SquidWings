//! What each router page says, as typed records. Field order follows the constructors in the router's own
//! scripts (Huawei EG8145V5, firmware V5R020C10S212).

use crate::js::{calls, var};
use serde::Serialize;
use std::collections::BTreeMap;

fn at(row: &[String], i: usize) -> String {
    row.get(i).cloned().unwrap_or_default()
}

fn num<T: std::str::FromStr>(row: &[String], i: usize) -> Option<T> {
    row.get(i).and_then(|v| v.trim().parse().ok())
}

pub fn norm_mac(mac: &str) -> String {
    mac.trim().to_ascii_uppercase().replace('-', ":")
}

pub fn valid_mac(mac: &str) -> bool {
    let parts: Vec<&str> = mac.split(':').collect();
    parts.len() == 6
        && parts
            .iter()
            .all(|p| p.len() == 2 && p.chars().all(|c| c.is_ascii_hexdigit()))
}

/// The instance number at the end of a TR-069 path segment: `...WLANConfiguration.5.AssociatedDevice.2` with
/// `WLANConfiguration.` gives 5.
pub fn instance(domain: &str, after: &str) -> Option<u8> {
    let rest = &domain[domain.find(after)? + after.len()..];
    rest.split('.').next()?.parse().ok()
}

/// SSID instances 1 to 4 are the 2.4 GHz band, 5 to 8 the 5 GHz band (SsidPerBand = 4).
pub fn band_of_ssid(index: u8) -> &'static str {
    if index >= 5 { "5g" } else { "2g" }
}

/// A Wi-Fi client as the radio sees it (getassociateddeviceinfo.asp).
#[derive(Clone, Debug, Default, Serialize)]
pub struct Assoc {
    pub mac: String,
    pub ssid_index: u8,
    pub uptime_s: u64,
    pub rx_mbps: u32,
    pub tx_mbps: u32,
    pub rssi: i32,
    pub noise: i32,
    pub snr: i32,
    pub quality: u32,
    pub standard: String,
    pub power_save: bool,
    pub ip: String,
    pub name: String,
    pub streams: String,
}

pub fn assoc(text: &str) -> Vec<Assoc> {
    calls(text, "stAssociatedDevice")
        .into_iter()
        .filter(|r| r.len() >= 15)
        .map(|r| Assoc {
            mac: norm_mac(&at(&r, 1)),
            ssid_index: instance(&r[0], "WLANConfiguration.").unwrap_or(0),
            uptime_s: num(&r, 2).unwrap_or(0),
            rx_mbps: num(&r, 3).unwrap_or(0),
            tx_mbps: num(&r, 4).unwrap_or(0),
            rssi: num(&r, 5).unwrap_or(0),
            noise: num(&r, 6).unwrap_or(0),
            snr: num(&r, 7).unwrap_or(0),
            quality: num(&r, 8).unwrap_or(0),
            standard: at(&r, 9),
            power_save: at(&r, 11) == "1",
            ip: at(&r, 13),
            name: at(&r, 14),
            streams: at(&r, 15),
        })
        .collect()
}

/// A device the router knows on its LAN, cable or Wi-Fi, online or not (GetLanUserDevInfo.asp).
#[derive(Clone, Debug, Default, Serialize)]
pub struct UserDev {
    pub domain: String,
    pub ip: String,
    pub mac: String,
    pub port: String,
    pub ip_type: String,
    pub dhcp_vendor: String,
    pub online: bool,
    pub port_type: String,
    pub online_for: String,
    pub hostname: String,
    pub device_type: String,
    pub alias: String,
    pub user_type: String,
    pub lease_s: Option<u64>,
}

pub fn userdevs(text: &str) -> Vec<UserDev> {
    calls(text, "USERDevice")
        .into_iter()
        .filter(|r| r.len() >= 10)
        .map(|r| UserDev {
            domain: at(&r, 0),
            ip: at(&r, 1),
            mac: norm_mac(&at(&r, 2)),
            port: at(&r, 3),
            ip_type: at(&r, 4),
            dhcp_vendor: at(&r, 5),
            online: at(&r, 6).eq_ignore_ascii_case("online"),
            port_type: at(&r, 7),
            online_for: at(&r, 8),
            hostname: at(&r, 9),
            device_type: at(&r, 12),
            alias: at(&r, 13),
            user_type: at(&r, 14),
            lease_s: num(&r, 15),
        })
        .filter(|d| valid_mac(&d.mac))
        .collect()
}

/// "4:21" (hours:minutes online) as seconds.
pub fn hours_minutes(text: &str) -> Option<u64> {
    let (h, m) = text.split_once(':')?;
    Some(h.trim().parse::<u64>().ok()? * 3600 + m.trim().parse::<u64>().ok()? * 60)
}

#[derive(Clone, Debug, Default, Serialize)]
pub struct Internet {
    pub kind: String,
    pub name: String,
    pub status: String,
    pub connected: bool,
    pub ip: String,
    pub gateway: String,
    pub dns: Vec<String>,
    pub uptime_s: Option<u64>,
    pub last_error: String,
    pub vlan: String,
}

#[derive(Clone, Copy, Debug, Default)]
pub struct Counters {
    pub sent: u64,
    pub received: u64,
}

fn big(high: Option<u64>, low: Option<u64>, plain: Option<u64>) -> u64 {
    match (high, low) {
        (Some(h), Some(l)) => (h << 32) + l,
        _ => plain.unwrap_or(0),
    }
}

/// The internet connection (PPPoE or IP routed, the one with INTERNET in its name) and its byte counters
/// (wan_list.asp).
pub fn wan(text: &str) -> (Option<Internet>, Option<Counters>) {
    let mut found: Vec<(String, Internet)> = Vec::new();
    for r in calls(text, "WanPPP").into_iter().filter(|r| r.len() >= 40) {
        found.push((
            at(&r, 0),
            Internet {
                kind: "PPPoE".into(),
                name: at(&r, 7),
                status: at(&r, 4),
                connected: at(&r, 4) == "Connected",
                ip: at(&r, 13),
                gateway: at(&r, 14),
                dns: at(&r, 17)
                    .split(',')
                    .filter(|s| !s.is_empty())
                    .map(str::to_string)
                    .collect(),
                uptime_s: num(&r, 39),
                last_error: at(&r, 5),
                vlan: at(&r, 22),
            },
        ));
    }
    for r in calls(text, "WanIP").into_iter().filter(|r| r.len() >= 43) {
        found.push((
            at(&r, 0),
            Internet {
                kind: "IP".into(),
                name: at(&r, 7),
                status: at(&r, 4),
                connected: at(&r, 4) == "Connected",
                ip: at(&r, 14),
                gateway: at(&r, 16),
                dns: at(&r, 19)
                    .split(',')
                    .filter(|s| !s.is_empty())
                    .map(str::to_string)
                    .collect(),
                uptime_s: num(&r, 42),
                last_error: at(&r, 5),
                vlan: at(&r, 20),
            },
        ));
    }
    let pick = found
        .iter()
        .position(|(_, w)| w.name.to_ascii_uppercase().contains("INTERNET"))
        .or_else(|| found.iter().position(|(_, w)| w.connected))
        .or(if found.is_empty() { None } else { Some(0) });
    let Some(i) = pick else { return (None, None) };
    let (domain, internet) = found.swap_remove(i);
    let stats_domain = format!("{domain}.Stats");
    let counters = calls(text, "WaninfoStats")
        .into_iter()
        .find(|r| r.first() == Some(&stats_domain))
        .map(|r| Counters {
            sent: big(num(&r, 11), num(&r, 12), num(&r, 1)),
            received: big(num(&r, 13), num(&r, 14), num(&r, 2)),
        });
    (Some(internet), counters)
}

#[derive(Clone, Debug, Default, Serialize)]
pub struct Optic {
    pub status: String,
    pub tx_dbm: Option<f64>,
    pub rx_dbm: Option<f64>,
    pub voltage_mv: Option<f64>,
    pub temp_c: Option<f64>,
    pub bias_ma: Option<f64>,
}

pub fn optic(text: &str) -> Option<Optic> {
    let r = calls(text, "stOpticInfo").into_iter().next()?;
    let f = |i: usize| at(&r, i).trim().parse::<f64>().ok();
    Some(Optic {
        status: at(&r, 1),
        tx_dbm: f(2),
        rx_dbm: f(3),
        voltage_mv: f(4),
        temp_c: f(5),
        bias_ma: f(6),
    })
}

#[derive(Clone, Debug, Default, Serialize)]
pub struct RouterInfo {
    pub model: String,
    pub serial: String,
    pub hardware: String,
    pub software: String,
    pub vendor: String,
    pub released: String,
    pub mac: String,
    pub cpu: Option<u32>,
    pub memory: Option<u32>,
    pub uptime_s: Option<u64>,
}

fn percent(text: Option<String>) -> Option<u32> {
    text?.trim().trim_end_matches('%').parse().ok()
}

pub fn router_info(text: &str) -> RouterInfo {
    let mut info = RouterInfo::default();
    if let Some(r) = calls(text, "stDeviceInfo").into_iter().next() {
        info.serial = at(&r, 1);
        info.hardware = at(&r, 2);
        info.software = at(&r, 3);
        info.model = at(&r, 4);
        info.vendor = at(&r, 5);
        info.released = at(&r, 6).trim().replace('_', " ");
        info.mac = at(&r, 7);
    }
    info.cpu = percent(var(text, "cpuUsed"));
    info.memory = percent(var(text, "memUsed"));
    info.uptime_s = var(text, "dev_uptime").and_then(|v| v.trim().parse().ok());
    info
}

/// One SSID's settings (WlanBasic.asp). `fields` keeps every value by name, for a save that changes only
/// what the user asked.
#[derive(Clone, Debug, Default, Serialize)]
pub struct Wlan {
    pub index: u8,
    pub band: String,
    pub domain: String,
    pub ssid: String,
    pub enabled: bool,
    pub visible: bool,
    pub max_clients: u32,
    pub security: String,
    pub isolation: bool,
    #[serde(skip)]
    pub fields: BTreeMap<String, String>,
}

const WLAN_FIELDS: [&str; 31] = [
    "domain",
    "name",
    "enable",
    "ssid",
    "wlHide",
    "DeviceNum",
    "wmmEnable",
    "BeaconType",
    "BasicEncryptionModes",
    "BasicAuthenticationMode",
    "KeyIndex",
    "EncryptionLevel",
    "WPAEncryptionModes",
    "WPAAuthenticationMode",
    "IEEE11iEncryptionModes",
    "IEEE11iAuthenticationMode",
    "X_HW_WPAand11iEncryptionModes",
    "X_HW_WPAand11iAuthenticationMode",
    "WPARekey",
    "RadiusServer",
    "RadiusPort",
    "RadiusKey",
    "X_HW_ServiceEnable",
    "LowerLayers",
    "X_HW_WAPIEncryptionModes",
    "X_HW_WAPIAuthenticationMode",
    "X_HW_WAPIServer",
    "X_HW_WAPIPort",
    "X_HW_WPSConfigurated",
    "UAPSDEnable",
    "IsolationEnable",
];

/// The security mode the router's own page would show for these settings.
pub fn auth_mode(f: &BTreeMap<String, String>) -> &'static str {
    let get = |k: &str| f.get(k).map(String::as_str).unwrap_or("");
    match get("BeaconType") {
        "WPA" => {
            if get("WPAAuthenticationMode") == "PSKAuthentication" {
                "wpa-psk"
            } else {
                "wpa"
            }
        }
        "11i" => {
            if get("IEEE11iAuthenticationMode") == "PSKAuthentication" {
                "wpa2-psk"
            } else {
                "wpa2"
            }
        }
        "WPAand11i" => {
            if get("X_HW_WPAand11iAuthenticationMode") == "PSKAuthentication" {
                "wpa/wpa2-psk"
            } else {
                "wpa/wpa2"
            }
        }
        "WPA3" => "wpa3-psk",
        "WPA2/WPA3" => "wpa2/wpa3-psk",
        "Basic" => {
            if get("BasicEncryptionModes") == "None" {
                "open"
            } else {
                "wep"
            }
        }
        _ => "other",
    }
}

pub fn security_label(mode: &str) -> &'static str {
    match mode {
        "wpa2-psk" => "WPA2 (AES)",
        "wpa/wpa2-psk" => "WPA/WPA2 campuran",
        "wpa3-psk" => "WPA3",
        "wpa2/wpa3-psk" => "WPA2/WPA3",
        "wpa-psk" => "WPA (lama)",
        "open" => "Terbuka, tanpa password",
        "wep" => "WEP (tidak aman)",
        _ => "Enterprise / lainnya",
    }
}

pub fn wlans(text: &str) -> Vec<Wlan> {
    calls(text, "stWlan")
        .into_iter()
        .filter(|r| r.len() >= WLAN_FIELDS.len() && r[0].contains("WLANConfiguration."))
        .map(|r| {
            let fields: BTreeMap<String, String> = WLAN_FIELDS
                .iter()
                .zip(r.iter())
                .map(|(k, v)| (k.to_string(), v.clone()))
                .collect();
            let index = instance(&r[0], "WLANConfiguration.").unwrap_or(0);
            let mode = auth_mode(&fields);
            Wlan {
                index,
                band: band_of_ssid(index).into(),
                domain: at(&r, 0),
                ssid: at(&r, 3),
                enabled: at(&r, 2) == "1",
                visible: at(&r, 4) == "1",
                max_clients: num(&r, 5).unwrap_or(32),
                security: security_label(mode).into(),
                isolation: at(&r, 30) == "1",
                fields,
            }
        })
        .collect()
}

/// A radio's settings (stWlanWifi on WlanBasic.asp): standard, channel (0 = automatic), power, width.
#[derive(Clone, Debug, Default, Serialize)]
pub struct RadioCfg {
    pub ssid_index: u8,
    pub standard: String,
    pub channel: u32,
    pub power: u32,
    pub country: String,
    pub auto_channel: bool,
    pub width: String,
    /// The router's own channel-width code (X_HW_HT20): 0 auto 20/40, 1 20 MHz, 2 40 MHz, 3 auto 20/40/80.
    pub width_code: u8,
}

pub fn radio_cfgs(text: &str) -> Vec<RadioCfg> {
    calls(text, "stWlanWifi")
        .into_iter()
        .filter(|r| r.len() >= 10 && r[0].contains("WLANConfiguration."))
        .map(|r| RadioCfg {
            ssid_index: instance(&r[0], "WLANConfiguration.").unwrap_or(0),
            standard: at(&r, 4),
            channel: num(&r, 5).unwrap_or(0),
            power: num(&r, 6).unwrap_or(100),
            country: at(&r, 7),
            auto_channel: at(&r, 8) == "1",
            width: width_label(num(&r, 9).unwrap_or(0)).into(),
            width_code: num(&r, 9).unwrap_or(0),
        })
        .collect()
}

pub fn width_label(code: u8) -> &'static str {
    match code {
        0 => "Otomatis 20/40 MHz",
        1 => "20 MHz",
        2 => "40 MHz",
        3 => "Otomatis 20/40/80 MHz",
        4 => "160 MHz",
        _ => "",
    }
}

/// Beacon and frame settings of one SSID (X_HW_AdvanceConf, from wlanadvance_com_api.asp). The advanced
/// Wi-Fi form sends them back unchanged with every save.
#[derive(Clone, Debug, PartialEq)]
pub struct WlanAdv {
    pub ssid_index: u8,
    pub dtim: String,
    pub beacon: String,
    pub rts: String,
    pub frag: String,
}

pub fn wlan_advs(text: &str) -> Vec<WlanAdv> {
    calls(text, "stWlanAdv")
        .into_iter()
        .filter(|r| r.len() >= 5)
        .filter_map(|r| {
            Some(WlanAdv {
                ssid_index: instance(&r[0], "WLANConfiguration.")?,
                dtim: at(&r, 1),
                beacon: at(&r, 2),
                rts: at(&r, 3),
                frag: at(&r, 4),
            })
        })
        .collect()
}

/// Band steering ("1" on, "0" off) from wlan_list.asp's StXHWGlobalConfig.
pub fn band_steering(text: &str) -> Option<String> {
    calls(text, "StXHWGlobalConfig")
        .into_iter()
        .find(|r| r.len() >= 2)
        .map(|r| at(&r, 1))
}

/// Radio power switches (wlan_list.asp): instance 1 is 2.4 GHz, 2 is 5 GHz.
#[derive(Clone, Debug, Default, Serialize)]
pub struct Radio {
    pub index: u8,
    pub band: String,
    pub enabled: bool,
}

pub fn radios(text: &str) -> Vec<Radio> {
    calls(text, "stRadio")
        .into_iter()
        .filter(|r| r.len() >= 3)
        .filter_map(|r| {
            let index = instance(&r[0], "Radio.")?;
            Some(Radio {
                index,
                band: if at(&r, 1).starts_with('5') {
                    "5g".into()
                } else {
                    "2g".into()
                },
                enabled: at(&r, 2) == "1",
            })
        })
        .collect()
}

/// The live channel each SSID runs on (wlaninfo.asp): automatic channel shows its pick here.
pub fn live_channels(text: &str) -> BTreeMap<u8, u32> {
    calls(text, "stWlan")
        .into_iter()
        .filter(|r| r.len() >= 24 && r[0].contains("WLANConfiguration."))
        .filter_map(|r| Some((instance(&r[0], "WLANConfiguration.")?, num(&r, 13)?)))
        .collect()
}

#[derive(Clone, Debug, Default, Serialize)]
pub struct Filter {
    pub domain: String,
    pub ssid_index: u8,
    pub name: String,
    pub mac: String,
}

#[derive(Clone, Debug, Default, Serialize)]
pub struct Filters {
    pub enabled: bool,
    /// 0 = blacklist (listed devices are refused), 1 = whitelist (only listed devices may join).
    pub mode: u8,
    pub list: Vec<Filter>,
}

pub fn filters(text: &str) -> Filters {
    let list = calls(text, "stMacFilter")
        .into_iter()
        .filter(|r| r.len() >= 4)
        .map(|r| Filter {
            domain: at(&r, 0),
            ssid_index: at(&r, 1)
                .chars()
                .last()
                .and_then(|c| c.to_digit(10))
                .unwrap_or(0) as u8,
            name: at(&r, 2),
            mac: norm_mac(&at(&r, 3)),
        })
        .collect();
    Filters {
        enabled: var(text, "enableFilter").as_deref() == Some("1"),
        mode: var(text, "Mode").and_then(|m| m.parse().ok()).unwrap_or(0),
        list,
    }
}

#[derive(Clone, Debug, Default, Serialize)]
pub struct Neighbour {
    pub band: String,
    pub ssid: String,
    pub bssid: String,
    pub channel: u32,
    pub rssi: i32,
    pub security: String,
    pub standard: String,
    pub max_mbps: u32,
}

pub fn neighbours(text: &str) -> Vec<Neighbour> {
    calls(text, "stNeighbourAP")
        .into_iter()
        .filter(|r| r.len() >= 11)
        .map(|r| Neighbour {
            band: if instance(&r[0], "Radio.") == Some(2) {
                "5g".into()
            } else {
                "2g".into()
            },
            ssid: at(&r, 1),
            bssid: norm_mac(&at(&r, 2)),
            channel: num(&r, 4).unwrap_or(0),
            rssi: num(&r, 5).unwrap_or(-100),
            security: at(&r, 9),
            standard: at(&r, 10),
            max_mbps: num(&r, 11).unwrap_or(0),
        })
        .collect()
}

/// The page token every change must carry (`<input id="hwonttoken" value="...">`).
pub fn page_token(text: &str) -> Option<String> {
    let at = text.find("hwonttoken")?;
    let rest = &text[at..];
    let start = rest.find("value=\"")? + 7;
    let end = rest[start..].find('"')?;
    let token = &rest[start..start + end];
    (!token.is_empty() && token.chars().all(|c| c.is_ascii_alphanumeric()))
        .then(|| token.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    const ASSOC: &str = r#"new Array(new stAssociatedDevice("InternetGatewayDevice\x2eLANDevice\x2e1\x2eWLANConfiguration\x2e5\x2eAssociatedDevice\x2e1","02\x3a1A\x3a2B\x3a00\x3a00\x3a06","23388","325","468","\x2d65","\x2d86","21","29","11ac","4294967295","0","0","192\x2e168\x2e1\x2e7","laptop\x2dku","2\x2a2","1","1","1","0"),null);"#;

    #[test]
    fn wifi_clients() {
        let list = assoc(ASSOC);
        assert_eq!(list.len(), 1);
        let c = &list[0];
        assert_eq!(
            (c.mac.as_str(), c.ssid_index, c.rssi, c.rx_mbps, c.tx_mbps),
            ("02:1A:2B:00:00:06", 5, -65, 325, 468)
        );
        assert_eq!(
            (
                c.ip.as_str(),
                c.name.as_str(),
                c.uptime_s,
                c.streams.as_str()
            ),
            ("192.168.1.7", "laptop-ku", 23388, "2*2")
        );
    }

    #[test]
    fn lan_devices() {
        let text = r#"new USERDevice("InternetGatewayDevice.LANDevice.1.X_HW_UserDev.1","192\x2e168\x2e1\x2e151","02\x3a11\x3a22\x3a33\x3a44\x3a55","SSID1","DHCP","android\x2ddhcp\x2d16","Online","WIFI","4\x3a21","hp\x2dtamu","1","1","0","","","3166"),new USERDevice("x","","zz","LAN1","DHCP","","Offline","ETH","0:0","bad","1","1","0","","","")"#;
        let list = userdevs(text);
        assert_eq!(list.len(), 1, "an unreadable MAC is dropped");
        let d = &list[0];
        assert_eq!(
            (
                d.mac.as_str(),
                d.port.as_str(),
                d.online,
                d.hostname.as_str()
            ),
            ("02:11:22:33:44:55", "SSID1", true, "hp-tamu")
        );
        assert_eq!(hours_minutes(&d.online_for), Some(4 * 3600 + 21 * 60));
        assert_eq!(d.lease_s, Some(3166));
    }

    #[test]
    fn internet_and_counters() {
        let mut ppp = vec![
            "\"InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1.WANPPPConnection.1\""
                .to_string(),
        ];
        let mut vals: Vec<String> = (1..53).map(|i| format!("\"v{i}\"")).collect();
        vals[3] = "\"Connected\"".into();
        vals[6] = "\"1_INTERNET_R_VID_236\"".into();
        vals[12] = "\"10\\x2e1\\x2e2\\x2e3\"".into();
        vals[16] = "\"203.0.113.1,203.0.113.2\"".into();
        vals[38] = "\"5000\"".into();
        ppp.extend(vals);
        let text = format!(
            "new WanPPP({});new WaninfoStats(\"InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1.WANPPPConnection.1.Stats\",\"9\",\"8\",\"0\",\"0\",\"0\",\"0\",\"0\",\"0\",\"0\",\"0\",\"1\",\"10\",\"18\",\"20\",\"0\",\"1\"),null);",
            ppp.join(",")
        );
        let (internet, counters) = wan(&text);
        let internet = internet.unwrap();
        assert!(internet.connected);
        assert_eq!(
            (internet.ip.as_str(), internet.uptime_s, internet.dns.len()),
            ("10.1.2.3", Some(5000), 2)
        );
        let c = counters.unwrap();
        assert_eq!(
            (c.sent, c.received),
            ((1u64 << 32) + 10, (18u64 << 32) + 20)
        );
    }

    #[test]
    fn optic_and_router() {
        let o = optic(r#"new Array(new stOpticInfo("x","ok","\x202\x2e36","\x2d22\x2e52","3376","50","9","\x2d\x2d","\x2d\x2d"),null);"#).unwrap();
        assert_eq!(
            (o.tx_dbm, o.rx_dbm, o.temp_c),
            (Some(2.36), Some(-22.52), Some(50.0))
        );
        let info = router_info(
            r#"new stDeviceInfo("d","SN1","26AD\x2eA","V5R020C10S212","EG8145V5","HWTC","2022\x2d06\x2d22\x5f14\x3a20\x3a32\x20","24\x3aF6","d","m","a");var cpuUsed = '3%';var memUsed = '47%';var dev_uptime = '243480';"#,
        );
        assert_eq!(
            (info.model.as_str(), info.cpu, info.memory, info.uptime_s),
            ("EG8145V5", Some(3), Some(47), Some(243480))
        );
        assert_eq!(info.released, "2022-06-22 14:20:32");
    }

    #[test]
    fn wlan_settings_and_security() {
        let mut row: Vec<String> = WLAN_FIELDS.iter().map(|_| "\"\"".to_string()).collect();
        row[0] = "\"InternetGatewayDevice\\x2eLANDevice\\x2e1\\x2eWLANConfiguration\\x2e5\"".into();
        row[2] = "\"1\"".into();
        row[3] = "\"Rumah\\x205G\"".into();
        row[4] = "\"1\"".into();
        row[5] = "\"32\"".into();
        row[7] = "\"WPAand11i\"".into();
        row[17] = "\"PSKAuthentication\"".into();
        let list = wlans(&format!("new stWlan({});", row.join(",")));
        assert_eq!(list.len(), 1);
        let w = &list[0];
        assert_eq!(
            (
                w.index,
                w.band.as_str(),
                w.ssid.as_str(),
                w.enabled,
                w.visible
            ),
            (5, "5g", "Rumah 5G", true, true)
        );
        assert_eq!(w.security, "WPA/WPA2 campuran");
        assert_eq!(auth_mode(&w.fields), "wpa/wpa2-psk");
    }

    #[test]
    fn filters_radios_neighbours_token() {
        let f = filters(
            r#"var enableFilter = '1'; var Mode = '0'; var MacFilterSrc = new Array(new stMacFilter("InternetGatewayDevice.X_HW_Security.WLANMacFilter.1","SSID-5","hp","aa:bb:cc:dd:ee:ff"),null);"#,
        );
        assert!(f.enabled);
        assert_eq!(f.mode, 0);
        assert_eq!(
            (f.list[0].ssid_index, f.list[0].mac.as_str()),
            (5, "AA:BB:CC:DD:EE:FF")
        );
        let r = radios(
            r#"new stRadio("InternetGatewayDevice\x2eLANDevice\x2e1\x2eWiFi\x2eRadio\x2e2","5GHz","0")"#,
        );
        assert_eq!(
            (r[0].index, r[0].band.as_str(), r[0].enabled),
            (2, "5g", false)
        );
        let n = neighbours(
            r#"new stNeighbourAP("InternetGatewayDevice.LANDevice.1.WiFi.Radio.1.X_HW_NeighborAP.1","Tetangga","B8\x3a3A\x3a08\x3a12\x3a41\x3aB1","AP","6","\x2d83","\x2d90","1","100","WPA2","11n","300")"#,
        );
        assert_eq!(
            (n[0].band.as_str(), n[0].channel, n[0].rssi),
            ("2g", 6, -83)
        );
        assert_eq!(
            page_token(r#"<input type="hidden" name="onttoken" id="hwonttoken" value="54c6df93">"#)
                .as_deref(),
            Some("54c6df93")
        );
        assert_eq!(page_token(r#"id="hwonttoken" value="a<b""#), None);
    }

    #[test]
    fn macs() {
        assert!(valid_mac("AA:BB:CC:DD:EE:FF"));
        assert!(!valid_mac("AA:BB:CC:DD:EE"));
        assert!(!valid_mac("GG:BB:CC:DD:EE:FF"));
        assert_eq!(norm_mac(" aa-bb-cc-dd-ee-ff "), "AA:BB:CC:DD:EE:FF");
    }

    #[test]
    fn reads_advanced_wifi_settings() {
        let text = r#"var WlanAdvs = new Array(new stWlanAdv("InternetGatewayDevice\x2eLANDevice\x2e1\x2eWLANConfiguration\x2e5\x2eX\x5fHW\x5fAdvanceConf","3","100","2346","2346"),null);
        XHWGlobalConfigArr = new Array(new StXHWGlobalConfig("InternetGatewayDevice\x2eLANDevice\x2e1\x2eWiFi\x2eX\x5fHW\x5fGlobalConfig","1"),null)"#;
        let advs = wlan_advs(text);
        assert_eq!(
            advs,
            vec![WlanAdv {
                ssid_index: 5,
                dtim: "3".into(),
                beacon: "100".into(),
                rts: "2346".into(),
                frag: "2346".into()
            }]
        );
        assert_eq!(band_steering(text).as_deref(), Some("1"));
        assert_eq!(width_label(3), "Otomatis 20/40/80 MHz");
    }
}
