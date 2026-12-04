//! Name lookups for hundreds of hosts at once.
//!
//! A home router answers one lookup at a time well and five hundred at once badly: measured here, the
//! system resolver (getaddrinfo through the router) took a median of 5 s per name when 387 site hosts
//! were asked together, while one UDP socket sending all 387 questions to a public resolver had every
//! answer back in 60 ms. So a search asks the public resolvers for every host before the first request,
//! and the requests connect to those addresses. A host with no answer in time goes to the system resolver
//! as before, so a network that blocks outside DNS is only slower, never broken.
//!
//! Answers are checked against the question (random id, same name), so a stray packet cannot plant an
//! address.

use std::collections::HashMap;
use std::net::{IpAddr, Ipv4Addr, SocketAddr, SocketAddrV4, UdpSocket};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use ureq::config::Config;
use ureq::http::Uri;
use ureq::unversioned::resolver::{DefaultResolver, ResolvedSocketAddrs, Resolver};
use ureq::unversioned::transport::NextTimeout;

/// Cloudflare, Google, Quad9: a question goes to the first, and to the next when it gets no answer.
pub const PUBLIC: [SocketAddr; 3] = [
    SocketAddr::V4(SocketAddrV4::new(Ipv4Addr::new(1, 1, 1, 1), 53)),
    SocketAddr::V4(SocketAddrV4::new(Ipv4Addr::new(8, 8, 8, 8), 53)),
    SocketAddr::V4(SocketAddrV4::new(Ipv4Addr::new(9, 9, 9, 9), 53)),
];

/// How long a question waits before it is sent again, to the next resolver.
const RESEND: Duration = Duration::from_millis(200);
/// The longest a search waits for the answers; a host still without one goes to the system resolver.
pub const WAIT: Duration = Duration::from_millis(450);
/// A host met on the way (a redirect to another host) waits at most this long for its answer.
const ONE_HOST_WAIT: Duration = Duration::from_millis(400);
const TYPE_A: u16 = 1;
const CLASS_IN: u16 = 1;

/// A DNS question for the IPv4 addresses of `host`; None for a name DNS cannot carry.
pub fn question(id: u16, host: &str) -> Option<Vec<u8>> {
    let host = host.trim_end_matches('.');
    if host.is_empty() || host.len() > 253 || !host.is_ascii() {
        return None;
    }
    let mut packet = Vec::with_capacity(18 + host.len());
    packet.extend_from_slice(&id.to_be_bytes());
    packet.extend_from_slice(&[0x01, 0x00, 0, 1, 0, 0, 0, 0, 0, 0]); // recursion desired, one question
    for label in host.split('.') {
        if label.is_empty() || label.len() > 63 {
            return None;
        }
        packet.push(label.len() as u8);
        packet.extend_from_slice(label.as_bytes());
    }
    packet.push(0);
    packet.extend_from_slice(&TYPE_A.to_be_bytes());
    packet.extend_from_slice(&CLASS_IN.to_be_bytes());
    Some(packet)
}

/// What came back for one question.
#[derive(Clone, Debug, PartialEq)]
pub enum Answer {
    /// The name has these IPv4 addresses.
    Found(Vec<Ipv4Addr>),
    /// The resolver says the name does not exist.
    Missing,
    /// No usable answer (an error code, no IPv4 address, a cut packet): ask the system instead.
    Unusable,
}

fn read_u16(packet: &[u8], at: usize) -> Option<u16> {
    Some(u16::from_be_bytes([*packet.get(at)?, *packet.get(at + 1)?]))
}

/// The name at `at` (uncompressed, as in a question), lowercased, and where it ends.
fn read_name(packet: &[u8], mut at: usize) -> Option<(String, usize)> {
    let mut name = String::new();
    loop {
        let len = *packet.get(at)? as usize;
        at += 1;
        if len == 0 {
            return Some((name, at));
        }
        if len > 63 {
            return None;
        }
        if !name.is_empty() {
            name.push('.');
        }
        name.push_str(&String::from_utf8_lossy(packet.get(at..at + len)?).to_ascii_lowercase());
        at += len;
    }
}

