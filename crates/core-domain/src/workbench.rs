use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};

use crate::ContainerIsolationMode;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum OrbitTheme {
    Classic,
    Focus,
    Forest,
    Ocean,
    Cliff,
    Library,
    Aurora,
}

impl Default for OrbitTheme {
    fn default() -> Self {
        Self::Classic
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ThemeMode {
    /// Follow the operating system's light/dark appearance.
    System,
    Dark,
    Light,
}

impl Default for ThemeMode {
    fn default() -> Self {
        Self::System
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct AppSettings {
    pub orbit_theme: OrbitTheme,
    pub theme_mode: ThemeMode,
    /// Drops accent colors from whichever theme is active. Settings saved before this existed read as off.
    #[serde(default)]
    pub monochrome: bool,
    pub default_container_mode: ContainerIsolationMode,
    /// Optional explicit Docker/Podman socket URI overriding auto-discovery.
    pub container_socket_override: Option<String>,
    /// Software GL / DMABUF workaround preference for Linux/ChromeOS Crostini.
    pub disable_webkit_dmabuf: bool,
    /// System notifications when Rift needs the user and isn't in front.
    #[serde(default = "on")]
    pub desktop_alerts: bool,
}

fn on() -> bool {
    true
}

impl Default for AppSettings {
    fn default() -> Self {
        Self {
            orbit_theme: OrbitTheme::Classic,
            theme_mode: ThemeMode::System,
            monochrome: false,
            default_container_mode: ContainerIsolationMode::Shared,
            container_socket_override: None,
            disable_webkit_dmabuf: false,
            desktop_alerts: true,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AssetKind {
    Host,
    Endpoint,
    Service,
    UploadedFile,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Asset {
    pub id: String,
    pub engagement_id: String,
    pub kind: AssetKind,
    pub name: String,
    pub metadata_json: String,
    pub created_at: DateTime<Utc>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PlanCheckStatus {
    Queued,
    Running,
    NeedsApproval,
    Done,
    Skipped,
    DeadEnd,
    ConfirmedFinding,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct PlanCheck {
    pub id: String,
    pub engagement_id: String,
    pub phase_name: String,
    pub title: String,
    pub subtitle: String,
    pub tool_id: Option<String>,
    pub status: PlanCheckStatus,
    pub sort_order: i32,
    pub notes: String,
    pub last_block_id: Option<String>,
    /// The user chose this state, so the agent leaves it alone.
    pub settled_by_user: bool,
    pub updated_at: DateTime<Utc>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct AssetCounts {
    pub hosts: usize,
    pub endpoints: usize,
    pub services: usize,
    pub uploaded_files: usize,
    pub saved_logins: usize,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TerminalBlockOrigin {
    Human,
    /// The user ran a tool.
    Dispatch,
    Agent,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct TerminalSessionRecord {
    pub id: String,
    pub engagement_id: String,
    pub title: String,
    pub created_at: DateTime<Utc>,
    pub closed_at: Option<DateTime<Utc>>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct TerminalCommandBlock {
    pub id: String,
    pub session_id: String,
    pub engagement_id: String,
    pub origin: TerminalBlockOrigin,
    pub tool_id: Option<String>,
    /// Always scrubbed before SQLite persistence.
    pub command: String,
    pub cwd: String,
    /// Always scrubbed before SQLite persistence.
    pub output_scrubbed: String,
    pub exit_code: Option<i32>,
    pub duration_ms: Option<u64>,
    pub started_at: DateTime<Utc>,
    pub finished_at: Option<DateTime<Utc>>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PracticeLabKind {
    JuiceShop,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PracticeLabStatus {
    Stopped,
    Provisioning,
    Running,
    Error,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct PracticeLabRecord {
    pub id: String,
    pub engagement_id: String,
    pub kind: PracticeLabKind,
    pub container_name: String,
    pub network_name: String,
    pub internal_target: String,
    pub internal_ip: Option<String>,
    pub host_port: Option<u16>,
    pub preview_url: Option<String>,
    pub status: PracticeLabStatus,
    pub last_message: String,
    pub created_at: DateTime<Utc>,
    pub updated_at: DateTime<Utc>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum FindingSeverity {
    Critical,
    High,
    Medium,
    Low,
    Info,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum VerificationStatus {
    Confirmed,
    NeedsCheck,
    FalsePositive,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Finding {
    pub id: String,
    pub engagement_id: String,
    pub title: String,
    pub severity: FindingSeverity,
    pub status: VerificationStatus,
    pub cwe: Option<String>,
    pub summary: String,
    pub created_at: DateTime<Utc>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct EvidenceArtifact {
    pub id: String,
    pub engagement_id: String,
    pub finding_id: Option<String>,
    pub sha256: String,
    pub relative_path: String,
    pub media_type: String,
    pub byte_len: u64,
    pub created_at: DateTime<Utc>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ChatThread {
    pub id: String,
    pub engagement_id: String,
    /// The thread this one was forked from.
    pub parent_thread_id: Option<String>,
    pub title: String,
    /// The model it uses. `None` until one is chosen, or when its connection was removed.
    pub connection_id: Option<String>,
    pub model_id: Option<String>,
    /// The thinking level chosen here. `None` follows the model.
    pub level: Option<crate::ThinkingLevel>,
    /// Shared by a thread and its forks, so a provider can reuse what they have in common.
    #[serde(skip)]
    pub cache_key: String,
    /// The engagement as it was described when the thread started. Never changes.
    #[serde(skip)]
    pub context_text: String,
    /// The scope the model was last told about.
    #[serde(skip)]
    pub told_scope: String,
    pub created_at: DateTime<Utc>,
    pub updated_at: DateTime<Utc>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TurnRole {
    User,
    Assistant,
    /// Results of the lookups and runs the assistant asked for.
    Tool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TurnStatus {
    /// Still arriving.
    Streaming,
    Complete,
    /// The connection broke off partway, or Rift was closed.
    CutOff,
    /// The user pressed Stop.
    Stopped,
    /// The provider or model declined.
    Refused,
    /// Nothing arrived.
    Failed,
    /// A limit was reached. The user can let it go on.
    Paused,
    /// The user asked for another try. Kept, but neither shown nor sent.
    Replaced,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ChatTurn {
    pub id: String,
    pub thread_id: String,
    pub seq: i64,
    pub role: TurnRole,
    pub status: TurnStatus,
    /// What the user reads.
    pub content: String,
    /// What a model gets to read, as JSON.
    #[serde(skip)]
    pub parts_json: String,
    /// What the user attached to this message, as shown.
    pub mentions: Vec<String>,
    /// The model that wrote it.
    pub model: Option<String>,
    /// Something the user should know about it, such as why it stopped.
    pub notice: Option<String>,
    pub created_at: DateTime<Utc>,
}

/// A summary that stands in for the start of a long thread.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ThreadCheckpoint {
    pub thread_id: String,
    /// The last turn it covers.
    pub upto_seq: i64,
    /// The last turn there was when it was made.
    pub made_at_seq: i64,
    pub summary: String,
    pub created_at: DateTime<Utc>,
}
