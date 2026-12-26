use std::collections::{HashMap, VecDeque};
use std::path::PathBuf;
use std::pin::Pin;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;

use bollard::container::{
    Config, CreateContainerOptions, LogOutput, NetworkingConfig, RemoveContainerOptions,
    StartContainerOptions,
};
use bollard::exec::{CreateExecOptions, StartExecResults};
use bollard::image::BuildImageOptions;
use bollard::models::{EndpointSettings, HostConfig};
use bollard::volume::CreateVolumeOptions;
use bollard::Docker;
use bytes::Bytes;
use core_domain::{
    ContainerIsolationMode, Engagement, EngagementPreset, FirewallSelfTestReport,
    MAX_RPC_FRAME_BYTES, RpcEnvelope, RunnerRequest, RunnerResponse, ScopePolicy,
};
use futures_util::StreamExt;
use tokio::io::{AsyncWrite, AsyncWriteExt};
use tokio::sync::Mutex;

use crate::runtime::discovery::{connect_local_runtime, TOOLBOX_IMAGE_NAME};
use crate::runtime::{
    engine_error_detail, ContainerProvisionStatus, ExecutionBackend, RuntimeError,
};

const SHARED_CONTAINER_NAME: &str = "dylen-rift-shared-toolbox";
const WORKSPACES_VOLUME_NAME: &str = "dylen-rift-workspaces";
/// Build output lines kept so a failed image build can be diagnosed from the log.
const BUILD_LOG_TAIL_LINES: usize = 30;

struct ActiveRpcSession {
    stdin: Pin<Box<dyn AsyncWrite + Send>>,
    stdout: Pin<Box<dyn futures_util::Stream<Item = Result<LogOutput, bollard::errors::Error>> + Send>>,
    read_buf: Vec<u8>,
}

/// Manages local Docker / Podman / OrbStack / WSL2 containers using:
/// - Named Volume (`dylen-rift-workspaces`) for genuine Linux POSIX 0711/0700 UID isolation
/// - Multi-stage local `Dockerfile` build (zero commercial redistribution of NPSL/GPL tools)
/// - `bollard` `create_exec` / `start_exec` attached bidirectional binary RPC (no broken cross-VM Unix sockets)
pub struct LocalContainerBackend {
    repo_root: PathBuf,
    sessions: Mutex<HashMap<String, Arc<Mutex<ActiveRpcSession>>>>,
    next_rpc_id: AtomicU64,
}

impl LocalContainerBackend {
    pub fn new(repo_root: PathBuf) -> Self {
        Self {
            repo_root,
            sessions: Mutex::new(HashMap::new()),
            next_rpc_id: AtomicU64::new(1),
        }
    }

    pub fn container_name_for(engagement: &Engagement) -> String {
        match engagement.container_mode {
            ContainerIsolationMode::Shared => SHARED_CONTAINER_NAME.to_string(),
            ContainerIsolationMode::Dedicated => format!("dylen-rift-eng-{}", engagement.slug),
        }
    }

    async fn ensure_workspaces_volume(&self, docker: &Docker) -> Result<(), RuntimeError> {
        let opts = CreateVolumeOptions {
            name: WORKSPACES_VOLUME_NAME.to_string(),
            ..Default::default()
        };
        docker
            .create_volume(opts)
            .await
            .map_err(|e| RuntimeError::Container(format!("could not create named volume: {e}")))?;
        Ok(())
    }

