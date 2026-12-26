use chrono::Utc;
use core_domain::{Asset, AssetKind};
use quick_xml::events::Event;
use quick_xml::Reader;
use uuid::Uuid;

use crate::registry::SkillOutputFormat;

/// Deterministically parses structured output from Phase 1B CLI tools into `Asset` rows.
/// Tolerates truncated trailing lines caused by `Ctrl+C` preemption without panicking.
pub fn parse_tool_output(
    engagement_id: &str,
    format: SkillOutputFormat,
    raw_output: &str,
) -> Vec<Asset> {
    match format {
        SkillOutputFormat::SubfinderJsonl => parse_subfinder_jsonl(engagement_id, raw_output),
        SkillOutputFormat::HttpxJsonl => parse_httpx_jsonl(engagement_id, raw_output),
        SkillOutputFormat::DnsxJsonl => parse_dnsx_jsonl(engagement_id, raw_output),
        SkillOutputFormat::FfufJson => parse_ffuf_json(engagement_id, raw_output),
        SkillOutputFormat::NucleiJsonl => parse_nuclei_jsonl(engagement_id, raw_output),
        SkillOutputFormat::NmapXml => parse_nmap_xml(engagement_id, raw_output),
    }
}

fn make_asset(engagement_id: &str, kind: AssetKind, name: String, meta: serde_json::Value) -> Asset {
    Asset {
        id: Uuid::new_v4().to_string(),
        engagement_id: engagement_id.to_string(),
        kind,
        name,
        metadata_json: meta.to_string(),
        created_at: Utc::now(),
    }
}

fn parse_subfinder_jsonl(engagement_id: &str, raw: &str) -> Vec<Asset> {
    let mut out = Vec::new();
    for line in raw.lines() {
        let trimmed = line.trim();
        if !trimmed.starts_with('{') {
            continue;
        }
        let Ok(val) = serde_json::from_str::<serde_json::Value>(trimmed) else {
            continue;
        };
        if let Some(host) = val.get("host").and_then(|v| v.as_str()) {
            let source = val.get("source").and_then(|v| v.as_str()).unwrap_or("subfinder");
            out.push(make_asset(
                engagement_id,
                AssetKind::Host,
                host.to_ascii_lowercase(),
                serde_json::json!({ "source": source }),
            ));
        }
    }
    out
}

fn parse_httpx_jsonl(engagement_id: &str, raw: &str) -> Vec<Asset> {
    let mut out = Vec::new();
    for line in raw.lines() {
        let trimmed = line.trim();
        if !trimmed.starts_with('{') {
            continue;
        }
        let Ok(val) = serde_json::from_str::<serde_json::Value>(trimmed) else {
            continue;
        };
        if let Some(url) = val.get("url").and_then(|v| v.as_str()) {
            let meta = serde_json::json!({
                "source": "httpx",
                "status_code": val.get("status_code"),
                "title": val.get("title"),
                "tech": val.get("tech"),
                "webserver": val.get("webserver"),
            });
            out.push(make_asset(engagement_id, AssetKind::Service, url.to_string(), meta));
        }
        if let Some(host) = val.get("host").and_then(|v| v.as_str()) {
            out.push(make_asset(
                engagement_id,
                AssetKind::Host,
                host.to_ascii_lowercase(),
                serde_json::json!({ "source": "httpx" }),
            ));
        }
    }
    out
}

fn parse_dnsx_jsonl(engagement_id: &str, raw: &str) -> Vec<Asset> {
    let mut out = Vec::new();
    for line in raw.lines() {
        let trimmed = line.trim();
        if !trimmed.starts_with('{') {
            continue;
        }
        let Ok(val) = serde_json::from_str::<serde_json::Value>(trimmed) else {
            continue;
        };
        if let Some(host) = val.get("host").and_then(|v| v.as_str()) {
            out.push(make_asset(
                engagement_id,
                AssetKind::Host,
                host.to_ascii_lowercase(),
                serde_json::json!({
                    "source": "dnsx",
                    "a": val.get("a"),
                    "aaaa": val.get("aaaa"),
                    "cname": val.get("cname"),
                }),
            ));
        }
    }
    out
}

fn parse_ffuf_json(engagement_id: &str, raw: &str) -> Vec<Asset> {
    let mut out = Vec::new();
    // Try full JSON first; tolerate surrounding terminal text by locating top-level object.
    let candidate = raw
        .find('{')
        .and_then(|s| raw.rfind('}').map(|e| &raw[s..=e]))
        .unwrap_or(raw);
    let Ok(val) = serde_json::from_str::<serde_json::Value>(candidate) else {
        return out;
    };
    if let Some(results) = val.get("results").and_then(|v| v.as_array()) {
        for item in results {
            if let Some(url) = item.get("url").and_then(|v| v.as_str()) {
                out.push(make_asset(
                    engagement_id,
                    AssetKind::Endpoint,
                    url.to_string(),
                    serde_json::json!({
                        "source": "ffuf",
                        "status": item.get("status"),
                        "length": item.get("length"),
                        "words": item.get("words"),
                    }),
                ));
            }
        }
    }
    out
}

