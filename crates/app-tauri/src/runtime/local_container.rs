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
use bollard::image::{BuildImageOptions, ListImagesOptions};
use bollard::models::{EndpointSettings, HostConfig};
use bollard::volume::CreateVolumeOptions;
use bollard::Docker;
use bytes::Bytes;
use core_domain::{
    terminal_text, ContainerIsolationMode, Engagement, EngagementPreset, ExactRequest, Exchange,
    FirewallSelfTestReport, GatewayAddress, SlotUse, Traffic, TrafficOrigin,
    MAX_RPC_FRAME_BYTES, RpcEnvelope, RunnerRequest, RunnerResponse, ScopePolicy,
};
use core_orchestrator::News;
use futures_util::StreamExt;
use sha2::{Digest, Sha256};
use tokio::io::{AsyncWrite, AsyncWriteExt};
use tokio::sync::{mpsc, Mutex};
use zeroize::Zeroizing;

use crate::runtime::gateway::{Counts, Door, Doors, GatewayLink, Listener};
use crate::runtime::discovery::{connect_local_runtime, TOOLBOX_IMAGE_REPO};
use crate::runtime::{
    engine_error_detail, ContainerProvisionStatus, ExecutionBackend, RuntimeError,
};

const SHARED_CONTAINER_NAME: &str = "dylen-rift-shared-toolbox";
const WORKSPACES_VOLUME_NAME: &str = "dylen-rift-workspaces";
/// Build output lines kept so a failed image build can be diagnosed from the log.
const BUILD_LOG_TAIL_LINES: usize = 30;

struct ActiveRpcSession {
    /// Differs for every connection. The runner's DNS service ends with its connection, so rules
    /// loaded over an earlier one no longer count.
    number: u64,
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
    /// Named after the files it is built from, so a change to them is a different image.
    image: String,
    /// What was checked, by engagement. Only `ensure_ready` adds to it.
    verified: Mutex<HashMap<String, Verified>>,
    sessions: Mutex<HashMap<String, Arc<Mutex<ActiveRpcSession>>>>,
    /// The Gateway of each engagement that was opened.
    gateways: Mutex<HashMap<String, GatewayLink>>,
    doors: std::sync::Mutex<HashMap<String, Arc<Doors>>>,
    listener: Arc<Listener>,
    next_rpc_id: AtomicU64,
}

/// The firewall was checked with this scope, in this start of this container.
#[derive(PartialEq, Eq)]
struct Verified {
    container: String,
    session: u64,
    gateway: u64,
    scope: ScopePolicy,
    dedicated: bool,
}

pub(super) type ExecPipes = (
    Pin<Box<dyn AsyncWrite + Send>>,
    Pin<Box<dyn futures_util::Stream<Item = Result<LogOutput, bollard::errors::Error>> + Send>>,
);

impl LocalContainerBackend {
    pub fn new(repo_root: PathBuf) -> Self {
        let image = toolbox_image_name(&repo_root).unwrap_or_else(|err| {
            tracing::error!("could not read the toolbox build files: {err}");
            format!("{TOOLBOX_IMAGE_REPO}:unknown")
        });
        Self {
            repo_root,
            image,
            verified: Mutex::new(HashMap::new()),
            sessions: Mutex::new(HashMap::new()),
            gateways: Mutex::new(HashMap::new()),
            doors: std::sync::Mutex::default(),
            listener: Arc::default(),
            next_rpc_id: AtomicU64::new(1),
        }
    }

    /// Calls `listener` with everything that passes a Gateway. Can be set once.
    pub fn on_traffic(&self, listener: impl Fn(Traffic) + Send + Sync + 'static) {
        self.listener.set(listener);
    }

    /// Calls `listener` with an engagement and how many requests and connections left for its
    /// targets during the last second, whenever that changes. Can be set once.
    pub fn on_speed(&self, listener: impl Fn(&str, u32) + Send + Sync + 'static) {
        self.listener.set_speed(listener);
    }

    fn doors(&self, engagement_id: &str) -> Arc<Doors> {
        let mut doors = self.doors.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        doors.entry(engagement_id.to_string()).or_default().clone()
    }