    async fn ensure_toolbox_image(
        &self,
        docker: &Docker,
        on_progress: &(dyn Fn(&str) + Send + Sync),
    ) -> Result<(), RuntimeError> {
        if docker.inspect_image(TOOLBOX_IMAGE_NAME).await.is_ok() {
            return Ok(());
        }

        on_progress("Building local security toolbox image (one-time native build)…");
        let repo_root = self.repo_root.clone();
        let tar_gz = tokio::task::spawn_blocking(move || build_context_tar_gz(&repo_root))
            .await
            .map_err(|e| RuntimeError::Build(format!("build archive task failed: {e}")))??;

        let opts = BuildImageOptions {
            dockerfile: "containers/toolbox-base/Dockerfile".to_string(),
            t: TOOLBOX_IMAGE_NAME.to_string(),
            rm: true,
            ..Default::default()
        };

        let mut stream = docker.build_image(opts, None, Some(Bytes::from(tar_gz)));
        let mut recent_output: VecDeque<String> = VecDeque::with_capacity(BUILD_LOG_TAIL_LINES);
        while let Some(chunk) = stream.next().await {
            let failure = match chunk {
                Ok(info) => {
                    if let Some(line) = info.stream {
                        let clean = line.trim();
                        if !clean.is_empty() {
                            on_progress(clean);
                            if recent_output.len() == BUILD_LOG_TAIL_LINES {
                                recent_output.pop_front();
                            }
                            recent_output.push_back(clean.to_string());
                        }
                    }
                    info.error
                }
                Err(e) => Some(engine_error_detail(&e)),
            };
            if let Some(detail) = failure {
                tracing::error!(
                    "toolbox image build failed: {detail}\nlast build output:\n{}",
                    Vec::from(recent_output).join("\n")
                );
                return Err(RuntimeError::Build(
                    "The security toolbox could not be built. Check your internet connection, then try again."
                        .into(),
                ));
            }
        }
        Ok(())
    }

    async fn ensure_container_running(
        &self,
        docker: &Docker,
        container_name: &str,
        network_name: Option<&str>,
    ) -> Result<(), RuntimeError> {
        if let Ok(info) = docker.inspect_container(container_name, None).await {
            let running = info
                .state
                .and_then(|s| s.running)
                .unwrap_or(false);
            if running {
                return Ok(());
            }
            // Drop any stale cached RPC pipe before restarting a stopped container.
            self.sessions.lock().await.remove(container_name);
            docker
                .start_container(container_name, None::<StartContainerOptions<String>>)
                .await
                .map_err(|e| RuntimeError::Container(e.to_string()))?;
            return Ok(());
        }

        self.ensure_workspaces_volume(docker).await?;

        // Drop all capabilities by default and grant only the exact minimal set required
        // for per-engagement UID isolation (SETUID/SETGID/CHOWN/DAC_OVERRIDE) and
        // container-internal nftables egress scope enforcement (NET_ADMIN/NET_RAW).
        let host_config = HostConfig {
            binds: Some(vec![format!("{WORKSPACES_VOLUME_NAME}:/workspaces")]),
            cap_drop: Some(vec!["ALL".to_string()]),
            cap_add: Some(vec![
                "NET_ADMIN".to_string(),
                "NET_RAW".to_string(),
                "SETUID".to_string(),
                "SETGID".to_string(),
                "CHOWN".to_string(),
                "FOWNER".to_string(),
                "DAC_OVERRIDE".to_string(),
            ]),
            ..Default::default()
        };

        let networking_config = network_name.map(|net| {
            let mut endpoints_config = HashMap::new();
            endpoints_config.insert(net.to_string(), EndpointSettings::default());
            NetworkingConfig { endpoints_config }
        });

        let config = Config {
            image: Some(TOOLBOX_IMAGE_NAME.to_string()),
            host_config: Some(host_config),
            networking_config,
            ..Default::default()
        };

        let opts = CreateContainerOptions {
            name: container_name,
            platform: None,
        };

        docker
            .create_container(Some(opts), config)
            .await
            .map_err(|e| RuntimeError::Container(format!("create container failed: {e}")))?;

        docker
            .start_container(container_name, None::<StartContainerOptions<String>>)
            .await
            .map_err(|e| RuntimeError::Container(format!("start container failed: {e}")))?;

        Ok(())
    }

    async fn get_or_open_session(
        &self,
        docker: &Docker,
        container_name: &str,
    ) -> Result<Arc<Mutex<ActiveRpcSession>>, RuntimeError> {
        {
            let map = self.sessions.lock().await;
            if let Some(existing) = map.get(container_name) {
                return Ok(Arc::clone(existing));
            }
        }

        let exec = docker
            .create_exec(
                container_name,
                CreateExecOptions {
                    attach_stdin: Some(true),
                    attach_stdout: Some(true),
                    attach_stderr: Some(true),
                    tty: Some(false),
                    cmd: Some(vec!["/usr/local/bin/rift-runner", "serve-stdio"]),
                    ..Default::default()
                },
            )
            .await
            .map_err(|e| RuntimeError::Rpc(format!("create_exec failed: {e}")))?;

        let started = docker
            .start_exec(&exec.id, None)
            .await
            .map_err(|e| RuntimeError::Rpc(format!("start_exec failed: {e}")))?;

        let StartExecResults::Attached { output, input } = started else {
            return Err(RuntimeError::Rpc("runner exec did not attach stdio".into()));
        };

        let session = Arc::new(Mutex::new(ActiveRpcSession {
            stdin: input,
            stdout: output,
            read_buf: Vec::new(),
        }));
        self.sessions
            .lock()
            .await
            .insert(container_name.to_string(), Arc::clone(&session));
        Ok(session)
    }

