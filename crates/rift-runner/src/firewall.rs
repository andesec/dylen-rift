use std::net::IpAddr;

use core_domain::{FirewallSelfTestReport, ScopePolicy};
#[cfg(target_os = "linux")]
use core_security::ScopeEnforcer;
use ipnet::IpNet;
use thiserror::Error;

#[cfg(target_os = "linux")]
use crate::workspace::resolve_assigned_uid;

#[derive(Debug, Error)]
pub enum FirewallError {
    #[cfg(target_os = "linux")]
    #[error("firewall command failed: {0}")]
    CommandFailed(String),
    #[error("I/O error: {0}")]
    Io(#[from] std::io::Error),
    #[cfg(not(target_os = "linux"))]
    #[error("container firewall enforcement requires a Linux container environment")]
    UnsupportedPlatform,
}

/// Extracts explicitly allowed IPv4/IPv6 CIDR/bare-IP nets and separate port-pinned
/// `(IpAddr, u16)` rules so exact lab targets (such as `<juice_ip>:3000`) stay locked
/// strictly to their authorized port in nftables.
#[allow(dead_code)]
pub fn extract_static_allowed_rules(
    policy: &ScopePolicy,
) -> (Vec<String>, Vec<String>, Vec<(IpAddr, u16)>) {
    let mut v4 = Vec::new();
    let mut v6 = Vec::new();
    let mut pinned = Vec::new();
    for raw in &policy.allowed_targets {
        let trimmed = raw.trim();
        if let Ok(net) = trimmed.parse::<IpNet>() {
            match net {
                IpNet::V4(n) => v4.push(n.to_string()),
                IpNet::V6(n) => v6.push(n.to_string()),
            }
            continue;
        }
        let stripped = trimmed
            .strip_prefix("https://")
            .or_else(|| trimmed.strip_prefix("http://"))
            .unwrap_or(trimmed);
        let authority = stripped.split('/').next().unwrap_or(stripped);
        let (host, port) = if let Some(after_open) = authority.strip_prefix('[') {
            match after_open.split_once(']') {
                Some((addr, rest)) => (
                    addr,
                    rest.strip_prefix(':').and_then(|p| p.parse::<u16>().ok()),
                ),
                None => continue,
            }
        } else if authority.matches(':').count() == 1 {
            match authority.rsplit_once(':') {
                Some((h, p)) => (h, p.parse::<u16>().ok()),
                None => (authority, None),
            }
        } else {
            (authority, None)
        };
        if let Ok(ip) = host.parse::<IpAddr>() {
            if let Some(p) = port {
                pinned.push((ip, p));
            } else {
                match ip {
                    IpAddr::V4(a) => v4.push(format!("{a}/32")),
                    IpAddr::V6(a) => v6.push(format!("{a}/128")),
                }
            }
        }
    }
    (v4, v6, pinned)
}

#[allow(dead_code)]
pub fn extract_static_allowed_nets(policy: &ScopePolicy) -> (Vec<String>, Vec<String>) {
    let (v4, v6, _) = extract_static_allowed_rules(policy);
    (v4, v6)
}

/// Returns true when `ip` is authorized strictly via port-pinned `IP:port` rules (never bare IP/CIDR),
/// so dynamic DNS allowance must not widen it to all ports in `@allowed_v4` / `@allowed_v6`.
#[allow(dead_code)]
pub fn is_ip_strictly_port_pinned(policy: &ScopePolicy, ip: IpAddr) -> bool {
    let (v4, v6, pinned) = extract_static_allowed_rules(policy);
    let pinned_hit = pinned.iter().any(|(p_ip, _)| *p_ip == ip);
    if !pinned_hit {
        return false;
    }
    let broad_hit = match ip {
        IpAddr::V4(a) => v4.iter().any(|n| n.parse::<IpNet>().map(|net| net.contains(&IpAddr::V4(a))).unwrap_or(false)),
        IpAddr::V6(a) => v6.iter().any(|n| n.parse::<IpNet>().map(|net| net.contains(&IpAddr::V6(a))).unwrap_or(false)),
    };
    !broad_hit
}

#[cfg(target_os = "linux")]
pub fn apply_container_firewall(
    slug: &str,
    policy: &ScopePolicy,
    dedicated_container: bool,
    dns_port: u16,
    looked_up: &[IpAddr],
) -> Result<usize, FirewallError> {
    use std::io::Write;
    use std::process::{Command, Stdio};

    // Outside the testing hours nothing may leave, not even what is already connected.
    let open = policy.testing_hours.is_open(chrono::Utc::now());

    let (mut v4_nets, mut v6_nets, pinned_ports) = extract_static_allowed_rules(policy);
    for ip in looked_up {
        match ip {
            IpAddr::V4(_) => v4_nets.push(ip.to_string()),
            IpAddr::V6(_) => v6_nets.push(ip.to_string()),
        }
    }
    let uid = resolve_assigned_uid(slug).map_err(|e| FirewallError::CommandFailed(e.to_string()))?;
    let table_name = format!("rift_scope_{slug}");

    let v4_elements = if v4_nets.is_empty() {
        String::new()
    } else {
        format!("elements = {{ {} }}", v4_nets.join(", "))
    };
    let v6_elements = if v6_nets.is_empty() {
        String::new()
    } else {
        format!("elements = {{ {} }}", v6_nets.join(", "))
    };

    let owner_guard = if dedicated_container {
        // Dedicated container: filter all non-root outbound sockets in this container netns.
        "meta skuid != 0".to_string()
    } else {
        // Shared container: scope rules specifically to this engagement's real Linux UID.
        format!("meta skuid {uid}")
    };

    let mut pinned_rules = String::new();
    for (ip, port) in &pinned_ports {
        let family = match ip {
            IpAddr::V4(_) => "ip",
            IpAddr::V6(_) => "ip6",
        };
        pinned_rules.push_str(&format!(
            "        {owner_guard} {family} daddr {ip} tcp dport {port} accept\n"
        ));
        pinned_rules.push_str(&format!(
            "        {owner_guard} {family} daddr {ip} udp dport {port} accept\n"
        ));
    }

    // A lookup is recognized by where the redirect sent it. Its interface is still the one toward
    // the resolver the tool had chosen.
    let allow_rules = if open {
        format!(
            r#"        ct state established,related accept
        {owner_guard} ip daddr 127.0.0.1 udp dport {dns_port} accept
{pinned_rules}        {owner_guard} ip daddr @allowed_v4 accept
        {owner_guard} ip6 daddr @allowed_v6 accept
"#
        )
    } else {
        String::new()
    };

    // `priority dstnat` is only a valid name in prerouting chains, so the number is used.
    // Transparently redirect engagement UDP/53 DNS to rift-runner's scoped DNS forwarder
    // via native `redirect to :PORT` (works cleanly without altering route_localnet)
    // and drop all non-allowed egress (including unscoped Docker DNS 127.0.0.11).
    let nft_script = format!(
        r#"
table inet {table_name}
delete table inet {table_name}
table inet {table_name} {{
    set allowed_v4 {{
        type ipv4_addr
        flags interval
        auto-merge
        {v4_elements}
    }}
    set allowed_v6 {{
        type ipv6_addr
        flags interval
        auto-merge
        {v6_elements}
    }}
    counter rift_dropped {{
        packets 0 bytes 0
    }}
    chain nat_output {{
        type nat hook output priority -100; policy accept;
        {owner_guard} udp dport 53 redirect to :{dns_port}
    }}
    chain output {{
        type filter hook output priority 0; policy accept;
{allow_rules}        {owner_guard} counter name rift_dropped drop
    }}
}}
"#
    );

    let mut child = Command::new("nft")
        .arg("-f")
        .arg("-")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()?;

    if let Some(mut stdin) = child.stdin.take() {
        stdin.write_all(nft_script.as_bytes())?;
    }
    let output = child.wait_with_output()?;
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        return Err(FirewallError::CommandFailed(format!(
            "nftables apply failed (ensure CAP_NET_ADMIN is granted): {}",
            stderr.trim()
        )));
    }