    /// Gives something that is about to send traffic its own door, so that its requests can be told
    /// from others. `secret` is the login they carry, which isn't kept with them.
    pub async fn take_door(
        &self,
        engagement: &Engagement,
        origin: TrafficOrigin,
        secret: Option<Zeroizing<String>>,
        usage: SlotUse,
        news: Option<mpsc::UnboundedSender<News>>,
        socket_override: Option<&str>,
    ) -> Result<Door, RuntimeError> {
        self.ensure_ready(engagement, socket_override).await?;
        let mut gateways = self.gateways.lock().await;
        let link = gateways.get_mut(&engagement.id).ok_or(RuntimeError::NotRunning)?;
        let doors = self.doors(&engagement.id);
        let door = Door::take(&doors, link.number, origin, secret, usage, news);
        if door.slot != 0 {
            link.use_slot(door.slot, usage).await?;
        }
        Ok(door)
    }

    /// Waits until everything a door let through was heard, and returns its counts. Also says whether
    /// the Gateway was there all the time: without it nothing gets out, and nothing is found.
    pub async fn close_door(&self, engagement: &Engagement, door: Door) -> (Counts, bool) {
        let mut gateways = self.gateways.lock().await;
        let link = gateways.get_mut(&engagement.id).filter(|link| link.number == door.gateway);
        let was_there = match link {
            Some(link) if door.slot != 0 => {
                link.use_slot(door.slot, SlotUse::default()).await.is_ok()
            }
            Some(link) => link.is_running(),
            None => false,
        };
        (door.counts(), was_there)
    }

    /// Lets a run's requests go on although its target didn't answer.
    pub async fn release_door(&self, engagement: &Engagement, slot: u8, dont_hold_again: bool) {
        if let Some(link) = self.gateways.lock().await.get(&engagement.id) {
            link.release(slot, dont_hold_again).await;
        }
    }

    /// Sends one request exactly as it is, and returns what came of it. Dropping this cancels it.
    pub async fn send_exactly(
        &self,
        engagement: &Engagement,
        request: ExactRequest,
        socket_override: Option<&str>,
    ) -> Result<Exchange, RuntimeError> {
        self.ensure_ready(engagement, socket_override).await?;
        let id = self.next_rpc_id.fetch_add(1, Ordering::Relaxed);
        let sent = {
            let gateways = self.gateways.lock().await;
            let link = gateways.get(&engagement.id).ok_or(RuntimeError::NotRunning)?;
            link.send(id, request).await?
        };
        let gone = || RuntimeError::Rpc("the Gateway went away while sending".into());
        sent.finish().await.ok_or_else(gone)
    }

