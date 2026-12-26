use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CapabilityTier {
    /// Passive / local analysis — allowed by default.
    Tier0Passive = 0,
    /// Safe in-scope discovery (subfinder, httpx, nmap discovery).
    Tier1Discovery = 1,
    /// Active fuzzing and intrusive scanning (ffuf, active nuclei, sqlmap detection).
    Tier2ActiveScan = 2,
    /// Exploitation, credential spraying, payload upload, tunneling.
    Tier3HighImpact = 3,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PermissionDecision {
    AllowOnce,
    AllowInEngagement,
    AllowAlwaysInScope,
    Deny,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum GrantScope {
    Engagement,
    GlobalInScope,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct PermissionGrant {
    pub id: String,
    pub engagement_id: Option<String>,
    pub tool_id: String,
    pub tier: CapabilityTier,
    pub scope: GrantScope,
    pub created_at: DateTime<Utc>,
    pub revoked_at: Option<DateTime<Utc>>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct PendingApproval {
    pub id: String,
    pub engagement_id: String,
    pub tool_id: String,
    pub tier: CapabilityTier,
    /// True for destructive payloads, lockout-risk spraying, or persistence:
    /// locked strictly to `AllowOnce` (Destructive-Action Ceiling).
    pub destructive_ceiling: bool,
    pub summary: String,
    pub command_preview: String,
    pub target_display: String,
    pub max_requests_per_sec: u32,
    pub created_at: DateTime<Utc>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AuditOutcome {
    Allowed,
    BlockedByScope,
    DeniedByUser,
    GrantCreated,
    GrantRevoked,
    FirewallSelfTestPassed,
    FirewallSelfTestFailed,
    SecretAccessed,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct AuditEntry {
    pub id: String,
    pub engagement_id: String,
    pub outcome: AuditOutcome,
    pub tool_id: Option<String>,
    pub target: Option<String>,
    /// Always scrubbed before persistence — never contains plaintext secrets.
    pub detail: String,
    pub created_at: DateTime<Utc>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SecretKind {
    TargetLogin,
    ApiToken,
    SessionCookie,
    SshKey,
    ProviderApiKey,
}

/// Non-secret metadata safe to display in UI lists and persist in SQLite.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct VaultSecretMeta {
    pub id: String,
    pub engagement_id: Option<String>,
    /// Opaque handle passed to tools / AI (e.g. `vault://eng_a/user_b`).
    pub handle: String,
    pub label: String,
    pub username: String,
    pub kind: SecretKind,
    pub notes: String,
    pub created_at: DateTime<Utc>,
}