    Ok(v4_nets.len() + v6_nets.len() + pinned_ports.len())
}

#[cfg(target_os = "linux")]
pub fn add_dynamic_allowed_ip(slug: &str, ip: IpAddr) {
    use std::process::Command;
    let table = format!("rift_scope_{slug}");
    let (set_name, elem) = match ip {
        IpAddr::V4(v4) => ("allowed_v4", format!("{v4}/32")),
        IpAddr::V6(v6) => ("allowed_v6", format!("{v6}/128")),
    };
    let _ = Command::new("nft")
        .args(["add", "element", "inet", &table, set_name, "{", &elem, "}"])
        .status();
}

#[cfg(target_os = "linux")]
pub fn remove_container_firewall(slug: &str) {
    use std::process::Command;
    let table = format!("rift_scope_{slug}");
    let _ = Command::new("nft")
        .args(["delete", "table", "inet", &table])
        .status();
}

#[cfg(not(target_os = "linux"))]
pub fn remove_container_firewall(_slug: &str) {}

#[cfg(not(target_os = "linux"))]
pub fn apply_container_firewall(
    _slug: &str,
    _policy: &ScopePolicy,
    _dedicated_container: bool,
    _dns_port: u16,
    _looked_up: &[IpAddr],
) -> Result<usize, FirewallError> {
    Err(FirewallError::UnsupportedPlatform)
}

