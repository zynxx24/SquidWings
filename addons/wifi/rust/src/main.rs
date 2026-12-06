//! wifid: keeps reading the home router and answers the SquidWings Wi-Fi page on a loopback port.
//!
//!     wifid            run (poll the router, serve http://127.0.0.1:8766)
//!     wifid once       log in, read everything once, print a short summary (no secrets), exit
//!     wifid tool NAME  one chat tool (arguments as JSON on stdin, one JSON answer), see tool.rs
//!
//! The router and its login come from WIFI_* settings in the SquidWings .env (see settings.rs), or from
//! config.json in the data folder (SQUIDWINGS_WIFI_DIR, default ~/.local/share/squidwings/addons/wifi).
//! The API key the SquidWings server sends is made in that folder on first start (file `key`).

mod daemon;
mod http;
mod js;
mod parse;
mod router;
mod settings;
mod state;
mod tool;

use daemon::{Daemon, Group};
use std::fs;
use std::path::Path;
use std::sync::Arc;
use std::thread;

fn local_macs() -> Vec<String> {
    let Ok(entries) = fs::read_dir("/sys/class/net") else {
        return Vec::new();
    };
    entries
        .flatten()
        .filter_map(|e| fs::read_to_string(e.path().join("address")).ok())
        .map(|m| parse::norm_mac(&m))
        .filter(|m| parse::valid_mac(m) && m != "00:00:00:00:00:00")
        .collect()
}

fn ensure_key(dir: &Path) -> std::io::Result<String> {
    let path = dir.join("key");
    if let Ok(k) = fs::read_to_string(&path) {
        let k = k.trim().to_string();
        if k.len() >= 32 {
            return Ok(k);
        }
    }
    let mut bytes = [0u8; 24];
    fs::File::open("/dev/urandom")
        .and_then(|mut f| std::io::Read::read_exact(&mut f, &mut bytes))?;
    let key: String = bytes.iter().map(|b| format!("{b:02x}")).collect();
    state::write_private(&path, &key)?;
    Ok(key)
}

/// Seconds east of UTC: from the settings, else from the system's `date +%z`.
fn utc_offset(dir: &Path) -> i64 {
    if let Some(m) = settings::load(dir).ok().and_then(|s| s.utc_offset_minutes) {
        return m * 60;
    }
    let text = std::process::Command::new("date")
        .arg("+%z")
        .output()
        .ok()
        .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string())
        .unwrap_or_default();
    if text.len() == 5 {
        let sign = if text.starts_with('-') { -1 } else { 1 };
        let h: i64 = text[1..3].parse().unwrap_or(0);
        let m: i64 = text[3..5].parse().unwrap_or(0);
        return sign * (h * 3600 + m * 60);
    }
    0
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    if args.get(1).map(String::as_str) == Some("tool") {
        // A chat tool asks the running daemon; it needs no router login of its own.
        println!("{}", tool::run(args.get(2).map_or("", String::as_str)));
        return;
    }
    let dir = state::data_dir();
    if let Err(e) = fs::create_dir_all(&dir) {
        eprintln!(
            "wifid: folder data {} tidak bisa dibuat: {e}",
            dir.display()
        );
        std::process::exit(2);
    }
    let (account, listen) = match daemon::read_account(&dir) {
        Ok(v) => v,
        Err(e) => {
            eprintln!("wifid: {e}");
            std::process::exit(2);
        }
    };
    let key = match ensure_key(&dir) {
        Ok(k) => k,
        Err(e) => {
            eprintln!("wifid: kunci API tidak bisa dibuat: {e}");
            std::process::exit(2);
        }
    };
    let state = state::State::load(&dir, utc_offset(&dir));
    let daemon = Arc::new(Daemon::new(account, state, dir.clone(), key, local_macs()));

    if std::env::args().nth(1).as_deref() == Some("once") {
        let mut failed = false;
        for g in [
            Group::Wan,
            Group::Assoc,
            Group::Devs,
            Group::Optic,
            Group::Info,
            Group::Wlan,
            Group::Radios,
            Group::Filters,
        ] {
            if let Err(e) = daemon.poll(g) {
                eprintln!("{g:?}: {}", e.text());
                failed = true;
                break;
            }
        }
        let s = daemon.status();
        println!(
            "router: {} {}",
            s["router"]["model"], s["router"]["software"]
        );
        println!(
            "internet: {} ip {}",
            s["internet"]["status"], s["internet"]["ip"]
        );
        println!("fiber rx: {} dBm", s["optic"]["rx_dbm"]);
        println!(
            "ssid: {}",
            s["ssids"]
                .as_array()
                .map(|a| a
                    .iter()
                    .map(|x| format!("{} ({})", x["ssid"], x["band"]))
                    .collect::<Vec<_>>()
                    .join(", "))
                .unwrap_or_default()
        );
        println!(
            "perangkat online: {}, dikenal: {}",
            s["counts"]["online"],
            s["devices"].as_array().map(Vec::len).unwrap_or(0)
        );
        println!("filter: {}", s["filter"]);
        std::process::exit(i32::from(failed));
    }

    let poller = Arc::clone(&daemon);
    thread::spawn(move || poller.run_poller());
    if let Err(e) = daemon.serve(&listen) {
        eprintln!("wifid: tidak bisa mendengar di {listen}: {e}");
        std::process::exit(1);
    }
}
