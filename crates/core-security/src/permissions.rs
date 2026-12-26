use std::sync::Mutex;

use chrono::Utc;
use core_domain::{
    CapabilityTier, GrantScope, PendingApproval, PermissionDecision, PermissionGrant, ScopePolicy,
    TierPolicyDefault,
};
use thiserror::Error;
use uuid::Uuid;

#[derive(Debug, Error, PartialEq, Eq)]
pub enum SecurityError {
    #[error("pending approval not found: {0}")]
    ApprovalNotFound(String),
    #[error("high-impact or destructive actions cannot be pre-approved (locked to Allow Once)")]
    DestructiveCeilingViolation,
    #[error("security gate lock poisoned")]
    LockPoisoned,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum GateEvaluation {
    ApprovedAutomatically { reason: String },
    NeedsUserApproval,
}

#[derive(Debug, Clone)]
pub struct ResolvedApproval {
    pub approval: PendingApproval,
    pub decision: PermissionDecision,
    pub edited_command: Option<String>,
    pub new_grant: Option<PermissionGrant>,
}

/// Deterministic Progressive Permission Gate with an unbypassable Destructive-Action Ceiling.
pub struct PermissionGate {
    pending: Mutex<Vec<PendingApproval>>,
}

impl Default for PermissionGate {
    fn default() -> Self {
        Self::new()
    }
}

impl PermissionGate {
    pub fn new() -> Self {
        Self {
            pending: Mutex::new(Vec::new()),
        }
    }

    /// Evaluates whether an in-scope tool action is covered by policy/grants or requires
    /// explicit user approval. High-impact/destructive ceiling actions ALWAYS require approval.
    pub fn evaluate_action(
        scope: &ScopePolicy,
        grants: &[PermissionGrant],
        engagement_id: &str,
        tool_id: &str,
        tier: CapabilityTier,
        destructive_ceiling: bool,
    ) -> GateEvaluation {
        // Hard invariant: destructive / lockout-risk actions are ALWAYS locked to Allow Once.
        if destructive_ceiling {
            return GateEvaluation::NeedsUserApproval;
        }

        if tier == CapabilityTier::Tier0Passive {
            return GateEvaluation::ApprovedAutomatically {
                reason: "Passive local analysis (Tier 0)".into(),
            };
        }

        if tier == CapabilityTier::Tier1Discovery
            && scope.discovery_policy == TierPolicyDefault::AutoApproved
        {
            return GateEvaluation::ApprovedAutomatically {
                reason: "Discovery tools auto-approved in Scope & Rules".into(),
            };
        }

        if tier == CapabilityTier::Tier2ActiveScan
            && scope.active_scan_policy == TierPolicyDefault::AutoApproved
        {
            return GateEvaluation::ApprovedAutomatically {
                reason: "Active scanning auto-approved in Scope & Rules".into(),
            };
        }

        // Check active, non-revoked grants for this tool and tier.
        let matched = grants.iter().find(|g| {
            g.revoked_at.is_none()
                && g.tool_id.eq_ignore_ascii_case(tool_id)
                && g.tier >= tier
                && match g.scope {
                    GrantScope::GlobalInScope => true,
                    GrantScope::Engagement => g.engagement_id.as_deref() == Some(engagement_id),
                }
        });

        if let Some(grant) = matched {
            let label = match grant.scope {
                GrantScope::GlobalInScope => "Active global in-scope grant",
                GrantScope::Engagement => "Active engagement grant",
            };
            return GateEvaluation::ApprovedAutomatically {
                reason: format!("{label} for {}", grant.tool_id),
            };
        }

        GateEvaluation::NeedsUserApproval
    }

    pub fn enqueue(&self, approval: PendingApproval) -> Result<PendingApproval, SecurityError> {
        let mut queue = self
            .pending
            .lock()
            .map_err(|_| SecurityError::LockPoisoned)?;
        queue.push(approval.clone());
        Ok(approval)
    }

    pub fn list_pending(
        &self,
        engagement_id: Option<&str>,
    ) -> Result<Vec<PendingApproval>, SecurityError> {
        let queue = self
            .pending
            .lock()
            .map_err(|_| SecurityError::LockPoisoned)?;
        Ok(queue
            .iter()
            .filter(|item| match engagement_id {
                Some(id) => item.engagement_id == id,
                None => true,
            })
            .cloned()
            .collect())
    }

    pub fn clear_for_engagement(&self, engagement_id: &str) -> Result<(), SecurityError> {
        let mut queue = self
            .pending
            .lock()
            .map_err(|_| SecurityError::LockPoisoned)?;
        queue.retain(|item| item.engagement_id != engagement_id);
        Ok(())
    }