    /// Opens a dedicated attached stdio pipe running `rift-runner pty-session` for one
    /// Shared Terminal tab so high-throughput PTY output never blocks control RPC calls.
    pub async fn open_pty_exec_stream(
        &self,
        engagement: &Engagement,
        cols: u16,
        rows: u16,
        socket_override: Option<&str>,
    ) -> Result<
        (
            Pin<Box<dyn AsyncWrite + Send>>,
            Pin<Box<dyn futures_util::Stream<Item = Result<LogOutput, bollard::errors::Error>> + Send>>,
        ),
        RuntimeError,
    > {
        let connected = connect_local_runtime(socket_override).await?;
        let container_name = Self::container_name_for(engagement);
        let running = connected
            .docker
            .inspect_container(&container_name, None)
            .await
            .ok()
            .and_then(|c| c.state)
            .and_then(|s| s.running)
            .unwrap_or(false);
        if !running {
            return Err(RuntimeError::Container(
                "Start the engagement container before opening a terminal.".into(),
            ));
        }

        let cols_s = cols.max(20).to_string();
        let rows_s = rows.max(5).to_string();
        let exec = connected
            .docker
            .create_exec(
                &container_name,
                CreateExecOptions {
                    attach_stdin: Some(true),
                    attach_stdout: Some(true),
                    attach_stderr: Some(true),
                    tty: Some(false),
                    cmd: Some(vec![
                        "/usr/local/bin/rift-runner",
                        "pty-session",
                        "--slug",
                        &engagement.slug,
                        "--cols",
                        &cols_s,
                        "--rows",
                        &rows_s,
                    ]),
                    ..Default::default()
                },
            )
            .await
            .map_err(|e| RuntimeError::Rpc(format!("create_exec pty failed: {e}")))?;

        let started = connected
            .docker
            .start_exec(&exec.id, None)
            .await
            .map_err(|e| RuntimeError::Rpc(format!("start_exec pty failed: {e}")))?;

        match started {
            StartExecResults::Attached { output, input } => Ok((input, output)),
            StartExecResults::Detached => Err(RuntimeError::Rpc(
                "terminal exec did not attach stdio".into(),
            )),
        }
    }

    pub async fn provision_for_engagement_on_network(
        &self,
        engagement: &Engagement,
        network_name: Option<&str>,
        socket_override: Option<&str>,
        on_progress: &(dyn Fn(&str) + Send + Sync),
    ) -> Result<ContainerProvisionStatus, RuntimeError> {
        let connected = connect_local_runtime(socket_override).await?;
        let container_name = Self::container_name_for(engagement);

        self.ensure_toolbox_image(&connected.docker, on_progress)
            .await?;
        on_progress(&format!("Starting isolated container {container_name}…"));
        self.ensure_container_running(&connected.docker, &container_name, network_name)
            .await?;

        on_progress("Preparing isolated per-engagement workspace (UID + 0700)…");
        let ws_resp = self
            .send_rpc_to_container(
                &connected.docker,
                &container_name,
                RunnerRequest::EnsureWorkspace {
                    engagement_slug: engagement.slug.clone(),
                },
            )
            .await?;
        if let RunnerResponse::Error { message, .. } = ws_resp {
            return Err(RuntimeError::Container(message));
        }

        on_progress("Applying fail-closed DNS and egress scope rules…");
        let dedicated = engagement.container_mode == ContainerIsolationMode::Dedicated;
        let scope_resp = self
            .send_rpc_to_container(
                &connected.docker,
                &container_name,
                RunnerRequest::ApplyScopePolicy {
                    engagement_slug: engagement.slug.clone(),
                    scope: engagement.scope.clone(),
                    dedicated_container: dedicated,
                },
            )
            .await?;
        if let RunnerResponse::Error { message, .. } = scope_resp {
            return Err(RuntimeError::Container(message));
        }

        on_progress("Running fail-closed container firewall self-test…");
        let self_test = match self
            .send_rpc_to_container(
                &connected.docker,
                &container_name,
                RunnerRequest::RunFirewallSelfTest {
                    engagement_slug: engagement.slug.clone(),
                    dedicated_container: dedicated,
                },
            )
            .await?
        {
            RunnerResponse::SelfTestResult { report } => report,
            RunnerResponse::Error { message, .. } => FirewallSelfTestReport {
                passed: false,
                backend: "unknown".into(),
                dns_scope_enforced: false,
                egress_drop_verified: false,
                uid_match_supported: false,
                diagnostic: message,
            },
            _ => FirewallSelfTestReport {
                passed: false,
                backend: "unknown".into(),
                dns_scope_enforced: false,
                egress_drop_verified: false,
                uid_match_supported: false,
                diagnostic: "Unexpected response from runner firewall self-test".into(),
            },
        };

        let message = if self_test.passed {
            "Isolated container running and fail-closed scope firewall verified.".into()
        } else {
            "Container started, but the fail-closed firewall self-test did not pass. Review diagnostics below before running tools.".into()
        };

        Ok(ContainerProvisionStatus {
            engagement_id: engagement.id.clone(),
            container_name,
            mode: engagement.container_mode,
            running: true,
            runner_reachable: true,
            self_test: Some(self_test),
            message,
        })
    }

