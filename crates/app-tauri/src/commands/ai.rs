use chrono::Utc;
use core_ai::{list_models, normalize_address, AiError, Endpoint, ModelList};
use core_domain::{
    AiCall, AiConnection, AiModel, AiTotals, ConnectionKind, OwnModelFacts, RequestFormat, RunsOn,
    ThinkingLevel,
};
use core_orchestrator::engine::connection_secret_id;
use serde::{Deserialize, Serialize};
use tauri::State;
use uuid::Uuid;
use zeroize::Zeroizing;

use crate::AppState;

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct AiModelView {
    #[serde(flatten)]
    model: AiModel,
    runs_on: RunsOn,
    /// False when the server names a request format this version doesn't know.
    usable: bool,
    /// The thinking levels to choose from. Empty when there is no choice.
    levels: Vec<ThinkingLevel>,
    /// Where a chat with it starts.
    start_level: Option<ThinkingLevel>,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct AiConnectionView {
    #[serde(flatten)]
    connection: AiConnection,
    models: Vec<AiModelView>,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SaveAiConnectionInput {
    /// `None` adds a new connection.
    id: Option<String>,
    kind: ConnectionKind,
    base_url: String,
    /// `None` picks the format for each model.
    format: Option<RequestFormat>,
    runs_on: RunsOn,
    /// `None` keeps the saved key.
    key: Option<String>,
}

#[tauri::command]
pub fn list_ai_connections(state: State<'_, AppState>) -> Result<Vec<AiConnectionView>, String> {
    connection_views(&state)
}

/// Saves a connection once its models could be loaded, so a wrong address or key is never kept.
#[tauri::command]
pub async fn save_ai_connection(
    state: State<'_, AppState>,
    input: SaveAiConnectionInput,
) -> Result<Vec<AiConnectionView>, String> {
    state.vault.ask_again();
    let known = state.storage.list_ai_connections().map_err(storage_error)?;
    let existing = match &input.id {
        Some(id) => Some(
            known
                .iter()
                .find(|c| &c.id == id)
                .ok_or("That connection no longer exists.")?,
        ),
        None => None,
    };
    let typed_key = input
        .key
        .map(Zeroizing::new)
        .map(|key| Zeroizing::new(key.trim().to_string()))
        .filter(|key| !key.is_empty());

    let now = Utc::now();
    let own_server = input.kind == ConnectionKind::OwnServer;
    let mut connection = AiConnection {
        id: existing.map_or_else(|| Uuid::new_v4().to_string(), |c| c.id.clone()),
        name: String::new(),
        kind: input.kind,
        base_url: normalize_address(&input.base_url)?,
        // Orbit names the format of each model itself.
        format: input.format.filter(|_| input.kind != ConnectionKind::Orbit),
        runs_on: if own_server { input.runs_on } else { RunsOn::Cloud },
        has_key: typed_key.is_some() || existing.is_some_and(|c| c.has_key),
        created_at: existing.map_or(now, |c| c.created_at),
        models_loaded_at: now,
    };
    connection.name = usual_name(&connection);

    // A new format or place changes nothing about the list, so the server needn't be running.
    let same_server = existing.filter(|c| {
        typed_key.is_none() && c.kind == connection.kind && c.base_url == connection.base_url
    });
    let loaded = match same_server {
        Some(saved) => {
            connection.name = saved.name.clone();
            connection.models_loaded_at = saved.models_loaded_at;
            None
        }
        None => {
            let key = match &typed_key {
                Some(key) => Some(key.clone()),
                None => state.chat.connection_key(&connection)?,
            };
            let list = load(&state, &connection, key).await?;
            if let Some(server) = list.server {
                connection.name = server.to_string();
            }
            connection.name = free_name(&connection, &known);
            Some(list.models)
        }
    };

    let secret_id = connection_secret_id(&connection.id);
    let replaced_key = match &typed_key {
        Some(key) => {
            let old = match existing {
                Some(saved) => state.chat.connection_key(saved)?,
                None => None,
            };
            state
                .vault
                .set_secret(&secret_id, None, key.to_string())
                .map_err(|err| {
                    tracing::error!("saving a connection key failed: {err}");
                    "Could not save the key. Your computer's key store has to allow it.".to_string()
                })?;
            old
        }
        None => None,
    };
    if let Err(err) = state.storage.save_ai_connection(&connection, loaded.as_deref()) {
        // Put the key back as it was, so key and address keep belonging together.
        if typed_key.is_some() {
            let undone = match replaced_key {
                Some(old) => state.vault.set_secret(&secret_id, None, old.to_string()),
                None => state.vault.delete_secret(&secret_id).map(|_| ()),
            };
            if let Err(err) = undone {
                tracing::error!("restoring a connection key failed: {err}");
            }
        }
        return Err(storage_error(err));
    }
    connection_views(&state)
}

#[tauri::command]
pub async fn reload_ai_models(
    state: State<'_, AppState>,
    connection_id: String,
) -> Result<Vec<AiConnectionView>, String> {
    let mut connection = state
        .storage
        .get_ai_connection(&connection_id)
        .map_err(storage_error)?;
    state.vault.ask_again();
    let key = state.chat.connection_key(&connection)?;
    let list = load(&state, &connection, key).await?;
    connection.models_loaded_at = Utc::now();
    state
        .storage
        .save_ai_connection(&connection, Some(&list.models))
        .map_err(storage_error)?;
    connection_views(&state)
}

#[tauri::command]
pub fn delete_ai_connection(
    state: State<'_, AppState>,
    connection_id: String,
) -> Result<Vec<AiConnectionView>, String> {
    let connection = state
        .storage
        .get_ai_connection(&connection_id)
        .map_err(storage_error)?;
    // The key goes first: if that fails, the connection is still there to try again from.
    if connection.has_key {
        state
            .vault
            .delete_secret(&connection_secret_id(&connection_id))
            .map_err(|err| {
                tracing::error!("removing a connection key failed: {err}");
                "Could not remove the key. Your computer's key store has to allow it.".to_string()
            })?;
    }
    state
        .storage
        .delete_ai_connection(&connection_id)
        .map_err(storage_error)?;
    connection_views(&state)
}

#[tauri::command]
pub fn set_ai_model_chosen(
    state: State<'_, AppState>,
    connection_id: String,
    model_id: String,
    chosen: bool,
) -> Result<Vec<AiConnectionView>, String> {
    state
        .storage
        .set_ai_model_chosen(&connection_id, &model_id, chosen)
        .map_err(storage_error)?;
    connection_views(&state)
}

#[tauri::command]
pub fn set_default_ai_model(
    state: State<'_, AppState>,
    connection_id: String,
    model_id: String,
) -> Result<Vec<AiConnectionView>, String> {
    state
        .storage
        .set_default_ai_model(&connection_id, &model_id)
        .map_err(storage_error)?;
    connection_views(&state)
}

/// Saves what the user knows about a model and its server didn't say.
#[tauri::command]
pub fn set_own_model_facts(
    state: State<'_, AppState>,
    connection_id: String,
    model_id: String,
    own: OwnModelFacts,
) -> Result<Vec<AiConnectionView>, String> {
    state
        .storage
        .set_own_model_facts(&connection_id, &model_id, &own)
        .map_err(storage_error)?;
    connection_views(&state)
}

#[tauri::command]
pub fn list_ai_calls(
    state: State<'_, AppState>,
    engagement_id: String,
    limit: usize,
) -> Result<Vec<AiCall>, String> {
    state
        .storage
        .list_ai_calls(&engagement_id, limit)
        .map_err(activity_error)
}

#[tauri::command]
pub fn get_ai_totals(
    state: State<'_, AppState>,
    engagement_id: String,
) -> Result<AiTotals, String> {
    state.storage.ai_totals(&engagement_id).map_err(activity_error)
}

fn activity_error(err: core_storage::StorageError) -> String {
    tracing::error!("AI activity storage error: {err}");
    "Could not read this engagement's AI activity.".to_string()
}

fn connection_views(state: &AppState) -> Result<Vec<AiConnectionView>, String> {
    let connections = state.storage.list_ai_connections().map_err(storage_error)?;
    let mut models = state.storage.list_ai_models().map_err(storage_error)?;
    Ok(connections
        .into_iter()
        .map(|connection| {
            let (own, rest) = std::mem::take(&mut models)
                .into_iter()
                .partition(|m: &AiModel| m.connection_id == connection.id);
            models = rest;
            let own: Vec<AiModel> = own;
            AiConnectionView {
                models: own
                    .into_iter()
                    .map(|model| AiModelView {
                        runs_on: connection.runs_on_for(&model.reported),
                        usable: connection.format_for(&model.reported).is_some(),
                        levels: model.thinking().map(|t| t.choices()).unwrap_or_default(),
                        start_level: model.level_for(None),
                        model,
                    })
                    .collect(),
                connection,
            }
        })
        .collect())
}

async fn load(
    state: &AppState,
    connection: &AiConnection,
    key: Option<Zeroizing<String>>,
) -> Result<ModelList, String> {
    let endpoint = Endpoint {
        name: connection.name.clone(),
        kind: connection.kind,
        base_url: connection.base_url.clone(),
        key,
    };
    list_models(&state.http, &endpoint, connection.usual_format())
        .await
        .map_err(|err: AiError| {
            tracing::warn!(connection = %connection.name, "loading models failed: {}", err.detail);
            err.message
        })
}

fn usual_name(connection: &AiConnection) -> String {
    match connection.kind {
        ConnectionKind::Orbit => "Orbit".into(),
        ConnectionKind::OpenRouter => "OpenRouter".into(),
        ConnectionKind::CloudProvider | ConnectionKind::OwnServer => {
            let address = &connection.base_url;
            let host = address.split_once("://").map_or(address.as_str(), |(_, rest)| rest);
            host.split('/').next().unwrap_or(host).to_string()
        }
    }
}

/// Two connections of the same kind get a number, so the model menu can tell them apart.
fn free_name(connection: &AiConnection, known: &[AiConnection]) -> String {
    let taken = |name: &str| {
        known
            .iter()
            .any(|other| other.id != connection.id && other.name == name)
    };
    let name = &connection.name;
    if !taken(name) {
        return name.clone();
    }
    (2..)
        .map(|number| format!("{name} {number}"))
        .find(|candidate| !taken(candidate))
        .unwrap_or_else(|| name.clone())
}

fn storage_error(err: core_storage::StorageError) -> String {
    tracing::error!("AI connections storage error: {err}");
    match err {
        core_storage::StorageError::NotFound(_) => {
            "That is no longer in your AI connections.".to_string()
        }
        _ => "Could not read or save your AI connections.".to_string(),
    }
}
