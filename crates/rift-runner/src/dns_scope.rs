use std::net::{IpAddr, Ipv4Addr, Ipv6Addr, SocketAddr};
use std::sync::Arc;

use core_domain::ScopePolicy;
use core_security::ScopeEnforcer;
use tokio::net::UdpSocket;
use tokio::sync::RwLock;

/// Parses the QNAME from a raw RFC 1035 DNS packet (starting at byte 12).
pub fn parse_dns_query_name(packet: &[u8]) -> Option<String> {
    if packet.len() < 12 {
        return None;
    }
    let qdcount = u16::from_be_bytes([packet[4], packet[5]]);
    if qdcount == 0 {
        return None;
    }
    let (name, _) = read_dns_name(packet, 12)?;
    Some(name.to_ascii_lowercase())
}

/// Extracts all A (IPv4) and AAAA (IPv6) answer IPs from an RFC 1035 DNS response packet.
pub fn extract_answer_ips(packet: &[u8]) -> Option<Vec<IpAddr>> {
    if packet.len() < 12 {
        return None;
    }
    let qdcount = u16::from_be_bytes([packet[4], packet[5]]) as usize;
    let ancount = u16::from_be_bytes([packet[6], packet[7]]) as usize;

    let mut offset = 12usize;
    for _ in 0..qdcount {
        let (_, next) = read_dns_name(packet, offset)?;
        if next + 4 > packet.len() {
            return None;
        }
        offset = next + 4; // QTYPE + QCLASS
    }

    let mut ips = Vec::new();
    for _ in 0..ancount {
        let (_, next) = read_dns_name(packet, offset)?;
        if next + 10 > packet.len() {
            return None;
        }
        let rtype = u16::from_be_bytes([packet[next], packet[next + 1]]);
        let rdlength = u16::from_be_bytes([packet[next + 8], packet[next + 9]]) as usize;
        let rdata_start = next + 10;
        let rdata_end = rdata_start.checked_add(rdlength)?;
        if rdata_end > packet.len() {
            return None;
        }
        if rtype == 1 && rdlength == 4 {
            let octets: [u8; 4] = packet[rdata_start..rdata_end].try_into().ok()?;
            ips.push(IpAddr::V4(Ipv4Addr::from(octets)));
        } else if rtype == 28 && rdlength == 16 {
            let octets: [u8; 16] = packet[rdata_start..rdata_end].try_into().ok()?;
            ips.push(IpAddr::V6(Ipv6Addr::from(octets)));
        }
        offset = rdata_end;
    }
    Some(ips)
}

/// Builds a minimal RFC 1035 REFUSED (RCODE=5) DNS response matching the query ID and question.
pub fn build_refused_response(query: &[u8]) -> Vec<u8> {
    if query.len() < 12 {
        return Vec::new();
    }
    let mut resp = query.to_vec();
    // QR=1, preserve OPCODE/RD, RA=1, RCODE=5 (REFUSED).
    resp[2] = (query[2] & 0x79) | 0x80;
    resp[3] = 0x85;
    // Zero ANCOUNT, NSCOUNT, ARCOUNT.
    resp[6..12].fill(0);
    resp
}

fn read_dns_name(packet: &[u8], start: usize) -> Option<(String, usize)> {
    let mut labels: Vec<String> = Vec::new();
    let mut pos = start;
    let mut end_after_first_jump: Option<usize> = None;
    let mut jumps = 0u8;

    loop {
        if pos >= packet.len() {
            return None;
        }
        let len = packet[pos];
        if len == 0 {
            let final_offset = end_after_first_jump.unwrap_or(pos + 1);
            return Some((labels.join("."), final_offset));
        }
        // Pointer compression (top two bits set: 11xxxxxx).
        if (len & 0xC0) == 0xC0 {
            if pos + 1 >= packet.len() {
                return None;
            }
            jumps += 1;
            if jumps > 16 {
                return None; // guard against pointer loops
            }
            if end_after_first_jump.is_none() {
                end_after_first_jump = Some(pos + 2);
            }
            let ptr = (((len & 0x3F) as usize) << 8) | (packet[pos + 1] as usize);
            if ptr >= packet.len() {
                return None;
            }
            pos = ptr;
            continue;
        }
        if (len & 0xC0) != 0 {
            return None; // reserved label type
        }
        let label_len = len as usize;
        let label_start = pos + 1;
        let label_end = label_start.checked_add(label_len)?;
        if label_end > packet.len() {
            return None;
        }
        let label = std::str::from_utf8(&packet[label_start..label_end]).ok()?;
        labels.push(label.to_string());
        pos = label_end;
    }
}