    async fn send_rpc_to_container(
        &self,
        docker: &Docker,
        container_name: &str,
        request: RunnerRequest,
    ) -> Result<RunnerResponse, RuntimeError> {
        let session = self.get_or_open_session(docker, container_name).await?;
        let id = self.next_rpc_id.fetch_add(1, Ordering::Relaxed);
        let frame_body = serde_json::to_vec(&RpcEnvelope {
            id,
            payload: request,
        })
        .map_err(|e| RuntimeError::Rpc(e.to_string()))?;

        let mut guard = session.lock().await;
        let write_res: Result<(), RuntimeError> = async {
            guard
                .stdin
                .write_all(&(frame_body.len() as u32).to_be_bytes())
                .await
                .map_err(|e| RuntimeError::Rpc(e.to_string()))?;
            guard
                .stdin
                .write_all(&frame_body)
                .await
                .map_err(|e| RuntimeError::Rpc(e.to_string()))?;
            guard
                .stdin
                .flush()
                .await
                .map_err(|e| RuntimeError::Rpc(e.to_string()))?;
            Ok(())
        }
        .await;

        if let Err(err) = write_res {
            drop(guard);
            self.sessions.lock().await.remove(container_name);
            return Err(err);
        }

        // Read framed length-prefixed response from attached container stdout.
        let read_res = read_rpc_frame(&mut guard).await;
        match read_res {
            Ok(env) => Ok(env.payload),
            Err(err) => {
                drop(guard);
                self.sessions.lock().await.remove(container_name);
                Err(err)
            }
        }
    }
}

fn build_context_tar_gz(repo_root: &std::path::Path) -> Result<Vec<u8>, RuntimeError> {
    let mut encoder = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::fast());
    {
        let mut tar = tar::Builder::new(&mut encoder);
        let dockerfile = repo_root.join("containers/toolbox-base/Dockerfile");
        if !dockerfile.exists() {
            return Err(RuntimeError::Build(format!(
                "Missing toolbox Dockerfile at {}",
                dockerfile.display()
            )));
        }
        tar.append_path_with_name(&dockerfile, "containers/toolbox-base/Dockerfile")?;
        for file in ["containers/toolbox-base/runner-workspace.toml", "Cargo.lock"] {
            tar.append_path_with_name(repo_root.join(file), file)?;
        }

        for crate_dir in [
            "crates/core-domain",
            "crates/core-security",
            "crates/rift-runner",
        ] {
            let full = repo_root.join(crate_dir);
            if !full.exists() {
                return Err(RuntimeError::Build(format!(
                    "Missing crate directory {} for runner build",
                    full.display()
                )));
            }
            append_dir_excluding_target(&mut tar, &full, std::path::Path::new(crate_dir))?;
        }
        tar.finish()?;
    }
    let bytes = encoder.finish()?;
    Ok(bytes)
}