#[cfg(not(target_os = "linux"))]
pub fn add_dynamic_allowed_ip(_slug: &str, _ip: IpAddr) {}

/// Addresses reserved for documentation, so nothing real ever has one.
#[cfg(target_os = "linux")]
const NOBODY: [&str; 3] = ["192.0.2.1", "198.51.100.1", "203.0.113.1"];

/// Sends a packet as the engagement's user to an address outside the scope, and checks that the
/// firewall caught it.
#[cfg(target_os = "linux")]
fn drops_out_of_scope(slug: &str, policy: &ScopePolicy, uid: u32) -> Result<(), String> {
    use std::process::Command;

    let target = NOBODY
        .iter()
        .find(|ip| {
            !ScopeEnforcer::check_target(policy, ip).allowed
        })
        .ok_or("the scope covers every address the check could use")?;
    let dropped = || -> Result<u64, String> {
        let out = Command::new("nft")
            .args(["list", "counter", "inet", &format!("rift_scope_{slug}"), "rift_dropped"])
            .output()
            .map_err(|e| e.to_string())?;
        let text = String::from_utf8_lossy(&out.stdout);
        text.split_whitespace()
            .skip_while(|word| *word != "packets")
            .nth(1)
            .and_then(|count| count.parse().ok())
            .ok_or_else(|| "the scope rules are not loaded".to_string())
    };
    let before = dropped()?;
    // The send itself fails when the packet is dropped, which is what should happen.
    let _ = Command::new("/usr/bin/setpriv")
        .args([
            &format!("--reuid={uid}"),
            &format!("--regid={uid}"),
            "--clear-groups",
            "--",
            "/bin/bash",
            "-c",
            &format!("echo rift > /dev/udp/{target}/9"),
        ])
        .stderr(std::process::Stdio::null())
        .status();
    if dropped()? > before {
        Ok(())
    } else {
        Err(format!("a packet to {target}, outside the scope, was not stopped"))
    }
}

