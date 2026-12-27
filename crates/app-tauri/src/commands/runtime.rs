use core_domain::{AuditOutcome, FirewallSelfTestReport};
use tauri::ipc::{Channel, InvokeResponseBody};
use tauri::State;

use crate::ipc_stream::send_utf8_line;
use crate::runtime::{ContainerProvisionStatus, ExecutionBackend};
use crate::AppState;

#[tauri::command]
pub async fn provision_engagement_container(
    state: State<'_, AppState>,
    engagement_id: String,
    progress_channel: Channel<InvokeResponseBody>,
) -> Result<ContainerProvisionStatus, String> {
    let engagement = state.storage.get_engagement(&engagement_id).map_err(|err| {
        tracing::error!("provision lookup error: {err}");
        "Could not find that engagement.".to_string()
    })?;
    let socket_override = state
        .storage
        .get_settings()
        .ok()
        .and_then(|s| s.container_socket_override);

    let on_progress = |line: &str| {
        let _ = send_utf8_line(&progress_channel, line);
    };

    let status = state
        .runtime
        .provision_for_engagement(&engagement, socket_override.as_deref(), &on_progress)
        .await
        .map_err(|err| {
            tracing::error!("provision_engagement_container error: {err}");
            err.to_string()
        })?;

    if let Some(ref report) = status.self_test {
        let outcome = if report.passed {
            AuditOutcome::FirewallSelfTestPassed
        } else {
            AuditOutcome::FirewallSelfTestFailed
        };
        state.record_scrubbed_audit(
            &engagement_id,
            outcome,
            None,
            Some(status.container_name.clone()),
            &report.diagnostic,
        );
    }
    state.queue.kick(&engagement_id);

    Ok(status)
}

#[tauri::command]
pub async fn get_container_status(
    state: State<'_, AppState>,
    engagement_id: String,
) -> Result<ContainerProvisionStatus, String> {
    let engagement = state.storage.get_engagement(&engagement_id).map_err(|err| {
        tracing::error!("get_container_status lookup error: {err}");
        "Could not find that engagement.".to_string()
    })?;
    let socket_override = state
        .storage
        .get_settings()
        .ok()
        .and_then(|s| s.container_socket_override);

    state
        .runtime
        .status_for_engagement(&engagement, socket_override.as_deref())
        .await
        .map_err(|err| {
            tracing::error!("get_container_status error: {err}");
            "Could not check container status.".to_string()
        })
}

#[tauri::command]
pub async fn run_firewall_self_test(
    state: State<'_, AppState>,
    engagement_id: String,
) -> Result<FirewallSelfTestReport, String> {
    let engagement = state.storage.get_engagement(&engagement_id).map_err(|err| {
        tracing::error!("run_firewall_self_test lookup error: {err}");
        "Could not find that engagement.".to_string()
    })?;
    let socket_override = state
        .storage
        .get_settings()
        .ok()
        .and_then(|s| s.container_socket_override);

    let report = state
        .runtime
        .run_firewall_self_test(&engagement, socket_override.as_deref())
        .await
        .map_err(|err| {
            tracing::error!("run_firewall_self_test error: {err}");
            err.to_string()
        })?;

    let outcome = if report.passed {
        AuditOutcome::FirewallSelfTestPassed
    } else {
        AuditOutcome::FirewallSelfTestFailed
    };
    state.record_scrubbed_audit(
        &engagement_id,
        outcome,
        None,
        None,
        &report.diagnostic,
    );

    Ok(report)
}