    pub fn resolve(
        &self,
        approval_id: &str,
        decision: PermissionDecision,
        edited_command: Option<String>,
    ) -> Result<ResolvedApproval, SecurityError> {
        let mut queue = self
            .pending
            .lock()
            .map_err(|_| SecurityError::LockPoisoned)?;
        let pos = queue
            .iter()
            .position(|a| a.id == approval_id)
            .ok_or_else(|| SecurityError::ApprovalNotFound(approval_id.to_string()))?;

        // Enforce Destructive-Action Ceiling BEFORE mutating queue so invalid decisions
        // never silently drop a pending gate.
        if queue[pos].destructive_ceiling
            && matches!(
                decision,
                PermissionDecision::AllowInEngagement | PermissionDecision::AllowAlwaysInScope
            )
        {
            return Err(SecurityError::DestructiveCeilingViolation);
        }

        let approval = queue.remove(pos);
        let new_grant = match decision {
            PermissionDecision::AllowInEngagement => Some(PermissionGrant {
                id: Uuid::new_v4().to_string(),
                engagement_id: Some(approval.engagement_id.clone()),
                tool_id: approval.tool_id.clone(),
                tier: approval.tier,
                scope: GrantScope::Engagement,
                created_at: Utc::now(),
                revoked_at: None,
            }),
            PermissionDecision::AllowAlwaysInScope => Some(PermissionGrant {
                id: Uuid::new_v4().to_string(),
                engagement_id: None,
                tool_id: approval.tool_id.clone(),
                tier: approval.tier,
                scope: GrantScope::GlobalInScope,
                created_at: Utc::now(),
                revoked_at: None,
            }),
            PermissionDecision::AllowOnce | PermissionDecision::Deny => None,
        };

        Ok(ResolvedApproval {
            approval,
            decision,
            edited_command,
            new_grant,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample_pending(destructive_ceiling: bool) -> PendingApproval {
        PendingApproval {
            id: "appr-1".into(),
            engagement_id: "eng-1".into(),
            tool_id: if destructive_ceiling { "netexec".into() } else { "ffuf".into() },
            tier: if destructive_ceiling {
                CapabilityTier::Tier3HighImpact
            } else {
                CapabilityTier::Tier2ActiveScan
            },
            destructive_ceiling,
            summary: "Test action".into(),
            command_preview: "ffuf -u https://api.staging.acme.test/FUZZ".into(),
            target_display: "api.staging.acme.test".into(),
            max_requests_per_sec: 15,
            created_at: Utc::now(),
        }
    }

    #[test]
    fn destructive_ceiling_cannot_be_preapproved_or_bypassed_by_grants() {
        let mut scope = ScopePolicy::default();
        scope.active_scan_policy = TierPolicyDefault::AutoApproved;

        // Even with a global Tier3 grant in storage, destructive_ceiling must still require approval.
        let forged_grant = PermissionGrant {
            id: "g-1".into(),
            engagement_id: None,
            tool_id: "netexec".into(),
            tier: CapabilityTier::Tier3HighImpact,
            scope: GrantScope::GlobalInScope,
            created_at: Utc::now(),
            revoked_at: None,
        };
        assert_eq!(
            PermissionGate::evaluate_action(
                &scope,
                &[forged_grant],
                "eng-1",
                "netexec",
                CapabilityTier::Tier3HighImpact,
                true,
            ),
            GateEvaluation::NeedsUserApproval
        );

        let gate = PermissionGate::new();
        gate.enqueue(sample_pending(true)).unwrap();
        assert_eq!(
            gate.resolve("appr-1", PermissionDecision::AllowInEngagement, None)
                .unwrap_err(),
            SecurityError::DestructiveCeilingViolation
        );
        // Pending approval remains queued after rejected resolution.
        assert_eq!(gate.list_pending(Some("eng-1")).unwrap().len(), 1);
        let ok = gate
            .resolve("appr-1", PermissionDecision::AllowOnce, None)
            .unwrap();
        assert!(ok.new_grant.is_none());
    }

    #[test]
    fn grant_creation_and_instant_revocation() {
        let scope = ScopePolicy::default(); // Tier2 defaults to AskFirst.
        let gate = PermissionGate::new();
        gate.enqueue(sample_pending(false)).unwrap();
        let resolved = gate
            .resolve("appr-1", PermissionDecision::AllowInEngagement, None)
            .unwrap();
        let mut grant = resolved.new_grant.expect("engagement grant created");

        assert!(matches!(
            PermissionGate::evaluate_action(
                &scope,
                std::slice::from_ref(&grant),
                "eng-1",
                "ffuf",
                CapabilityTier::Tier2ActiveScan,
                false,
            ),
            GateEvaluation::ApprovedAutomatically { .. }
        ));

        // Grant for eng-1 must NEVER approve eng-2.
        assert_eq!(
            PermissionGate::evaluate_action(
                &scope,
                std::slice::from_ref(&grant),
                "eng-2",
                "ffuf",
                CapabilityTier::Tier2ActiveScan,
                false,
            ),
            GateEvaluation::NeedsUserApproval
        );

        // Revocation takes effect immediately.
        grant.revoked_at = Some(Utc::now());
        assert_eq!(
            PermissionGate::evaluate_action(
                &scope,
                &[grant],
                "eng-1",
                "ffuf",
                CapabilityTier::Tier2ActiveScan,
                false,
            ),
            GateEvaluation::NeedsUserApproval
        );
    }
}
