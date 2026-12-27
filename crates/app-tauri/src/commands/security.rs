use chrono::Utc;
use core_domain::{
    AuditEntry, AuditOutcome, PermissionGrant, SecretKind, VaultSecretMeta,
};
use core_security::ScopeEnforcer;
use serde::Serialize;
use tauri::State;
use uuid::Uuid;

use crate::AppState;

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ScopeCheckResult {
    pub allowed: bool,
    pub reason: String,
}

#[tauri::command]
pub fn check_target_scope(
    state: State<'_, AppState>,
    engagement_id: String,
    target: String,
) -> Result<ScopeCheckResult, String> {
    let engagement = state.storage.get_engagement(&engagement_id).map_err(|err| {
        tracing::error!("check_target_scope lookup error: {err}");
        "Could not load engagement scope.".to_string()
    })?;

    let decision = ScopeEnforcer::check_target(&engagement.scope, &target);
    let outcome = if decision.allowed {
        AuditOutcome::Allowed
    } else {
        AuditOutcome::BlockedByScope
    };
    state.record_scrubbed_audit(
        &engagement_id,
        outcome,
        None,
        Some(target),
        &decision.reason,
    );

    Ok(ScopeCheckResult {
        allowed: decision.allowed,
        reason: decision.reason,
    })
}

#[tauri::command]
pub fn list_vault_secrets(
    state: State<'_, AppState>,
    engagement_id: String,
) -> Result<Vec<VaultSecretMeta>, String> {
    state.storage.list_vault_meta(&engagement_id).map_err(|err| {
        tracing::error!("list_vault_secrets error: {err}");
        "Could not load saved logins.".to_string()
    })
}

#[tauri::command]
pub fn add_vault_secret(
    state: State<'_, AppState>,
    engagement_id: String,
    label: String,
    username: String,
    secret: String,
    kind: SecretKind,
    notes: String,
) -> Result<VaultSecretMeta, String> {
    let engagement = state.storage.get_engagement(&engagement_id).map_err(|err| {
        tracing::error!("add_vault_secret lookup error: {err}");
        "Could not find that engagement.".to_string()
    })?;

    let clean_label = label.trim().to_string();
    if clean_label.is_empty() || secret.is_empty() {
        return Err("Provide both a label and a password or token.".into());
    }

    let secret_id = Uuid::new_v4().to_string();
    let short: String = secret_id.chars().filter(|c| *c != '-').take(6).collect();
    let label_slug: String = clean_label
        .to_ascii_lowercase()
        .chars()
        .map(|c| if c.is_ascii_alphanumeric() { c } else { '_' })
        .take(20)
        .collect();
    let handle = format!("vault://eng_{}/{label_slug}_{short}", engagement.slug);

    state
        .vault
        .set_secret(&secret_id, Some(engagement_id.clone()), secret)
        .map_err(|err| {
            tracing::error!("vault set_secret failed: {err}");
            "Could not seal that credential in the encrypted vault.".to_string()
        })?;

    let meta = VaultSecretMeta {
        id: secret_id.clone(),
        engagement_id: Some(engagement_id),
        handle,
        label: clean_label,
        username: username.trim().to_string(),
        kind,
        notes: notes.trim().to_string(),
        created_at: Utc::now(),
    };

    if let Err(err) = state.storage.upsert_vault_meta(&meta) {
        tracing::error!("upsert_vault_meta failed: {err}");
        let _ = state.vault.delete_secret(&secret_id);
        return Err("Could not save credential metadata.".to_string());
    }

    Ok(meta)
}

