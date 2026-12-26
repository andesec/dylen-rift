use chrono::Utc;
use core_domain::{PlanCheck, PlanCheckStatus};
use core_skills::default_plan_checks;
use tauri::State;
use uuid::Uuid;

use crate::commands::tools::{prepare_tool_run, PrepareToolRunResult};
use crate::AppState;

#[tauri::command]
pub fn list_plan_checks(
    state: State<'_, AppState>,
    engagement_id: String,
) -> Result<Vec<PlanCheck>, String> {
    let engagement = state.storage.get_engagement(&engagement_id).map_err(|err| {
        tracing::error!("list_plan_checks engagement lookup error: {err}");
        "Could not find that engagement.".to_string()
    })?;

    let mut checks = state
        .storage
        .list_plan_checks(&engagement_id)
        .map_err(|err| {
            tracing::error!("list_plan_checks error: {err}");
            "Could not load Plan & Checklist.".to_string()
        })?;

    if checks.is_empty() {
        let seeded = default_plan_checks(&engagement_id, engagement.preset);
        state
            .storage
            .seed_plan_checks(&engagement_id, &seeded)
            .map_err(|err| {
                tracing::error!("seed_plan_checks error: {err}");
                "Could not generate starting checklist.".to_string()
            })?;
        checks = seeded;
    }

    Ok(checks)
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
        .update_plan_check_status(&engagement_id, &check_id, status)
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
pub fn run_plan_check(
    state: State<'_, AppState>,
    engagement_id: String,
    check_id: String,
    target_override: Option<String>,
) -> Result<PrepareToolRunResult, String> {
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
    let raw_target = target_override
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .or_else(|| engagement.scope.allowed_targets.first().cloned())
        .ok_or_else(|| "Add at least one target in Scope & Rules first.".to_string())?;

    let target = match tool_id.as_str() {
        "ffuf" if !raw_target.contains("FUZZ") => {
            if raw_target.starts_with("http://") || raw_target.starts_with("https://") {
                format!("{}/FUZZ", raw_target.trim_end_matches('/'))
            } else {
                format!("http://{}/FUZZ", raw_target.trim_end_matches('/'))
            }
        }
        "httpx" | "nuclei"
            if !raw_target.starts_with("http://") && !raw_target.starts_with("https://") =>
        {
            format!("http://{raw_target}")
        }
        "nmap" => raw_target
            .strip_prefix("https://")
            .or_else(|| raw_target.strip_prefix("http://"))
            .unwrap_or(&raw_target)
            .split('/')
            .next()
            .unwrap_or(&raw_target)
            .to_string(),
        "dnsx" | "subfinder" => raw_target
            .strip_prefix("https://")
            .or_else(|| raw_target.strip_prefix("http://"))
            .unwrap_or(&raw_target)
            .split('/')
            .next()
            .unwrap_or(&raw_target)
            .split(':')
            .next()
            .unwrap_or(&raw_target)
            .to_string(),
        _ => raw_target,
    };

    prepare_tool_run(state, engagement_id, tool_id, target, None, Some(check_id))
}
