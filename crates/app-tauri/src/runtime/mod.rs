pub mod discovery;
pub mod gateway;
pub mod labs;
pub mod local_container;

use core_domain::{
    ContainerIsolationMode, Engagement, FirewallSelfTestReport, RunnerRequest, RunnerResponse,
};
use serde::{Deserialize, Serialize};
use thiserror::Error;

pub use discovery::{discover_container_runtime, RuntimeDiscoveryStatus};
pub use local_container::LocalContainerBackend;

#[derive(Debug, Error)]
pub enum RuntimeError {
    #[error("container engine unavailable: {0}")]
    Unavailable(String),
    #[error("container operation failed: {0}")]
    Container(String),
    #[error("The engagement's container is off.")]
    NotRunning,
    /// The scope isn't enforced, so nothing may run.
    #[error("The container's firewall couldn't be verified, so nothing runs in it. {0}")]
    Unsafe(String),
    #[error("runner communication error: {0}")]
    Rpc(String),
    #[error("image build error: {0}")]
    Build(String),
    #[error("I/O error: {0}")]
    Io(#[from] std::io::Error),
}

/// The engine's own message for logs. `bollard` prints stream failures only as "Docker stream error".
pub(crate) fn engine_error_detail(err: &bollard::errors::Error) -> String {
    match err {
        bollard::errors::Error::DockerStreamError { error } => error.clone(),
        other => other.to_string(),
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ContainerProvisionStatus {
    pub engagement_id: String,
    pub container_name: String,
    pub mode: ContainerIsolationMode,
    pub running: bool,
    pub runner_reachable: bool,
    pub self_test: Option<FirewallSelfTestReport>,
    pub message: String,
}

/// Execution plane abstraction implemented by LocalContainerBackend (Phase 1A)
/// and later by remote servers.
#[allow(async_fn_in_trait)]
pub trait ExecutionBackend: Send + Sync {
    async fn provision_for_engagement(
        &self,
        engagement: &Engagement,
        socket_override: Option<&str>,
        on_progress: &(dyn Fn(&str) + Send + Sync),
    ) -> Result<ContainerProvisionStatus, RuntimeError>;

    async fn status_for_engagement(
        &self,
        engagement: &Engagement,
        socket_override: Option<&str>,
    ) -> Result<ContainerProvisionStatus, RuntimeError>;

    async fn apply_scope(
        &self,
        engagement: &Engagement,
        socket_override: Option<&str>,
    ) -> Result<(), RuntimeError>;

    async fn remove_scope(
        &self,
        engagement: &Engagement,
        socket_override: Option<&str>,
    ) -> Result<(), RuntimeError>;

    async fn run_firewall_self_test(
        &self,
        engagement: &Engagement,
        socket_override: Option<&str>,
    ) -> Result<FirewallSelfTestReport, RuntimeError>;

    async fn cleanup_engagement(
        &self,
        engagement: &Engagement,
        socket_override: Option<&str>,
    ) -> Result<(), RuntimeError>;

    async fn send_rpc(
        &self,
        engagement: &Engagement,
        request: RunnerRequest,
        socket_override: Option<&str>,
    ) -> Result<RunnerResponse, RuntimeError>;
}
