use core_domain::{
    QueueItem, QueueState, RunnerRequest, RunnerResponse, ToolVersionProbe, ToolVersionStatus,
};
use core_orchestrator::{Ask, What};
use core_skills::SkillDescriptor;
use serde::Serialize;
use tauri::State;

use crate::runtime::ExecutionBackend;
use crate::AppState;

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ToolInventoryItem {
    pub skill: SkillDescriptor,
    pub available: bool,
    pub version: Option<String>,
    pub checked_runtime: bool,
}

#[tauri::command]
pub async fn list_tools(
    state: State<'_, AppState>,
    engagement_id: Option<String>,
) -> Result<Vec<ToolInventoryItem>, String> {
    let descriptors = state.skills.list();
    let mut version_map = std::collections::HashMap::<String, ToolVersionStatus>::new();
    let mut checked_runtime = false;

    if let Some(eng_id) = engagement_id {
        if let Ok(engagement) = state.storage.get_engagement(&eng_id) {
            let socket_override = state
                .storage
                .get_settings()
                .ok()
                .and_then(|s| s.container_socket_override);
            let probes: Vec<ToolVersionProbe> = descriptors
                .iter()
                .map(|s| ToolVersionProbe {
                    tool_id: s.id.clone(),
                    binary: s.binary.clone(),
                    version_args: s.version_args.clone(),
                })
                .collect();
            if let Ok(RunnerResponse::ToolVersionsResult { statuses }) = state
                .runtime
                .send_rpc(
                    &engagement,
                    RunnerRequest::CheckToolVersions { tools: probes },
                    socket_override.as_deref(),
                )
                .await
            {
                checked_runtime = true;
                for st in statuses {
                    version_map.insert(st.tool_id.clone(), st);
                }
            }
        }
    }

    Ok(descriptors
        .into_iter()
        .map(|skill| {
            let st = version_map.get(&skill.id);
            ToolInventoryItem {
                available: st.map(|s| s.available).unwrap_or(false),
                // Some tools print a drawn banner first; that is not a version.
                version: st
                    .and_then(|s| s.version.clone())
                    .filter(|v| v.chars().any(|c| c.is_ascii_digit())),
                checked_runtime,
                skill,
            }
        })
        .collect())
}

#[tauri::command]
pub fn get_tool_playbook(state: State<'_, AppState>, tool_id: String) -> Result<String, String> {
    state
        .skills
        .get_playbook(&tool_id)
        .ok_or_else(|| "Playbook not found for that tool.".to_string())
}

/// Puts a tool the user chose into the queue.
#[tauri::command]
pub fn run_tool(
    state: State<'_, AppState>,
    engagement_id: String,
    tool_id: String,
    target: String,
    secret_id: Option<String>,
) -> Result<QueueItem, String> {
    submit(
        &state,
        &engagement_id,
        Ask {
            login: secret_id,
            ..Ask::by_user(What::Tool {
                tool_id,
                target,
                options: Default::default(),
            })
        },
    )
}

pub(crate) fn submit(
    state: &AppState,
    engagement_id: &str,
    ask: Ask,
) -> Result<QueueItem, String> {
    let item = state.queue.submit(engagement_id, ask)?;
    if item.state == QueueState::Blocked {
        return Err(format!(
            "Blocked by scope: {}",
            item.note.unwrap_or_default()
        ));
    }
    Ok(item)
}
