use chrono::{DateTime, Duration, NaiveTime, Timelike, Utc};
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

/// When testing is allowed, each day. The end itself is outside, and the window may cross midnight.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", default)]
pub struct TestingHours {
    pub enabled: bool,
    /// Minutes after midnight UTC, 0..=1439.
    pub start_minute_utc: u16,
    pub end_minute_utc: u16,
}

/// What the "Public lookup sites" switch allows. Each knows subdomains and needs no account.
pub const PUBLIC_LOOKUP_SITES: [&str; 4] = [
    "crt.sh",
    "api.hackertarget.com",
    "rapiddns.io",
    "web.archive.org",
];

pub const MINUTES_PER_DAY: u16 = 24 * 60;

impl TestingHours {
    pub fn is_open(&self, now: DateTime<Utc>) -> bool {
        if !self.enabled {
            return true;
        }
        let minute = (now.hour() * 60 + now.minute()) as u16;
        if self.start_minute_utc <= self.end_minute_utc {
            (self.start_minute_utc..self.end_minute_utc).contains(&minute)
        } else {
            minute >= self.start_minute_utc || minute < self.end_minute_utc
        }
    }

    /// When the window closes, or opens again if it is closed now.
    pub fn next_change(&self, now: DateTime<Utc>) -> Option<DateTime<Utc>> {
        if !self.enabled {
            return None;
        }
        let next = if self.is_open(now) {
            self.end_minute_utc
        } else {
            self.start_minute_utc
        };
        let midnight = now.date_naive().and_time(NaiveTime::MIN).and_utc();
        let today = midnight + Duration::minutes(next.into());
        Some(if today > now {
            today
        } else {
            today + Duration::days(1)
        })
    }

    pub fn describe(&self) -> String {
        let time = |minute: u16| format!("{:02}:{:02}", minute / 60, minute % 60);
        format!(
            "{} to {} UTC",
            time(self.start_minute_utc),
            time(self.end_minute_utc)
        )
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
    /// Public lookup sites a tool may ask about the target, such as crt.sh. They can be reached, but
    /// are never a target themselves.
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
    /// Personal, health and card data from targets reaches a model only as stand-ins.
    #[serde(default = "yes")]
    pub hide_personal_data: bool,
    /// The agent pauses after this much for one message, in cents, or after this many steps.
    /// `None` is no limit.
    pub auto_pause_spend_usd: Option<u32>,
    pub auto_pause_steps: Option<u32>,
}

fn yes() -> bool {
    true
}

impl ScopePolicy {
    /// Whether both let the same traffic through, apart from testing hours.
    pub fn same_reach(&self, other: &Self) -> bool {
        self.allowed_targets == other.allowed_targets
            && self.excluded_targets == other.excluded_targets
            && self.passive_recon_allowlist == other.passive_recon_allowlist
    }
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
            hide_personal_data: true,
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