fn append_dir_excluding_target<W: std::io::Write>(
    tar: &mut tar::Builder<W>,
    src_dir: &std::path::Path,
    archive_prefix: &std::path::Path,
) -> Result<(), RuntimeError> {
    for entry in std::fs::read_dir(src_dir)? {
        let entry = entry?;
        let name = entry.file_name();
        if name == "target" || name == ".DS_Store" {
            continue;
        }
        let path = entry.path();
        let archive_path = archive_prefix.join(&name);
        if path.is_dir() {
            append_dir_excluding_target(tar, &path, &archive_path)?;
        } else if path.is_file() {
            tar.append_path_with_name(&path, &archive_path)?;
        }
    }
    Ok(())
}

async fn read_rpc_frame(
    session: &mut ActiveRpcSession,
) -> Result<RpcEnvelope<RunnerResponse>, RuntimeError> {
    loop {
        if session.read_buf.len() >= 4 {
            let len = u32::from_be_bytes([
                session.read_buf[0],
                session.read_buf[1],
                session.read_buf[2],
                session.read_buf[3],
            ]) as usize;
            if len == 0 || len > MAX_RPC_FRAME_BYTES {
                return Err(RuntimeError::Rpc(format!("invalid runner frame length {len}")));
            }
            if session.read_buf.len() >= 4 + len {
                let body: Vec<u8> = session.read_buf.drain(..4 + len).skip(4).collect();
                let env: RpcEnvelope<RunnerResponse> = serde_json::from_slice(&body)
                    .map_err(|e| RuntimeError::Rpc(format!("decode runner response: {e}")))?;
                return Ok(env);
            }
        }

        match tokio::time::timeout(std::time::Duration::from_secs(15), session.stdout.next()).await
        {
            Ok(Some(Ok(LogOutput::StdOut { message }))) => {
                session.read_buf.extend_from_slice(&message);
            }
            Ok(Some(Ok(LogOutput::StdErr { message }))) => {
                tracing::debug!(
                    "rift-runner stderr: {}",
                    String::from_utf8_lossy(&message).trim()
                );
            }
            Ok(Some(Ok(_))) => {}
            Ok(Some(Err(e))) => return Err(RuntimeError::Rpc(e.to_string())),
            Ok(None) => return Err(RuntimeError::Rpc("runner stream closed".into())),
            Err(_) => return Err(RuntimeError::Rpc("timed out waiting for runner reply".into())),
        }
    }
}

impl ExecutionBackend for LocalContainerBackend {
    async fn provision_for_engagement(
        &self,
        engagement: &Engagement,
        socket_override: Option<&str>,
        on_progress: &(dyn Fn(&str) + Send + Sync),
    ) -> Result<ContainerProvisionStatus, RuntimeError> {
        let network = (engagement.preset == EngagementPreset::PracticeLab)
            .then(|| crate::runtime::labs::lab_network_name(&engagement.slug));
        self.provision_for_engagement_on_network(
            engagement,
            network.as_deref(),
            socket_override,
            on_progress,
        )
        .await
    }

    async fn status_for_engagement(
        &self,
        engagement: &Engagement,
        socket_override: Option<&str>,
    ) -> Result<ContainerProvisionStatus, RuntimeError> {
        let container_name = Self::container_name_for(engagement);
        let Ok(connected) = connect_local_runtime(socket_override).await else {
            return Ok(ContainerProvisionStatus {
                engagement_id: engagement.id.clone(),
                container_name,
                mode: engagement.container_mode,
                running: false,
                runner_reachable: false,
                self_test: None,
                message: "Container runtime is offline. Start Docker Desktop, OrbStack, or Podman to launch.".into(),
            });
        };

        let running = connected
            .docker
            .inspect_container(&container_name, None)
            .await
            .ok()
            .and_then(|c| c.state)
            .and_then(|s| s.running)
            .unwrap_or(false);

        if !running {
            return Ok(ContainerProvisionStatus {
                engagement_id: engagement.id.clone(),
                container_name,
                mode: engagement.container_mode,
                running: false,
                runner_reachable: false,
                self_test: None,
                message: "Container not started yet. Click Start container to isolate workspace and activate egress rules.".into(),
            });
        }

        let pong = self
            .send_rpc_to_container(&connected.docker, &container_name, RunnerRequest::Ping)
            .await
            .is_ok();

        Ok(ContainerProvisionStatus {
            engagement_id: engagement.id.clone(),
            container_name,
            mode: engagement.container_mode,
            running: true,
            runner_reachable: pong,
            self_test: None,
            message: if pong {
                "Isolated container and runner are online.".into()
            } else {
                "Container is running, but the runner sidecar needs a restart.".into()
            },
        })
    }

