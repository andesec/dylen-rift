use std::collections::BTreeMap;
use std::path::Path;

use core_domain::{CapabilityTier, ScopePolicy};
use core_security::ScopeEnforcer;
use serde::{Deserialize, Serialize};
use thiserror::Error;

#[derive(Debug, Error)]
pub enum SkillError {
    #[error("could not read skills directory '{0}': {1}")]
    Io(String, std::io::Error),
    #[error("invalid skill manifest '{0}': {1}")]
    Manifest(String, String),
    #[error("unknown tool '{0}'")]
    UnknownTool(String),
    #[error("invalid target: {0}")]
    InvalidTarget(String),
    #[error("Blocked by Scope: {0}")]
    ScopeDenied(String),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SkillOutputFormat {
    SubfinderJsonl,
    HttpxJsonl,
    DnsxJsonl,
    FfufJson,
    NucleiJsonl,
    NmapXml,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SkillTargetKind {
    Domain,
    HostOrUrl,
    HostOrCidr,
    UrlWithFuzzMarker,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SkillManifest {
    pub id: String,
    pub name: String,
    pub binary: String,
    pub version_args: Vec<String>,
    pub category: String,
    pub default_risk_tier: CapabilityTier,
    pub output_format: SkillOutputFormat,
    pub target_kind: SkillTargetKind,
    pub summary: String,
    pub description: String,
    pub default_rate_flag: Option<String>,
    pub supports_auth_env: bool,
    pub auth_header_flag: Option<String>,
    /// Safe baseline arguments with placeholders `{target}`, `{rate}`, `{output_file}`.
    /// Never embeds raw secret values.
    pub command_args: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SkillDescriptor {
    pub id: String,
    pub name: String,
    pub binary: String,
    pub version_args: Vec<String>,
    pub category: String,
    pub default_risk_tier: CapabilityTier,
    pub output_format: SkillOutputFormat,
    pub target_kind: SkillTargetKind,
    pub summary: String,
    pub description: String,
    pub supports_auth_env: bool,
    pub auth_header_flag: Option<String>,
    pub playbook_markdown: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct BuiltToolCommand {
    pub tool_id: String,
    pub tier: CapabilityTier,
    pub target_display: String,
    pub command: String,
    pub output_format: SkillOutputFormat,
    pub uses_auth_env: bool,
}

pub struct SkillRegistry {
    skills: BTreeMap<String, (SkillManifest, String)>,
}

impl SkillRegistry {
    /// Loads every `skills/<tool>/skill.toml` + `SKILL.md` deterministically sorted by id.
    pub fn load_from_dir(skills_dir: &Path) -> Result<Self, SkillError> {
        let mut skills = BTreeMap::new();
        if !skills_dir.exists() {
            return Ok(Self { skills });
        }
        let entries = std::fs::read_dir(skills_dir)
            .map_err(|e| SkillError::Io(skills_dir.display().to_string(), e))?;
        for entry in entries {
            let entry = entry.map_err(|e| SkillError::Io(skills_dir.display().to_string(), e))?;
            let dir = entry.path();
            if !dir.is_dir() {
                continue;
            }
            let manifest_path = dir.join("skill.toml");
            if !manifest_path.is_file() {
                continue;
            }
            let raw_toml = std::fs::read_to_string(&manifest_path)
                .map_err(|e| SkillError::Io(manifest_path.display().to_string(), e))?;
            let manifest: SkillManifest = toml::from_str(&raw_toml)
                .map_err(|e| SkillError::Manifest(manifest_path.display().to_string(), e.to_string()))?;
            let playbook_path = dir.join("SKILL.md");
            let playbook_markdown = if playbook_path.is_file() {
                std::fs::read_to_string(&playbook_path).unwrap_or_default()
            } else {
                String::new()
            };
            skills.insert(manifest.id.clone(), (manifest, playbook_markdown));
        }
        Ok(Self { skills })
    }

    pub fn list(&self) -> Vec<SkillDescriptor> {
        self.skills
            .values()
            .map(|(m, md)| SkillDescriptor {
                id: m.id.clone(),
                name: m.name.clone(),
                binary: m.binary.clone(),
                version_args: m.version_args.clone(),
                category: m.category.clone(),
                default_risk_tier: m.default_risk_tier,
                output_format: m.output_format,
                target_kind: m.target_kind,
                summary: m.summary.clone(),
                description: m.description.clone(),
                supports_auth_env: m.supports_auth_env,
                auth_header_flag: m.auth_header_flag.clone(),
                playbook_markdown: md.clone(),
            })
            .collect()
    }

    pub fn get(&self, tool_id: &str) -> Option<&SkillManifest> {
        self.skills.get(tool_id).map(|(m, _)| m)
    }

    pub fn get_playbook(&self, tool_id: &str) -> Option<String> {
        self.skills.get(tool_id).map(|(_, md)| md.clone())
    }

    /// Validates `raw_target` deterministically against `scope` and constructs a shell-safe
    /// command line. Credentials are never interpolated into arguments — callers supply
    /// `$RIFT_AUTH_HEADER` via an ephemeral `0600` workspace env file sourced right before run.
    pub fn build_command(
        &self,
        tool_id: &str,
        raw_target: &str,
        scope: &ScopePolicy,
        use_auth_env: bool,
    ) -> Result<BuiltToolCommand, SkillError> {
        let manifest = self
            .get(tool_id)
            .ok_or_else(|| SkillError::UnknownTool(tool_id.to_string()))?;

        let target = raw_target.trim();
        if target.is_empty() || target.chars().any(char::is_whitespace) {
            return Err(SkillError::InvalidTarget(
                "Enter a single valid target host, domain, CIDR, or URL.".into(),
            ));
        }

        // Check normalized target against Scope Policy before building any command.
        let check_target = target.replace("FUZZ", "index");
        let decision = ScopeEnforcer::check_target(scope, &check_target);
        if !decision.allowed {
            return Err(SkillError::ScopeDenied(decision.reason));
        }

        let rate = scope.max_requests_per_sec.max(1).to_string();
        let mut parts: Vec<String> = Vec::with_capacity(manifest.command_args.len() + 4);
        parts.push(manifest.binary.clone());

        // For nmap targeting a port-pinned host:port / IP:port (such as a Practice Lab),
        // split into `-p <port>` + `<host>` so port-pinned scopes validate and scan cleanly.
        let nmap_pinned = if manifest.id == "nmap" {
            split_nmap_host_port(target)
        } else {
            None
        };

        let mut skip_next = false;
        for arg in &manifest.command_args {
            if skip_next {
                skip_next = false;
                continue;
            }
            if let Some((ref host_only, port)) = nmap_pinned {
                if arg == "--top-ports" {
                    parts.push("-p".to_string());
                    parts.push(port.to_string());
                    skip_next = true;
                    continue;
                }
                if arg == "{target}" {
                    parts.push(posix_single_quote(host_only));
                    continue;
                }
            }
            let expanded = arg
                .replace("{target}", target)
                .replace("{rate}", &rate);
            if arg == "{target}" || arg.contains("{target}") {
                parts.push(posix_single_quote(&expanded));
            } else {
                parts.push(expanded);
            }
        }

        let mut uses_auth_env = false;
        if use_auth_env && manifest.supports_auth_env {
            if let Some(ref flag) = manifest.auth_header_flag {
                parts.push(flag.clone());
                // Double-quoted shell env variable reference; value comes from ephemeral 0600 file.
                parts.push("\"$RIFT_AUTH_HEADER\"".to_string());
                uses_auth_env = true;
            }
        }

        Ok(BuiltToolCommand {
            tool_id: manifest.id.clone(),
            tier: manifest.default_risk_tier,
            target_display: check_target,
            command: parts.join(" "),
            output_format: manifest.output_format,
            uses_auth_env,
        })
    }
}

/// Splits a port-pinned `host:port`, `IPv4:port`, or `[IPv6]:port` for `nmap -p <port> <host>`.
fn split_nmap_host_port(raw: &str) -> Option<(String, u16)> {
    let stripped = raw
        .strip_prefix("https://")
        .or_else(|| raw.strip_prefix("http://"))
        .unwrap_or(raw);
    let authority = stripped.split('/').next().unwrap_or(stripped);
    if let Some(after_open) = authority.strip_prefix('[') {
        let (addr, rest) = after_open.split_once(']')?;
        let port = rest.strip_prefix(':')?.parse::<u16>().ok()?;
        return Some((addr.to_string(), port));
    }
    if authority.matches(':').count() == 1 {
        let (host, port_str) = authority.rsplit_once(':')?;
        let port = port_str.parse::<u16>().ok()?;
        if !host.is_empty() {
            return Some((host.to_string(), port));
        }
    }
    None
}

/// Single-quotes an arbitrary value safely for POSIX `/bin/bash`.
pub fn posix_single_quote(value: &str) -> String {
    let mut out = String::with_capacity(value.len() + 2);
    out.push('\'');
    for ch in value.chars() {
        if ch == '\'' {
            out.push_str("'\\''");
        } else {
            out.push(ch);
        }
    }
    out.push('\'');
    out
}

/// Best-effort target token extractor used to re-validate edited commands inside the
/// Permission Gate before dispatch. Splits on whitespace and shell command delimiters
/// so chained commands (`;curl`, `&&`, `|`, `$(...)`), URLs, bare IPv4/IPv6 literals,
/// `host:port`/`IP:port` tokens, CIDRs, and hostnames are all inspected deterministically.
pub fn extract_command_targets(command: &str) -> Vec<String> {
    let mut targets = Vec::new();
    for raw_tok in command.split(|c: char| {
        c.is_whitespace()
            || matches!(
                c,
                ';' | '|' | '&' | '(' | ')' | '`' | '<' | '>' | ',' | '"' | '\''
            )
    }) {
        let tok = raw_tok.trim();
        if tok.is_empty() || tok.starts_with('-') || tok.starts_with('$') || tok.starts_with('/') {
            continue;
        }
        // Strip leading `user@` or `key=` prefixes (e.g. `URL=http://evil.com`).
        let cleaned = tok
            .rsplit_once('=')
            .map(|(_, v)| v)
            .unwrap_or(tok)
            .trim_matches(|c| c == '"' || c == '\'');
        if cleaned.is_empty() || cleaned.starts_with('$') || cleaned.starts_with('/') {
            continue;
        }
        if cleaned.starts_with("http://") || cleaned.starts_with("https://") {
            targets.push(cleaned.replace("FUZZ", "index"));
            continue;
        }
        // CIDR block (e.g. 10.10.14.0/24 or fd00::/64).
        if cleaned.contains('/')
            && cleaned
                .split('/')
                .next()
                .map(|ip| ip.parse::<std::net::IpAddr>().is_ok())
                .unwrap_or(false)
        {
            targets.push(cleaned.to_string());
            continue;
        }
        // Bare IPv4 / IPv6 literal.
        if cleaned.parse::<std::net::IpAddr>().is_ok() {
            targets.push(cleaned.to_string());
            continue;
        }
        // Bracketed IPv6:port or host:port / IPv4:port.
        if let Some(after_open) = cleaned.strip_prefix('[') {
            if let Some((ip_part, rest)) = after_open.split_once(']') {
                if ip_part.parse::<std::net::IpAddr>().is_ok()
                    && (rest.is_empty()
                        || rest
                            .strip_prefix(':')
                            .map(|p| p.parse::<u16>().is_ok())
                            .unwrap_or(false))
                {
                    targets.push(cleaned.to_string());
                    continue;
                }
            }
        } else if let Some((host, port)) = cleaned.rsplit_once(':') {
            if !host.is_empty()
                && port.parse::<u16>().is_ok()
                && (host.parse::<std::net::IpAddr>().is_ok()
                    || host
                        .bytes()
                        .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_' || b == b'.'))
            {
                targets.push(cleaned.to_string());
                continue;
            }
        }
        if cleaned.contains('.')
            && !cleaned.ends_with(".txt")
            && !cleaned.ends_with(".json")
            && !cleaned.ends_with(".jsonl")
            && !cleaned.ends_with(".xml")
            && !cleaned.ends_with(".yaml")
            && !cleaned.ends_with(".yml")
        {
            let host_only = cleaned.split('/').next().unwrap_or(cleaned);
            // Ignore obvious numeric decimals such as `1.5`, while catching dotted IPv4/hosts.
            let is_numeric_decimal = host_only
                .bytes()
                .all(|b| b.is_ascii_digit() || b == b'.')
                && host_only.matches('.').count() < 3;
            if !is_numeric_decimal {
                targets.push(cleaned.to_string());
            }
        }
    }
    targets
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn posix_quoting_blocks_shell_metacharacter_escape() {
        let quoted = posix_single_quote("api.test'; id; echo '");
        assert_eq!(quoted, "'api.test'\\''; id; echo '\\'''");
    }

    #[test]
    fn build_command_enforces_scope_and_never_embeds_secrets() {
        let mut skills = BTreeMap::new();
        skills.insert(
            "httpx".into(),
            (
                SkillManifest {
                    id: "httpx".into(),
                    name: "httpx".into(),
                    binary: "httpx".into(),
                    version_args: vec!["-version".into()],
                    category: "Discovery".into(),
                    default_risk_tier: CapabilityTier::Tier1Discovery,
                    output_format: SkillOutputFormat::HttpxJsonl,
                    target_kind: SkillTargetKind::HostOrUrl,
                    summary: "HTTP probing".into(),
                    description: "Probes live HTTP endpoints".into(),
                    default_rate_flag: Some("-rl".into()),
                    supports_auth_env: true,
                    auth_header_flag: Some("-H".into()),
                    command_args: vec!["-u".into(), "{target}".into(), "-json".into(), "-rl".into(), "{rate}".into()],
                },
                String::new(),
            ),
        );
        let reg = SkillRegistry { skills };
        let scope = ScopePolicy {
            allowed_targets: vec!["juice-shop:3000".into()],
            ..ScopePolicy::default()
        };

        let err = reg.build_command("httpx", "https://evil.example.com", &scope, false);
        assert!(matches!(err, Err(SkillError::ScopeDenied(_))));

        let ok = reg
            .build_command("httpx", "http://juice-shop:3000", &scope, true)
            .expect("in-scope");
        assert!(ok.uses_auth_env);
        assert!(ok.command.contains("\"$RIFT_AUTH_HEADER\""));
    }

    #[test]
    fn nmap_port_pinned_target_uses_exact_port_and_stays_in_scope() {
        let mut skills = BTreeMap::new();
        skills.insert(
            "nmap".into(),
            (
                SkillManifest {
                    id: "nmap".into(),
                    name: "Nmap".into(),
                    binary: "nmap".into(),
                    version_args: vec!["--version".into()],
                    category: "Discovery".into(),
                    default_risk_tier: CapabilityTier::Tier1Discovery,
                    output_format: SkillOutputFormat::NmapXml,
                    target_kind: SkillTargetKind::HostOrCidr,
                    summary: "Port scan".into(),
                    description: "Scans ports".into(),
                    default_rate_flag: None,
                    supports_auth_env: false,
                    auth_header_flag: None,
                    command_args: vec![
                        "-sT".into(),
                        "-sV".into(),
                        "--top-ports".into(),
                        "100".into(),
                        "--max-rate".into(),
                        "{rate}".into(),
                        "-oX".into(),
                        "-".into(),
                        "{target}".into(),
                    ],
                },
                String::new(),
            ),
        );
        let reg = SkillRegistry { skills };
        let scope = ScopePolicy {
            allowed_targets: vec!["juice-shop:3000".into()],
            ..ScopePolicy::default()
        };

        let built = reg
            .build_command("nmap", "juice-shop:3000", &scope, false)
            .expect("port-pinned lab target should pass scope");
        assert!(built.command.contains("-p 3000"));
        assert!(!built.command.contains("--top-ports"));
        assert!(built.command.ends_with("'juice-shop'"));

        let wrong_port = reg.build_command("nmap", "juice-shop:8080", &scope, false);
        assert!(matches!(wrong_port, Err(SkillError::ScopeDenied(_))));
    }

    #[test]
    fn target_extractor_catches_sneaked_host_in_edited_command() {
        let found = extract_command_targets(
            "httpx -u 'http://juice-shop:3000';curl 169.254.169.254 && nmap 192.168.1.9 $(echo evil.example) -rate 1.5",
        );
        assert!(found.contains(&"http://juice-shop:3000".to_string()));
        assert!(found.contains(&"169.254.169.254".to_string()));
        assert!(found.contains(&"192.168.1.9".to_string()));
        assert!(found.contains(&"evil.example".to_string()));
        assert!(!found.contains(&"1.5".to_string()));
    }
}
