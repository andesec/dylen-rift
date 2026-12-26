use aho_corasick::{AhoCorasick, AhoCorasickBuilder, MatchKind};
use base64::engine::general_purpose::{STANDARD as B64_STD, URL_SAFE_NO_PAD as B64_URL};
use base64::Engine;
use regex::Regex;
use zeroize::Zeroizing;

/// Base streaming/line secret redactor used from Phase 1A onward before persisting
/// command transcripts, logs, or audit entries to SQLite.
/// Phase 2 extends this with deterministic engagement-scoped HMAC pseudonyms for cloud AI.
pub struct BaseSecretScrubber {
    vault_matcher: Option<(AhoCorasick, usize)>,
    pem_re: Regex,
    jwt_re: Regex,
    bearer_re: Regex,
    aws_key_re: Regex,
    github_re: Regex,
    cookie_re: Regex,
}

impl BaseSecretScrubber {
    pub fn new(known_secrets: &[Zeroizing<String>]) -> Self {
        let mut patterns: Vec<String> = Vec::new();
        for secret in known_secrets {
            let s = secret.as_str();
            // Skip very short values (< 6 chars) to prevent mangling normal log text.
            if s.len() < 6 {
                continue;
            }
            patterns.push(s.to_string());
            let b64 = B64_STD.encode(s.as_bytes());
            if b64.len() >= 8 {
                patterns.push(b64);
            }
            let b64_url = B64_URL.encode(s.as_bytes());
            if b64_url.len() >= 8 {
                patterns.push(b64_url);
            }
            let pct = percent_encode_simple(s);
            if pct != s {
                patterns.push(pct);
            }
        }

        let vault_matcher = if patterns.is_empty() {
            None
        } else {
            let count = patterns.len();
            AhoCorasickBuilder::new()
                .match_kind(MatchKind::LeftmostLongest)
                .build(&patterns)
                .ok()
                .map(|ac| (ac, count))
        };

        Self {
            vault_matcher,
            pem_re: Regex::new(
                r"(?s)-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
            )
            .expect("valid pem regex"),
            jwt_re: Regex::new(r"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
                .expect("valid jwt regex"),
            bearer_re: Regex::new(r"(?i)(Authorization\s*:\s*Bearer\s+)([^\s\r\n;,'`]+)")
                .expect("valid bearer regex"),
            aws_key_re: Regex::new(r"\bAKIA[0-9A-Z]{16}\b").expect("valid aws regex"),
            github_re: Regex::new(r"\bgh[pousr]_[A-Za-z0-9_]{20,}\b").expect("valid gh regex"),
            cookie_re: Regex::new(r"(?i)((?:Set-)?Cookie\s*:\s*)([^\r\n]+)")
                .expect("valid cookie regex"),
        }
    }

    pub fn scrub(&self, input: &str) -> String {
        let mut out = if let Some((ref ac, count)) = self.vault_matcher {
            ac.replace_all(input, &vec!["[REDACTED_VAULT_SECRET]"; count])
        } else {
            input.to_string()
        };

        out = self
            .pem_re
            .replace_all(&out, "[REDACTED_PRIVATE_KEY]")
            .into_owned();
        out = self.jwt_re.replace_all(&out, "[REDACTED_JWT]").into_owned();
        out = self
            .bearer_re
            .replace_all(&out, "${1}[REDACTED_BEARER]")
            .into_owned();
        out = self
            .aws_key_re
            .replace_all(&out, "[REDACTED_AWS_KEY]")
            .into_owned();
        out = self
            .github_re
            .replace_all(&out, "[REDACTED_GITHUB_TOKEN]")
            .into_owned();
        out = self
            .cookie_re
            .replace_all(&out, "${1}[REDACTED_COOKIE]")
            .into_owned();

        out
    }
}

fn percent_encode_simple(input: &str) -> String {
    let mut out = String::with_capacity(input.len());
    for b in input.bytes() {
        if b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_' | b'.' | b'~') {
            out.push(b as char);
        } else {
            out.push_str(&format!("%{b:02X}"));
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn scrubs_vault_secrets_encoded_variants_and_standard_tokens() {
        let raw_pass = "P@ssw0rd!Acme#2026";
        let scrubber = BaseSecretScrubber::new(&[Zeroizing::new(raw_pass.into())]);

        let b64 = B64_STD.encode(raw_pass.as_bytes());
        let pct = percent_encode_simple(raw_pass);
        let sample = format!(
            "login={raw_pass} b64={b64} url={pct}\n\
             Authorization: Bearer super_secret_bearer_token\n\
             Cookie: session=abc123; csrf=xyz\n\
             jwt=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3OCJ9.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c\n\
             aws=AKIAIOSFODNN7EXAMPLE"
        );

        let cleaned = scrubber.scrub(&sample);
        assert!(!cleaned.contains(raw_pass));
        assert!(!cleaned.contains(&b64));
        assert!(!cleaned.contains(&pct));
        assert!(!cleaned.contains("super_secret_bearer_token"));
        assert!(!cleaned.contains("session=abc123"));
        assert!(!cleaned.contains("SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"));
        assert!(!cleaned.contains("AKIAIOSFODNN7EXAMPLE"));
        assert!(cleaned.contains("[REDACTED_VAULT_SECRET]"));
        assert!(cleaned.contains("[REDACTED_JWT]"));
        assert!(cleaned.contains("[REDACTED_AWS_KEY]"));
    }
}
