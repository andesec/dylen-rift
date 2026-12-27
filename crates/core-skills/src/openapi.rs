use chrono::Utc;
use core_domain::{Asset, AssetKind, PlanCheck, PlanCheckStatus};
use openapiv3::OpenAPI;
use thiserror::Error;
use uuid::Uuid;

#[derive(Debug, Error)]
pub enum OpenApiImportError {
    #[error("This file is not valid JSON or YAML OpenAPI 3.0 / 3.1: {0}")]
    Parse(String),
    #[error("Expected an OpenAPI 3.x specification with a 'paths' object.")]
    MissingPaths,
}

#[derive(Debug, Clone)]
pub struct OpenApiImportResult {
    pub title: String,
    pub version: String,
    pub servers: Vec<String>,
    pub endpoints: Vec<Asset>,
    pub suggested_checks: Vec<PlanCheck>,
}

/// Parses OpenAPI 3.0 / 3.1 specs in either JSON or YAML format into deduplicated
/// `AssetKind::Endpoint` records and follow-up methodology checklist items.
pub fn import_openapi_spec(
    engagement_id: &str,
    raw_content: &str,
    base_sort_order: i32,
) -> Result<OpenApiImportResult, OpenApiImportError> {
    let trimmed = raw_content.trim();
    if trimmed.is_empty() {
        return Err(OpenApiImportError::Parse("file is empty".into()));
    }

    // Parse generic JSON/YAML value first so both OpenAPI 3.0 and 3.1 succeed cleanly.
    let value: serde_json::Value = if trimmed.starts_with('{') {
        serde_json::from_str(trimmed).map_err(|e| OpenApiImportError::Parse(e.to_string()))?
    } else {
        serde_yml::from_str(trimmed).map_err(|e| OpenApiImportError::Parse(e.to_string()))?
    };

    let spec_version = value
        .get("openapi")
        .and_then(|v| v.as_str())
        .ok_or_else(|| OpenApiImportError::Parse("missing 'openapi' version field".into()))?;
    if !spec_version.starts_with("3.") {
        return Err(OpenApiImportError::Parse(format!(
            "unsupported OpenAPI version '{spec_version}' (expected 3.0 or 3.1)"
        )));
    }

    // Parse typed OpenAPI 3.0 when spec-compliant; fall back to the generic 3.x path walker
    // for OpenAPI 3.1 or real-world partial specs that omit optional metadata/responses.
    let typed_30 = if spec_version.starts_with("3.0") {
        serde_json::from_value::<OpenAPI>(value.clone()).ok()
    } else {
        None
    };

    let paths = value
        .get("paths")
        .and_then(|v| v.as_object())
        .ok_or(OpenApiImportError::MissingPaths)?;

    let title = typed_30
        .as_ref()
        .map(|doc| doc.info.title.clone())
        .filter(|t| !t.trim().is_empty())
        .or_else(|| {
            value
                .get("info")
                .and_then(|i| i.get("title"))
                .and_then(|v| v.as_str())
                .map(String::from)
        })
        .unwrap_or_else(|| "Imported API".to_string());

    let servers: Vec<String> = if let Some(ref doc) = typed_30 {
        doc.servers.iter().map(|s| s.url.clone()).collect()
    } else {
        value
            .get("servers")
            .and_then(|v| v.as_array())
            .map(|arr| {
                arr.iter()
                    .filter_map(|s| s.get("url").and_then(|u| u.as_str()).map(String::from))
                    .collect()
            })
            .unwrap_or_default()
    };

    let mut endpoints = Vec::new();
    let methods = ["get", "post", "put", "patch", "delete", "head", "options"];

    for (path, item) in paths {
        let Some(obj) = item.as_object() else {
            continue;
        };
        for method in methods {
            let Some(op) = obj.get(method) else {
                continue;
            };
            let summary = op
                .get("summary")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string();
            let auth_required = op.get("security").is_some() || value.get("security").is_some();
            let name = format!("{} {path}", method.to_ascii_uppercase());
            endpoints.push(Asset {
                id: Uuid::new_v4().to_string(),
                engagement_id: engagement_id.to_string(),
                kind: AssetKind::Endpoint,
                name,
                metadata_json: serde_json::json!({
                    "source": "openapi",
                    "api_title": title,
                    "summary": summary,
                    "auth_required": auth_required,
                })
                .to_string(),
                created_at: Utc::now(),
            });
        }
    }

    let suggested_checks = if endpoints.is_empty() {
        Vec::new()
    } else {
        vec![PlanCheck {
            id: Uuid::new_v4().to_string(),
            engagement_id: engagement_id.to_string(),
            phase_name: "API Review".into(),
            title: format!("Review {} imported routes from {title}", endpoints.len()),
            subtitle: "Verify authentication, authorization boundaries, and input validation on imported API operations.".into(),
            tool_id: None,
            status: PlanCheckStatus::Queued,
            sort_order: base_sort_order + 1,
            notes: String::new(),
            last_block_id: None,
            settled_by_user: false,
            updated_at: Utc::now(),
        }]
    };

    Ok(OpenApiImportResult {
        title,
        version: spec_version.to_string(),
        servers,
        endpoints,
        suggested_checks,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn imports_openapi_30_yaml_and_rejects_malformed() {
        let yaml = r#"
openapi: 3.0.3
info:
  title: Sample API
  version: "1.0"
servers:
  - url: http://juice-shop:3000
paths:
  /rest/products:
    get:
      summary: List products
      responses:
        "200":
          description: OK
    post:
      summary: Create product
      responses:
        "201":
          description: Created
"#;
        let res = import_openapi_spec("eng-1", yaml, 10).expect("valid openapi 3.0 yaml");
        assert_eq!(res.endpoints.len(), 2);
        assert_eq!(res.suggested_checks.len(), 1);
        assert!(res.endpoints.iter().any(|e| e.name == "GET /rest/products"));

        assert!(import_openapi_spec("eng-1", "not: [valid: yaml", 10).is_err());
        assert!(import_openapi_spec("eng-1", r#"{"hello":"world"}"#, 10).is_err());
    }

    #[test]
    fn imports_openapi_31_json() {
        let json = r#"{
            "openapi": "3.1.0",
            "info": {"title": "Modern API", "version": "2.0"},
            "paths": {
                "/api/orders/{id}": {
                    "get": {"summary": "Fetch order"}
                }
            }
        }"#;
        let res = import_openapi_spec("eng-1", json, 20).expect("valid openapi 3.1 json");
        assert_eq!(res.endpoints.len(), 1);
        assert_eq!(res.version, "3.1.0");
    }
}
