use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};
use uuid::Uuid;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum EngagementPreset {
    WebAppApi,
    ApiOnly,
    InternalAd,
    PracticeLab,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ContainerIsolationMode {
    Shared,
    Dedicated,
}

impl Default for ContainerIsolationMode {
    fn default() -> Self {
        Self::Shared
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AutonomyMode {
    Learn,
    CoPilot,
    Autonomous,
}

impl Default for AutonomyMode {
    fn default() -> Self {
        Self::CoPilot
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TierPolicyDefault {
    AutoApproved,
    AskFirst,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct TestingHours {
    pub enabled: bool,
    /// 24-hour UTC start hour (0..=23).
    pub start_hour_utc: u8,
    /// 24-hour UTC end hour (0..=23).
    pub end_hour_utc: u8,
}

impl Default for TestingHours {
    fn default() -> Self {
        Self {
            enabled: false,
            start_hour_utc: 0,
            end_hour_utc: 23,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ScopePolicy {
    /// Domains, wildcards (`*.staging.acme.test`), CIDRs (`10.10.14.0/24`),
    /// exact IPs, or exact `IP:port` / `host:port` lab targets.
    pub allowed_targets: Vec<String>,
    /// Domains, hosts, or URL path patterns (`/admin/delete/*`) always blocked.
    pub excluded_targets: Vec<String>,
    /// Explicit passive recon API hosts allowed (e.g. crt.sh) when enabled.
    pub passive_recon_allowlist: Vec<String>,
    /// Maximum requests per second across active tools.
    pub max_requests_per_sec: u32,
    pub testing_hours: TestingHours,
    /// Tier 1 safe discovery default inside this engagement.
    pub discovery_policy: TierPolicyDefault,
    /// Tier 2 active scanning/fuzzing default inside this engagement.
    pub active_scan_policy: TierPolicyDefault,
    /// When true, blocks all outbound cloud AI calls deterministically.
    pub local_ai_only: bool,
    /// Optional autonomous spend/step pause cap (e.g. `$5.00 / 40 steps`).
    pub auto_pause_spend_usd: Option<u32>,
    pub auto_pause_steps: Option<u32>,
}

impl Default for ScopePolicy {
    fn default() -> Self {
        Self {
            allowed_targets: Vec::new(),
            excluded_targets: Vec::new(),
            passive_recon_allowlist: Vec::new(),
            max_requests_per_sec: 15,
            testing_hours: TestingHours::default(),
            discovery_policy: TierPolicyDefault::AutoApproved,
            active_scan_policy: TierPolicyDefault::AskFirst,
            local_ai_only: false,
            auto_pause_spend_usd: Some(500), // cents ($5.00)
            auto_pause_steps: Some(40),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Engagement {
    pub id: String,
    /// Short deterministic slug used for isolated workspace UID (`eng_<slug>`).
    pub slug: String,
    pub name: String,
    pub preset: EngagementPreset,
    pub focus_goals: String,
    pub container_mode: ContainerIsolationMode,
    pub autonomy_mode: AutonomyMode,
    pub scope: ScopePolicy,
    pub created_at: DateTime<Utc>,
    pub updated_at: DateTime<Utc>,
}

impl Engagement {
    pub fn generate_id_and_slug() -> (String, String) {
        let id = Uuid::new_v4().to_string();
        // 8 hex characters keep Linux username `eng_<slug>` <= 12 chars (POSIX safe).
        let slug: String = id.chars().filter(|c| *c != '-').take(8).collect();
        (id, slug)
    }

    pub fn workspace_username(&self) -> String {
        format!("eng_{}", self.slug)
    }

    pub fn workspace_dir(&self) -> String {
        format!("/workspaces/eng_{}", self.slug)
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct InitialLoginInput {
    pub label: String,
    pub username: String,
    pub secret: String,
    pub notes: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct CreateEngagementInput {
    pub name: String,
    pub preset: EngagementPreset,
    pub focus_goals: String,
    pub container_mode: ContainerIsolationMode,
    pub autonomy_mode: AutonomyMode,
    pub scope: ScopePolicy,
    pub initial_logins: Vec<InitialLoginInput>,
}
