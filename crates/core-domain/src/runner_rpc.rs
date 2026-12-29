use serde::{Deserialize, Serialize};

use crate::{GatewayAddress, ScopePolicy};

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
        /// Everything that leaves goes there.
        gateway: GatewayAddress,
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
    Interrupt,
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

/// One piece of a run's result file, in `rift-runner run-command` output. The other tags are the
/// same as for a terminal, with `RunEvent` as the JSON.
pub const RUN_TAG_RESULT: u8 = 0x03;

/// A result file is read up to this size.
pub const MAX_RESULT_BYTES: usize = 32 * 1024 * 1024;

/// Where a tool writes the results Rift reads. Set by the runner for every run.
pub const RESULT_FILE_VAR: &str = "RIFT_OUT";
/// The Gateway's address, for tools that are told about their proxy in the command.
pub const PROXY_VAR: &str = "RIFT_PROXY";
/// The header of the login a run uses, such as `Authorization: Bearer …`.
pub const LOGIN_HEADER_VAR: &str = "RIFT_AUTH_HEADER";

/// The first message to `rift-runner run-command`. Not logged: `env` can hold a login.
#[derive(Clone, Serialize, Deserialize)]
pub struct RunJob {
    pub engagement_slug: String,
    pub command: String,
    pub env: Vec<(String, String)>,
    /// Which door of the Gateway its traffic goes through. 0 when it has none of its own.
    #[serde(default)]
    pub slot: u8,
    pub cols: u16,
    pub rows: u16,
}

/// Every later message to `rift-runner run-command`.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "op", rename_all = "snake_case")]
pub enum RunControl {
    Input { data_b64: String },
    Resize { cols: u16, rows: u16 },
    /// Asks the program to end, and ends it when it doesn't.
    Stop,
    /// Freezes the program.
    Hold,
    Continue,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "event", rename_all = "snake_case")]
pub enum RunEvent {
    /// `exit_code` is `None` when a signal ended the program.
    Finished {
        exit_code: Option<i32>,
        /// The result file was read to its end.
        result_complete: bool,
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