#[tauri::command]
pub fn reveal_vault_secret(
    state: State<'_, AppState>,
    engagement_id: String,
    secret_id: String,
) -> Result<String, String> {
    let metas = state.storage.list_vault_meta(&engagement_id).map_err(|err| {
        tracing::error!("reveal_vault_secret meta error: {err}");
        "Could not verify credential ownership.".to_string()
    })?;
    let owned = metas.iter().find(|m| m.id == secret_id).ok_or_else(|| {
        "That credential does not belong to the active engagement.".to_string()
    })?;

    state.vault.ask_again();
    let secret = state.vault.get_secret(&secret_id).map_err(|err| {
        tracing::error!("reveal_vault_secret unlock error: {err}");
        "Could not unlock that credential from the encrypted vault.".to_string()
    })?;

    state.record_scrubbed_audit(
        &engagement_id,
        AuditOutcome::SecretAccessed,
        None,
        Some(owned.handle.clone()),
        &format!("Operator revealed local credential '{}'", owned.label),
    );

    Ok((*secret).clone())
}

#[tauri::command]
pub fn delete_vault_secret(
    state: State<'_, AppState>,
    engagement_id: String,
    secret_id: String,
) -> Result<(), String> {
    let metas = state.storage.list_vault_meta(&engagement_id).map_err(|err| {
        tracing::error!("delete_vault_secret meta error: {err}");
        "Could not verify credential ownership.".to_string()
    })?;
    if !metas.iter().any(|m| m.id == secret_id) {
        return Err("That credential does not belong to the active engagement.".into());
    }

    state.vault.delete_secret(&secret_id).map_err(|err| {
        tracing::error!("vault delete_secret error: {err}");
        "Could not remove credential from the encrypted vault.".to_string()
    })?;
    state.storage.delete_vault_meta(&secret_id).map_err(|err| {
        tracing::error!("delete_vault_meta error: {err}");
        "Could not remove credential record.".to_string()
    })?;
    Ok(())
}

#[tauri::command]
pub fn list_grants(
    state: State<'_, AppState>,
    engagement_id: String,
) -> Result<Vec<PermissionGrant>, String> {
    state
        .storage
        .list_grants_for_engagement(&engagement_id)
        .map_err(|err| {
            tracing::error!("list_grants error: {err}");
            "Could not load active tool approvals.".to_string()
        })
}

#[tauri::command]
pub fn revoke_grant(
    state: State<'_, AppState>,
    engagement_id: String,
    grant_id: String,
) -> Result<(), String> {
    let grants = state
        .storage
        .list_grants_for_engagement(&engagement_id)
        .map_err(|err| {
            tracing::error!("revoke_grant ownership check error: {err}");
            "Could not verify tool approval ownership.".to_string()
        })?;
    let owned = grants.iter().find(|g| g.id == grant_id).ok_or_else(|| {
        "That tool approval does not belong to the active engagement.".to_string()
    })?;

    state.storage.revoke_grant(&grant_id).map_err(|err| {
        tracing::error!("revoke_grant error: {err}");
        "Could not revoke that tool approval.".to_string()
    })?;
    state.record_scrubbed_audit(
        &engagement_id,
        AuditOutcome::GrantRevoked,
        Some(owned.tool_id.clone()),
        None,
        &format!("Revoked approval for {}", owned.tool_id),
    );
    Ok(())
}

#[tauri::command]
pub fn revoke_all_engagement_grants(
    state: State<'_, AppState>,
    engagement_id: String,
) -> Result<usize, String> {
    let count = state
        .storage
        .revoke_all_engagement_grants(&engagement_id)
        .map_err(|err| {
            tracing::error!("revoke_all_engagement_grants error: {err}");
            "Could not revoke active tool approvals.".to_string()
        })?;
    if count > 0 {
        state.record_scrubbed_audit(
            &engagement_id,
            AuditOutcome::GrantRevoked,
            None,
            None,
            &format!("Revoked {count} approved tool grant(s) for this engagement"),
        );
    }
    Ok(count)
}

#[tauri::command]
pub fn list_audit_entries(
    state: State<'_, AppState>,
    engagement_id: String,
    limit: Option<usize>,
) -> Result<Vec<AuditEntry>, String> {
    state
        .storage
        .list_audit_entries(&engagement_id, limit.unwrap_or(50).min(500))
        .map_err(|err| {
            tracing::error!("list_audit_entries error: {err}");
            "Could not load the security audit log.".to_string()
        })
}
