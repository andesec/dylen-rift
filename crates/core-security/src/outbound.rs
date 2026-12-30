//! Replaces secrets with stand-ins such as `[TOKEN_1]` in everything a model gets to read.
//!
//! Within an engagement the same secret always gets the same stand-in. That lets a model say
//! "TOKEN_1 also works on the second host", and keeps earlier messages identical, so a provider can
//! reuse what it has already read.

use std::borrow::Cow;
use std::collections::HashMap;
use std::sync::{Arc, LazyLock, Mutex};

use aho_corasick::{AhoCorasick, AhoCorasickBuilder, MatchKind};
use base64::engine::general_purpose::{STANDARD_NO_PAD, URL_SAFE_NO_PAD};
use base64::Engine;
use hmac::{Hmac, Mac};
use regex::{Captures, Regex};
use serde_json::Value;
use sha2::Sha256;
use thiserror::Error;
use zeroize::Zeroizing;

/// Shorter values are left alone: hiding a word like "admin" everywhere would ruin the text.
pub const SHORTEST_HIDDEN: usize = 6;
/// Shorter encoded forms would match ordinary text by chance.
const SHORTEST_ENCODED: usize = 8;
/// One line of a longer secret, such as an SSH key.
const SHORTEST_LINE: usize = 16;

/// Text that can't be checked must not be sent.
#[derive(Debug, Error)]
pub enum ScrubError {
    #[error("the saved secrets could not be turned into a search")]
    Search,
    #[error("a secret could not be given a number")]
    Number,
}

/// Gives the fingerprint of a secret, or of something personal, its number among those of its kind
/// in the engagement: the same one every time, also after a restart. The kind, such as `TOKEN`,
/// comes first. `None` when that couldn't be stored.
pub type SecretNumbers = Arc<dyn Fn(&str, &str) -> Option<u32> + Send + Sync>;

/// The kind of everything hidden here.
const TOKEN: &str = "TOKEN";

static STAND_IN: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
        r"\[(?:TOKEN|EMAIL|PHONE|CARD|CARD_DETAIL|IBAN|NAME|ADDRESS|BIRTH_DATE|ID_NUMBER|HEALTH)(?:_[0-9]+)?\]",
    )
    .expect("valid stand-in pattern")
});

/// The first stand-in in a text. Where one is used as if it were the value, nothing can work.
pub fn stand_in_in(text: &str) -> Option<&str> {
    STAND_IN.find(text).map(|found| found.as_str())
}

/// Whether there is nothing left to hide in a value.
pub(crate) fn is_hidden(value: &str) -> bool {
    value.contains("[REDACTED") || STAND_IN.find(value).is_some_and(|found| found.len() == value.len())
}

pub struct OutboundScrubber {
    known: Option<AhoCorasick>,
    /// The fingerprint of the secret each search pattern belongs to.
    owners: Vec<String>,
    key: Zeroizing<Vec<u8>>,
    numbers: SecretNumbers,
    seen: Mutex<HashMap<String, u32>>,
}

