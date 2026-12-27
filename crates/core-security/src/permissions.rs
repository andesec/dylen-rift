use chrono::Utc;
use core_domain::{
    CapabilityTier, GrantScope, PermissionDecision, PermissionGrant, ScopePolicy,
    TierPolicyDefault,
};
use thiserror::Error;
use uuid::Uuid;

#[derive(Debug, Error, PartialEq, Eq)]
pub enum SecurityError {
    #[error("this can only be allowed once at a time")]
    DestructiveCeilingViolation,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum GateEvaluation {
    ApprovedAutomatically { reason: String },
    NeedsUserApproval,
}

/// Decides what may run without asking. Keeps nothing itself: what waits is in the queue.
pub struct PermissionGate;

impl PermissionGate {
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

    /// The lasting approval a decision creates, if any. `once_only` actions never get one.
    pub fn grant_for(
        decision: PermissionDecision,
        engagement_id: &str,
        tool_id: &str,
        tier: CapabilityTier,
        once_only: bool,
    ) -> Result<Option<PermissionGrant>, SecurityError> {
        let scope = match decision {
            PermissionDecision::AllowOnce | PermissionDecision::Deny => return Ok(None),
            _ if once_only => return Err(SecurityError::DestructiveCeilingViolation),
            PermissionDecision::AllowInEngagement => GrantScope::Engagement,
            PermissionDecision::AllowAlwaysInScope => GrantScope::GlobalInScope,
        };
        Ok(Some(PermissionGrant {
            id: Uuid::new_v4().to_string(),
            engagement_id: (scope == GrantScope::Engagement).then(|| engagement_id.to_string()),
            tool_id: tool_id.to_string(),
            tier,
            scope,
            created_at: Utc::now(),
            revoked_at: None,
        }))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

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

        let grant = |decision| {
            PermissionGate::grant_for(
                decision,
                "eng-1",
                "netexec",
                CapabilityTier::Tier3HighImpact,
                true,
            )
        };
        assert_eq!(
            grant(PermissionDecision::AllowInEngagement),
            Err(SecurityError::DestructiveCeilingViolation)
        );
        assert_eq!(grant(PermissionDecision::AllowOnce), Ok(None));
    }

    #[test]
    fn grant_creation_and_instant_revocation() {
        let scope = ScopePolicy::default(); // Tier2 defaults to AskFirst.
        let mut grant = PermissionGate::grant_for(
            PermissionDecision::AllowInEngagement,
            "eng-1",
            "ffuf",
            CapabilityTier::Tier2ActiveScan,
            false,
        )
        .unwrap()
        .expect("engagement grant created");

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
