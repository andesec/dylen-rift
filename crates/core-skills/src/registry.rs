use std::collections::BTreeMap;
use std::path::Path;

use core_domain::{CapabilityTier, ScopePolicy, LOGIN_HEADER_VAR};
use core_security::ScopeEnforcer;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use thiserror::Error;

#[derive(Debug, Error)]
pub enum SkillError {
    #[error("could not read skills directory '{0}': {1}")]
    Io(String, std::io::Error),
    #[error("invalid skill manifest '{0}': {1}")]
    Manifest(String, String),
    #[error("unknown tool '{0}'")]
    UnknownTool(String),
    #[error("{0}")]
    InvalidTarget(String),
    /// Written for the user and the model.
    #[error("{0}")]
    InvalidOption(String),
    #[error("{0}")]
    Unavailable(String),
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
    pub supports_auth_env: bool,
    pub auth_header_flag: Option<String>,
    /// The tool reads its target from a pipe instead of an argument.
    #[serde(default)]
    pub target_on_stdin: bool,
    /// It asks public websites, so it is useless until the user allows those.
    #[serde(default)]
    pub asks_public_sites: bool,
    /// Some of its checks are about the target's own certificate, so the Gateway shows it that one.
    #[serde(default)]
    pub looks_at_certificates: bool,
    /// How many requests the tool has under way at once when nobody says otherwise. `{threads}` is
    /// never more than that.
    #[serde(default = "one")]
    pub usual_threads: u32,
    /// Arguments of every run, with `{target}`, `{rate}` and `{threads}`. `$RIFT_OUT` is where
    /// results go.
    pub command_args: Vec<String>,
    #[serde(default)]
    pub options: Vec<SkillOption>,
}

fn one() -> u32 {
    1
}

/// One thing about a run that can be chosen. Nothing else can be added to a command, because many
/// flags of these tools can name another target.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all(serialize = "camelCase"))]
pub struct SkillOption {
    pub name: String,
    pub help: String,
    pub kind: OptionKind,
    /// Added when the option is used, with `{value}`.
    #[serde(default)]
    pub args: Vec<String>,
    /// Added when it isn't used and has no default.
    #[serde(default)]
    pub otherwise: Vec<String>,
    #[serde(default)]
    pub default: Option<String>,
    /// For `words`: only these.
    #[serde(default)]
    pub allowed: Vec<String>,
    #[serde(default)]
    pub min: u64,
    #[serde(default)]
    pub max: u64,
    #[serde(default)]
    pub choices: Vec<OptionChoice>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum OptionKind {
    /// `80,443,8000-8100`
    Ports,
    Number,
    /// Names separated by commas.
    Words,
    /// Paths on the target, separated by commas.
    Paths,
    Switch,
    Choice,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all(serialize = "camelCase"))]
pub struct OptionChoice {
    pub value: String,
    pub help: String,
    #[serde(default)]
    pub args: Vec<String>,
    /// When it makes the run riskier than the tool usually is.
    #[serde(default)]
    pub tier: Option<CapabilityTier>,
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
    pub options: Vec<SkillOption>,
    pub playbook_markdown: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct BuiltToolCommand {
    pub tool_id: String,
    pub tier: CapabilityTier,
    /// The target as it is checked against the scope.
    pub target_display: String,
    /// The target as the tool gets it.
    pub target: String,
    pub command: String,
}

/// How to go about a kind of testing. Has no program of its own.
#[derive(Debug, Clone, Deserialize)]
pub struct MethodSkill {
    pub id: String,
    pub name: String,
    #[serde(skip)]
    pub playbook_markdown: String,
}

/// Which of the two kinds a `skill.toml` describes.
#[derive(Deserialize)]
struct SkillKind {
    #[serde(default)]
    kind: Option<String>,
}

#[derive(Default)]
pub struct SkillRegistry {
    skills: BTreeMap<String, (SkillManifest, String)>,
    methods: BTreeMap<String, MethodSkill>,
}

impl SkillRegistry {
    /// Loads every `skills/<tool>/skill.toml` + `SKILL.md` deterministically sorted by id.
    pub fn load_from_dir(skills_dir: &Path) -> Result<Self, SkillError> {
        let (mut skills, mut methods) = (BTreeMap::new(), BTreeMap::new());
        if !skills_dir.exists() {
            return Ok(Self::default());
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
            let unreadable = |e: toml::de::Error| {
                SkillError::Manifest(manifest_path.display().to_string(), e.to_string())
            };
            let playbook_path = dir.join("SKILL.md");
            let playbook_markdown = if playbook_path.is_file() {
                std::fs::read_to_string(&playbook_path).unwrap_or_default()
            } else {
                String::new()
            };
            let kind: SkillKind = toml::from_str(&raw_toml).map_err(unreadable)?;
            if kind.kind.as_deref() == Some("method") {
                let method: MethodSkill = toml::from_str(&raw_toml).map_err(unreadable)?;
                methods.insert(method.id.clone(), MethodSkill { playbook_markdown, ..method });
                continue;
            }
            let manifest: SkillManifest = toml::from_str(&raw_toml).map_err(unreadable)?;
            skills.insert(manifest.id.clone(), (manifest, playbook_markdown));
        }
        Ok(Self { skills, methods })
    }