/// What looks like a secret even when nobody saved it. `value` is the part to hide.
static TOKENS: LazyLock<Vec<Regex>> = LazyLock::new(|| {
    [
        r"(?s)(?P<value>-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\z))",
        // Only the signature: the header and claims are what a tester needs to see.
        r"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.(?P<value>[A-Za-z0-9_-]{8,})",
        r"(?i)\bAuthorization[\x22']?\s*[:=]\s*[\x22']?(?:Bearer|Basic|Token|Digest)\s+(?P<value>[^\s;,'\x22`]+)",
        r"(?i)\bBearer\s+(?P<value>[A-Za-z0-9._~+/=\[\]-]{16,})",
        r"(?i)\bx-(?:api-key|auth-token|access-token)[\x22']?\s*[:=]\s*[\x22']?(?P<value>[^\s;,'\x22`]{6,})",
        r"\b(?P<value>AKIA[0-9A-Z]{16})\b",
        r"\b(?P<value>gh[pousr]_[A-Za-z0-9_]{20,})\b",
        r"\b(?P<value>glpat-[A-Za-z0-9_-]{16,})",
        r"\b(?P<value>sk-[A-Za-z0-9_-]{20,})",
        r"\b(?P<value>xox[abprs]-[A-Za-z0-9-]{10,})",
        r"\b(?P<value>AIza[0-9A-Za-z_-]{35})",
        r"(?i)\b(?:password|passwd|pwd|secret|client_secret|api_?key|access_token|refresh_token|token|session|session_?id)=(?P<value>[^\s&;'\x22]{6,})",
        r"(?i)\x22(?:password|passwd|pwd|secret|client_secret|api_?key|access_?token|refresh_?token|token|session|session_?id)\x22\s*:\s*\x22(?P<value>[^\x22\\]{6,})\x22",
    ]
    .iter()
    .map(|pattern| Regex::new(pattern).expect("valid token pattern"))
    .collect()
});

static COOKIES: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)\b(?P<name>(?:Set-)?Cookie)\s*:\s*(?P<value>[^\r\n]+)")
        .expect("valid cookie pattern")
});

/// Whether something in a text looks like a cookie or token that is still readable.
pub fn holds_a_token(text: &str) -> bool {
    let is_readable = |found: Captures<'_>| can_hide(&found["value"]);
    TOKENS.iter().any(|pattern| pattern.captures_iter(text).any(is_readable))
        || COOKIES.captures_iter(text).any(|found| {
            found["value"]
                .split(';')
                .any(|piece| piece.split_once('=').is_some_and(|(_, value)| can_hide(value.trim())))
        })
}

impl OutboundScrubber {
    /// `key` belongs to one engagement, so two engagements can't be linked by their stand-ins.
    pub fn new(
        secrets: &[Zeroizing<String>],
        key: Zeroizing<Vec<u8>>,
        numbers: SecretNumbers,
    ) -> Result<Self, ScrubError> {
        let mut patterns = Vec::new();
        let mut owners = Vec::new();
        for secret in secrets {
            if secret.len() < SHORTEST_HIDDEN {
                continue;
            }
            let owner = fingerprint(&key, secret);
            for pattern in written_forms(secret) {
                patterns.push(pattern);
                owners.push(owner.clone());
            }
        }
        let known = if patterns.is_empty() {
            None
        } else {
            let search = AhoCorasickBuilder::new()
                .match_kind(MatchKind::LeftmostLongest)
                .build(&patterns)
                .map_err(|_| ScrubError::Search)?;
            Some(search)
        };
        Ok(Self {
            known,
            owners,
            key,
            numbers,
            seen: Mutex::new(HashMap::new()),
        })
    }

