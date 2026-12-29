use chrono::Utc;
use core_domain::{Asset, AssetKind};
use quick_xml::events::Event;
use quick_xml::Reader;
use uuid::Uuid;

use crate::registry::SkillOutputFormat;

/// Reads what a tool wrote into `Asset` rows. A last line that was cut off by a stop is left out.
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
                    "name": val.get("info").and_then(|i| i.get("name")),
                    "severity": severity,
                }),
            ));
        }
    }
    out
}

fn parse_nmap_xml(engagement_id: &str, raw: &str) -> Vec<Asset> {
    #[derive(Default)]
    struct Port {
        id: String,
        protocol: String,
        open: bool,
        service: String,
        product: String,
        version: String,
    }
    let mut out = Vec::new();
    let mut reader = Reader::from_str(raw);
    reader.config_mut().trim_text(true);
    let mut host: Option<String> = None;
    let mut port: Option<Port> = None;

    while let Ok(event) = reader.read_event() {
        let (tag, is_empty) = match &event {
            Event::Start(tag) => (tag, false),
            Event::Empty(tag) => (tag, true),
            Event::End(tag) => {
                match tag.name().as_ref() {
                    b"port" => {
                        // Closed and filtered ports are listed too, with a guess at their service.
                        if let (Some(host), Some(port)) = (&host, port.take().filter(|p| p.open)) {
                            out.push(make_asset(
                                engagement_id,
                                AssetKind::Service,
                                format!("{host}:{}/{}", port.id, port.protocol),
                                serde_json::json!({
                                    "source": "nmap",
                                    "service": port.service,
                                    "product": port.product,
                                    "version": port.version,
                                }),
                            ));
                        }
                    }
                    b"host" => host = None,
                    _ => {}
                }
                continue;
            }
            Event::Eof => break,
            _ => continue,
        };
        let value = |name: &str| {
            tag.attributes()
                .flatten()
                .find(|attribute| attribute.key.as_ref() == name.as_bytes())
                .and_then(|attribute| attribute.unescape_value().ok())
                .map(|value| value.into_owned())
                .unwrap_or_default()
        };
        let mut found = |name: String| {
            out.push(make_asset(
                engagement_id,
                AssetKind::Host,
                name.clone(),
                serde_json::json!({ "source": "nmap" }),
            ));
            host = Some(name);
        };
        match tag.name().as_ref() {
            b"address" if value("addrtype") != "mac" => found(value("addr")),
            b"hostname" => found(value("name").to_ascii_lowercase()),
            b"port" if !is_empty => {
                port = Some(Port {
                    id: value("portid"),
                    protocol: value("protocol"),
                    ..Port::default()
                });
            }
            b"state" => {
                if let Some(port) = &mut port {
                    port.open = value("state") == "open";
                }
            }
            // Added by Rift after the results of a host, because Nmap doesn't see it.
            b"certificate" => {
                let ending = format!(":{}/tcp", value("portid"));
                let service = out.iter_mut().rev().find(|asset| {
                    asset.kind == AssetKind::Service && asset.name.ends_with(&ending)
                });
                let facts = service.and_then(|asset| {
                    let facts = serde_json::from_str::<serde_json::Value>(&asset.metadata_json);
                    Some((facts.ok()?, asset))
                });
                if let Some((mut facts, asset)) = facts {
                    facts["encryption"] = value("version").into();
                    facts["certificate_for"] = value("names").into();
                    facts["certificate_from"] = value("issuer").into();
                    facts["certificate_until"] = value("until").into();
                    facts["encryption_problem"] = value("problem").into();
                    asset.metadata_json = facts.to_string();
                }
            }
            b"service" => {
                if let Some(port) = &mut port {
                    port.service = value("name");
                    port.product = value("product");
                    port.version = value("version");
                }
            }
            _ => {}
        }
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
        </nmaprun>
        <certificate portid="3000" version="TLS 1.0" names="juice-shop" issuer="" until="" problem="old"/>"#;
        let assets = parse_tool_output("eng-1", SkillOutputFormat::NmapXml, xml);
        assert!(assets.iter().any(|a| a.metadata_json.contains(r#""encryption_problem":"old""#)));
        assert!(assets.iter().any(|a| a.kind == AssetKind::Host && a.name == "juice-shop"));
        assert!(assets.iter().any(|a| a.kind == AssetKind::Service && a.name == "juice-shop:3000/tcp"));
    }
}