/// Past a possibly compressed name.
fn skip_name(packet: &[u8], mut at: usize) -> Option<usize> {
    loop {
        let len = *packet.get(at)?;
        if len & 0xC0 == 0xC0 {
            return Some(at + 2);
        }
        at += 1 + len as usize;
        if len == 0 {
            return Some(at);
        }
    }
}

/// The id, the asked name, and the answer of a reply packet.
pub fn reply(packet: &[u8]) -> Option<(u16, String, Answer)> {
    let id = read_u16(packet, 0)?;
    let flags = read_u16(packet, 2)?;
    let questions = read_u16(packet, 4)?;
    let records = read_u16(packet, 6)?;
    if flags & 0x8000 == 0 || questions != 1 {
        return None; // not a reply, or not one of ours
    }
    let (name, mut at) = read_name(packet, 12)?;
    at += 4;
    if flags & 0x0200 != 0 {
        return Some((id, name, Answer::Unusable)); // truncated
    }
    match flags & 0x000F {
        0 => {}
        3 => return Some((id, name, Answer::Missing)),
        _ => return Some((id, name, Answer::Unusable)),
    }
    let mut found = Vec::new();
    for _ in 0..records {
        at = skip_name(packet, at)?;
        let kind = read_u16(packet, at)?;
        let class = read_u16(packet, at + 2)?;
        let len = read_u16(packet, at + 8)? as usize;
        let data = packet.get(at + 10..at + 10 + len)?;
        if kind == TYPE_A && class == CLASS_IN && len == 4 {
            found.push(Ipv4Addr::new(data[0], data[1], data[2], data[3]));
        }
        at += 10 + len;
    }
    Some((id, name, if found.is_empty() { Answer::Unusable } else { Answer::Found(found) }))
}

fn random_base() -> u16 {
    let nanos = SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |t| t.subsec_nanos());
    let mixed = (nanos ^ std::process::id().rotate_left(16)).wrapping_mul(0x9E37_79B9);
    (mixed >> 16) as u16
}

/// One question on its way: who asked, the packet, when it last went out, and to which resolvers.
struct Asking {
    host: String,
    packet: Vec<u8>,
    sent: Instant,
    /// The resolver it goes to next, and how many have been asked.
    next: usize,
    asked: usize,
}

impl Asking {
    fn send(&mut self, socket: &UdpSocket, servers: &[SocketAddr]) {
        let _ = socket.send_to(&self.packet, servers[self.next % servers.len()]);
        self.sent = Instant::now();
        self.next += 1;
        self.asked += 1;
    }
}

/// Ask `servers` for every host at once and wait at most `wait`. Hosts left out had no usable answer.
pub fn resolve_all(hosts: &[String], servers: &[SocketAddr], wait: Duration) -> HashMap<String, Answer> {
    let mut answers = HashMap::new();
    resolve_each(hosts, servers, wait, &mut |host, answer| {
        answers.insert(host, answer);
    });
    answers
}