    /// A skill that explains how to test something, without a tool of its own.
    pub fn method(&self, id: &str) -> Option<&MethodSkill> {
        self.methods.get(id)
    }

    /// The tools.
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
                options: m.options.clone(),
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

    /// Why a tool may not run against `target`, or `None` when it may.
    pub fn refused_target(
        &self,
        tool_id: &str,
        target: &str,
        scope: &ScopePolicy,
    ) -> Option<String> {
        // Looking up a name involves no port, so any port of that host in the scope is enough.
        let only_the_name = self
            .get(tool_id)
            .is_some_and(|skill| skill.target_kind == SkillTargetKind::Domain);
        if only_the_name && ScopeEnforcer::check_dns_host(scope, target) {
            return None;
        }
        // `*.example.com` doesn't cover `example.com`, but asking others for the names below it is
        // about exactly what is in scope, and sends nothing to it.
        let asks_others = self.get(tool_id).is_some_and(|skill| skill.asks_public_sites);
        if asks_others && ScopeEnforcer::check_dns_host(scope, &format!("any-name.{target}")) {
            return None;
        }
        let decision = ScopeEnforcer::check_target(scope, target);
        (!decision.allowed).then_some(decision.reason)
    }

    /// Checks the target against the scope and builds a command line for it. A login never becomes
    /// part of it: the command reads the header from its environment.
    pub fn build_command(
        &self,
        tool_id: &str,
        raw_target: &str,
        options: &BTreeMap<String, Value>,
        scope: &ScopePolicy,
        with_login: bool,
    ) -> Result<BuiltToolCommand, SkillError> {
        let manifest = self
            .get(tool_id)
            .ok_or_else(|| SkillError::UnknownTool(tool_id.to_string()))?;
        let target = normalize_target(manifest.target_kind, raw_target)?;
        let shown = target.replace("FUZZ", "index");
        if let Some(reason) = self.refused_target(tool_id, &shown, scope) {
            return Err(SkillError::ScopeDenied(reason));
        }
        if manifest.asks_public_sites && scope.passive_recon_allowlist.is_empty() {
            return Err(SkillError::Unavailable(format!(
                "{} asks public websites what they know about a domain. Turn on Public lookup sites in Scope & rules to use it.",
                manifest.name
            )));
        }
        if with_login && !manifest.supports_auth_env {
            return Err(SkillError::InvalidOption(format!(
                "{} can't sign in. Run it without a login.",
                manifest.name
            )));
        }
        if let Some(unknown) = options
            .keys()
            .find(|name| !manifest.options.iter().any(|option| option.name == **name))
        {
            let known: Vec<&str> = manifest.options.iter().map(|o| o.name.as_str()).collect();
            return Err(SkillError::InvalidOption(format!(
                "{} has no option {unknown}. It has: {}.",
                manifest.name,
                if known.is_empty() { "none".into() } else { known.join(", ") }
            )));
        }

        let is_nmap = manifest.output_format == SkillOutputFormat::NmapXml;
        let pinned = is_nmap.then(|| split_nmap_host_port(&target)).flatten();
        let host = pinned.as_ref().map_or(target.as_str(), |(host, _)| host);
        let limit = scope.max_requests_per_sec.max(1);
        let rate = limit.to_string();
        // What is under way waits at the Gateway for its turn while the tool's own clock runs. More
        // than this would only wait there until the tool gives up on it.
        let threads = limit.saturating_mul(2).min(manifest.usual_threads.max(2)).to_string();
        let quoted = |arg: &str| {
            if arg.contains("{target}") {
                posix_single_quote(&arg.replace("{target}", host))
            } else if arg.starts_with('$') {
                format!("\"{arg}\"")
            } else {
                arg.replace("{rate}", &rate).replace("{threads}", &threads)
            }
        };

        let mut tier = manifest.default_risk_tier;
        let mut parts = vec![manifest.binary.clone()];
        parts.extend(manifest.command_args.iter().map(|arg| quoted(arg)));
        // Nmap only gets ports that are open. The Gateway finds them, because only it can tell.
        let mut finder = vec!["rift-runner".to_string(), "find-ports".to_string()];
        for option in &manifest.options {
            let given = options.get(&option.name).filter(|value| !value.is_null());
            if let (OptionKind::Ports, Some((_, port))) = (option.kind, &pinned) {
                if given.is_some() {
                    return Err(SkillError::InvalidOption(format!(
                        "The target already names port {port}, so ports can't be given too."
                    )));
                }
                finder.extend(["--ports".to_string(), port.to_string()]);
                continue;
            }
            let value = match given {
                Some(value) => Some(plain(option, value)?),
                None => option.default.clone(),
            };
            let list = if option.kind == OptionKind::Ports { &mut finder } else { &mut parts };
            match value {
                Some(value) => {
                    let (args, raised) = option_args(option, &value, scope, &target)?;
                    tier = raised.map_or(tier, |raised| tier.max(raised));
                    list.extend(args.iter().map(|arg| quoted(arg)));
                }
                None => list.extend(option.otherwise.iter().map(|arg| quoted(arg))),
            }
        }
        if is_nmap {
            finder.extend([posix_single_quote(host), "--".into()]);
            parts.splice(0..0, finder);
        }
        if let (true, Some(flag)) = (with_login, &manifest.auth_header_flag) {
            parts.push(flag.clone());
            parts.push(format!("\"${LOGIN_HEADER_VAR}\""));
        }
        let mut command = parts.join(" ");
        if manifest.target_on_stdin {
            command = format!("echo {} | {command}", posix_single_quote(&target));
        }

        Ok(BuiltToolCommand {
            tool_id: manifest.id.clone(),
            tier,
            target_display: shown,
            target,
            command,
        })
    }
}

/// Brings what someone typed or a model wrote into the form a tool expects.
fn normalize_target(kind: SkillTargetKind, raw: &str) -> Result<String, SkillError> {
    let target = raw.trim().trim_start_matches("*.");
    if target.is_empty() || target.chars().any(|c| c.is_whitespace() || c.is_control()) {
        return Err(SkillError::InvalidTarget(
            "Give one target: a host, a domain, an address range or a URL.".into(),
        ));
    }
    if target.starts_with('-') {
        return Err(SkillError::InvalidTarget("A target can't start with a dash.".into()));
    }
    let without_scheme = target
        .strip_prefix("https://")
        .or_else(|| target.strip_prefix("http://"));
    let bare = without_scheme.unwrap_or(target);
    let as_url = || {
        if without_scheme.is_some() {
            target.to_string()
        } else {
            format!("http://{target}")
        }
    };
    Ok(match kind {
        SkillTargetKind::HostOrUrl => as_url(),
        SkillTargetKind::UrlWithFuzzMarker if target.contains("FUZZ") => {
            let url = as_url();
            let after_host = url.splitn(4, '/').nth(3).unwrap_or_default();
            if url.matches("FUZZ").count() != 1 || !after_host.contains("FUZZ") {
                return Err(SkillError::InvalidTarget(
                    "FUZZ marks the one place that is filled in, and has to come after the host."
                        .into(),
                ));
            }
            url
        }
        SkillTargetKind::UrlWithFuzzMarker => {
            format!("{}/FUZZ", as_url().trim_end_matches('/'))
        }
        SkillTargetKind::HostOrCidr => {
            if target.parse::<ipnet::IpNet>().is_ok() {
                target.to_string()
            } else {
                bare.split('/').next().unwrap_or(bare).to_string()
            }
        }
        SkillTargetKind::Domain => {
            let host = bare.split('/').next().unwrap_or(bare);
            host.split(':').next().unwrap_or(host).to_string()
        }
    })
}

/// An option's value as text, whatever JSON type a model used for it.
fn plain(option: &SkillOption, value: &Value) -> Result<String, SkillError> {
    match value {
        Value::String(text) => Ok(text.trim().to_string()),
        Value::Number(number) => Ok(number.to_string()),
        Value::Bool(on) => Ok(on.to_string()),
        Value::Array(items) => items
            .iter()
            .map(|item| plain(option, item))
            .collect::<Result<Vec<_>, _>>()
            .map(|items| items.join(",")),
        _ => Err(SkillError::InvalidOption(format!(
            "{} needs a plain value.",
            option.name
        ))),
    }
}

/// Checks a value and turns it into arguments. Every kind only lets characters through that mean
/// nothing to a shell.
fn option_args(
    option: &SkillOption,
    value: &str,
    scope: &ScopePolicy,
    target: &str,
) -> Result<(Vec<String>, Option<CapabilityTier>), SkillError> {
    let refuse = |why: String| Err(SkillError::InvalidOption(format!("{}: {why}", option.name)));
    let parts = || value.split(',').map(str::trim);
    let words = |extra: &str| {
        parts().all(|word| {
            !word.is_empty()
                && !word.starts_with('-')
                && word
                    .chars()
                    .all(|c| c.is_ascii_alphanumeric() || extra.contains(c))
        })
    };
    match option.kind {
        OptionKind::Switch => {
            return match value {
                "true" => Ok((option.args.clone(), None)),
                "false" => Ok((Vec::new(), None)),
                _ => refuse("true or false.".into()),
            };
        }
        OptionKind::Choice => {
            return match option.choices.iter().find(|choice| choice.value == value) {
                Some(choice) => Ok((choice.args.clone(), choice.tier)),
                None => {
                    let known: Vec<&str> =
                        option.choices.iter().map(|c| c.value.as_str()).collect();
                    refuse(format!("one of {}.", known.join(", ")))
                }
            };
        }
        OptionKind::Number => {
            if !value
                .parse::<u64>()
                .is_ok_and(|n| (option.min..=option.max).contains(&n))
            {
                return refuse(format!("a number from {} to {}.", option.min, option.max));
            }
        }
        OptionKind::Ports => {
            let port = |text: &str| text.parse::<u16>().is_ok_and(|port| port > 0);
            let fine = parts().all(|part| match part.split_once('-') {
                Some((from, to)) => port(from) && port(to),
                None => port(part),
            });
            if !fine {
                return refuse("ports like 80,443 or 8000-8100.".into());
            }
        }
        OptionKind::Words => {
            if !words("_-.") {
                return refuse("names separated by commas.".into());
            }
            if let Some(unknown) = parts()
                .find(|word| !option.allowed.is_empty() && !option.allowed.iter().any(|a| a == word))
            {
                return refuse(format!(
                    "{unknown} isn't possible. Possible: {}.",
                    option.allowed.join(", ")
                ));
            }
        }
        OptionKind::Paths => {
            if !words("/_-.~") || !parts().all(|path| path.starts_with('/')) {
                return refuse("paths like /login,/api/users.".into());
            }
            let base = target.trim_end_matches('/');
            for path in parts() {
                let decision = ScopeEnforcer::check_target(scope, &format!("{base}{path}"));
                if !decision.allowed {
                    return Err(SkillError::ScopeDenied(decision.reason));
                }
            }
        }
    }
    let value = parts().collect::<Vec<_>>().join(",");
    let args = option.args.iter().map(|arg| arg.replace("{value}", &value)).collect();
    Ok((args, None))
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

/// `results.csv` in a command is a file, not a host. Whatever this gets wrong, the container's
/// firewall still decides by address.
const FILE_ENDINGS: [&str; 24] = [
    "txt", "json", "jsonl", "xml", "yaml", "yml", "csv", "log", "html", "htm", "js", "css", "php",
    "sh", "py", "conf", "pcap", "gz", "tar", "sql", "key", "pem", "out", "tmp",
];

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
        if tok.is_empty() || tok.starts_with(['-', '$', '/', '.']) {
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
            && !cleaned
                .rsplit_once('.')
                .is_some_and(|(_, ending)| FILE_ENDINGS.contains(&ending))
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
    use serde_json::json;

    #[test]
    fn posix_quoting_blocks_shell_metacharacter_escape() {
        let quoted = posix_single_quote("api.test'; id; echo '");
        assert_eq!(quoted, "'api.test'\\''; id; echo '\\'''");
    }

    /// The tools as they ship, because their files decide what a command can become.
    fn shipped() -> SkillRegistry {
        SkillRegistry::load_from_dir(&Path::new(env!("CARGO_MANIFEST_DIR")).join("../../skills"))
            .expect("the shipped tools load")
    }

    fn lab() -> ScopePolicy {
        ScopePolicy {
            allowed_targets: vec!["juice-shop:3000".into(), "*.shop.example".into()],
            excluded_targets: vec!["/admin/delete/*".into()],
            ..ScopePolicy::default()
        }
    }

    fn build(
        tool: &str,
        target: &str,
        options: serde_json::Value,
    ) -> Result<BuiltToolCommand, SkillError> {
        let options = serde_json::from_value(options).unwrap();
        shipped().build_command(tool, target, &options, &lab(), false)
    }

    #[test]
    fn commands_stay_in_scope_and_never_contain_a_login() {
        let none = BTreeMap::new();
        let tools = shipped();
        for tool in tools.list() {
            let outside = tools.build_command(&tool.id, "evil.example", &none, &lab(), false);
            assert!(matches!(outside, Err(SkillError::ScopeDenied(_))), "{}", tool.id);
        }
        let signed_in = tools
            .build_command("httpx", "juice-shop:3000", &none, &lab(), true)
            .unwrap();
        assert!(signed_in.command.contains("\"$RIFT_AUTH_HEADER\""));
        assert!(matches!(
            tools.build_command("nmap", "juice-shop:3000", &none, &lab(), true),
            Err(SkillError::InvalidOption(_))
        ));
    }

    #[test]
    fn nmap_scans_exactly_the_port_a_target_names() {
        let built = build("nmap", "http://juice-shop:3000/", json!({})).unwrap();
        assert!(built.command.contains("find-ports --ports 3000 'juice-shop' -- nmap "));
        assert!(!built.command.contains("--top-ports"));
        assert!(matches!(
            build("nmap", "juice-shop:8080", json!({})),
            Err(SkillError::ScopeDenied(_))
        ));
        assert!(build("nmap", "juice-shop:3000", json!({ "ports": "1-65535" })).is_err());
    }

    #[test]
    fn options_cannot_add_a_target_or_a_second_command() {
        let host = "www.shop.example";
        let bad = [
            ("nmap", json!({ "ports": "80 evil.example" })),
            ("nmap", json!({ "ports": "80;curl evil.example" })),
            ("nmap", json!({ "scripts": "../evil" })),
            ("nmap", json!({ "iL": "/etc/hosts" })),
            ("httpx", json!({ "paths": "@evil.example" })),
            ("httpx", json!({ "paths": "/a -u http://evil.example" })),
            ("httpx", json!({ "paths": "/$(id)" })),
            ("httpx", json!({ "paths": "/admin/delete/1" })),
            ("nuclei", json!({ "tags": "cve,-u,evil.example" })),
            ("nuclei", json!({ "severity": "high -u evil.example" })),
            ("ffuf", json!({ "wordlist": "/etc/passwd" })),
            ("ffuf", json!({ "extensions": ".php -x http://evil.example" })),
        ];
        for (tool, options) in bad {
            assert!(build(tool, host, options.clone()).is_err(), "{tool} {options}");
        }
        for target in ["www.shop.example;id", "-iL", "a b"] {
            let built = build("httpx", target, json!({}));
            assert!(built.is_err(), "{target}");
        }
    }

    #[test]
    fn subfinder_asks_about_a_wildcard_only_when_allowed_to() {
        let mut scope = lab();
        let ask = |scope: &ScopePolicy, domain: &str| {
            shipped().build_command("subfinder", domain, &BTreeMap::new(), scope, false)
        };
        assert!(matches!(ask(&scope, "*.shop.example"), Err(SkillError::Unavailable(_))));
        scope.passive_recon_allowlist = vec!["crt.sh".into()];
        assert!(ask(&scope, "*.shop.example").unwrap().command.contains("'shop.example'"));
        assert!(matches!(ask(&scope, "example"), Err(SkillError::ScopeDenied(_))));
        assert!(matches!(ask(&scope, "crt.sh"), Err(SkillError::ScopeDenied(_))));
    }

    #[test]
    fn riskier_choices_are_noticed() {
        let host = "www.shop.example";
        let vuln = build("nmap", host, json!({ "scripts": "vuln" })).unwrap();
        assert_eq!(vuln.tier, CapabilityTier::Tier3HighImpact);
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
        assert!(extract_command_targets("sort results.csv | tee sorted.csv").is_empty());
    }
}
