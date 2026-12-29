use std::net::{IpAddr, Ipv4Addr, Ipv6Addr};

use chrono::Utc;
use core_domain::{ScopePolicy, MINUTES_PER_DAY};
use ipnet::IpNet;
use thiserror::Error;

#[derive(Debug, Error, PartialEq, Eq)]
pub enum ScopeValidationError {
    #[error("at least one allowed target is required so scope fails closed")]
    EmptyAllowedTargets,
    #[error("wildcard-only target '{0}' is too broad; specify a concrete domain or CIDR")]
    OverbroadTarget(String),
    #[error("invalid target syntax: '{0}'")]
    InvalidTarget(String),
    #[error("testing hours need a start and an end that differ")]
    InvalidTestingHours,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ScopeDecision {
    pub allowed: bool,
    pub reason: String,
}

impl ScopeDecision {
    pub fn allow(reason: impl Into<String>) -> Self {
        Self {
            allowed: true,
            reason: reason.into(),
        }
    }

    pub fn deny(reason: impl Into<String>) -> Self {
        Self {
            allowed: false,
            reason: reason.into(),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
struct ParsedTarget {
    host: String,
    ip: Option<IpAddr>,
    port: Option<u16>,
    /// As it was written, without the query. `path_readings` says what a server may make of it.
    path: Option<String>,
}

#[derive(Debug, Clone)]
enum TargetRule {
    ExactDomain(String),
    WildcardDomain(String), // suffix without leading "*.", e.g. "staging.acme.test"
    ExactHostPort(String, u16),
    ExactIp(IpAddr),
    ExactIpPort(IpAddr, u16),
    Cidr(IpNet),
    PathPrefix(String), // only valid in excluded_targets
}

pub fn validate_scope_policy(policy: &ScopePolicy) -> Result<(), ScopeValidationError> {
    if policy.allowed_targets.is_empty() {
        return Err(ScopeValidationError::EmptyAllowedTargets);
    }
    let hours = &policy.testing_hours;
    if hours.enabled
        && (hours.start_minute_utc >= MINUTES_PER_DAY
            || hours.end_minute_utc >= MINUTES_PER_DAY
            || hours.start_minute_utc == hours.end_minute_utc)
    {
        return Err(ScopeValidationError::InvalidTestingHours);
    }
    for raw in &policy.allowed_targets {
        let trimmed = raw.trim();
        if trimmed.is_empty() || trimmed == "*" || trimmed == "*.*" || trimmed == "0.0.0.0/0" || trimmed == "::/0" {
            return Err(ScopeValidationError::OverbroadTarget(raw.clone()));
        }
        match parse_rule(trimmed, false) {
            Some(_) => {}
            None => return Err(ScopeValidationError::InvalidTarget(raw.clone())),
        }
    }
    for raw in &policy.excluded_targets {
        let trimmed = raw.trim();
        if trimmed.is_empty() {
            return Err(ScopeValidationError::InvalidTarget(raw.clone()));
        }
        if parse_rule(trimmed, true).is_none() {
            return Err(ScopeValidationError::InvalidTarget(raw.clone()));
        }
    }
    Ok(())
}

/// Deterministic, fail-closed Scope Policy enforcer.
pub struct ScopeEnforcer;

impl ScopeEnforcer {
    /// Checks a target URL, domain, IP, `host:port`, or `IP:port`. Testing hours aren't part of it:
    /// outside them an action waits, while a target outside the scope is never allowed.
    pub fn check_target(policy: &ScopePolicy, raw_target: &str) -> ScopeDecision {
        if policy.allowed_targets.is_empty() {
            return ScopeDecision::deny("Scope has no allowed targets (default deny)");
        }
        let Some(parsed) = parse_target(raw_target) else {
            return ScopeDecision::deny(format!("'{raw_target}' isn't an address Rift can check"));
        };

        // 1. Exclusions always take precedence over allowed targets.
        for raw_ex in &policy.excluded_targets {
            let Some(rule) = parse_rule(raw_ex.trim(), true) else {
                return ScopeDecision::deny(format!(
                    "Malformed exclusion rule '{raw_ex}' (fail-closed)"
                ));
            };
            if rule_matches_target(&rule, &parsed) {
                return ScopeDecision::deny(format!("Matches excluded rule '{raw_ex}'"));
            }
        }

        // 2. Check allowed targets. Public lookup sites can be reached but are never a target.
        let mut matched_rule: Option<TargetRule> = None;
        for raw_allow in &policy.allowed_targets {
            if let Some(rule) = parse_rule(raw_allow.trim(), false) {
                if rule_matches_target(&rule, &parsed) {
                    matched_rule = Some(rule);
                    break;
                }
            }
        }

        let Some(matched) = matched_rule else {
            return ScopeDecision::deny(format!(
                "Host '{}' is outside allowed targets",
                parsed.host
            ));
        };

        // 3. Reject restricted/private/loopback/cloud-metadata IPs unless explicitly matched
        // by an IP, IP:port, or CIDR rule.
        if let Some(ip) = parsed.ip {
            if is_restricted_ip(ip) && !rule_explicitly_authorizes_ip(&matched, ip, parsed.port) {
                return ScopeDecision::deny(format!(
                    "Private, loopback, or cloud-metadata IP {ip} is blocked by default"
                ));
            }
        }

        ScopeDecision::allow(format!("In scope for '{}'", parsed.host))
    }

    /// Validates a resolved IP address (anti-DNS-rebinding check for container DNS & proxy).
    /// Blocks private, loopback, link-local, and cloud-metadata IPs unless explicitly
    /// listed in `policy.allowed_targets` as an IP, IP:port, or CIDR.
    pub fn check_resolved_ip(
        policy: &ScopePolicy,
        ip: IpAddr,
        port: Option<u16>,
    ) -> ScopeDecision {
        let canonical = canonicalize_ip(ip);

        // First check explicit IP/CIDR exclusions.
        for raw_ex in &policy.excluded_targets {
            if let Some(rule) = parse_rule(raw_ex.trim(), true) {
                if rule_matches_ip(&rule, canonical, port) {
                    return ScopeDecision::deny(format!(
                        "Resolved IP {canonical} matches excluded rule '{raw_ex}'"
                    ));
                }
            }
        }

        if is_restricted_ip(canonical) {
            for raw_allow in &policy.allowed_targets {
                if let Some(rule) = parse_rule(raw_allow.trim(), false) {
                    if rule_explicitly_authorizes_ip(&rule, canonical, port) {
                        return ScopeDecision::allow(format!(
                            "Explicitly scoped internal/lab IP {canonical}"
                        ));
                    }
                }
            }
            return ScopeDecision::deny(format!(
                "Resolved IP {canonical} is private, loopback, or cloud metadata (blocked)"
            ));
        }

        ScopeDecision::allow(format!("Public resolved IP {canonical} permitted"))
    }

    /// Validates a resolved IP address strictly during DNS lookup (where no transport port
    /// exists yet), allowing exact `IP:port` lab pins to resolve while leaving
    /// `check_resolved_ip(policy, ip, port)` strictly port-enforced.
    pub fn check_resolved_ip_for_dns(policy: &ScopePolicy, ip: IpAddr) -> ScopeDecision {
        let canonical = canonicalize_ip(ip);

        for raw_ex in &policy.excluded_targets {
            if let Some(rule) = parse_rule(raw_ex.trim(), true) {
                if rule_matches_ip_for_dns(&rule, canonical) {
                    return ScopeDecision::deny(format!(
                        "Resolved IP {canonical} matches excluded rule '{raw_ex}'"
                    ));
                }
            }
        }

        if is_restricted_ip(canonical) {
            for raw_allow in &policy.allowed_targets {
                if let Some(rule) = parse_rule(raw_allow.trim(), false) {
                    if rule_explicitly_authorizes_ip_for_dns(&rule, canonical) {
                        return ScopeDecision::allow(format!(
                            "Explicitly scoped internal/lab IP {canonical} (port enforced at firewall)"
                        ));
                    }
                }
            }
            return ScopeDecision::deny(format!(
                "Resolved IP {canonical} is private, loopback, or cloud metadata (blocked)"
            ));
        }

        ScopeDecision::allow(format!("Public resolved IP {canonical} permitted"))
    }

    /// Whether some address on this host is a target, whatever the port.
    pub fn check_dns_host(policy: &ScopePolicy, host: &str) -> bool {
        let Some(parsed) = parse_target(host) else {
            return false;
        };
        let matches = |raw: &String, excluded: bool| {
            parse_rule(raw.trim(), excluded)
                .is_some_and(|rule| rule_matches_host_only(&rule, &parsed))
        };
        policy.allowed_targets.iter().any(|raw| matches(raw, false))
            && !policy.excluded_targets.iter().any(|raw| matches(raw, true))
    }

    /// The exclusion a path falls under, however it is written.
    pub fn excluded_path(policy: &ScopePolicy, path: &str) -> Option<String> {
        policy
            .excluded_targets
            .iter()
            .map(|rule| rule.trim())
            .find(|rule| rule.starts_with('/') && path_matches_exclusion(rule, path))
            .map(str::to_string)
    }

    /// Checks one web request to a named host. Public lookup sites can be asked, too. Without a path
    /// it says whether anything may be asked there.
    pub fn check_request(policy: &ScopePolicy, host: &str, port: u16, path: &str) -> ScopeDecision {
        let host = if host.contains(':') { format!("[{host}]") } else { host.to_string() };
        let url = format!("http://{host}:{port}{path}");
        let decision = Self::check_target(policy, &url);
        if decision.allowed || !matches!(port, 80 | 443) {
            return decision;
        }
        let excluded = parse_target(&url).is_none_or(|target| {
            policy.excluded_targets.iter().any(|raw| {
                parse_rule(raw.trim(), true).is_none_or(|rule| rule_matches_target(&rule, &target))
            })
        });
        if !excluded && is_lookup_site(policy, &host) {
            return ScopeDecision::allow(format!("'{host}' is a public lookup site"));
        }
        decision
    }

    /// Checks whether a port of a host may be tried, at the address it has. Being reachable isn't
    /// enough: the scope has to name the host itself.
    pub fn check_port(policy: &ScopePolicy, host: &str, ip: IpAddr, port: u16) -> ScopeDecision {
        let host = if host.contains(':') { format!("[{host}]") } else { host.to_string() };
        let named = Self::check_target(policy, &format!("{host}:{port}"));
        if named.allowed {
            Self::check_resolved_ip(policy, ip, Some(port))
        } else {
            named
        }
    }

    /// Checks a connection made to a bare address. The firewall let it through because the address
    /// is in scope or belongs to a name that is; which name isn't known here.
    pub fn check_connection(policy: &ScopePolicy, ip: IpAddr, port: u16) -> ScopeDecision {
        let resolved = Self::check_resolved_ip(policy, ip, Some(port));
        if !resolved.allowed {
            return resolved;
        }
        let ip = canonicalize_ip(ip);
        let covers = |raw: &String| match parse_rule(raw.trim(), false) {
            Some(TargetRule::ExactDomain(_) | TargetRule::WildcardDomain(_)) => true,
            Some(TargetRule::ExactHostPort(_, wanted)) => wanted == port,
            Some(TargetRule::PathPrefix(_)) | None => false,
            Some(rule) => rule_matches_ip(&rule, ip, Some(port)),
        };
        // Public lookup sites are only there to be asked over the web.
        let covered = policy.allowed_targets.iter().any(covers)
            || (matches!(port, 80 | 443) && policy.passive_recon_allowlist.iter().any(covers));
        if covered {
            ScopeDecision::allow(format!("{ip} may be reached on port {port}"))
        } else {
            ScopeDecision::deny(format!("{ip} on port {port} is outside allowed targets"))
        }
    }

    /// Whether the scope names this host, as a target or as a public lookup site.
    pub fn knows_host(policy: &ScopePolicy, host: &str) -> bool {
        Self::check_dns_host(policy, host) || is_lookup_site(policy, host)
    }

    /// Checks the name a request asks for. Many sites can share one address, and the name decides
    /// which of them answers, so an address in scope isn't enough. `connected` is the host the
    /// connection was made to.
    pub fn check_host_name(policy: &ScopePolicy, name: &str, connected: &str) -> ScopeDecision {
        let (Some(asked), Some(connected)) = (parse_target(name), parse_target(connected)) else {
            return ScopeDecision::deny(format!("'{name}' isn't a host name Rift can check"));
        };
        let excluded = policy.excluded_targets.iter().any(|raw| {
            parse_rule(raw.trim(), true).is_some_and(|rule| rule_matches_host_only(&rule, &asked))
        });
        if excluded {
            return ScopeDecision::deny(format!("Host '{}' is excluded", asked.host));
        }
        // Set aside for testing and documentation, so no such name belongs to anyone.
        let nobodys = ["test", "example", "invalid"]
            .iter()
            .any(|ending| asked.host.rsplit('.').next() == Some(*ending));
        if asked.host == connected.host
            || (asked.ip.is_some() && asked.ip == connected.ip)
            || nobodys
            || Self::knows_host(policy, &asked.host)
        {
            return ScopeDecision::allow(format!("'{}' may be asked for", asked.host));
        }
        ScopeDecision::deny(format!(
            "Host '{}' is outside allowed targets, and could be someone else's site on the same server",
            asked.host
        ))
    }

    /// Checks a domain name strictly for DNS resolution (no path or port component).
    /// Matches both bare domain rules and port-pinned `host:port` rules (port is enforced
    /// at the container firewall and pre-flight URL checks).
    pub fn check_dns_domain(policy: &ScopePolicy, domain: &str) -> ScopeDecision {
        let trimmed = domain.trim().trim_end_matches('.').to_ascii_lowercase();
        if trimmed.is_empty() || trimmed.contains('/') || trimmed.contains(char::is_whitespace) {
            return ScopeDecision::deny("Invalid DNS domain (fail-closed)");
        }
        if policy.allowed_targets.is_empty() {
            return ScopeDecision::deny("Scope has no allowed targets (default deny)");
        }
        if !policy.testing_hours.is_open(Utc::now()) {
            return ScopeDecision::deny(format!(
                "Outside the testing hours ({})",
                policy.testing_hours.describe()
            ));
        }
        let Some(parsed) = parse_target(&trimmed) else {
            return ScopeDecision::deny("DNS domain could not be parsed cleanly (fail-closed)");
        };
        for raw_ex in &policy.excluded_targets {
            if let Some(rule) = parse_rule(raw_ex.trim(), true) {
                if rule_matches_host_only(&rule, &parsed) {
                    return ScopeDecision::deny(format!("Matches excluded rule '{raw_ex}'"));
                }
            }
        }
        for raw_allow in policy
            .allowed_targets
            .iter()
            .chain(policy.passive_recon_allowlist.iter())
        {
            if let Some(rule) = parse_rule(raw_allow.trim(), false) {
                if rule_matches_host_only(&rule, &parsed) {
                    return ScopeDecision::allow(format!("In scope for DNS lookup '{}'", parsed.host));
                }
            }
        }
        ScopeDecision::deny(format!("Host '{}' is outside allowed targets", parsed.host))
    }
}

fn is_lookup_site(policy: &ScopePolicy, host: &str) -> bool {
    parse_target(host).is_some_and(|target| {
        policy.passive_recon_allowlist.iter().any(|raw| {
            parse_rule(raw.trim(), false).is_some_and(|rule| rule_matches_host_only(&rule, &target))
        })
    })
}

pub fn is_restricted_ip(ip: IpAddr) -> bool {
    match canonicalize_ip(ip) {
        IpAddr::V4(v4) => is_restricted_v4(v4),
        IpAddr::V6(v6) => is_restricted_v6(v6),
    }
}

fn canonicalize_ip(ip: IpAddr) -> IpAddr {
    match ip {
        IpAddr::V6(v6) => {
            if let Some(mapped) = v6.to_ipv4_mapped() {
                IpAddr::V4(mapped)
            } else {
                IpAddr::V6(v6)
            }
        }
        other => other,
    }
}

fn is_restricted_v4(v4: Ipv4Addr) -> bool {
    let octets = v4.octets();
    v4.is_loopback()                                    // 127.0.0.0/8
        || v4.is_private()                              // 10/8, 172.16/12, 192.168/16
        || v4.is_link_local()                           // 169.254.0.0/16 (includes AWS/GCP/Azure 169.254.169.254)
        || v4.is_unspecified()                          // 0.0.0.0
        || v4.is_broadcast()                            // 255.255.255.255
        || v4.is_multicast()                            // 224.0.0.0/4
        || octets[0] == 0                               // 0.0.0.0/8
        || (octets[0] == 100 && (octets[1] & 0b1100_0000) == 64) // 100.64.0.0/10 CGNAT / Tailscale
        || (octets[0] == 192 && octets[1] == 0 && octets[2] == 0) // 192.0.0.0/24 IETF protocol
}

fn is_restricted_v6(v6: Ipv6Addr) -> bool {
    let seg0 = v6.segments()[0];
    v6.is_loopback()                     // ::1
        || v6.is_unspecified()           // ::
        || v6.is_multicast()             // ff00::/8
        || (seg0 & 0xfe00) == 0xfc00     // fc00::/7 Unique Local (ULA)
        || (seg0 & 0xffc0) == 0xfe80     // fe80::/10 Link-Local
}

/// Decoding a path more often than this only makes sense to hide something.
const MAX_DECODES: usize = 8;

/// Every way a server could read a path, because servers differ: `/%61dmin`, `/x/../admin`,
/// `/admin;v=1`, `//Admin.` and `\\admin` can all lead to `/admin`. `None` when it is written in a
/// way whose meaning can't be known, such as a broken or overlong encoding.
fn path_readings(raw: &str) -> Option<Vec<String>> {
    let mut path = raw.split(['?', '#']).next().unwrap_or(raw).to_string();
    let mut readings = Vec::new();
    for round in 0..=MAX_DECODES {
        for follow_dots in [true, false] {
            let reading = read_segments(&path, follow_dots);
            if !readings.contains(&reading) {
                readings.push(reading);
            }
        }
        let decoded = percent_decode(&path, round == 0)?;
        if decoded == path {
            return Some(readings);
        }
        path = decoded;
    }
    None
}

/// The one plain reading of a path the user wrote in a rule.
fn plain_path(raw: &str) -> String {
    read_segments(&fully_decoded(raw), true)
}

fn fully_decoded(raw: &str) -> String {
    let mut path = raw.to_string();
    while let Some(decoded) = percent_decode(&path, false).filter(|decoded| *decoded != path) {
        path = decoded;
    }
    path
}

/// Undoes one layer of percent-encoding. `None` for a zero byte, an overlong character, the old
/// `%u0061` form and, when `strict`, a `%` that encodes nothing.
fn percent_decode(text: &str, strict: bool) -> Option<String> {
    let bytes = text.as_bytes();
    let hex = |at: usize| bytes.get(at).and_then(|byte| (*byte as char).to_digit(16));
    let mut out = Vec::with_capacity(bytes.len());
    let mut at = 0;
    while at < bytes.len() {
        if bytes[at] != b'%' {
            out.push(bytes[at]);
            at += 1;
        } else if let (Some(high), Some(low)) = (hex(at + 1), hex(at + 2)) {
            let byte = (high * 16 + low) as u8;
            if matches!(byte, 0 | 0xC0 | 0xC1) {
                return None;
            }
            out.push(byte);
            at += 3;
        } else if strict || matches!(bytes.get(at + 1), Some(b'u' | b'U')) {
            return None;
        } else {
            out.push(b'%');
            at += 1;
        }
    }
    // Older sites encode in Latin-1, where every byte is a character.
    Some(String::from_utf8(out).unwrap_or_else(|err| {
        err.into_bytes().into_iter().map(char::from).collect()
    }))
}

/// A path as its folders, without what servers ignore: case, empty parts, `;` parameters, and the
/// dots and spaces Windows drops at the end of a name. Not every server follows `..`.
fn read_segments(path: &str, follow_dots: bool) -> String {
    let path = path.to_lowercase().replace('\\', "/");
    let mut stack: Vec<&str> = Vec::new();
    for segment in path.split('/') {
        let segment = segment.split(';').next().unwrap_or_default().trim_end();
        match segment {
            "" | "." => {}
            ".." if follow_dots => {
                stack.pop();
            }
            ".." => stack.push(segment),
            name => {
                let name = name.trim_end_matches(|c: char| c == '.' || c.is_whitespace());
                if !name.is_empty() {
                    stack.push(name);
                }
            }
        }
    }
    format!("/{}", stack.join("/"))
}

fn parse_target(raw: &str) -> Option<ParsedTarget> {
    let trimmed = raw.trim();
    if trimmed.is_empty() || trimmed.chars().any(char::is_whitespace) {
        return None;
    }

    let (rest, default_port) = if let Some(after) = trimmed.strip_prefix("https://") {
        (after, Some(443))
    } else if let Some(after) = trimmed.strip_prefix("http://") {
        (after, Some(80))
    } else if let Some(after) = trimmed.strip_prefix("wss://") {
        (after, Some(443))
    } else if let Some(after) = trimmed.strip_prefix("ws://") {
        (after, Some(80))
    } else if trimmed.contains("://") {
        // Unknown scheme: strip scheme conservatively without guessing port.
        let (_, after) = trimmed.split_once("://")?;
        (after, None)
    } else {
        (trimmed, None)
    };

    let (authority, path) = match rest.find(&['/', '?', '#'][..]) {
        Some(idx) => {
            let (a, p) = rest.split_at(idx);
            let path = p.split(['?', '#']).next().filter(|path| !path.is_empty());
            (a, Some(path.unwrap_or("/").to_string()))
        }
        None => (rest, None),
    };

    // Strip optional userinfo (`user:pass@host`) if present.
    let host_port = authority.rsplit_once('@').map(|(_, h)| h).unwrap_or(authority);
    if host_port.is_empty() {
        return None;
    }

    let (host_raw, explicit_port) = split_host_and_port(host_port)?;
    let host = host_raw.trim_end_matches('.').to_ascii_lowercase();
    if host.is_empty() {
        return None;
    }

    let ip = host.parse::<IpAddr>().ok().map(canonicalize_ip);
    if ip.is_none() && !is_valid_hostname(&host) {
        return None;
    }

    Some(ParsedTarget {
        host,
        ip,
        port: explicit_port.or(default_port),
        path,
    })
}

fn split_host_and_port(input: &str) -> Option<(&str, Option<u16>)> {
    if let Some(after_open) = input.strip_prefix('[') {
        let (addr, rest) = after_open.split_once(']')?;
        if rest.is_empty() {
            return Some((addr, None));
        }
        let port_str = rest.strip_prefix(':')?;
        let port = port_str.parse::<u16>().ok()?;
        return Some((addr, Some(port)));
    }

    // Plain IPv6 literal without brackets has multiple colons and no port.
    if input.matches(':').count() > 1 {
        return Some((input, None));
    }

    if let Some((host, port_str)) = input.rsplit_once(':') {
        let port = port_str.parse::<u16>().ok()?;
        return Some((host, Some(port)));
    }

    Some((input, None))
}

fn is_valid_hostname(host: &str) -> bool {
    if host.is_empty() || host.len() > 253 {
        return false;
    }
    host.split('.').all(|label| {
        !label.is_empty()
            && label.len() <= 63
            && !label.starts_with('-')
            && !label.ends_with('-')
            && label
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
    })
}

fn parse_rule(raw: &str, allow_path_rule: bool) -> Option<TargetRule> {
    if raw.is_empty() || raw.chars().any(char::is_whitespace) {
        return None;
    }

    if raw.starts_with('/') {
        if !allow_path_rule {
            return None;
        }
        return Some(TargetRule::PathPrefix(raw.to_string()));
    }

    if let Ok(net) = raw.parse::<IpNet>() {
        return Some(TargetRule::Cidr(net));
    }

    if let Some(suffix) = raw.strip_prefix("*.") {
        let clean = suffix.trim_end_matches('.').to_ascii_lowercase();
        if !is_valid_hostname(&clean) || !clean.contains('.') {
            return None;
        }
        return Some(TargetRule::WildcardDomain(clean));
    }

    // Strip optional http(s):// if user pasted a full URL into allowed targets.
    let stripped = raw
        .strip_prefix("https://")
        .or_else(|| raw.strip_prefix("http://"))
        .unwrap_or(raw);
    let authority = stripped.split('/').next().unwrap_or(stripped);

    let (host_raw, port) = split_host_and_port(authority)?;
    let host = host_raw.trim_end_matches('.').to_ascii_lowercase();
    if let Ok(ip) = host.parse::<IpAddr>() {
        let canonical = canonicalize_ip(ip);
        return match port {
            Some(p) => Some(TargetRule::ExactIpPort(canonical, p)),
            None => Some(TargetRule::ExactIp(canonical)),
        };
    }

    if !is_valid_hostname(&host) {
        return None;
    }

    match port {
        Some(p) => Some(TargetRule::ExactHostPort(host, p)),
        None => Some(TargetRule::ExactDomain(host)),
    }
}

fn rule_matches_target(rule: &TargetRule, target: &ParsedTarget) -> bool {
    match rule {
        TargetRule::ExactDomain(domain) => target.host == *domain,
        TargetRule::WildcardDomain(suffix) => {
            target.host.len() > suffix.len() + 1
                && target.host.ends_with(suffix.as_str())
                && target.host.as_bytes()[target.host.len() - suffix.len() - 1] == b'.'
        }
        TargetRule::ExactHostPort(host, port) => {
            target.host == *host && target.port == Some(*port)
        }
        TargetRule::ExactIp(ip) => target.ip == Some(*ip),
        TargetRule::ExactIpPort(ip, port) => target.ip == Some(*ip) && target.port == Some(*port),
        TargetRule::Cidr(net) => target.ip.map(|ip| net.contains(&ip)).unwrap_or(false),
        TargetRule::PathPrefix(pattern) => {
            let Some(ref path) = target.path else {
                return false;
            };
            path_matches_exclusion(pattern, path)
        }
    }
}

fn rule_matches_host_only(rule: &TargetRule, target: &ParsedTarget) -> bool {
    match rule {
        TargetRule::ExactHostPort(host, _) => target.host == *host,
        TargetRule::ExactIpPort(ip, _) => target.ip == Some(*ip),
        other => rule_matches_target(other, target),
    }
}

fn rule_matches_ip(rule: &TargetRule, ip: IpAddr, port: Option<u16>) -> bool {
    match rule {
        TargetRule::ExactIp(r_ip) => *r_ip == ip,
        TargetRule::ExactIpPort(r_ip, r_port) => *r_ip == ip && port == Some(*r_port),
        TargetRule::Cidr(net) => net.contains(&ip),
        _ => false,
    }
}

fn rule_matches_ip_for_dns(rule: &TargetRule, ip: IpAddr) -> bool {
    match rule {
        TargetRule::ExactIp(r_ip) | TargetRule::ExactIpPort(r_ip, _) => *r_ip == ip,
        TargetRule::Cidr(net) => net.contains(&ip),
        _ => false,
    }
}

fn rule_explicitly_authorizes_ip(rule: &TargetRule, ip: IpAddr, port: Option<u16>) -> bool {
    match rule {
        TargetRule::ExactIp(r_ip) => *r_ip == ip,
        TargetRule::ExactIpPort(r_ip, r_port) => *r_ip == ip && port == Some(*r_port),
        TargetRule::Cidr(net) => net.contains(&ip),
        _ => false,
    }
}

fn rule_explicitly_authorizes_ip_for_dns(rule: &TargetRule, ip: IpAddr) -> bool {
    match rule {
        TargetRule::ExactIp(r_ip) | TargetRule::ExactIpPort(r_ip, _) => *r_ip == ip,
        TargetRule::Cidr(net) => net.contains(&ip),
        _ => false,
    }
}

/// `*` stands for anything, and `/folder/*` includes the folder itself. A path that can't be read
/// for certain counts as excluded.
fn path_matches_exclusion(pattern: &str, raw_path: &str) -> bool {
    let Some(readings) = path_readings(raw_path) else {
        return true;
    };
    let folder = pattern.strip_suffix("/*").map(plain_path);
    let mut pieces = pattern.split('*');
    let start = plain_path(pieces.next().unwrap_or_default());
    // Reading a piece drops the slash at its end, which `/a/*/b` needs.
    let written = pattern.split('*').next().unwrap_or_default();
    let start = if pattern.contains('*') && written.ends_with('/') && start != "/" {
        format!("{start}/")
    } else {
        start
    };
    let rest: Vec<String> = pieces.map(|piece| fully_decoded(piece).to_lowercase()).collect();
    readings.iter().any(|path| {
        if folder.as_ref() == Some(path) {
            return true;
        }
        let Some((last, middle)) = rest.split_last() else {
            return *path == start;
        };
        let Some(mut left) = path.strip_prefix(start.as_str()) else {
            return false;
        };
        for piece in middle {
            let Some(at) = left.find(piece.as_str()) else {
                return false;
            };
            left = &left[at + piece.len()..];
        }
        left.ends_with(last.trim_end_matches('/'))
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use chrono::TimeZone;
    use core_domain::TestingHours;

    fn sample_policy() -> ScopePolicy {
        ScopePolicy {
            allowed_targets: vec![
                "*.staging.acme.test".into(),
                "10.10.14.0/24".into(),
                "127.0.0.1:3000".into(),
            ],
            excluded_targets: vec!["payments.staging.acme.test".into(), "/admin/delete/*".into()],
            ..ScopePolicy::default()
        }
    }

    #[test]
    fn wildcard_subdomain_and_exclusion_precedence() {
        let policy = sample_policy();
        assert!(ScopeEnforcer::check_target(&policy, "https://api.staging.acme.test/orders").allowed);
        assert!(!ScopeEnforcer::check_target(&policy, "https://staging.acme.test").allowed);
        assert!(!ScopeEnforcer::check_target(&policy, "https://evil-staging.acme.test").allowed);
        assert!(!ScopeEnforcer::check_target(&policy, "https://payments.staging.acme.test/pay").allowed);
    }

    #[test]
    fn path_exclusion_blocks_traversal_tricks() {
        let policy = sample_policy();
        assert!(!ScopeEnforcer::check_target(&policy, "https://api.staging.acme.test/admin/delete/42").allowed);
        assert!(
            !ScopeEnforcer::check_target(
                &policy,
                "https://api.staging.acme.test/admin/safe/../delete/42"
            )
            .allowed
        );
        assert!(ScopeEnforcer::check_target(&policy, "https://api.staging.acme.test/admin/users").allowed);
    }

    #[test]
    fn private_loopback_and_cloud_metadata_ips_blocked_unless_explicit() {
        let policy = sample_policy();
        // Cloud metadata & unrelated loopback ports must be denied.
        assert!(!ScopeEnforcer::check_resolved_ip(&policy, "169.254.169.254".parse().unwrap(), Some(80)).allowed);
        assert!(!ScopeEnforcer::check_resolved_ip(&policy, "::ffff:169.254.169.254".parse().unwrap(), Some(80)).allowed);
        assert!(!ScopeEnforcer::check_resolved_ip(&policy, "127.0.0.1".parse().unwrap(), Some(8080)).allowed);
        assert!(!ScopeEnforcer::check_resolved_ip(&policy, "::1".parse().unwrap(), Some(3000)).allowed);
        assert!(!ScopeEnforcer::check_resolved_ip(&policy, "192.168.1.1".parse().unwrap(), None).allowed);

        // Explicitly scoped lab port & CIDR are allowed.
        assert!(ScopeEnforcer::check_resolved_ip(&policy, "127.0.0.1".parse().unwrap(), Some(3000)).allowed);
        assert!(ScopeEnforcer::check_resolved_ip(&policy, "10.10.14.22".parse().unwrap(), Some(443)).allowed);
    }

    #[test]
    fn dns_lookup_permits_port_pinned_practice_lab_without_loosening_port_checks() {
        let policy = ScopePolicy {
            allowed_targets: vec!["juice-shop:3000".into(), "172.24.0.2:3000".into()],
            ..ScopePolicy::default()
        };
        assert!(ScopeEnforcer::check_dns_domain(&policy, "juice-shop").allowed);
        assert!(ScopeEnforcer::check_resolved_ip_for_dns(&policy, "172.24.0.2".parse().unwrap()).allowed);
        assert!(!ScopeEnforcer::check_resolved_ip_for_dns(&policy, "172.24.0.9".parse().unwrap()).allowed);
        assert!(ScopeEnforcer::check_target(&policy, "http://juice-shop:3000/rest/products").allowed);
        assert!(!ScopeEnforcer::check_target(&policy, "http://juice-shop:8080/").allowed);
        assert!(!ScopeEnforcer::check_resolved_ip(&policy, "172.24.0.2".parse().unwrap(), Some(8080)).allowed);
    }

    #[test]
    fn empty_or_overbroad_scope_fails_closed() {
        let empty = ScopePolicy::default();
        assert!(validate_scope_policy(&empty).is_err());
        assert!(!ScopeEnforcer::check_target(&empty, "https://example.com").allowed);

        let mut wildcard_all = ScopePolicy::default();
        wildcard_all.allowed_targets.push("*".into());
        assert!(validate_scope_policy(&wildcard_all).is_err());
    }

    #[test]
    fn testing_hours_cross_midnight_and_end_on_time() {
        let hours = TestingHours {
            enabled: true,
            start_minute_utc: 22 * 60,
            end_minute_utc: 6 * 60,
        };
        let at = |hour, minute| Utc.with_ymd_and_hms(2026, 12, 26, hour, minute, 0).unwrap();
        assert!(hours.is_open(at(23, 30)));
        assert!(hours.is_open(at(5, 59)));
        assert!(!hours.is_open(at(6, 0)));
        assert!(!hours.is_open(at(14, 0)));
        assert_eq!(
            hours.next_change(at(23, 30)),
            Some(Utc.with_ymd_and_hms(2026, 12, 27, 6, 0, 0).unwrap())
        );
        assert_eq!(hours.next_change(at(14, 0)), Some(at(22, 0)));
    }

    #[test]
    fn public_lookup_sites_are_reachable_but_never_a_target() {
        let policy = ScopePolicy {
            passive_recon_allowlist: vec!["crt.sh".into()],
            ..sample_policy()
        };
        assert!(ScopeEnforcer::check_dns_domain(&policy, "crt.sh").allowed);
        assert!(!ScopeEnforcer::check_target(&policy, "https://crt.sh").allowed);
    }

    #[test]
    fn an_excluded_path_is_found_however_it_is_written() {
        let policy = ScopePolicy {
            excluded_targets: vec![
                "/admin/delete/*".into(),
                "/logout".into(),
                "/api/*/purge".into(),
                "/caf%C3%A9".into(),
                "/shop/*/%63lose".into(),
            ],
            ..sample_policy()
        };
        for path in [
            "/admin/delete",
            "/admin/delete/7",
            "/%61dmin/delete/7",
            "/%2561dmin/delete/7",
            "/admin%2Fdelete%2F7",
            "/admin%5cdelete/7",
            "/Admin/DELETE/7",
            "//admin///delete/7",
            "/./admin/./delete/7",
            "/shop/../admin/delete/7",
            "/shop/%2e%2e/admin/delete/7",
            "/shop/..;/admin/delete/7",
            "/admin;v=1/delete;x/7",
            "/admin/delete/../../shop",
            "/admin./delete%20/7",
            "/admin/delete/7?next=/shop",
            // Nobody can say what these mean, so they don't pass.
            "/%c0%afadmin/x",
            "/%u0061dmin/delete/7",
            "/shop%00.png",
            "/shop%zz",
            "/logout",
            "/LogOut/",
            "/logout?x=1",
            "/api/v2/purge",
            "/api/v2/users/purge/",
            "/caf\u{e9}",
            "/caf%c3%a9",
            "/shop/7/close",
        ] {
            let url = format!("https://api.staging.acme.test{path}");
            assert!(!ScopeEnforcer::check_target(&policy, &url).allowed, "{path} got through");
            assert!(ScopeEnforcer::excluded_path(&policy, path).is_some(), "{path}");
        }
        for path in [
            "/",
            "/administration",
            "/admin/deleted",
            "/admin/list?then=/admin/delete/7",
            "/logout-help",
            "/api/purge-list",
            "/100%25",
            "/caf%e8",
            "/a%20b/c;d=1",
        ] {
            let url = format!("https://api.staging.acme.test{path}");
            assert!(ScopeEnforcer::check_target(&policy, &url).allowed, "{path} was stopped");
        }
    }

    #[test]
    fn a_request_cannot_ask_for_someone_elses_site_on_the_same_address() {
        let policy = ScopePolicy {
            excluded_targets: vec!["pay.shop.org".into()],
            allowed_targets: vec!["*.shop.org".into(), "10.0.0.5:8080".into()],
            ..ScopePolicy::default()
        };
        let asks = |name, connected| ScopeEnforcer::check_host_name(&policy, name, connected).allowed;
        assert!(asks("www.shop.org", "www.shop.org"));
        assert!(asks("api.shop.org:8443", "www.shop.org"));
        assert!(asks("203.0.113.9", "203.0.113.9:443"));
        assert!(asks("anything.test", "www.shop.org"));
        for name in [
            "other-customer.org",
            "pay.shop.org",
            "PAY.shop.org.",
            "www.shop.org.evil.org",
            "test",
            "203.0.113.10",
            "",
            "www.shop.org evil.org",
        ] {
            assert_eq!(asks(name, "www.shop.org"), name == "test", "{name}");
        }
    }
}
