use chrono::Utc;
use core_domain::{
    AuditOutcome, CapabilityTier, PendingApproval, PlanCheckStatus, RunnerRequest, RunnerResponse,
    ToolVersionProbe, ToolVersionStatus,
};
use core_security::{GateEvaluation, PermissionGate};
use core_skills::SkillDescriptor;
use serde::Serialize;
use tauri::State;
use uuid::Uuid;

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

#[derive(Debug, Clone, Serialize)]
#[serde(tag = "outcome", rename_all = "snake_case")]
pub enum PrepareToolRunResult {
    ReadyToRun {
        tool_id: String,
        command: String,
        target_display: String,
        secret_id: Option<String>,
        plan_check_id: Option<String>,
    },
    NeedsApproval {
        approval: PendingApproval,
    },
}

#[derive(Debug, Clone)]
pub struct QueuedToolDispatch {
    pub engagement_id: String,
    pub tool_id: String,
    pub command: String,
    pub secret_id: Option<String>,
    pub plan_check_id: Option<String>,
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

#[tauri::command]
pub fn prepare_tool_run(
    state: State<'_, AppState>,
    engagement_id: String,
    tool_id: String,
    target: String,
    secret_id: Option<String>,
    plan_check_id: Option<String>,
) -> Result<PrepareToolRunResult, String> {
    let engagement = state.storage.get_engagement(&engagement_id).map_err(|err| {
        tracing::error!("prepare_tool_run lookup error: {err}");
        "Could not load engagement rules.".to_string()
    })?;

    let built = state
        .skills
        .build_command(&tool_id, &target, &engagement.scope, secret_id.is_some())
        .map_err(|err| {
            let msg = err.to_string();
            if msg.starts_with("Blocked by Scope:") {
                state.record_scrubbed_audit(
                    &engagement_id,
                    AuditOutcome::BlockedByScope,
                    Some(tool_id.clone()),
                    Some(target.clone()),
                    &msg,
                );
            }
            msg
        })?;

    let grants = state
        .storage
        .list_grants_for_engagement(&engagement_id)
        .map_err(|err| {
            tracing::error!("prepare_tool_run grants lookup error: {err}");
            "Could not load tool approvals.".to_string()
        })?;

    let destructive_ceiling = built.tier == CapabilityTier::Tier3HighImpact;

    match PermissionGate::evaluate_action(
        &engagement.scope,
        &grants,
        &engagement_id,
        &built.tool_id,
        built.tier,
        destructive_ceiling,
    ) {
        GateEvaluation::ApprovedAutomatically { reason } => {
            state.record_scrubbed_audit(
                &engagement_id,
                AuditOutcome::Allowed,
                Some(built.tool_id.clone()),
                Some(built.target_display.clone()),
                &reason,
            );
            Ok(PrepareToolRunResult::ReadyToRun {
                tool_id: built.tool_id,
                command: built.command,
                target_display: built.target_display,
                secret_id,
                plan_check_id,
            })
        }
        GateEvaluation::NeedsUserApproval => {
            let scrubbed_cmd = state.scrub_text(&engagement_id, &built.command);
            let approval_id = Uuid::new_v4().to_string();
            let pending = PendingApproval {
                id: approval_id.clone(),
                engagement_id: engagement_id.clone(),
                tool_id: built.tool_id.clone(),
                tier: built.tier,
                destructive_ceiling,
                summary: format!("Run {}", built.tool_id),
                command_preview: scrubbed_cmd,
                target_display: built.target_display.clone(),
                max_requests_per_sec: engagement.scope.max_requests_per_sec,
                created_at: Utc::now(),
            };
            let queued = state.permission_gate.enqueue(pending).map_err(|err| {
                tracing::error!("enqueue tool approval error: {err}");
                "Could not queue tool approval.".to_string()
            })?;
            if let Some(ref check_id) = plan_check_id {
                let _ = state.storage.update_plan_check_status(
                    &engagement_id,
                    check_id,
                    PlanCheckStatus::NeedsApproval,
                );
            }
            if let Ok(mut map) = state.queued_dispatches.lock() {
                map.insert(
                    approval_id,
                    QueuedToolDispatch {
                        engagement_id,
                        tool_id: built.tool_id,
                        command: built.command,
                        secret_id,
                        plan_check_id,
                    },
                );
            }
            Ok(PrepareToolRunResult::NeedsApproval { approval: queued })
        }
    }
}