/// `resolve_all`, handing each usable answer to `found` the moment it arrives.
pub fn resolve_each(hosts: &[String], servers: &[SocketAddr], wait: Duration, found: &mut dyn FnMut(String, Answer)) {
    let started = Instant::now();
    let Ok(socket) = UdpSocket::bind((Ipv4Addr::UNSPECIFIED, 0)) else { return };
    if servers.is_empty() || socket.set_read_timeout(Some(Duration::from_millis(10))).is_err() {
        return;
    }
    let base = random_base();
    let mut pending: HashMap<u16, Asking> = HashMap::new();
    for (index, host) in hosts.iter().enumerate().take(usize::from(u16::MAX)) {
        let id = base.wrapping_add(index as u16);
        let host = host.to_ascii_lowercase();
        if let Some(packet) = question(id, &host) {
            // Spread over the resolvers: one of them alone drops part of a burst of thousands.
            let mut asking = Asking { host, packet, sent: started, next: index, asked: 0 };
            asking.send(&socket, servers);
            pending.insert(id, asking);
        }
    }
    let mut buffer = [0u8; 1500];
    while !pending.is_empty() && started.elapsed() < wait {
        while let Ok((size, from)) = socket.recv_from(&mut buffer) {
            if !servers.contains(&from) {
                continue;
            }
            let Some((id, name, answer)) = reply(&buffer[..size]) else { continue };
            let Some(asking) = pending.get_mut(&id).filter(|a| a.host == name) else { continue };
            if answer == Answer::Unusable && asking.asked < servers.len() {
                // A failure code from one resolver: ask the next one now rather than after RESEND.
                asking.send(&socket, servers);
            } else if let Some(asking) = pending.remove(&id)
                && answer != Answer::Unusable
            {
                found(asking.host, answer);
            }
            if pending.is_empty() {
                break;
            }
        }
        let now = Instant::now();
        for asking in pending.values_mut().filter(|a| now.duration_since(a.sent) >= RESEND) {
            asking.send(&socket, servers);
        }
    }
}

/// The answer for one host of a bulk lookup, filled in by the lookup's thread. Each request waits on
/// its own host's slot, so an answer wakes only the requests that need it.
#[derive(Debug, Default)]
struct Slot {
    /// None: still asking. Some(None): the lookup ended without an answer. Some(Some(..)): the answer.
    answer: Mutex<Option<Option<Answer>>>,
    ready: Condvar,
}

impl Slot {
    fn fill(&self, answer: Option<Answer>) {
        let mut guard = self.answer.lock().unwrap_or_else(|p| p.into_inner());
        if guard.is_none() {
            *guard = Some(answer);
            self.ready.notify_all();
        }
    }

    /// The answer, waiting until it arrives, the lookup ends, or `left` runs out.
    fn wait(&self, left: Duration) -> Option<Answer> {
        // No deadline (a request without a time limit) waits at most as long as a lookup does.
        let until = Instant::now() + left.min(WAIT);
        let mut guard = self.answer.lock().unwrap_or_else(|p| p.into_inner());
        loop {
            if let Some(answer) = guard.as_ref() {
                return answer.clone();
            }
            let rest = until.saturating_duration_since(Instant::now());
            if rest.is_zero() {
                return None;
            }
            guard = self.ready.wait_timeout(guard, rest).unwrap_or_else(|p| p.into_inner()).0;
        }
    }
}

/// A ureq resolver for one search. The hosts known in advance are looked up together in the background
/// (`resolve_each`), and each request goes as soon as its own host has an answer rather than after the
/// slowest one. A host met on the way (a redirect) is asked on the spot. Anything without an answer goes
/// to the system resolver.
#[derive(Debug)]
pub struct Prepared {
    slots: HashMap<String, Arc<Slot>>,
    servers: Vec<SocketAddr>,
    system: DefaultResolver,
}

impl Prepared {
    /// Start looking up `hosts` (lowercase) at `servers`; no servers means the system resolver only.
    pub fn start(hosts: &[String], servers: Vec<SocketAddr>, wait: Duration) -> Prepared {
        let slots: HashMap<String, Arc<Slot>> = if servers.is_empty() {
            HashMap::new()
        } else {
            hosts.iter().map(|h| (h.clone(), Arc::new(Slot::default()))).collect()
        };
        if !slots.is_empty() {
            let (hosts, servers, sink) = (hosts.to_vec(), servers.clone(), slots.clone());
            let lookup = move || {
                resolve_each(&hosts, &servers, wait, &mut |host, answer| {
                    if let Some(slot) = sink.get(&host) {
                        slot.fill(Some(answer));
                    }
                });
                for slot in sink.values() {
                    slot.fill(None);
                }
            };
            if std::thread::Builder::new().name("dns".into()).spawn(lookup).is_err() {
                slots.values().for_each(|slot| slot.fill(None));
            }
        }
        Prepared { slots, servers, system: DefaultResolver::default() }
    }