    async fn apply_scope(
        &self,
        engagement: &Engagement,
        scope: &ScopePolicy,
        socket_override: Option<&str>,
    ) -> Result<(), RuntimeError> {
        let connected = connect_local_runtime(socket_override).await?;
        let container_name = Self::container_name_for(engagement);
        let running = connected
            .docker
            .inspect_container(&container_name, None)
            .await
            .ok()
            .and_then(|c| c.state)
            .and_then(|s| s.running)
            .unwrap_or(false);
        if !running {
            return Ok(());
        }

        let resp = self
            .send_rpc_to_container(
                &connected.docker,
                &container_name,
                RunnerRequest::ApplyScopePolicy {
                    engagement_slug: engagement.slug.clone(),
                    scope: scope.clone(),
                    dedicated_container: engagement.container_mode
                        == ContainerIsolationMode::Dedicated,
                },
            )
            .await?;

        if let RunnerResponse::Error { message, .. } = resp {
            return Err(RuntimeError::Container(message));
        }
        Ok(())
    }

    async fn remove_scope(
        &self,
        engagement: &Engagement,
        socket_override: Option<&str>,
    ) -> Result<(), RuntimeError> {
        let Ok(connected) = connect_local_runtime(socket_override).await else {
            return Ok(());
        };
        let container_name = Self::container_name_for(engagement);
        let running = connected
            .docker
            .inspect_container(&container_name, None)
            .await
            .ok()
            .and_then(|c| c.state)
            .and_then(|s| s.running)
            .unwrap_or(false);
        if !running {
            return Ok(());
        }
        let _ = self
            .send_rpc_to_container(
                &connected.docker,
                &container_name,
                RunnerRequest::RemoveScopePolicy {
                    engagement_slug: engagement.slug.clone(),
                },
            )
            .await;
        Ok(())
    }

    async fn run_firewall_self_test(
        &self,
        engagement: &Engagement,
        socket_override: Option<&str>,
    ) -> Result<FirewallSelfTestReport, RuntimeError> {
        let connected = connect_local_runtime(socket_override).await?;
        let container_name = Self::container_name_for(engagement);
        let dedicated = engagement.container_mode == ContainerIsolationMode::Dedicated;
        match self
            .send_rpc_to_container(
                &connected.docker,
                &container_name,
                RunnerRequest::RunFirewallSelfTest {
                    engagement_slug: engagement.slug.clone(),
                    dedicated_container: dedicated,
                },
            )
            .await?
        {
            RunnerResponse::SelfTestResult { report } => Ok(report),
            RunnerResponse::Error { message, .. } => Err(RuntimeError::Container(message)),
            _ => Err(RuntimeError::Rpc(
                "unexpected response to firewall self-test".into(),
            )),
        }
    }

    async fn cleanup_engagement(
        &self,
        engagement: &Engagement,
        socket_override: Option<&str>,
    ) -> Result<(), RuntimeError> {
        let Ok(connected) = connect_local_runtime(socket_override).await else {
            return Ok(());
        };
        let container_name = Self::container_name_for(engagement);
        let _ = self
            .send_rpc_to_container(
                &connected.docker,
                &container_name,
                RunnerRequest::RemoveWorkspace {
                    engagement_slug: engagement.slug.clone(),
                },
            )
            .await;

        if engagement.container_mode == ContainerIsolationMode::Dedicated {
            self.sessions.lock().await.remove(&container_name);
            let _ = connected
                .docker
                .remove_container(
                    &container_name,
                    Some(RemoveContainerOptions {
                        force: true,
                        ..Default::default()
                    }),
                )
                .await;
        }
        if engagement.preset == EngagementPreset::PracticeLab {
            let _ = crate::runtime::labs::cleanup_practice_lab(&engagement.slug, socket_override).await;
        }
        Ok(())
    }

    async fn send_rpc(
        &self,
        engagement: &Engagement,
        request: RunnerRequest,
        socket_override: Option<&str>,
    ) -> Result<RunnerResponse, RuntimeError> {
        let connected = connect_local_runtime(socket_override).await?;
        let container_name = Self::container_name_for(engagement);
        self.send_rpc_to_container(&connected.docker, &container_name, request)
            .await
    }
}
