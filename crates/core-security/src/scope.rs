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

/// Whether requests anywhere under `url` could reach a path the scope excludes. For scanners that
/// choose their own paths, which nothing checks one by one.
pub fn could_reach_excluded_path(policy: &ScopePolicy, url: &str) -> Option<String> {
    let base = parse_target(url)?.path.unwrap_or_else(|| "/".into());
    policy
        .excluded_targets
        .iter()
        .map(|rule| rule.trim())
        .find(|rule| {
            rule.starts_with('/') && {
                let excluded = normalize_path(rule.trim_end_matches('*'));
                let under = |inner: &str, outer: &str| {
                    outer == "/" || inner == outer || inner.starts_with(&format!("{outer}/"))
                };
                under(&excluded, &base) || under(&base, &excluded)
            }
        })
        .map(str::to_string)
}

/// Normalizes a URL path (collapsing `//`, `.`, and `..` segments) so traversal tricks
/// like `/admin/foo/../delete/1` cannot bypass `/admin/delete/*` exclusions.
pub fn normalize_path(raw: &str) -> String {
    let without_query = raw.split(&['?', '#'][..]).next().unwrap_or(raw);
    let mut stack: Vec<&str> = Vec::new();
    for seg in without_query.split('/') {
        match seg {
            "" | "." => {}
            ".." => {
                stack.pop();
            }
            s => stack.push(s),
        }
    }
    if stack.is_empty() {
        "/".to_string()
    } else {
        format!("/{}", stack.join("/"))
    }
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
            let p_str = if p.starts_with('/') {
                normalize_path(p)
            } else {
                "/".to_string()
            };
            (a, Some(p_str))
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

fn path_matches_exclusion(pattern: &str, normalized_path: &str) -> bool {
    if let Some(prefix) = pattern.strip_suffix("/*") {
        let norm_prefix = normalize_path(prefix);
        normalized_path == norm_prefix
            || normalized_path.starts_with(&format!("{norm_prefix}/"))
    } else if let Some(prefix) = pattern.strip_suffix('*') {
        let norm_prefix = normalize_path(prefix);
        normalized_path.starts_with(&norm_prefix)
    } else {
        normalized_path == normalize_path(pattern)
    }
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
    fn scanners_are_warned_about_excluded_paths() {
        let policy = sample_policy();
        let reach = |url| could_reach_excluded_path(&policy, url).is_some();
        assert!(reach("https://api.staging.acme.test"));
        assert!(reach("https://api.staging.acme.test/admin/"));
        assert!(!reach("https://api.staging.acme.test/shop/index"));
    }
}