/// Reads the container's original upstream DNS server saved during container init.
/// Keeps Docker's embedded DNS (`127.0.0.11`) so isolated Docker networks resolve cleanly,
/// skipping only `127.0.0.1` / `::1` (our own local listener).
pub fn discover_upstream_dns() -> SocketAddr {
    for path in ["/run/rift/resolv.conf.upstream", "/etc/resolv.conf"] {
        if let Ok(contents) = std::fs::read_to_string(path) {
            for line in contents.lines() {
                let trimmed = line.trim();
                if let Some(rest) = trimmed.strip_prefix("nameserver") {
                    if let Ok(ip) = rest.trim().parse::<IpAddr>() {
                        if ip != IpAddr::V4(Ipv4Addr::LOCALHOST)
                            && ip != IpAddr::V6(Ipv6Addr::LOCALHOST)
                        {
                            return SocketAddr::new(ip, 53);
                        }
                    }
                }
            }
        }
    }
    SocketAddr::new(IpAddr::V4(Ipv4Addr::new(1, 1, 1, 1)), 53)
}

/// Evaluates a raw DNS query packet + upstream response against `ScopePolicy`.
/// Returns `Ok(validated_ips)` only when both the domain and every returned IP are permitted.
pub fn validate_dns_exchange(
    policy: &ScopePolicy,
    query_packet: &[u8],
    response_packet: &[u8],
) -> Result<Vec<IpAddr>, String> {
    let domain = parse_dns_query_name(query_packet)
        .ok_or_else(|| "malformed DNS query packet".to_string())?;
    let domain_check = ScopeEnforcer::check_dns_domain(policy, &domain);
    if !domain_check.allowed {
        return Err(domain_check.reason);
    }

    let ips = extract_answer_ips(response_packet)
        .ok_or_else(|| "malformed DNS response packet".to_string())?;
    for ip in &ips {
        let ip_check = ScopeEnforcer::check_resolved_ip_for_dns(policy, *ip);
        if !ip_check.allowed {
            return Err(format!(
                "anti-DNS-rebinding block for '{domain}': {}",
                ip_check.reason
            ));
        }
    }
    Ok(ips)
}