    /// A resolver that already has its answers (tests).
    #[cfg(test)]
    fn known(answers: HashMap<String, Answer>) -> Prepared {
        let slots = answers
            .into_iter()
            .map(|(host, answer)| {
                let slot = Slot::default();
                slot.fill(Some(answer));
                (host, Arc::new(slot))
            })
            .collect();
        Prepared { slots, servers: Vec::new(), system: DefaultResolver::default() }
    }

    fn addresses(&self, ips: &[IpAddr], port: u16) -> ResolvedSocketAddrs {
        let mut out = self.empty();
        for ip in ips.iter().take(16) {
            out.push(SocketAddr::new(*ip, port));
        }
        out
    }
}

impl Resolver for Prepared {
    fn resolve(&self, uri: &Uri, config: &Config, timeout: NextTimeout) -> Result<ResolvedSocketAddrs, ureq::Error> {
        let host = uri.host().unwrap_or_default().trim_start_matches('[').trim_end_matches(']').to_ascii_lowercase();
        let port = uri.port_u16().unwrap_or(if uri.scheme_str() == Some("http") { 80 } else { 443 });
        if let Ok(ip) = host.parse::<IpAddr>() {
            return Ok(self.addresses(&[ip], port));
        }
        let left: Duration = *timeout.after;
        let answer = if let Some(slot) = self.slots.get(&host) {
            slot.wait(left)
        } else if !self.servers.is_empty() && host.contains('.') {
            resolve_all(std::slice::from_ref(&host), &self.servers, left.min(ONE_HOST_WAIT)).remove(&host)
        } else {
            None
        };
        match answer {
            Some(Answer::Found(ips)) => {
                Ok(self.addresses(&ips.iter().map(|ip| IpAddr::V4(*ip)).collect::<Vec<_>>(), port))
            }
            Some(Answer::Missing) => Err(ureq::Error::HostNotFound),
            _ => self.system.resolve(uri, config, timeout),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn reply_for(id: u16, host: &str, rcode: u8, ips: &[[u8; 4]]) -> Vec<u8> {
        let mut packet = question(id, host).expect("question");
        packet[2] = 0x81;
        packet[3] = 0x80 | rcode;
        packet[6..8].copy_from_slice(&(ips.len() as u16 + 1).to_be_bytes());
        // A CNAME first, then the addresses, all named by a pointer to the question.
        packet.extend_from_slice(&[0xC0, 12, 0, 5, 0, 1, 0, 0, 0, 60, 0, 2, 0xC0, 12]);
        for ip in ips {
            packet.extend_from_slice(&[0xC0, 12, 0, 1, 0, 1, 0, 0, 0, 60, 0, 4]);
            packet.extend_from_slice(ip);
        }
        packet
    }

    #[test]
    fn a_question_is_built_the_way_resolvers_read_it() {
        let packet = question(0x1234, "Api.GitHub.com.").expect("built");
        assert_eq!(&packet[..4], &[0x12, 0x34, 0x01, 0x00]);
        assert_eq!(&packet[12..], b"\x03Api\x06GitHub\x03com\x00\x00\x01\x00\x01");
        assert!(question(1, "a..b").is_none());
        assert!(question(1, "bücher.de").is_none(), "a name with non-ASCII letters goes to the system");
        assert!(question(1, &"a".repeat(64)).is_none());
    }

    #[test]
    fn replies_give_addresses_missing_names_or_nothing_usable() {
        let (id, name, answer) = reply(&reply_for(7, "Situs.example", 0, &[[1, 2, 3, 4], [5, 6, 7, 8]])).expect("read");
        assert_eq!((id, name.as_str()), (7, "situs.example"));
        assert_eq!(answer, Answer::Found(vec![Ipv4Addr::new(1, 2, 3, 4), Ipv4Addr::new(5, 6, 7, 8)]));
        assert_eq!(reply(&reply_for(7, "x.example", 3, &[])).expect("read").2, Answer::Missing);
        assert_eq!(reply(&reply_for(7, "x.example", 2, &[])).expect("read").2, Answer::Unusable);
        assert_eq!(reply(&reply_for(7, "x.example", 0, &[])).expect("read").2, Answer::Unusable, "CNAME only");
        let mut cut = reply_for(7, "x.example", 0, &[[1, 2, 3, 4]]);
        cut.truncate(cut.len() - 2);
        assert!(reply(&cut).is_none());
        assert!(reply(&question(7, "x.example").expect("q")).is_none(), "a question is not a reply");
    }

    #[test]
    fn a_local_resolver_answers_every_host_and_a_stranger_is_ignored() {
        let server = UdpSocket::bind("127.0.0.1:0").expect("bind");
        let address = server.local_addr().expect("addr");
        let stranger = UdpSocket::bind("127.0.0.1:0").expect("bind");
        std::thread::spawn(move || {
            let mut buffer = [0u8; 512];
            for _ in 0..3 {
                let Ok((size, from)) = server.recv_from(&mut buffer) else { return };
                let id = read_u16(&buffer, 0).unwrap_or(0);
                let (name, _) = read_name(&buffer[..size], 12).expect("name");
                // A forged answer from another port arrives first and must be ignored.
                let _ = stranger.send_to(&reply_for(id, &name, 0, &[[6, 6, 6, 6]]), from);
                let answer = if name == "hilang.example" {
                    reply_for(id, &name, 3, &[])
                } else {
                    reply_for(id, &name, 0, &[[10, 0, 0, 1]])
                };
                let _ = server.send_to(&answer, from);
            }
        });
        let hosts = vec!["satu.example".to_string(), "Dua.example".to_string(), "hilang.example".to_string()];
        let answers = resolve_all(&hosts, &[address], Duration::from_secs(3));
        assert_eq!(answers.get("satu.example"), Some(&Answer::Found(vec![Ipv4Addr::new(10, 0, 0, 1)])));
        assert_eq!(answers.get("dua.example"), Some(&Answer::Found(vec![Ipv4Addr::new(10, 0, 0, 1)])));
        assert_eq!(answers.get("hilang.example"), Some(&Answer::Missing));
    }

    #[test]
    fn the_prepared_resolver_uses_its_answers_and_ip_literals() {
        let known = HashMap::from([
            ("satu.example".to_string(), Answer::Found(vec![Ipv4Addr::new(10, 0, 0, 1)])),
            ("hilang.example".to_string(), Answer::Missing),
        ]);
        let resolver = Prepared::known(known);
        let config = Config::default();
        let timeout = NextTimeout {
            after: ureq::unversioned::transport::time::Duration::NotHappening,
            reason: ureq::Timeout::Global,
            per_read: None,
            per_write: None,
        };
        let ask = |url: &str| resolver.resolve(&url.parse::<Uri>().expect("uri"), &config, timeout);
        let found = ask("https://SATU.example/u/budi").expect("found");
        assert_eq!(&found[..], &["10.0.0.1:443".parse::<SocketAddr>().expect("addr")]);
        assert_eq!(ask("http://satu.example:8080/").expect("found")[0].port(), 8080);
        assert!(matches!(ask("https://hilang.example/"), Err(ureq::Error::HostNotFound)));
        assert_eq!(ask("http://127.0.0.1:9/").expect("ip")[0], "127.0.0.1:9".parse::<SocketAddr>().expect("addr"));
    }
}
