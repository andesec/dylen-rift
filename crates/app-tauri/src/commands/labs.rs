use chrono::Utc;
use core_domain::{
    AutonomyMode, ContainerIsolationMode, Engagement, EngagementPreset, PracticeLabKind,
    PracticeLabRecord, PracticeLabStatus, ScopePolicy, TierPolicyDefault,
};
use core_skills::default_plan_checks;
use serde::Serialize;
use tauri::ipc::{Channel, InvokeResponseBody};
use tauri::State;
use uuid::Uuid;

use crate::ipc_stream::send_utf8_line;
use crate::runtime::labs::{launch_juice_shop_lab, reset_juice_shop_lab};
use crate::AppState;

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct LaunchLabResponse {
    pub engagement: Engagement,
    pub lab: PracticeLabRecord,
}

#[tauri::command]
pub async fn launch_practice_lab(
    state: State<'_, AppState>,
    progress_channel: Channel<InvokeResponseBody>,
) -> Result<LaunchLabResponse, String> {
    // Reuse an existing OWASP Juice Shop lab engagement cleanly (idempotent launch).
    let existing_lab = state
        .storage
        .list_practice_labs()
        .ok()
        .and_then(|labs| labs.into_iter().next());

    let engagement = if let Some(ref lab) = existing_lab {
        state.storage.get_engagement(&lab.engagement_id).map_err(|err| {
            tracing::error!("launch_practice_lab engagement lookup error: {err}");
            "Could not open the existing Practice Lab engagement.".to_string()
        })?
    } else {
        let (id, slug) = Engagement::generate_id_and_slug();
        let now = Utc::now();
        let scope = ScopePolicy {
            allowed_targets: vec!["juice-shop:3000".to_string()],
            discovery_policy: TierPolicyDefault::AutoApproved,
            active_scan_policy: TierPolicyDefault::AskFirst,
            ..ScopePolicy::default()
        };
        let eng = Engagement {
            id: id.clone(),
            slug,
            name: "OWASP Juice Shop Lab".to_string(),
            preset: EngagementPreset::PracticeLab,
            focus_goals: "Hands-on practice inside an isolated localhost-only OWASP Juice Shop container.".to_string(),
            container_mode: ContainerIsolationMode::Dedicated,
            autonomy_mode: AutonomyMode::Learn,
            scope,
            created_at: now,
            updated_at: now,
        };
        state.storage.create_engagement(&eng).map_err(|err| {
            tracing::error!("launch_practice_lab create engagement error: {err}");
            "Could not create the Practice Lab engagement.".to_string()
        })?;
        let checks = default_plan_checks(&id, EngagementPreset::PracticeLab);
        let _ = state.storage.seed_plan_checks(&id, &checks);
        // Record the Practice Lab row immediately so retrying after a transient pull/runtime
        // failure reuses this engagement instead of creating duplicates.
        let placeholder = PracticeLabRecord {
            id: Uuid::new_v4().to_string(),
            engagement_id: id.clone(),
            kind: PracticeLabKind::JuiceShop,
            container_name: crate::runtime::labs::lab_container_name(&eng.slug),
            network_name: crate::runtime::labs::lab_network_name(&eng.slug),
            internal_target: "juice-shop:3000".to_string(),
            internal_ip: None,
            host_port: None,
            preview_url: None,
            status: PracticeLabStatus::Provisioning,
            last_message: "Preparing OWASP Juice Shop container…".to_string(),
            created_at: now,
            updated_at: now,
        };
        let _ = state.storage.upsert_practice_lab(&placeholder);
        eng
    };

    let socket_override = state
        .storage
        .get_settings()
        .ok()
        .and_then(|s| s.container_socket_override);

    let on_progress = |line: &str| {
        let _ = send_utf8_line(&progress_channel, line);
    };

    let launched = match launch_juice_shop_lab(
        &state.runtime,
        &engagement,
        existing_lab.as_ref(),
        socket_override.as_deref(),
        &on_progress,
    )
    .await
    {
        Ok(res) => res,
        Err(err) => {
            tracing::error!("launch_juice_shop_lab error: {err}");
            if let Ok(Some(mut rec)) = state.storage.get_practice_lab_by_engagement(&engagement.id) {
                rec.status = PracticeLabStatus::Error;
                rec.last_message = err.to_string();
                rec.updated_at = Utc::now();
                let _ = state.storage.upsert_practice_lab(&rec);
            }
            return Err(err.to_string());
        }
    };

    let updated_engagement = state
        .storage
        .update_engagement_scope(
            &engagement.id,
            &launched.updated_scope,
            ContainerIsolationMode::Dedicated,
        )
        .map_err(|err| {
            tracing::error!("update lab scope error: {err}");
            "Lab started, but could not save its scoped container IP.".to_string()
        })?;

    state
        .storage
        .upsert_practice_lab(&launched.record)
        .map_err(|err| {
            tracing::error!("upsert_practice_lab error: {err}");
            "Lab started, but could not save lab metadata.".to_string()
        })?;

    state.queue.scope_changed(&engagement.id, true);
    Ok(LaunchLabResponse {
        engagement: updated_engagement,
        lab: launched.record,
    })
}

