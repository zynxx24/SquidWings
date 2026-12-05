//! Telegram Mini App data, checked: who opened the page inside Telegram.
//!
//! A page opened from a bot's web-app button gets `initData`, a query string Telegram signs with the bot's
//! token (core.telegram.org/bots/webapps, "Validating data received via the Mini App"):
//!
//! * `secret = HMAC_SHA256(key = "WebAppData", message = bot_token)`
//! * `hash = hex(HMAC_SHA256(key = secret, message = data_check_string))`, where the data-check string is every
//!   field but `hash`, sorted by name, as `name=value` lines.
//!
//! Only Telegram and the bot know the token, so a valid hash proves the `user` field: the server can let the
//! owner's own Telegram account open what it opens only on this computer (the Terminal panel), without a PIN.

use sha2::{Digest, Sha256};

/// Why the data was not accepted; the page shows it.
#[derive(Debug, PartialEq, Eq)]
pub enum Refusal {
    Malformed,
    BadSignature,
    Expired,
    NoUser,
}

impl Refusal {
    pub fn reason(&self) -> &'static str {
        match self {
            Refusal::Malformed => "data Telegram tidak lengkap",
            Refusal::BadSignature => "tanda tangan Telegram tidak cocok",
            Refusal::Expired => "data Telegram sudah kedaluwarsa, buka lagi dari tombol bot",
            Refusal::NoUser => "data Telegram tanpa pengguna",
        }
    }
}

/// HMAC-SHA256 (RFC 2104).
pub fn hmac_sha256(key: &[u8], message: &[u8]) -> [u8; 32] {
    let mut block = [0u8; 64];
    if key.len() > block.len() {
        block[..32].copy_from_slice(&Sha256::digest(key));
    } else {
        block[..key.len()].copy_from_slice(key);
    }
    let mut inner = Sha256::new();
    inner.update(block.map(|b| b ^ 0x36));
    inner.update(message);
    let mut outer = Sha256::new();
    outer.update(block.map(|b| b ^ 0x5c));
    outer.update(inner.finalize());
    outer.finalize().into()
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

/// Equal without telling, by its timing, where two strings first differ.
fn same(a: &[u8], b: &[u8]) -> bool {
    a.len() == b.len() && a.iter().zip(b).fold(0u8, |acc, (x, y)| acc | (x ^ y)) == 0
}

/// The hash Telegram puts on `fields` (every field but `hash`) for the bot with `bot_token`.
pub fn sign(fields: &[(String, String)], bot_token: &str) -> String {
    let mut sorted: Vec<&(String, String)> = fields.iter().filter(|(k, _)| k != "hash").collect();
    sorted.sort_by(|a, b| a.0.cmp(&b.0));
    let check = sorted.iter().map(|(k, v)| format!("{k}={v}")).collect::<Vec<_>>().join("\n");
    let secret = hmac_sha256(b"WebAppData", bot_token.as_bytes());
    hex(&hmac_sha256(&secret, check.as_bytes()))
}

/// The Telegram user id `init_data` was signed for, when the signature is right and it was made at most
/// `max_age` seconds before `now` (unix seconds).
pub fn verify(init_data: &str, bot_token: &str, now: i64, max_age: i64) -> Result<i64, Refusal> {
    if bot_token.is_empty() || init_data.len() > 16 * 1024 {
        return Err(Refusal::Malformed);
    }
    let fields = crate::pyurl::parse_qsl(init_data, true);
    let mut names: Vec<&str> = fields.iter().map(|(k, _)| k.as_str()).collect();
    names.sort_unstable();
    if names.windows(2).any(|pair| pair[0] == pair[1]) {
        return Err(Refusal::Malformed); // a field twice: which one was signed is not clear
    }
    let field = |name: &str| fields.iter().find(|(k, _)| k == name).map(|(_, v)| v.as_str());
    let given = field("hash").ok_or(Refusal::Malformed)?;
    if !same(sign(&fields, bot_token).as_bytes(), given.to_ascii_lowercase().as_bytes()) {
        return Err(Refusal::BadSignature);
    }
    let made: i64 = field("auth_date").and_then(|v| v.parse().ok()).ok_or(Refusal::Malformed)?;
    if now - made > max_age || made - now > 300 {
        return Err(Refusal::Expired);
    }
    let user: serde_json::Value =
        serde_json::from_str(field("user").ok_or(Refusal::NoUser)?).map_err(|_| Refusal::NoUser)?;
    user.get("id").and_then(serde_json::Value::as_i64).ok_or(Refusal::NoUser)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn hmac_matches_rfc_4231() {
        assert_eq!(
            hex(&hmac_sha256(b"Jefe", b"what do ya want for nothing?")),
            "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843"
        );
        let long_key = [0xaau8; 131];
        assert_eq!(
            hex(&hmac_sha256(&long_key, b"Test Using Larger Than Block-Size Key - Hash Key First")),
            "60e431591ee0b67f0d8a26aacbf5b77f8e0bc6213728c5140546040f0ee37f54"
        );
    }

    fn signed(token: &str, auth_date: i64, user: &str) -> String {
        let fields = vec![
            ("auth_date".to_string(), auth_date.to_string()),
            ("query_id".to_string(), "AAH".to_string()),
            ("user".to_string(), user.to_string()),
        ];
        let hash = sign(&fields, token);
        let enc = |v: &str| crate::pyurl::quote_plus(v);
        format!("query_id=AAH&user={}&auth_date={auth_date}&hash={hash}", enc(user))
    }

    #[test]
    fn the_owner_is_read_from_signed_data() {
        let token = "123:ABC";
        let user = r#"{"id":5551234,"first_name":"Pemilik"}"#;
        let data = signed(token, 1_000_000, user);
        assert_eq!(verify(&data, token, 1_000_100, 86_400), Ok(5_551_234));
        assert_eq!(verify(&data, "123:OTHER", 1_000_100, 86_400), Err(Refusal::BadSignature));
        assert_eq!(verify(&data, token, 1_000_000 + 86_401, 86_400), Err(Refusal::Expired));
        assert_eq!(verify(&data.replace("5551234", "5551235"), token, 1_000_100, 86_400), Err(Refusal::BadSignature));
        assert_eq!(verify(&format!("{data}&hash=00"), token, 1_000_100, 86_400), Err(Refusal::Malformed));
        assert_eq!(verify("user=x", token, 0, 1), Err(Refusal::Malformed));
        assert_eq!(verify(&data, "", 1_000_100, 86_400), Err(Refusal::Malformed));
    }
}
