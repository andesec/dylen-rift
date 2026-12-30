use chrono::Utc;
use core_domain::{
    AuditOutcome, ContainerIsolationMode, CreateEngagementInput, Engagement, EngagementPreset, ScopePolicy,
    SecretKind, VaultSecretMeta,
};
use core_security::validate_scope_policy;
use core_skills::default_plan_checks;
use serde::Serialize;
use tauri::State;
use uuid::Uuid;

use crate::runtime::ExecutionBackend;
use crate::AppState;

#[tauri::command]
pub fn list_engagements(state: State<'_, AppState>) -> Result<Vec<Engagement>, String> {
    state.storage.list_engagements().map_err(|err| {
        tracing::error!("failed to list engagements: {err}");
        "Could not load your engagements.".to_string()
    })
}

#[tauri::command]
pub fn create_engagement(
    state: State<'_, AppState>,
    input: CreateEngagementInput,
) -> Result<Engagement, String> {
    let name = input.name.trim().to_string();
    if name.is_empty() {
        return Err("Give this engagement a name before saving.".into());
    }

    validate_scope_policy(&input.scope).map_err(|err| err.to_string())?;

    let (id, slug) = Engagement::generate_id_and_slug();
    let now = Utc::now();
    let engagement = Engagement {
        id: id.clone(),
        slug: slug.clone(),
        name,
        preset: input.preset,
        focus_goals: input.focus_goals,
        // Practice Labs always run in a Dedicated Container on an isolated Docker network.
        container_mode: if input.preset == EngagementPreset::PracticeLab {
            ContainerIsolationMode::Dedicated
        } else {
            input.container_mode
        },
        autonomy_mode: input.autonomy_mode,
        scope: input.scope,
        created_at: now,
        updated_at: now,
    };

    state.storage.create_engagement(&engagement).map_err(|err| {
        tracing::error!("create_engagement db error: {err}");
        "Could not save the new engagement.".to_string()
    })?;

    let checks = default_plan_checks(&id, engagement.preset);
    if let Err(err) = state.storage.seed_plan_checks(&id, &checks) {
        tracing::warn!("could not seed starting plan checks: {err}");
    }

    for (idx, login) in input.initial_logins.into_iter().enumerate() {
        let secret_id = Uuid::new_v4().to_string();
        let handle_slug: String = login
            .label
            .to_ascii_lowercase()
            .chars()
            .map(|c| if c.is_ascii_alphanumeric() { c } else { '_' })
            .take(24)
            .collect();
        let handle = format!("vault://eng_{slug}/{handle_slug}_{idx}");
        let meta = VaultSecretMeta {
            id: secret_id.clone(),
            engagement_id: Some(id.clone()),
            handle,
            label: login.label,
            username: login.username,
            kind: SecretKind::TargetLogin,
            notes: login.notes,
            created_at: Utc::now(),
        };

        if let Err(err) = state
            .vault
            .set_secret(&secret_id, Some(id.clone()), login.secret)
        {
            tracing::error!("failed to store initial login in vault: {err}");
            let _ = state.vault.delete_engagement_secrets(&id);
            let _ = state.storage.delete_engagement(&id);
            return Err("Could not save initial login credentials in the encrypted vault.".into());
        }

        if let Err(err) = state.storage.upsert_vault_meta(&meta) {
            tracing::error!("failed to save vault metadata: {err}");
            let _ = state.vault.delete_engagement_secrets(&id);
            let _ = state.storage.delete_engagement(&id);
            return Err("Could not save login metadata for this engagement.".into());
        }
    }

    Ok(engagement)
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct UpdatedScope {
    engagement: Engagement,
    /// Why the running container doesn't enforce it yet.
    container_problem: Option<String>,
}

#[tauri::command]
pub async fn update_engagement_scope(
    state: State<'_, AppState>,
    engagement_id: String,
    scope: ScopePolicy,
    container_mode: ContainerIsolationMode,
) -> Result<UpdatedScope, String> {
    validate_scope_policy(&scope).map_err(|err| err.to_string())?;

    let previous = state.storage.get_engagement(&engagement_id).map_err(|err| {
        tracing::error!("update_engagement_scope lookup error: {err}");
        "Could not find that engagement.".to_string()
    })?;

    if previous.preset == EngagementPreset::PracticeLab
        && container_mode != ContainerIsolationMode::Dedicated
    {
        return Err(
            "Practice Labs always run in a Dedicated Container on an isolated network.".into(),
        );
    }

    let updated = state
        .storage
        .update_engagement_scope(&engagement_id, &scope, container_mode)
        .map_err(|err| {
            tracing::error!("update_engagement_scope db error: {err}");
            "Could not update Scope & Rules.".to_string()
        })?;

    if updated.scope.local_ai_only {
        state.chat_runs.stop_cloud(&engagement_id);
    }

    let socket_override = state
        .storage
        .get_settings()
        .ok()
        .and_then(|s| s.container_socket_override);

    // If switching between Shared and Dedicated container mode, tear down stale
    // firewall/DNS rules on the previous container before syncing the new target.
    if previous.container_mode != updated.container_mode {
        if let Err(err) = state
            .runtime
            .remove_scope(&previous, socket_override.as_deref())
            .await
        {
            tracing::warn!("previous container scope cleanup warning: {err}");
        }
    }

    if previous.scope.testing_hours != updated.scope.testing_hours {
        let hours = &updated.scope.testing_hours;
        let now = if hours.enabled {
            hours.describe()
        } else {
            "any time".into()
        };
        state.record_scrubbed_audit(
            &engagement_id,
            AuditOutcome::TestingHoursChanged,
            None,
            None,
            &format!("Testing hours are now: {now}"),
        );
    }

    if previous.scope.hide_personal_data != updated.scope.hide_personal_data {
        state.record_scrubbed_audit(
            &engagement_id,
            AuditOutcome::PersonalDataChanged,
            None,
            None,
            if updated.scope.hide_personal_data {
                "Personal data is hidden from AI from now on"
            } else {
                "Personal data is no longer hidden from AI"
            },
        );
    }

    // Until the container has the new rules, nothing runs in it: every start checks them.
    let container_problem = state
        .runtime
        .apply_scope(&updated, socket_override.as_deref())
        .await
        .err()
        .map(|err| {
            tracing::error!("the container didn't take the new scope: {err}");
            err.to_string()
        });
    let reach = !previous.scope.same_reach(&updated.scope);
    state.queue.scope_changed(&engagement_id, reach);

    Ok(UpdatedScope {
        engagement: updated,
        container_problem,
    })
}

#[tauri::command]
pub async fn delete_engagement(
    state: State<'_, AppState>,
    engagement_id: String,
) -> Result<(), String> {
    let engagement = state.storage.get_engagement(&engagement_id).map_err(|err| {
        tracing::error!("delete_engagement lookup error: {err}");
        "Could not find that engagement.".to_string()
    })?;

    state.chat_runs.stop_all(&engagement_id);
    state.queue.stop_all(&engagement_id);
    state.run_screens.forget(&engagement_id);
    state.web.forget(&engagement_id);
    state.pty_manager.close_all_for_engagement(&engagement_id).await;
    if let Err(err) = state.vault.delete_engagement_secrets(&engagement_id) {
        tracing::error!("failed wiping vault secrets for deleted engagement: {err}");
        return Err("Could not remove this engagement's saved credentials from the vault.".into());
    }

    let socket_override = state
        .storage
        .get_settings()
        .ok()
        .and_then(|s| s.container_socket_override);
    if let Err(err) = state
        .runtime
        .cleanup_engagement(&engagement, socket_override.as_deref())
        .await
    {
        tracing::warn!("container workspace cleanup warning: {err}");
    }

    state.storage.delete_engagement(&engagement_id).map_err(|err| {
        tracing::error!("delete_engagement db error: {err}");
        "Could not delete the engagement record.".to_string()
    })
}
