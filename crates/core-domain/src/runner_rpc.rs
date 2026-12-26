use serde::{Deserialize, Serialize};

use crate::ScopePolicy;

/// Maximum binary RPC frame payload (16 MiB) preventing unbounded memory allocation.
pub const MAX_RPC_FRAME_BYTES: usize = 16 * 1024 * 1024;

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "op", rename_all = "snake_case")]
pub enum RunnerRequest {
    Ping,
    EnsureWorkspace {
        engagement_slug: String,
    },
    RemoveWorkspace {
        engagement_slug: String,
    },
    ApplyScopePolicy {
        engagement_slug: String,
        scope: ScopePolicy,
        dedicated_container: bool,
    },
    RemoveScopePolicy {
        engagement_slug: String,
    },
    RunFirewallSelfTest {
        engagement_slug: String,
        dedicated_container: bool,
    },
    WriteWorkspaceFile {
        engagement_slug: String,
        /// Must be a relative path inside the engagement workspace (no `..`).
        relative_path: String,
        mode: u32,
        /// Base64-encoded file bytes.
        content_b64: String,
    },
    ReadWorkspaceFile {
        engagement_slug: String,
        relative_path: String,
    },
    DeleteWorkspaceFile {
        engagement_slug: String,
        relative_path: String,
    },
    CheckToolVersions {
        tools: Vec<ToolVersionProbe>,
    },
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ToolVersionProbe {
    pub tool_id: String,
    pub binary: String,
    pub version_args: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ToolVersionStatus {
    pub tool_id: String,
    pub available: bool,
    pub version: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct WorkspaceInfo {
    pub username: String,
    pub uid: u32,
    pub workspace_dir: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct FirewallSelfTestReport {
    pub passed: bool,
    pub backend: String,
    pub dns_scope_enforced: bool,
    pub egress_drop_verified: bool,
    pub uid_match_supported: bool,
    pub diagnostic: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "status", rename_all = "snake_case")]
pub enum RunnerResponse {
    Pong {
        runner_version: String,
        os_arch: String,
    },
    WorkspaceReady {
        info: WorkspaceInfo,
    },
    WorkspaceRemoved {
        engagement_slug: String,
    },
    ScopeApplied {
        engagement_slug: String,
        dns_listen_addr: String,
        allowed_cidrs_loaded: usize,
    },
    ScopeRemoved {
        engagement_slug: String,
    },
    SelfTestResult {
        report: FirewallSelfTestReport,
    },
    FileWritten {
        relative_path: String,
        sha256: String,
        byte_len: u64,
    },
    FileContent {
        relative_path: String,
        sha256: String,
        content_b64: String,
    },
    FileDeleted {
        relative_path: String,
    },
    ToolVersionsResult {
        statuses: Vec<ToolVersionStatus>,
    },
    Error {
        code: String,
        message: String,
    },
}

/// First byte tag for multiplexed `rift-runner pty-session` stdout frames:
/// - `0x01`: raw coalesced PTY output bytes (zero JSON/base64 overhead)
/// - `0x02`: UTF-8 JSON `PtyEvent`
pub const PTY_TAG_RAW: u8 = 0x01;
pub const PTY_TAG_EVENT: u8 = 0x02;

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "op", rename_all = "snake_case")]
pub enum PtyClientMsg {
    Input {
        data_b64: String,
    },
    Resize {
        cols: u16,
        rows: u16,
    },
    RunCommand {
        command_id: String,
        command: String,
        /// Optional container-relative `.tmp/...` path holding `0600` KEY=VALUE env exports
        /// that the shell sources quietly and immediately unlinks before executing.
        ephemeral_env_file: Option<String>,
    },
    Interrupt,
    Pause,
    Resume,
    Snapshot,
    Close,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "event", rename_all = "snake_case")]
pub enum PtyEvent {
    Ready {
        cwd: String,
        uid: u32,
    },
    BlockStarted {
        command_id: String,
        is_dispatch: bool,
        command: String,
        cwd: String,
    },
    BlockOutputChunk {
        command_id: String,
        chunk: String,
    },
    BlockFinished {
        command_id: String,
        exit_code: i32,
        duration_ms: u64,
    },
    CwdChanged {
        cwd: String,
    },
    InteractiveChanged {
        interactive: bool,
        reason: String,
    },
    PausedChanged {
        paused: bool,
    },
    Snapshot {
        text: String,
    },
    Exited {
        exit_code: Option<i32>,
    },
    Error {
        message: String,
    },
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct RpcEnvelope<T> {
    pub id: u64,
    pub payload: T,
}