/// Checks, before anything may run, that:
/// 1) scoped DNS refuses out-of-scope domains and cloud metadata IPs (`169.254.169.254`),
/// 2) the kernel accepts the kinds of rules the scope needs,
/// 3) the rules that are loaded really stop a packet that leaves the scope.
#[cfg(target_os = "linux")]
pub fn run_fail_closed_self_test(
    slug: &str,
    policy: &ScopePolicy,
    dedicated_container: bool,
) -> FirewallSelfTestReport {
    use std::io::Write;
    use std::process::{Command, Stdio};

    let dns_blocks_oos = !ScopeEnforcer::check_dns_domain(policy, "blocked-selftest.invalid").allowed;
    let dns_blocks_meta =
        !ScopeEnforcer::check_resolved_ip(policy, "169.254.169.254".parse().unwrap(), Some(80))
            .allowed;
    let dns_ok = dns_blocks_oos && dns_blocks_meta;

    let probe_table = format!("rift_probe_{slug}");
    let uid = match resolve_assigned_uid(slug) {
        Ok(u) => u,
        Err(err) => {
            return FirewallSelfTestReport {
                passed: false,
                backend: "nftables (workspace missing)".into(),
                dns_scope_enforced: dns_ok,
                egress_drop_verified: false,
                uid_match_supported: false,
                diagnostic: format!("Could not resolve assigned Linux UID for engagement: {err}"),
            };
        }
    };
    let skuid_line = if dedicated_container {
        "meta skuid != 0".to_string()
    } else {
        format!("meta skuid {uid}")
    };

    // Probe BOTH filter output drop AND nat output redirect hooks so kernels lacking nf_nat fail closed.
    let probe_script = format!(
        r#"
table inet {probe_table} {{
    chain selftest_nat {{
        type nat hook output priority -100; policy accept;
        ip daddr 198.18.255.254 {skuid_line} udp dport 53 redirect to :53535
    }}
    chain selftest_filter {{
        type filter hook output priority 10; policy accept;
        ip daddr 198.18.255.254 {skuid_line} drop
    }}
}}
delete table inet {probe_table}
"#
    );

    let probe = Command::new("nft")
        .arg("-f")
        .arg("-")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .and_then(|mut child| {
            if let Some(mut stdin) = child.stdin.take() {
                stdin.write_all(probe_script.as_bytes())?;
            }
            child.wait_with_output()
        });

    match probe {
        Ok(out) if out.status.success() => {
            let stopped = drops_out_of_scope(slug, policy, uid);
            FirewallSelfTestReport {
                passed: dns_ok && stopped.is_ok(),
                backend: "nftables (inet)".into(),
                dns_scope_enforced: dns_ok,
                egress_drop_verified: stopped.is_ok(),
                uid_match_supported: true,
                diagnostic: match (dns_ok, stopped) {
                    (true, Ok(())) => "Traffic outside the scope is stopped, and names outside the scope aren't looked up.".into(),
                    (false, _) => "Names outside the scope or cloud metadata addresses were not refused.".into(),
                    (true, Err(reason)) => format!("The firewall check failed: {reason}."),
                },
            }
        }
        Ok(out) => {
            let stderr = String::from_utf8_lossy(&out.stderr).trim().to_string();
            FirewallSelfTestReport {
                passed: false,
                backend: "nftables (unavailable)".into(),
                dns_scope_enforced: dns_ok,
                egress_drop_verified: false,
                uid_match_supported: false,
                diagnostic: format!(
                    "Container kernel rejected nftables egress rule ({stderr}). Switch to Dedicated Container mode or verify Docker/Podman CAP_NET_ADMIN support."
                ),
            }
        }
        Err(err) => FirewallSelfTestReport {
            passed: false,
            backend: "nftables (missing)".into(),
            dns_scope_enforced: dns_ok,
            egress_drop_verified: false,
            uid_match_supported: false,
            diagnostic: format!("Could not invoke nft inside container: {err}"),
        },
    }
}

#[cfg(not(target_os = "linux"))]
pub fn run_fail_closed_self_test(
    _slug: &str,
    _policy: &ScopePolicy,
    _dedicated_container: bool,
) -> FirewallSelfTestReport {
    FirewallSelfTestReport {
        passed: false,
        backend: "non-linux".into(),
        dns_scope_enforced: false,
        egress_drop_verified: false,
        uid_match_supported: false,
        diagnostic: "Container firewall self-test only executes inside the Linux container runtime."
            .into(),
    }
}
