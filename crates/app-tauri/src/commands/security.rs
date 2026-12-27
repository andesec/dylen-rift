use chrono::Utc;
use core_domain::{
    AuditEntry, AuditOutcome, CapabilityTier, PendingApproval, PermissionDecision, PermissionGrant,
    PlanCheckStatus, SecretKind, VaultSecretMeta,
};
use core_security::{GateEvaluation, PermissionGate, ScopeEnforcer};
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
pub fn list_pending_approvals(
    state: State<'_, AppState>,
    engagement_id: Option<String>,
) -> Result<Vec<PendingApproval>, String> {
    state
        .permission_gate
        .list_pending(engagement_id.as_deref())
        .map_err(|err| {
            tracing::error!("list_pending_approvals error: {err}");
            "Could not load pending approvals.".to_string()
        })
}

#[tauri::command]
pub fn request_tool_approval(
    state: State<'_, AppState>,
    engagement_id: String,
    tool_id: String,
    tier: CapabilityTier,
    destructive_ceiling: bool,
    summary: String,
    command_preview: String,
    target_display: String,
) -> Result<Option<PendingApproval>, String> {
    let engagement = state.storage.get_engagement(&engagement_id).map_err(|err| {
        tracing::error!("request_tool_approval engagement lookup error: {err}");
        "Could not load engagement rules.".to_string()
    })?;

    // Always validate scope BEFORE queuing a permission prompt.
    let scope_check = ScopeEnforcer::check_target(&engagement.scope, &target_display);
    if !scope_check.allowed {
        state.record_scrubbed_audit(
            &engagement_id,
            AuditOutcome::BlockedByScope,
            Some(tool_id),
            Some(target_display),
            &scope_check.reason,
        );
        return Err(format!("Blocked by Scope: {}", scope_check.reason));
    }

    let grants = state
        .storage
        .list_grants_for_engagement(&engagement_id)
        .map_err(|err| {
            tracing::error!("request_tool_approval grants lookup error: {err}");
            "Could not load existing tool approvals.".to_string()
        })?;

    match PermissionGate::evaluate_action(
        &engagement.scope,
        &grants,
        &engagement_id,
        &tool_id,
        tier,
        destructive_ceiling,
    ) {
        GateEvaluation::ApprovedAutomatically { reason } => {
            state.record_scrubbed_audit(
                &engagement_id,
                AuditOutcome::Allowed,
                Some(tool_id),
                Some(target_display),
                &reason,
            );
            Ok(None)
        }
        GateEvaluation::NeedsUserApproval => {
            let scrubbed_cmd = state.scrub_text(&engagement_id, &command_preview);
            let pending = PendingApproval {
                id: Uuid::new_v4().to_string(),
                engagement_id,
                tool_id,
                tier,
                destructive_ceiling,
                summary,
                command_preview: scrubbed_cmd,
                target_display,
                max_requests_per_sec: engagement.scope.max_requests_per_sec,
                created_at: Utc::now(),
            };
            let queued = state.permission_gate.enqueue(pending).map_err(|err| {
                tracing::error!("enqueue approval error: {err}");
                "Could not queue approval request.".to_string()
            })?;
            Ok(Some(queued))
        }
    }
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ApprovedDispatch {
    pub engagement_id: String,
    pub tool_id: String,
    pub command: String,
    pub secret_id: Option<String>,
    pub plan_check_id: Option<String>,
}

#[tauri::command]
pub fn resolve_approval(
    state: State<'_, AppState>,
    approval_id: String,
    decision: PermissionDecision,
    edited_command: Option<String>,
) -> Result<Option<ApprovedDispatch>, String> {
    // Re-validate scope on any edited command BEFORE consuming or approving it.
    if decision != PermissionDecision::Deny {
        if let Some(ref edited) = edited_command {
            let pending_opt = state
                .permission_gate
                .list_pending(None)
                .ok()
                .and_then(|list| list.into_iter().find(|p| p.id == approval_id));
            if let Some(pending) = pending_opt {
                if let Ok(eng) = state.storage.get_engagement(&pending.engagement_id) {
                    for target in core_skills::extract_command_targets(edited) {
                        let check = ScopeEnforcer::check_target(&eng.scope, &target);
                        if !check.allowed {
                            state.record_scrubbed_audit(
                                &pending.engagement_id,
                                AuditOutcome::BlockedByScope,
                                Some(pending.tool_id),
                                Some(target),
                                &check.reason,
                            );
                            return Err(format!("Blocked by Scope: {}", check.reason));
                        }
                    }
                }
            }
        }
    }

    let resolved = state
        .permission_gate
        .resolve(&approval_id, decision, edited_command)
        .map_err(|err| err.to_string())?;

    let queued_dispatch = state
        .queued_dispatches
        .lock()
        .ok()
        .and_then(|mut map| map.remove(&approval_id));

    let decision_label = match decision {
        PermissionDecision::AllowOnce => "Allow once",
        PermissionDecision::AllowInEngagement => "Allow in this engagement",
        PermissionDecision::AllowAlwaysInScope => "Allow always (in scope)",
        PermissionDecision::Deny => "Deny",
    };

    if let Some(ref grant) = resolved.new_grant {
        state.storage.insert_grant(grant).map_err(|err| {
            tracing::error!("insert_grant failed: {err}");
            "Could not save tool approval.".to_string()
        })?;
        state.record_scrubbed_audit(
            &resolved.approval.engagement_id,
            AuditOutcome::GrantCreated,
            Some(resolved.approval.tool_id.clone()),
            Some(resolved.approval.target_display.clone()),
            &format!("Approved {} ({decision_label})", resolved.approval.tool_id),
        );
    }

    let outcome = match decision {
        PermissionDecision::Deny => AuditOutcome::DeniedByUser,
        _ => AuditOutcome::Allowed,
    };
    let detail = match decision {
        PermissionDecision::Deny => format!("Denied {}", resolved.approval.tool_id),
        _ => format!("Allowed {} ({decision_label})", resolved.approval.tool_id),
    };
    state.record_scrubbed_audit(
        &resolved.approval.engagement_id,
        outcome,
        Some(resolved.approval.tool_id.clone()),
        Some(resolved.approval.target_display),
        &detail,
    );

    if decision == PermissionDecision::Deny {
        if let Some(q) = queued_dispatch {
            if let Some(check_id) = q.plan_check_id {
                let _ = state.storage.update_plan_check_status(
                    &q.engagement_id,
                    &check_id,
                    PlanCheckStatus::Queued,
                );
            }
        }
        return Ok(None);
    }

    let dispatch = queued_dispatch.map(|q| ApprovedDispatch {
        engagement_id: q.engagement_id,
        tool_id: q.tool_id,
        command: resolved
            .edited_command
            .filter(|s| !s.trim().is_empty())
            .unwrap_or(q.command),
        secret_id: q.secret_id,
        plan_check_id: q.plan_check_id,
    });

    Ok(dispatch)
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
