use chrono::Utc;
use core_domain::{AskedBy, PlanCheck, PlanCheckStatus, QueueItem};
use core_orchestrator::{Ask, What};
use tauri::State;
use uuid::Uuid;

use crate::commands::tools::submit;
use crate::AppState;

#[tauri::command]
pub fn list_plan_checks(
    state: State<'_, AppState>,
    engagement_id: String,
) -> Result<Vec<PlanCheck>, String> {
    // The starting plan is written once, when the engagement is created. It is not refilled
    // here, or deleting the last step would bring every starting step back.
    state
        .storage
        .list_plan_checks(&engagement_id)
        .map_err(|err| {
            tracing::error!("list_plan_checks error: {err}");
            "Could not load Plan & Checklist.".to_string()
        })
}

#[tauri::command]
pub fn add_plan_check(
    state: State<'_, AppState>,
    engagement_id: String,
    phase_name: String,
    title: String,
    subtitle: String,
    tool_id: Option<String>,
) -> Result<PlanCheck, String> {
    let clean_title = title.trim().to_string();
    if clean_title.is_empty() {
        return Err("Enter a short step title.".into());
    }
    let existing = state
        .storage
        .list_plan_checks(&engagement_id)
        .unwrap_or_default();
    let max_order = existing.iter().map(|c| c.sort_order).max().unwrap_or(0);
    let check = PlanCheck {
        id: Uuid::new_v4().to_string(),
        engagement_id,
        phase_name: if phase_name.trim().is_empty() {
            "Custom Checks".to_string()
        } else {
            phase_name.trim().to_string()
        },
        title: clean_title,
        subtitle: subtitle.trim().to_string(),
        tool_id: tool_id.filter(|t| !t.trim().is_empty()),
        status: PlanCheckStatus::Queued,
        sort_order: max_order + 10,
        notes: String::new(),
        last_block_id: None,
        settled_by_user: false,
        updated_at: Utc::now(),
    };
    state.storage.add_plan_check(&check).map_err(|err| {
        tracing::error!("add_plan_check error: {err}");
        "Could not save the new checklist step.".to_string()
    })?;
    Ok(check)
}

#[tauri::command]
pub fn update_plan_check_status(
    state: State<'_, AppState>,
    engagement_id: String,
    check_id: String,
    status: PlanCheckStatus,
) -> Result<PlanCheck, String> {
    state
        .storage
        .update_plan_check_status(&engagement_id, &check_id, status, AskedBy::User)
        .map_err(|err| {
            tracing::error!("update_plan_check_status error: {err}");
            "Could not update checklist status.".to_string()
        })
}

#[tauri::command]
pub fn update_plan_check_notes(
    state: State<'_, AppState>,
    engagement_id: String,
    check_id: String,
    notes: String,
) -> Result<PlanCheck, String> {
    state
        .storage
        .update_plan_check_notes(&engagement_id, &check_id, &notes)
        .map_err(|err| {
            tracing::error!("update_plan_check_notes error: {err}");
            "Could not save checklist note.".to_string()
        })
}

#[tauri::command]
pub fn delete_plan_check(
    state: State<'_, AppState>,
    engagement_id: String,
    check_id: String,
) -> Result<(), String> {
    state
        .storage
        .delete_plan_check(&engagement_id, &check_id)
        .map_err(|err| {
            tracing::error!("delete_plan_check error: {err}");
            "Could not delete that step.".to_string()
        })
}

#[tauri::command]
pub fn run_plan_check(
    state: State<'_, AppState>,
    engagement_id: String,
    check_id: String,
    target_override: Option<String>,
) -> Result<QueueItem, String> {
    let check = state
        .storage
        .get_plan_check(&engagement_id, &check_id)
        .map_err(|err| {
            tracing::error!("run_plan_check lookup error: {err}");
            "Could not find that checklist step.".to_string()
        })?;
    let Some(tool_id) = check.tool_id else {
        return Err("This checklist step is a manual check and has no attached tool.".into());
    };
    let engagement = state.storage.get_engagement(&engagement_id).map_err(|err| {
        tracing::error!("run_plan_check engagement lookup error: {err}");
        "Could not load engagement scope.".to_string()
    })?;
    let target = target_override
        .filter(|target| !target.trim().is_empty())
        .or_else(|| engagement.scope.allowed_targets.first().cloned())
        .ok_or_else(|| "Add at least one target in Scope & Rules first.".to_string())?;
    submit(
        &state,
        &engagement_id,
        Ask {
            plan_check_id: Some(check_id),
            ..Ask::by_user(What::Tool {
                tool_id,
                target,
                options: Default::default(),
            })
        },
    )
}
