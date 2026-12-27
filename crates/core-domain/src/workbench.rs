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
    Dispatch,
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
pub struct Thread {
    pub id: String,
    pub engagement_id: String,
    pub parent_thread_id: Option<String>,
    pub title: String,
    pub created_at: DateTime<Utc>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Turn {
    pub id: String,
    pub thread_id: String,
    pub role: String,
    pub content: String,
    pub created_at: DateTime<Utc>,
}
