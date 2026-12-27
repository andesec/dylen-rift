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

#[cfg(target_os = "macos")]
const KEY_STORE: &str = "macOS Keychain";
#[cfg(target_os = "windows")]
const KEY_STORE: &str = "Windows Credential Manager";
#[cfg(not(any(target_os = "macos", target_os = "windows")))]
const KEY_STORE: &str = "system keyring";

#[tauri::command]
pub fn get_vault_status(state: State<'_, AppState>) -> VaultBackendStatus {
    let (label, using_fallback, notice) = match state.vault.sealed_by().as_deref() {
        None => (
            "Nothing saved yet",
            false,
            format!("When you save a login or an AI key it is encrypted, and your {KEY_STORE} keeps what unlocks it."),
        ),
        Some("OS Native Keychain") => (
            "Protected",
            false,
            format!("Saved logins and AI keys are encrypted, and your {KEY_STORE} keeps what unlocks them."),
        ),
        Some("Argon2id Encrypted Vault Fallback") => (
            "Protected by a passphrase",
            false,
            "Saved logins and AI keys are encrypted with the passphrase Rift was started with.".to_string(),
        ),
        Some(_) => (
            "Protected by a local file",
            true,
            "This computer has no system keyring, so the key is in a file only your user can read. Anyone who can copy your files can open saved logins and AI keys."
                .to_string(),
        ),
    };
    VaultBackendStatus {
        backend_label: label.to_string(),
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
    Ok(discover_container_runtime(effective.as_deref(), state.runtime.image()).await)
}