/// Spawns a local fail-closed UDP DNS forwarder bound to `127.0.0.1:<port>`.
/// Returns both the bound address and the task `JoinHandle` so callers can abort cleanly on cleanup.
pub async fn spawn_scoped_dns_forwarder(
    bind_addr: SocketAddr,
    policy: Arc<RwLock<ScopePolicy>>,
    on_validated_ip: Arc<dyn Fn(IpAddr) + Send + Sync>,
) -> std::io::Result<(SocketAddr, tokio::task::JoinHandle<()>)> {
    let socket = Arc::new(UdpSocket::bind(bind_addr).await?);
    let local_addr = socket.local_addr()?;
    let upstream = discover_upstream_dns();

    let handle = tokio::spawn(async move {
        let mut buf = [0u8; 4096];
        while let Ok((len, peer)) = socket.recv_from(&mut buf).await {
            let query = buf[..len].to_vec();
            let sock_clone = Arc::clone(&socket);
            let policy_clone = Arc::clone(&policy);
            let allow_cb = Arc::clone(&on_validated_ip);

            tokio::spawn(async move {
                let current_policy = policy_clone.read().await.clone();
                let Some(domain) = parse_dns_query_name(&query) else {
                    let _ = sock_clone
                        .send_to(&build_refused_response(&query), peer)
                        .await;
                    return;
                };
                if !ScopeEnforcer::check_dns_domain(&current_policy, &domain).allowed {
                    let _ = sock_clone
                        .send_to(&build_refused_response(&query), peer)
                        .await;
                    return;
                }

                let Ok(up_sock) = UdpSocket::bind("0.0.0.0:0").await else {
                    let _ = sock_clone
                        .send_to(&build_refused_response(&query), peer)
                        .await;
                    return;
                };
                if up_sock.send_to(&query, upstream).await.is_err() {
                    let _ = sock_clone
                        .send_to(&build_refused_response(&query), peer)
                        .await;
                    return;
                }

                let mut resp_buf = [0u8; 4096];
                let recv = tokio::time::timeout(
                    std::time::Duration::from_secs(4),
                    up_sock.recv(&mut resp_buf),
                )
                .await;
                let Ok(Ok(resp_len)) = recv else {
                    let _ = sock_clone
                        .send_to(&build_refused_response(&query), peer)
                        .await;
                    return;
                };
                let resp = &resp_buf[..resp_len];
                match validate_dns_exchange(&current_policy, &query, resp) {
                    Ok(ips) => {
                        for ip in ips {
                            allow_cb(ip);
                        }
                        let _ = sock_clone.send_to(resp, peer).await;
                    }
                    Err(_) => {
                        let _ = sock_clone
                            .send_to(&build_refused_response(&query), peer)
                            .await;
                    }
                }
            });
        }
    });

    Ok((local_addr, handle))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn build_test_query(domain: &str) -> Vec<u8> {
        let mut p = vec![
            0x12, 0x34, // ID
            0x01, 0x00, // Standard query, RD=1
            0x00, 0x01, // QDCOUNT=1
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        ];
        for label in domain.split('.') {
            p.push(label.len() as u8);
            p.extend_from_slice(label.as_bytes());
        }
        p.push(0);
        p.extend_from_slice(&[0x00, 0x01, 0x00, 0x01]); // QTYPE=A, QCLASS=IN
        p
    }

    fn build_test_a_response(query: &[u8], ip: Ipv4Addr) -> Vec<u8> {
        let mut r = query.to_vec();
        r[2] = 0x81;
        r[3] = 0x80;
        r[6] = 0x00;
        r[7] = 0x01; // ANCOUNT=1
        // Pointer to offset 12, TYPE=A, CLASS=IN, TTL=60, RDLENGTH=4, IP
        r.extend_from_slice(&[0xC0, 0x0C, 0x00, 0x01, 0x00, 0x01, 0x00, 0x00, 0x00, 0x3C, 0x00, 0x04]);
        r.extend_from_slice(&ip.octets());
        r
    }

    #[test]
    fn dns_parser_blocks_out_of_scope_and_metadata_rebinding() {
        let mut policy = ScopePolicy::default();
        policy.allowed_targets.push("*.staging.acme.test".into());

        let allowed_q = build_test_query("api.staging.acme.test");
        assert_eq!(
            parse_dns_query_name(&allowed_q).as_deref(),
            Some("api.staging.acme.test")
        );

        let public_resp = build_test_a_response(&allowed_q, Ipv4Addr::new(203, 0, 113, 10));
        assert_eq!(
            validate_dns_exchange(&policy, &allowed_q, &public_resp).unwrap(),
            vec![IpAddr::V4(Ipv4Addr::new(203, 0, 113, 10))]
        );

        // DNS rebinding to AWS/GCP/Azure metadata IP must be blocked fail-closed!
        let rebind_resp = build_test_a_response(&allowed_q, Ipv4Addr::new(169, 254, 169, 254));
        assert!(validate_dns_exchange(&policy, &allowed_q, &rebind_resp).is_err());

        // Out-of-scope domain must be blocked fail-closed!
        let oos_q = build_test_query("evil.example.org");
        let oos_resp = build_test_a_response(&oos_q, Ipv4Addr::new(93, 184, 216, 34));
        assert!(validate_dns_exchange(&policy, &oos_q, &oos_resp).is_err());
    }
}