    /// Scrubbing text a second time changes nothing.
    pub fn scrub<'a>(&self, text: &'a str) -> Result<Cow<'a, str>, ScrubError> {
        let mut out = Cow::Borrowed(text);
        if let Some(known) = &self.known {
            if known.is_match(text) {
                let mut clean = String::with_capacity(text.len());
                let mut from = 0;
                for found in known.find_iter(text) {
                    clean.push_str(&text[from..found.start()]);
                    clean.push_str(&self.stand_in(&self.owners[found.pattern().as_usize()])?);
                    from = found.end();
                }
                clean.push_str(&text[from..]);
                out = Cow::Owned(clean);
            }
        }
        for pattern in TOKENS.iter() {
            out = replace(pattern, out, |value| self.hide(value).map(Some))?;
        }
        replace_captures(&COOKIES, out, |found| self.hide_cookies(found))
    }

    /// Scrubs every text inside `value`. Returns whether anything changed.
    pub fn scrub_json(&self, value: &mut Value) -> Result<bool, ScrubError> {
        match value {
            Value::String(text) => match self.scrub(text)? {
                Cow::Borrowed(_) => Ok(false),
                Cow::Owned(clean) => {
                    let changed = clean != *text;
                    *text = clean;
                    Ok(changed)
                }
            },
            Value::Array(items) => {
                let mut changed = false;
                for item in items {
                    changed |= self.scrub_json(item)?;
                }
                Ok(changed)
            }
            Value::Object(fields) => {
                let mut changed = false;
                for (_, item) in fields.iter_mut() {
                    changed |= self.scrub_json(item)?;
                }
                Ok(changed)
            }
            Value::Null | Value::Bool(_) | Value::Number(_) => Ok(false),
        }
    }

    fn hide(&self, secret: &str) -> Result<String, ScrubError> {
        self.stand_in(&fingerprint(&self.key, secret))
    }

    fn stand_in(&self, fingerprint: &str) -> Result<String, ScrubError> {
        let mut seen = self.seen.lock().map_err(|_| ScrubError::Number)?;
        let number = match seen.get(fingerprint) {
            Some(number) => *number,
            None => {
                let number = (self.numbers)(TOKEN, fingerprint).ok_or(ScrubError::Number)?;
                seen.insert(fingerprint.to_string(), number);
                number
            }
        };
        Ok(format!("[TOKEN_{number}]"))
    }

    /// Hides cookie values but keeps their names, and the attributes of `Set-Cookie`: missing
    /// `HttpOnly` or `Secure` flags are findings.
    fn hide_cookies(&self, found: &Captures<'_>) -> Result<Option<String>, ScrubError> {
        let whole = &found[0];
        let line = &found["value"];
        let sets_one = found["name"].to_ascii_lowercase().starts_with("set-");
        let mut clean = Vec::new();
        for (index, piece) in line.split(';').enumerate() {
            match piece.split_once('=') {
                Some((name, value)) if (index == 0 || !sets_one) && can_hide(value.trim()) => {
                    clean.push(format!("{name}={}", self.hide(value.trim())?));
                }
                _ => clean.push(piece.to_string()),
            }
        }
        let start = whole.len() - line.len();
        Ok(Some(format!("{}{}", &whole[..start], clean.join(";"))))
    }
}

/// False for something already hidden, here or before it was saved.
fn can_hide(value: &str) -> bool {
    !value.is_empty() && !value.contains("[TOKEN_") && !is_hidden(value)
}

/// Replaces the `value` group of every match.
fn replace<'a>(
    pattern: &Regex,
    text: Cow<'a, str>,
    hide: impl Fn(&str) -> Result<Option<String>, ScrubError>,
) -> Result<Cow<'a, str>, ScrubError> {
    replace_captures(pattern, text, |found| {
        let whole = found.get(0).expect("a match has a whole");
        let value = found.name("value").expect("every pattern has a value");
        if !can_hide(value.as_str()) {
            return Ok(None);
        }
        let Some(hidden) = hide(value.as_str())? else {
            return Ok(None);
        };
        let before = &whole.as_str()[..value.start() - whole.start()];
        let after = &whole.as_str()[value.end() - whole.start()..];
        Ok(Some(format!("{before}{hidden}{after}")))
    })
}

fn replace_captures<'a>(
    pattern: &Regex,
    text: Cow<'a, str>,
    change: impl Fn(&Captures<'_>) -> Result<Option<String>, ScrubError>,
) -> Result<Cow<'a, str>, ScrubError> {
    let mut clean = String::new();
    let mut from = 0;
    for found in pattern.captures_iter(&text) {
        let whole = found.get(0).expect("a match has a whole");
        if let Some(changed) = change(&found)? {
            clean.push_str(&text[from..whole.start()]);
            clean.push_str(&changed);
            from = whole.end();
        }
    }
    if from == 0 {
        return Ok(text);
    }
    clean.push_str(&text[from..]);
    Ok(Cow::Owned(clean))
}