#[tauri::command]
pub async fn reset_practice_lab(
    state: State<'_, AppState>,
    engagement_id: String,
    progress_channel: Channel<InvokeResponseBody>,
) -> Result<LaunchLabResponse, String> {
    let engagement = state.storage.get_engagement(&engagement_id).map_err(|err| {
        tracing::error!("reset_practice_lab lookup error: {err}");
        "Could not find that Practice Lab engagement.".to_string()
    })?;
    let existing = state
        .storage
        .get_practice_lab_by_engagement(&engagement_id)
        .ok()
        .flatten();
    let socket_override = state
        .storage
        .get_settings()
        .ok()
        .and_then(|s| s.container_socket_override);

    let on_progress = |line: &str| {
        let _ = send_utf8_line(&progress_channel, line);
    };

    let launched = match reset_juice_shop_lab(
        &state.runtime,
        &engagement,
        existing.as_ref(),
        socket_override.as_deref(),
        &on_progress,
    )
    .await
    {
        Ok(res) => res,
        Err(err) => {
            tracing::error!("reset_juice_shop_lab error: {err}");
            if let Some(mut rec) = existing {
                rec.status = PracticeLabStatus::Error;
                rec.last_message = err.to_string();
                rec.updated_at = Utc::now();
                let _ = state.storage.upsert_practice_lab(&rec);
            }
            return Err(err.to_string());
        }
    };

    let updated_engagement = state
        .storage
        .update_engagement_scope(
            &engagement.id,
            &launched.updated_scope,
            ContainerIsolationMode::Dedicated,
        )
        .map_err(|err| {
            tracing::error!("update lab scope after reset error: {err}");
            "Lab reset, but could not update its scoped container IP.".to_string()
        })?;

    state
        .storage
        .upsert_practice_lab(&launched.record)
        .map_err(|err| {
            tracing::error!("save lab metadata after reset error: {err}");
            "Lab reset, but could not save lab metadata.".to_string()
        })?;

    state.queue.scope_changed(&engagement.id, true);
    Ok(LaunchLabResponse {
        engagement: updated_engagement,
        lab: launched.record,
    })
}

#[tauri::command]
pub fn get_practice_lab(
    state: State<'_, AppState>,
    engagement_id: String,
) -> Result<Option<PracticeLabRecord>, String> {
    state
        .storage
        .get_practice_lab_by_engagement(&engagement_id)
        .map_err(|err| {
            tracing::error!("get_practice_lab error: {err}");
            "Could not load Practice Lab status.".to_string()
        })
}

#[tauri::command]
pub fn list_practice_labs(state: State<'_, AppState>) -> Result<Vec<PracticeLabRecord>, String> {
    state.storage.list_practice_labs().map_err(|err| {
        tracing::error!("list_practice_labs error: {err}");
        "Could not load Practice Labs.".to_string()
    })
}

/// Opens only a strictly verified localhost preview URL (`http://127.0.0.1:<port>`)
/// in the operating system's default browser without passing URLs through a shell.
#[tauri::command]
pub fn open_lab_in_browser(url: String) -> Result<(), String> {
    let trimmed = url.trim();
    let Some(rest) = trimmed.strip_prefix("http://127.0.0.1:") else {
        return Err("Only localhost Practice Lab preview URLs can be opened directly.".into());
    };
    if rest.is_empty() || !rest.bytes().all(|b| b.is_ascii_digit()) || rest.parse::<u16>().is_err()
    {
        return Err("Invalid localhost Practice Lab port.".into());
    }

    open_in_system_browser(trimmed)
}

/// Hands a checked `http(s)` address to the system's browser, without a shell in between.
pub(crate) fn open_in_system_browser(url: &str) -> Result<(), String> {
    #[cfg(target_os = "macos")]
    let status = std::process::Command::new("open").arg(url).status();
    #[cfg(target_os = "linux")]
    let status = std::process::Command::new("xdg-open").arg(url).status();
    #[cfg(target_os = "windows")]
    let status = std::process::Command::new("rundll32")
        .args(["url.dll,FileProtocolHandler", url])
        .status();

    match status {
        Ok(s) if s.success() => Ok(()),
        Ok(_) => Err("Could not open your default browser.".into()),
        Err(err) => {
            tracing::error!("opening the system browser failed: {err}");
            Err("Could not launch your system browser.".into())
        }
    }
}