fn parse_nuclei_jsonl(engagement_id: &str, raw: &str) -> Vec<Asset> {
    let mut out = Vec::new();
    for line in raw.lines() {
        let trimmed = line.trim();
        if !trimmed.starts_with('{') {
            continue;
        }
        let Ok(val) = serde_json::from_str::<serde_json::Value>(trimmed) else {
            continue;
        };
        let matched = val
            .get("matched-at")
            .or_else(|| val.get("host"))
            .and_then(|v| v.as_str());
        if let Some(target) = matched {
            let template_id = val.get("template-id").and_then(|v| v.as_str()).unwrap_or("template");
            let severity = val
                .get("info")
                .and_then(|i| i.get("severity"))
                .and_then(|v| v.as_str())
                .unwrap_or("info");
            out.push(make_asset(
                engagement_id,
                AssetKind::Endpoint,
                format!("{target} [{template_id}]"),
                serde_json::json!({
                    "source": "nuclei",
                    "template_id": template_id,
                    "severity": severity,
                }),
            ));
        }
    }
    out
}

fn parse_nmap_xml(engagement_id: &str, raw: &str) -> Vec<Asset> {
    let mut out = Vec::new();
    let mut reader = Reader::from_str(raw);
    reader.config_mut().trim_text(true);

    let mut current_host: Option<String> = None;
    let mut current_port: Option<(String, String)> = None;
    let mut buf = Vec::new();

    loop {
        match reader.read_event_into(&mut buf) {
            Ok(Event::Start(e)) | Ok(Event::Empty(e)) => {
                match e.name().as_ref() {
                    b"address" => {
                        for attr in e.attributes().flatten() {
                            if attr.key.as_ref() == b"addr" {
                                if let Ok(addr) = attr.unescape_value() {
                                    let host = addr.into_owned();
                                    current_host = Some(host.clone());
                                    out.push(make_asset(
                                        engagement_id,
                                        AssetKind::Host,
                                        host,
                                        serde_json::json!({ "source": "nmap" }),
                                    ));
                                }
                            }
                        }
                    }
                    b"hostname" => {
                        for attr in e.attributes().flatten() {
                            if attr.key.as_ref() == b"name" {
                                if let Ok(name) = attr.unescape_value() {
                                    let host = name.into_owned().to_ascii_lowercase();
                                    current_host = Some(host.clone());
                                    out.push(make_asset(
                                        engagement_id,
                                        AssetKind::Host,
                                        host,
                                        serde_json::json!({ "source": "nmap" }),
                                    ));
                                }
                            }
                        }
                    }
                    b"port" => {
                        let mut portid = String::new();
                        let mut proto = "tcp".to_string();
                        for attr in e.attributes().flatten() {
                            match attr.key.as_ref() {
                                b"portid" => {
                                    if let Ok(v) = attr.unescape_value() {
                                        portid = v.into_owned();
                                    }
                                }
                                b"protocol" => {
                                    if let Ok(v) = attr.unescape_value() {
                                        proto = v.into_owned();
                                    }
                                }
                                _ => {}
                            }
                        }
                        if !portid.is_empty() {
                            current_port = Some((portid, proto));
                        }
                    }
                    b"service" => {
                        if let (Some(host), Some((portid, proto))) = (&current_host, &current_port) {
                            let mut svc_name = "unknown".to_string();
                            let mut product = String::new();
                            for attr in e.attributes().flatten() {
                                match attr.key.as_ref() {
                                    b"name" => {
                                        if let Ok(v) = attr.unescape_value() {
                                            svc_name = v.into_owned();
                                        }
                                    }
                                    b"product" => {
                                        if let Ok(v) = attr.unescape_value() {
                                            product = v.into_owned();
                                        }
                                    }
                                    _ => {}
                                }
                            }
                            out.push(make_asset(
                                engagement_id,
                                AssetKind::Service,
                                format!("{host}:{portid}/{proto}"),
                                serde_json::json!({
                                    "source": "nmap",
                                    "service": svc_name,
                                    "product": product,
                                }),
                            ));
                        }
                    }
                    _ => {}
                }
            }
            Ok(Event::End(e)) => {
                if e.name().as_ref() == b"port" {
                    current_port = None;
                } else if e.name().as_ref() == b"host" {
                    current_host = None;
                    current_port = None;
                }
            }
            Ok(Event::Eof) | Err(_) => break,
            Ok(_) => {}
        }
        buf.clear();
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn partial_jsonl_after_ctrl_c_parses_completed_lines_cleanly() {
        let sample = concat!(
            r#"{"host":"api.example.test","source":"crtsh"}"#,
            "\n",
            r#"{"host":"truncated.exam"#,
        );
        let assets = parse_tool_output("eng-1", SkillOutputFormat::SubfinderJsonl, sample);
        assert_eq!(assets.len(), 1);
        assert_eq!(assets[0].name, "api.example.test");
    }

    #[test]
    fn nmap_xml_extracts_hosts_and_services_safely() {
        let xml = r#"
        <nmaprun>
          <host>
            <address addr="172.24.0.2" addrtype="ipv4"/>
            <hostnames><hostname name="juice-shop"/></hostnames>
            <ports>
              <port protocol="tcp" portid="3000">
                <state state="open"/>
                <service name="http" product="Node.js Express"/>
              </port>
            </ports>
          </host>
        </nmaprun>"#;
        let assets = parse_tool_output("eng-1", SkillOutputFormat::NmapXml, xml);
        assert!(assets.iter().any(|a| a.kind == AssetKind::Host && a.name == "juice-shop"));
        assert!(assets.iter().any(|a| a.kind == AssetKind::Service && a.name == "juice-shop:3000/tcp"));
    }
}