pub(crate) fn fingerprint(key: &[u8], secret: &str) -> String {
    let mut mac = Hmac::<Sha256>::new_from_slice(key).expect("HMAC takes a key of any length");
    mac.update(secret.as_bytes());
    hex::encode(mac.finalize().into_bytes())
}

/// The ways a secret shows up in requests, responses and files.
fn written_forms(secret: &str) -> Vec<String> {
    let mut forms = vec![secret.to_string()];
    let upper = percent_encode(secret, true);
    let lower = percent_encode(secret, false);
    // As a form field, where a space is a plus.
    let form = upper.replace("%20", "+");
    // Inside JSON, and inside JSON that is itself text in JSON.
    let json = json_escape(secret);
    let json_twice = json_escape(&json);
    let html = secret
        .replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
        .replace('\'', "&#39;");
    let hexed = hex::encode(secret);
    let hexed_upper = hexed.to_uppercase();
    forms.extend([upper, lower, form, json, json_twice, html, hexed, hexed_upper]);
    // Base64 depends on what comes before the secret, as in `user:password`. These are the parts
    // that stay the same for each of the three possible positions.
    for lead in 0..3usize {
        let mut bytes = vec![0u8; lead];
        bytes.extend_from_slice(secret.as_bytes());
        let first_whole = (lead * 8).div_ceil(6);
        let last_whole = bytes.len() * 8 / 6;
        for encoded in [STANDARD_NO_PAD.encode(&bytes), URL_SAFE_NO_PAD.encode(&bytes)] {
            forms.push(encoded[first_whole..last_whole].to_string());
        }
    }
    // A saved key can show up indented, with other line ends or in part, so each line counts too.
    if secret.contains('\n') {
        forms.extend(
            secret
                .lines()
                .map(str::trim)
                .filter(|line| line.len() >= SHORTEST_LINE && !line.starts_with("-----"))
                .map(str::to_string),
        );
    }
    forms.retain(|form| form == secret || form.len() >= SHORTEST_ENCODED);
    forms.sort();
    forms.dedup();
    forms
}

fn json_escape(text: &str) -> String {
    let quoted = Value::from(text).to_string();
    quoted[1..quoted.len() - 1].to_string()
}

