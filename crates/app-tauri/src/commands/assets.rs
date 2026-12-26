use base64::engine::general_purpose::STANDARD as B64;
use base64::Engine;
use chrono::Utc;
use core_domain::{Asset, AssetCounts, AssetKind, RunnerRequest, RunnerResponse};
use core_skills::import_openapi_spec;
use serde::Serialize;
use sha2::{Digest, Sha256};
use tauri::State;
use uuid::Uuid;

use crate::runtime::ExecutionBackend;
use crate::AppState;

// Keep raw uploads under 10 MiB so Base64 encoding + JSON RPC framing stays strictly
// inside `MAX_RPC_FRAME_BYTES` (16 MiB).
const MAX_UPLOAD_BYTES: usize = 10 * 1024 * 1024;

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct UploadWorkspaceFileResult {
    pub asset: Asset,
    pub sha256: String,
    pub relative_path: String,
    pub openapi_endpoints_imported: usize,
    pub openapi_message: Option<String>,
}

#[tauri::command]
pub fn list_assets(
    state: State<'_, AppState>,
    engagement_id: String,
    kind: Option<AssetKind>,
) -> Result<Vec<Asset>, String> {
    state
        .storage
        .list_assets(&engagement_id, kind)
        .map_err(|err| {
            tracing::error!("list_assets error: {err}");
            "Could not load engagement assets.".to_string()
        })
}

#[tauri::command]
pub fn get_asset_counts(
    state: State<'_, AppState>,
    engagement_id: String,
) -> Result<AssetCounts, String> {
    state.storage.asset_counts(&engagement_id).map_err(|err| {
        tracing::error!("get_asset_counts error: {err}");
        "Could not load asset counts.".to_string()
    })
}

/// Validates and stores an uploaded file inside the engagement's isolated container
/// workspace (`uploads/<safe_name>`, mode `0600`) via `rift-runner` RPC.
/// If the file is `.json`, `.yaml`, or `.yml`, attempts OpenAPI 3.0 / 3.1 import.
#[tauri::command]
pub async fn upload_workspace_file(
    state: State<'_, AppState>,
    engagement_id: String,
    filename: String,
    content_b64: String,
) -> Result<UploadWorkspaceFileResult, String> {
    let engagement = state.storage.get_engagement(&engagement_id).map_err(|err| {
        tracing::error!("upload_workspace_file lookup error: {err}");
        "Could not find that engagement.".to_string()
    })?;

    let safe_name = sanitize_upload_filename(&filename)?;
    let bytes = B64
        .decode(content_b64.trim())
        .map_err(|_| "Uploaded file could not be decoded.".to_string())?;
    if bytes.is_empty() {
        return Err("That file is empty.".into());
    }
    if bytes.len() > MAX_UPLOAD_BYTES {
        return Err("Files larger than 10 MB are not supported for direct upload yet.".into());
    }

    let mut hasher = Sha256::new();
    hasher.update(&bytes);
    let local_sha256 = hex::encode(hasher.finalize());
    let relative_path = format!("uploads/{safe_name}");

    let socket_override = state
        .storage
        .get_settings()
        .ok()
        .and_then(|s| s.container_socket_override);

    let resp = state
        .runtime
        .send_rpc(
            &engagement,
            RunnerRequest::WriteWorkspaceFile {
                engagement_slug: engagement.slug.clone(),
                relative_path: relative_path.clone(),
                mode: 0o600,
                content_b64: B64.encode(&bytes),
            },
            socket_override.as_deref(),
        )
        .await
        .map_err(|err| {
            tracing::error!("WriteWorkspaceFile error: {err}");
            "Start the engagement container before uploading files into its isolated workspace."
                .to_string()
        })?;

    let (sha256, byte_len) = match resp {
        RunnerResponse::FileWritten {
            sha256, byte_len, ..
        } => (sha256, byte_len),
        RunnerResponse::Error { message, .. } => {
            tracing::error!("runner rejected upload: {message}");
            return Err("Could not write that file into the isolated workspace.".into());
        }
        _ => (local_sha256, bytes.len() as u64),
    };

    let lower = safe_name.to_ascii_lowercase();
    let mut openapi_endpoints_imported = 0usize;
    let mut openapi_message: Option<String> = None;

    if lower.ends_with(".yaml") || lower.ends_with(".yml") || lower.ends_with(".json") {
        if let Ok(text) = std::str::from_utf8(&bytes) {
            let max_order = state
                .storage
                .list_plan_checks(&engagement_id)
                .ok()
                .and_then(|list| list.iter().map(|c| c.sort_order).max())
                .unwrap_or(0);
            match import_openapi_spec(&engagement_id, text, max_order) {
                Ok(parsed) => {
                    openapi_endpoints_imported = parsed.endpoints.len();
                    if !parsed.endpoints.is_empty() {
                        state
                            .storage
                            .upsert_assets_batch(&parsed.endpoints)
                            .map_err(|err| {
                                tracing::error!("openapi endpoint upsert error: {err}");
                                "Imported spec parsed cleanly, but saving routes failed."
                                    .to_string()
                            })?;
                    }
                    for check in parsed.suggested_checks {
                        let _ = state.storage.add_plan_check(&check);
                    }
                    openapi_message = Some(format!(
                        "Imported {} routes from {} (OpenAPI {}).",
                        openapi_endpoints_imported, parsed.title, parsed.version
                    ));
                }
                Err(err) => {
                    openapi_message = Some(format!(
                        "Saved file. Not imported as OpenAPI: {err}"
                    ));
                }
            }
        }
    }

    let asset = Asset {
        id: Uuid::new_v4().to_string(),
        engagement_id: engagement_id.clone(),
        kind: AssetKind::UploadedFile,
        name: safe_name,
        metadata_json: serde_json::json!({
            "relative_path": relative_path,
            "sha256": sha256,
            "byte_len": byte_len,
            "openapi_endpoints": openapi_endpoints_imported,
        })
        .to_string(),
        created_at: Utc::now(),
    };
    state.storage.upsert_asset(&asset).map_err(|err| {
        tracing::error!("upsert uploaded file asset error: {err}");
        "Saved file to workspace, but could not record it in Files & Logins.".to_string()
    })?;

    Ok(UploadWorkspaceFileResult {
        asset,
        sha256,
        relative_path,
        openapi_endpoints_imported,
        openapi_message,
    })
}

fn sanitize_upload_filename(raw: &str) -> Result<String, String> {
    let base = raw
        .rsplit(['/', '\\'])
        .next()
        .unwrap_or(raw)
        .trim();
    if base.is_empty() || base == "." || base == ".." {
        return Err("Choose a file with a valid name.".into());
    }
    let clean: String = base
        .chars()
        .map(|c| {
            if c.is_ascii_alphanumeric() || matches!(c, '.' | '-' | '_') {
                c
            } else {
                '_'
            }
        })
        .take(96)
        .collect();
    if clean.is_empty() {
        return Err("Choose a file with a valid name.".into());
    }
    Ok(clean)
}
