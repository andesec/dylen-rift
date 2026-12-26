use core_domain::AppSettings;
use serde::Serialize;
use tauri::State;

use crate::runtime::{discover_container_runtime, RuntimeDiscoveryStatus};
use crate::AppState;

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct VaultBackendStatus {
    pub backend_label: String,
    pub using_fallback: bool,
    pub notice: String,
}

#[tauri::command]
pub fn get_vault_status(state: State<'_, AppState>) -> VaultBackendStatus {
    let label = state.vault.backend_label().to_string();
    let using_fallback = label != "OS Native Keychain";
    let notice = if using_fallback {
        "OS Keychain was unavailable at startup. Saved logins are sealed inside an encrypted local vault protected by an owner-only fallback key."
            .to_string()
    } else {
        "A single master key in your OS Keychain seals all per-engagement logins inside an encrypted local vault."
            .to_string()
    };
    VaultBackendStatus {
        backend_label: label,
        using_fallback,
        notice,
    }
}

#[tauri::command]
pub fn get_settings(state: State<'_, AppState>) -> Result<AppSettings, String> {
    state.storage.get_settings().map_err(|err| {
        tracing::error!("failed to load settings: {err}");
        "Could not load saved settings.".to_string()
    })
}

#[tauri::command]
pub fn save_settings(
    state: State<'_, AppState>,
    settings: AppSettings,
) -> Result<AppSettings, String> {
    state.storage.save_settings(&settings).map_err(|err| {
        tracing::error!("failed to save settings: {err}");
        "Could not save settings to local storage.".to_string()
    })?;
    state.sync_dmabuf_marker(settings.disable_webkit_dmabuf);
    Ok(settings)
}

#[tauri::command]
pub async fn discover_runtime(
    state: State<'_, AppState>,
    socket_override: Option<String>,
) -> Result<RuntimeDiscoveryStatus, String> {
    let effective = match socket_override {
        Some(s) if !s.trim().is_empty() => Some(s),
        _ => state
            .storage
            .get_settings()
            .ok()
            .and_then(|s| s.container_socket_override),
    };
    Ok(discover_container_runtime(effective.as_deref()).await)
}