fn percent_encode(text: &str, upper: bool) -> String {
    let mut out = String::with_capacity(text.len());
    for byte in text.bytes() {
        if byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_' | b'.' | b'~') {
            out.push(byte as char);
        } else if upper {
            out.push_str(&format!("%{byte:02X}"));
        } else {
            out.push_str(&format!("%{byte:02x}"));
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use base64::engine::general_purpose::STANDARD;
    use serde_json::json;

    /// Numbers fingerprints in order, like the database does, and outlives a scrubber.
    fn numbers() -> SecretNumbers {
        let known: Mutex<Vec<String>> = Mutex::new(Vec::new());
        Arc::new(move |_: &str, fingerprint: &str| {
            let mut known = known.lock().unwrap();
            let at = known.iter().position(|f| f == fingerprint);
            Some(at.unwrap_or_else(|| {
                known.push(fingerprint.to_string());
                known.len() - 1
            }) as u32
                + 1)
        })
    }

    fn scrubber(secrets: &[&str], key: &[u8], numbers: SecretNumbers) -> OutboundScrubber {
        let secrets: Vec<_> = secrets.iter().map(|s| Zeroizing::new(s.to_string())).collect();
        OutboundScrubber::new(&secrets, Zeroizing::new(key.to_vec()), numbers).unwrap()
    }

    #[test]
    fn a_saved_secret_is_hidden_in_every_form_it_is_written_in() {
        let secret = "P@ss \"w0rd\"&<Acme>\\2026";
        let scrub = scrubber(&[secret], b"key", numbers());
        let mut forms = written_forms(secret);
        for user in ["a", "bo", "eve", "user_b@acme.test"] {
            forms.push(STANDARD.encode(format!("{user}:{secret}")));
        }
        forms.push(json!({ "arguments": json!({ "p": secret }).to_string() }).to_string());
        for form in forms {
            let clean = scrub.scrub(&form).unwrap().into_owned();
            assert!(clean.contains("[TOKEN_1]"), "{form} -> {clean}");
            assert!(!clean.contains("w0rd"), "{form} -> {clean}");
            assert_eq!(scrub.scrub(&clean).unwrap(), clean, "a second pass");
        }
    }

    #[test]
    fn unsaved_tokens_are_hidden_and_what_a_tester_needs_stays() {
        let scrub = scrubber(&[], b"key", numbers());
        let jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3OCJ9.SflKxwRJSMeKKF2QT4fwpMeJf36POk6y";
        let text = format!(
            "Authorization: Bearer {jwt}\nauthorization: Basic dXNlcjpodW50ZXIy\n\
             Set-Cookie: sid=abc123; Path=/; HttpOnly\nCookie: sid=abc123; theme=dark1\n\
             {{\"password\": \"hunter2x\"}} /login?api_key=live_998877&next=/home {{\"token\":\"opaque-5512\"}} session=s-77120"
        );
        let clean = scrub.scrub(&text).unwrap().into_owned();
        for hidden in ["SflKxw", "dXNlcjpo", "abc123", "dark1", "hunter2x", "live_998877", "opaque-5512", "s-77120"] {
            assert!(!clean.contains(hidden), "{hidden} in {clean}");
        }
        for kept in ["eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3OCJ9.", "Path=/; HttpOnly", "next=/home"] {
            assert!(clean.contains(kept), "{kept} not in {clean}");
        }
        let cookie = clean.split("Set-Cookie: sid=").nth(1).unwrap();
        let stand_in = &cookie[..cookie.find(']').unwrap() + 1];
        assert!(clean.contains(&format!("\nCookie: sid={stand_in}")), "same cookie: {clean}");
        assert_eq!(scrub.scrub(&clean).unwrap(), clean, "a second pass");

        let prose = "The password field accepts any string; the cookie policy is fine.";
        assert_eq!(scrub.scrub(prose).unwrap(), prose);
    }

    #[test]
    fn a_part_of_a_key_is_hidden_too() {
        let line = "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAAB";
        let key = format!("-----BEGIN OPENSSH PRIVATE KEY-----\n{line}\n{line}2\n-----END OPENSSH PRIVATE KEY-----");
        let saved = scrubber(&[&key], b"key", numbers());
        for text in [format!("  {line}\r\n  {line}2"), key.replace('\n', "\r\n")] {
            let clean = saved.scrub(&text).unwrap().into_owned();
            assert!(!clean.contains("b3Blbn"), "{clean}");
        }
        let unsaved = scrubber(&[], b"key", numbers());
        let cut = &key[..70];
        assert!(!unsaved.scrub(cut).unwrap().contains("b3Blbn"));
    }

    #[test]
    fn stand_ins_survive_a_restart_and_differ_between_engagements() {
        let shared = numbers();
        let first = scrubber(&["alpha-secret", "beta-secret"], b"key-a", shared.clone());
        assert_eq!(first.scrub("beta-secret alpha-secret").unwrap(), "[TOKEN_1] [TOKEN_2]");
        let later = scrubber(&["new-secret", "alpha-secret", "beta-secret"], b"key-a", shared);
        assert_eq!(later.scrub("alpha-secret new-secret").unwrap(), "[TOKEN_2] [TOKEN_3]");

        assert_ne!(fingerprint(b"key-a", "alpha-secret"), fingerprint(b"key-b", "alpha-secret"));
    }

    #[test]
    fn a_secret_without_a_number_stops_the_text() {
        let scrub = scrubber(&["alpha-secret"], b"key", Arc::new(|_: &str, _: &str| None));
        assert!(scrub.scrub("alpha-secret").is_err());
        assert!(scrub.scrub("nothing here").is_ok());
    }
}