    pub fn image(&self) -> &str {
        &self.image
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
        if docker.inspect_image(&self.image).await.is_ok() {
            return Ok(());
        }

        on_progress("Building local security toolbox image (one-time native build)…");
        let repo_root = self.repo_root.clone();
        let tar_gz = tokio::task::spawn_blocking(move || build_context_tar_gz(&repo_root))
            .await
            .map_err(|e| RuntimeError::Build(format!("build archive task failed: {e}")))??;

        let opts = BuildImageOptions {
            dockerfile: "containers/toolbox-base/Dockerfile".to_string(),
            t: self.image.clone(),
            rm: true,
            ..Default::default()
        };

        let mut stream = docker.build_image(opts, None, Some(Bytes::from(tar_gz)));
        let mut recent_output: VecDeque<String> = VecDeque::with_capacity(BUILD_LOG_TAIL_LINES);
        while let Some(chunk) = stream.next().await {
            let failure = match chunk {
                Ok(info) => {
                    if let Some(line) = info.stream {
                        let clean = terminal_text(line.as_bytes());
                        let clean = clean.trim();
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
            let current = info.config.and_then(|c| c.image).as_deref() == Some(&self.image);
            if running && current {
                return Ok(());
            }
            // Drop any stale cached RPC pipe before restarting a stopped container.
            self.sessions.lock().await.remove(container_name);
            if current {
                docker
                    .start_container(container_name, None::<StartContainerOptions<String>>)
                    .await
                    .map_err(|e| RuntimeError::Container(e.to_string()))?;
                return Ok(());
            }
            // Made from an older toolbox. The workspaces are in the volume and stay.
            docker
                .remove_container(
                    container_name,
                    Some(RemoveContainerOptions {
                        force: true,
                        ..Default::default()
                    }),
                )
                .await
                .map_err(|e| {
                    RuntimeError::Container(format!("replace old container failed: {e}"))
                })?;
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
            image: Some(self.image.clone()),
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
            number: self.next_rpc_id.fetch_add(1, Ordering::Relaxed),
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

    /// Opens a shell of the user in the engagement's container.
    pub async fn open_pty_exec_stream(
        &self,
        engagement: &Engagement,
        slot: u8,
        cols: u16,
        rows: u16,
        socket_override: Option<&str>,
    ) -> Result<ExecPipes, RuntimeError> {
        let (cols, rows) = (cols.max(20).to_string(), rows.max(5).to_string());
        let slot = slot.to_string();
        self.open_runner(
            engagement,
            &[
                "pty-session",
                "--slug",
                &engagement.slug,
                "--slot",
                &slot,
                "--cols",
                &cols,
                "--rows",
                &rows,
            ],
            socket_override,
        )
        .await
    }

    /// Opens a runner for one command. What to run is its first message.
    pub async fn open_run_exec_stream(
        &self,
        engagement: &Engagement,
        socket_override: Option<&str>,
    ) -> Result<ExecPipes, RuntimeError> {
        self.open_runner(engagement, &["run-command"], socket_override).await
    }

    /// Everything that can send traffic starts here, so nothing does before the firewall was
    /// checked.
    async fn open_runner(
        &self,
        engagement: &Engagement,
        args: &[&str],
        socket_override: Option<&str>,
    ) -> Result<ExecPipes, RuntimeError> {
        self.ensure_ready(engagement, socket_override).await?;
        let connected = connect_local_runtime(socket_override).await?;
        Self::attach(&connected.docker, &Self::container_name_for(engagement), args).await
    }

    /// Starts the runner in a container and connects to it.
    async fn attach(
        docker: &Docker,
        container_name: &str,
        args: &[&str],
    ) -> Result<ExecPipes, RuntimeError> {
        let mut cmd = vec!["/usr/local/bin/rift-runner"];
        cmd.extend(args);
        let exec = docker
            .create_exec(
                container_name,
                CreateExecOptions {
                    attach_stdin: Some(true),
                    attach_stdout: Some(true),
                    attach_stderr: Some(true),
                    tty: Some(false),
                    cmd: Some(cmd),
                    ..Default::default()
                },
            )
            .await
            .map_err(|e| RuntimeError::Rpc(format!("create_exec failed: {e}")))?;
        let started = docker
            .start_exec(&exec.id, None)
            .await
            .map_err(|e| RuntimeError::Rpc(format!("start_exec failed: {e}")))?;
        match started {
            StartExecResults::Attached { output, input } => Ok((input, output)),
            StartExecResults::Detached => {
                Err(RuntimeError::Rpc("the runner did not attach its pipes".into()))
            }
        }
    }

    /// Makes sure the engagement's container runs with its current scope loaded and checked.
    /// Quick when nothing changed since the last time.
    pub async fn ensure_ready(
        &self,
        engagement: &Engagement,
        socket_override: Option<&str>,
    ) -> Result<(), RuntimeError> {
        let connected = match connect_local_runtime(socket_override).await {
            Ok(connected) => connected,
            Err(_) => return Err(RuntimeError::NotRunning),
        };
        let docker = &connected.docker;
        let container_name = Self::container_name_for(engagement);
        let container = running_container(docker, &container_name)
            .await
            .ok_or(RuntimeError::NotRunning)?;

        // Also notices a connection that died, and with it the DNS service.
        let ping = || self.send_rpc_to_container(docker, &container_name, RunnerRequest::Ping);
        if ping().await.is_err() {
            ping().await?;
        }
        let wanted = |session, gateway| Verified {
            container: container.clone(),
            session,
            gateway,
            scope: engagement.scope.clone(),
            dedicated: engagement.container_mode == ContainerIsolationMode::Dedicated,
        };
        let session = self.session_number(docker, &container_name).await?;
        if let Some(gateway) = self.running_gateway(engagement, &container).await {
            if self.verified.lock().await.get(&engagement.id) == Some(&wanted(session, gateway)) {
                return Ok(());
            }
        }

        let report = self.load_and_check(docker, &container_name, engagement).await?;
        if !report.passed {
            return Err(RuntimeError::Unsafe(report.diagnostic));
        }
        let session = self.session_number(docker, &container_name).await?;
        let gateway = self.running_gateway(engagement, &container).await.ok_or_else(|| {
            RuntimeError::Unsafe("The Gateway stopped, so nothing can run.".into())
        })?;
        self.verified
            .lock()
            .await
            .insert(engagement.id.clone(), wanted(session, gateway));
        Ok(())
    }

    /// The number of the engagement's Gateway, if it runs in this start of the container.
    async fn running_gateway(&self, engagement: &Engagement, container: &str) -> Option<u64> {
        let gateways = self.gateways.lock().await;
        let link = gateways.get(&engagement.id)?;
        (link.is_running() && link.container == container).then_some(link.number)
    }

    /// Gives the engagement's Gateway the scope, starting it when it doesn't run.
    async fn prepare_gateway(
        &self,
        docker: &Docker,
        container_name: &str,
        engagement: &Engagement,
    ) -> Result<GatewayAddress, RuntimeError> {
        let container =
            running_container(docker, container_name).await.ok_or(RuntimeError::NotRunning)?;
        // Held until it is ready, so that two callers can't start two.
        let mut gateways = self.gateways.lock().await;
        let fits = gateways
            .get(&engagement.id)
            .is_some_and(|link| link.is_running() && link.container == container);
        if !fits {
            gateways.remove(&engagement.id);
            let pipes =
                Self::attach(docker, container_name, &["gateway", "--slug", &engagement.slug])
                    .await?;
            let link = GatewayLink::new(
                self.next_rpc_id.fetch_add(1, Ordering::Relaxed),
                container,
                engagement.id.clone(),
                pipes,
                self.doors(&engagement.id),
                self.listener.clone(),
            );
            gateways.insert(engagement.id.clone(), link);
        }
        let Some(link) = gateways.get_mut(&engagement.id) else {
            return Err(RuntimeError::NotRunning);
        };
        let mut ready = link.set_scope(&engagement.scope).await;
        if !fits && ready.is_ok() {
            if let Err(err) = link.introduce(&self.doors(&engagement.id)).await {
                ready = Err(err);
            }
        }
        if ready.is_err() {
            gateways.remove(&engagement.id);
        }
        ready
    }

    async fn session_number(
        &self,
        docker: &Docker,
        container_name: &str,
    ) -> Result<u64, RuntimeError> {
        let session = self.get_or_open_session(docker, container_name).await?;
        let number = session.lock().await.number;
        Ok(number)
    }

    /// Loads the engagement's scope into its container and tries it out.
    async fn load_and_check(
        &self,
        docker: &Docker,
        container_name: &str,
        engagement: &Engagement,
    ) -> Result<FirewallSelfTestReport, RuntimeError> {
        self.verified.lock().await.remove(&engagement.id);
        let dedicated_container = engagement.container_mode == ContainerIsolationMode::Dedicated;
        let engagement_slug = engagement.slug.clone();
        let ask = |request| async move {
            match self.send_rpc_to_container(docker, container_name, request).await? {
                RunnerResponse::Error { message, .. } => Err(RuntimeError::Unsafe(message)),
                _ => Ok(()),
            }
        };
        ask(RunnerRequest::EnsureWorkspace {
            engagement_slug: engagement_slug.clone(),
        })
        .await?;
        // First the Gateway, so the firewall never lets out what a stricter scope just excluded.
        let gateway = self.prepare_gateway(docker, container_name, engagement).await?;
        ask(RunnerRequest::ApplyScopePolicy {
            engagement_slug: engagement_slug.clone(),
            scope: engagement.scope.clone(),
            dedicated_container,
            gateway,
        })
        .await?;
        let request = RunnerRequest::RunFirewallSelfTest {
            engagement_slug,
            dedicated_container,
        };
        match self.send_rpc_to_container(docker, container_name, request).await? {
            RunnerResponse::SelfTestResult { report } => Ok(report),
            RunnerResponse::Error { message, .. } => Err(RuntimeError::Unsafe(message)),
            _ => Err(RuntimeError::Rpc(
                "unexpected response to firewall self-test".into(),
            )),
        }
    }

    /// Removes toolbox images Rift built before this one. Engines refuse to remove one that is
    /// still used, which is what should happen.
    async fn remove_old_images(&self, docker: &Docker) {
        let options = ListImagesOptions::<String> {
            filters: HashMap::from([(
                "reference".to_string(),
                vec![TOOLBOX_IMAGE_REPO.to_string()],
            )]),
            ..Default::default()
        };
        let images = docker.list_images(Some(options)).await.unwrap_or_default();
        let ours = format!("{TOOLBOX_IMAGE_REPO}:");
        for tag in images.iter().flat_map(|image| &image.repo_tags) {
            if tag.starts_with(&ours) && *tag != self.image {
                if let Err(err) = docker.remove_image(tag, None, None).await {
                    tracing::info!("kept the old toolbox image {tag}: {err}");
                }
            }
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

        on_progress("Loading the scope into the container and checking the firewall…");
        // Its own error would stop the start; here the user should see what the check found.
        let self_test = match self.ensure_ready(engagement, socket_override).await {
            Ok(()) => FirewallSelfTestReport {
                passed: true,
                backend: "nftables (inet)".into(),
                dns_scope_enforced: true,
                egress_drop_verified: true,
                uid_match_supported: true,
                diagnostic: "Everything leaves through the Gateway, traffic outside the scope is stopped, and names outside the scope aren't looked up.".into(),
            },
            Err(RuntimeError::Unsafe(diagnostic)) => FirewallSelfTestReport {
                passed: false,
                backend: "nftables (inet)".into(),
                dns_scope_enforced: false,
                egress_drop_verified: false,
                uid_match_supported: false,
                diagnostic,
            },
            Err(err) => return Err(err),
        };
        self.remove_old_images(&connected.docker).await;

        let message = if self_test.passed {
            "The container is running and its firewall holds the scope.".into()
        } else {
            "The container started, but its firewall check failed, so nothing can run in it.".into()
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

/// Identifies one start of a container, or `None` when it isn't running.
async fn running_container(docker: &Docker, name: &str) -> Option<String> {
    let info = docker.inspect_container(name, None).await.ok()?;
    let state = info.state?;
    (state.running == Some(true)).then(|| {
        format!(
            "{} {}",
            info.id.unwrap_or_default(),
            state.started_at.unwrap_or_default()
        )
    })
}

const BUILD_FILES: [&str; 3] = [
    "containers/toolbox-base/Dockerfile",
    "containers/toolbox-base/runner-workspace.toml",
    "Cargo.lock",
];
const BUILD_CRATES: [&str; 3] = [
    "crates/core-domain",
    "crates/core-security",
    "crates/rift-runner",
];

fn toolbox_image_name(repo_root: &std::path::Path) -> std::io::Result<String> {
    fn add(dir: &std::path::Path, files: &mut Vec<PathBuf>) -> std::io::Result<()> {
        for entry in std::fs::read_dir(dir)? {
            let path = entry?.path();
            let name = path.file_name().unwrap_or_default();
            if name == "target" || name == ".DS_Store" {
                continue;
            }
            if path.is_dir() {
                add(&path, files)?;
            } else {
                files.push(path);
            }
        }
        Ok(())
    }
    let mut files: Vec<PathBuf> = BUILD_FILES.iter().map(|file| repo_root.join(file)).collect();
    for dir in BUILD_CRATES {
        add(&repo_root.join(dir), &mut files)?;
    }
    files.sort();
    let mut hash = Sha256::new();
    for file in files {
        let name = file.strip_prefix(repo_root).unwrap_or(&file);
        // Written the same way on every system.
        hash.update(name.to_string_lossy().replace('\\', "/"));
        hash.update([0]);
        hash.update(Sha256::digest(std::fs::read(&file)?));
    }
    let hash = hex::encode(hash.finalize());
    Ok(format!("{TOOLBOX_IMAGE_REPO}:{}", &hash[..12]))
}

fn build_context_tar_gz(repo_root: &std::path::Path) -> Result<Vec<u8>, RuntimeError> {
    let mut encoder = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::fast());
    {
        let mut tar = tar::Builder::new(&mut encoder);
        for file in BUILD_FILES {
            tar.append_path_with_name(repo_root.join(file), file)?;
        }

        for crate_dir in BUILD_CRATES {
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
        socket_override: Option<&str>,
    ) -> Result<(), RuntimeError> {
        self.verified.lock().await.remove(&engagement.id);
        match self.ensure_ready(engagement, socket_override).await {
            // It is loaded when the container starts.
            Err(RuntimeError::NotRunning) => Ok(()),
            other => other,
        }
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
        self.gateways.lock().await.remove(&engagement.id);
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
        if running_container(&connected.docker, &container_name).await.is_none() {
            return Err(RuntimeError::NotRunning);
        }
        self.load_and_check(&connected.docker, &container_name, engagement).await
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
        self.gateways.lock().await.remove(&engagement.id);
        self.doors
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .remove(&engagement.id);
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
