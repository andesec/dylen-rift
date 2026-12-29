mod dns_scope;
mod find_ports;
mod firewall;
// It only runs in the container. Elsewhere it is built for its tests.
#[cfg_attr(not(target_os = "linux"), allow(dead_code))]
mod gateway;
mod pty;
mod run;
mod workspace;

use std::collections::HashMap;
use std::net::{IpAddr, Ipv4Addr, SocketAddr};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use core_domain::{
    GatewayAddress, MAX_RPC_FRAME_BYTES, RpcEnvelope, RunnerRequest, RunnerResponse, ScopePolicy,
    ToolVersionProbe, ToolVersionStatus,
};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::sync::RwLock;

/// How often the testing hours are looked at.
const HOURS_CHECK: Duration = Duration::from_secs(10);

/// What is enforced for one engagement.
struct Scope {
    policy: Arc<RwLock<ScopePolicy>>,
    dns_addr: SocketAddr,
    /// The only way out.
    gateway: GatewayAddress,
    /// Addresses the scoped DNS service allowed under the current policy.
    looked_up: Arc<Mutex<Vec<IpAddr>>>,
    dedicated: bool,
    /// Whether the rules that are loaded let anything out.
    open: bool,
    dns: tokio::task::JoinHandle<()>,
}

impl Scope {
    async fn start(
        slug: &str,
        policy: ScopePolicy,
        dedicated: bool,
        gateway: GatewayAddress,
    ) -> std::io::Result<Self> {
        let policy = Arc::new(RwLock::new(policy));
        let looked_up: Arc<Mutex<Vec<IpAddr>>> = Arc::default();
        let (slug, for_dns, seen) = (slug.to_string(), policy.clone(), looked_up.clone());
        let allow = move |ip: IpAddr| {
            let pinned = for_dns
                .try_read()
                .map(|p| firewall::is_ip_strictly_port_pinned(&p, ip))
                .unwrap_or(true);
            if !pinned {
                if let Ok(mut seen) = seen.lock() {
                    if !seen.contains(&ip) {
                        seen.push(ip);
                    }
                }
                firewall::add_dynamic_allowed_ip(&slug, ip);
            }
        };
        let any_port = SocketAddr::new(IpAddr::V4(Ipv4Addr::LOCALHOST), 0);
        let (dns_addr, dns) =
            dns_scope::spawn_scoped_dns_forwarder(any_port, policy.clone(), Arc::new(allow)).await?;
        Ok(Self {
            policy,
            dns_addr,
            gateway,
            looked_up,
            dedicated,
            open: false,
            dns,
        })
    }

    async fn load(&mut self, slug: &str) -> Result<usize, firewall::FirewallError> {
        let policy = self.policy.read().await.clone();
        let looked_up = self.looked_up.lock().map(|l| l.clone()).unwrap_or_default();
        let open = policy.testing_hours.is_open(chrono::Utc::now());
        let loaded = firewall::apply_container_firewall(
            slug,
            &policy,
            self.dedicated,
            self.dns_addr.port(),
            &self.gateway,
            &looked_up,
        )?;
        self.open = open;
        Ok(loaded)
    }
}

type Scopes = Arc<tokio::sync::Mutex<HashMap<String, Scope>>>;

/// Closes and opens the firewall when testing hours end and start, also for typed commands.
async fn keep_hours(scopes: Scopes) {
    let mut tick = tokio::time::interval(HOURS_CHECK);
    loop {
        tick.tick().await;
        for (slug, scope) in scopes.lock().await.iter_mut() {
            let open = scope.policy.read().await.testing_hours.is_open(chrono::Utc::now());
            if open != scope.open {
                if let Err(err) = scope.load(slug).await {
                    tracing::error!("could not follow the testing hours: {err}");
                }
            }
        }
    }
}

async fn remove_scope(scopes: &Scopes, slug: &str) {
    if let Some(scope) = scopes.lock().await.remove(slug) {
        scope.dns.abort();
    }
    firewall::remove_container_firewall(slug);
}

#[tokio::main]
async fn main() {
    tracing_subscriber::fmt()
        .with_writer(std::io::stderr)
        .with_env_filter("info")
        .init();

    let mode = std::env::args().nth(1).unwrap_or_else(|| "serve-stdio".into());
    match mode.as_str() {
        "init" => run_container_init().await,
        "serve-stdio" => {
            if let Err(err) = run_stdio_rpc().await {
                eprintln!("rift-runner rpc exited: {err}");
                std::process::exit(1);
            }
        }
        "run-command" => {
            if let Err(err) = run::run_command().await {
                eprintln!("rift-runner run-command exited: {err}");
                std::process::exit(1);
            }
        }
        "find-ports" => {
            let args: Vec<String> = std::env::args().skip(2).collect();
            std::process::exit(match find_ports::run(&args) {
                Ok(code) => code,
                Err(reason) => {
                    eprintln!("{reason}");
                    1
                }
            });
        }
        #[cfg(target_os = "linux")]
        "gateway" => {
            let args: Vec<String> = std::env::args().collect();
            let err = gateway::launch(&arg_value(&args, "--slug").unwrap_or_default());
            eprintln!("rift-runner gateway couldn't start: {err}");
            std::process::exit(1);
        }
        #[cfg(target_os = "linux")]
        "gateway-worker" => {
            let args: Vec<String> = std::env::args().collect();
            let slug = arg_value(&args, "--slug").unwrap_or_default();
            let ended = gateway::work(&slug).await;
            if let Err(err) = &ended {
                eprintln!("rift-runner gateway exited: {err}");
            }
            // Without waiting for connections that are still open: they end here.
            std::process::exit(i32::from(ended.is_err()));
        }
        "pty-session" => {
            let args: Vec<String> = std::env::args().collect();
            let slug = arg_value(&args, "--slug").unwrap_or_default();
            let cols = arg_value(&args, "--cols")
                .and_then(|s| s.parse::<u16>().ok())
                .unwrap_or(100);
            let rows = arg_value(&args, "--rows")
                .and_then(|s| s.parse::<u16>().ok())
                .unwrap_or(30);
            let slot = arg_value(&args, "--slot").and_then(|s| s.parse().ok()).unwrap_or(0);
            if let Err(err) = pty::run_pty_session(&slug, slot, cols, rows).await {
                eprintln!("rift-runner pty-session exited: {err}");
                std::process::exit(1);
            }
        }
        other => {
            eprintln!("unknown rift-runner mode: {other}");
            std::process::exit(2);
        }
    }
}

async fn run_container_init() {
    #[cfg(target_os = "linux")]
    {
        let _ = std::fs::create_dir_all("/run/rift");
        if !std::path::Path::new("/run/rift/resolv.conf.upstream").exists() {
            let _ = std::fs::copy("/etc/resolv.conf", "/run/rift/resolv.conf.upstream");
        }
        let _ = workspace::ensure_workspaces_root();
    }

    #[cfg(target_os = "linux")]
    if let Err(err) = supervise().await {
        eprintln!("rift-runner init failed: {err}");
        std::process::exit(1);
    }
}

/// Keeps the container alive until it is stopped. As its first process it inherits every program
/// whose parent is gone, and has to clear away the ones that end.
#[cfg(target_os = "linux")]
async fn supervise() -> std::io::Result<()> {
    use tokio::signal::unix::{signal, SignalKind};

    let mut ended = signal(SignalKind::child())?;
    let mut stop = signal(SignalKind::terminate())?;
    loop {
        tokio::select! {
            _ = ended.recv() => {
                // SAFETY: only collects processes that have already ended. This process starts
                // none itself, so nothing else waits for them.
                while unsafe { libc::waitpid(-1, std::ptr::null_mut(), libc::WNOHANG) } > 0 {}
            }
            _ = stop.recv() => return Ok(()),
            _ = tokio::signal::ctrl_c() => return Ok(()),
        }
    }
}

async fn run_stdio_rpc() -> std::io::Result<()> {
    let mut stdin = tokio::io::stdin();
    let mut stdout = tokio::io::stdout();
    let scopes = Scopes::default();
    tokio::spawn(keep_hours(scopes.clone()));

    loop {
        let mut len_buf = [0u8; 4];
        match stdin.read_exact(&mut len_buf).await {
            Ok(_) => {}
            Err(e) if e.kind() == std::io::ErrorKind::UnexpectedEof => return Ok(()),
            Err(e) => return Err(e),
        }

        let frame_len = u32::from_be_bytes(len_buf) as usize;
        if frame_len == 0 || frame_len > MAX_RPC_FRAME_BYTES {
            let err_env = RpcEnvelope {
                id: 0,
                payload: RunnerResponse::Error {
                    code: "invalid_frame_size".into(),
                    message: format!("frame size {frame_len} exceeds limit"),
                },
            };
            write_frame(&mut stdout, &err_env).await?;
            return Ok(());
        }

        let mut body = vec![0u8; frame_len];
        stdin.read_exact(&mut body).await?;

        let envelope: RpcEnvelope<RunnerRequest> = match serde_json::from_slice(&body) {
            Ok(env) => env,
            Err(err) => {
                let err_env = RpcEnvelope {
                    id: 0,
                    payload: RunnerResponse::Error {
                        code: "decode_error".into(),
                        message: err.to_string(),
                    },
                };
                write_frame(&mut stdout, &err_env).await?;
                continue;
            }
        };

        let response = handle_request(&scopes, envelope.payload).await;
        let out_env = RpcEnvelope {
            id: envelope.id,
            payload: response,
        };
        write_frame(&mut stdout, &out_env).await?;
    }
}

async fn write_frame(
    stdout: &mut tokio::io::Stdout,
    envelope: &RpcEnvelope<RunnerResponse>,
) -> std::io::Result<()> {
    let bytes = serde_json::to_vec(envelope)
        .map_err(|e| std::io::Error::new(std::io::ErrorKind::InvalidData, e))?;
    let len = (bytes.len() as u32).to_be_bytes();
    stdout.write_all(&len).await?;
    stdout.write_all(&bytes).await?;
    stdout.flush().await
}

async fn handle_request(scopes: &Scopes, req: RunnerRequest) -> RunnerResponse {
    match req {
        RunnerRequest::Ping => RunnerResponse::Pong {
            runner_version: env!("CARGO_PKG_VERSION").to_string(),
            os_arch: format!("{}/{}", std::env::consts::OS, std::env::consts::ARCH),
        },

        RunnerRequest::EnsureWorkspace { engagement_slug } => {
            match workspace::ensure_engagement_workspace(&engagement_slug) {
                Ok(info) => RunnerResponse::WorkspaceReady { info },
                Err(err) => RunnerResponse::Error {
                    code: "workspace_error".into(),
                    message: err.to_string(),
                },
            }
        }

        RunnerRequest::RemoveWorkspace { engagement_slug } => {
            remove_scope(scopes, &engagement_slug).await;
            match workspace::remove_engagement_workspace(&engagement_slug) {
                Ok(()) => RunnerResponse::WorkspaceRemoved { engagement_slug },
                Err(err) => RunnerResponse::Error {
                    code: "workspace_remove_error".into(),
                    message: err.to_string(),
                },
            }
        }

        RunnerRequest::RemoveScopePolicy { engagement_slug } => {
            if let Err(err) = workspace::validate_slug(&engagement_slug) {
                return RunnerResponse::Error {
                    code: "invalid_slug".into(),
                    message: err.to_string(),
                };
            }
            remove_scope(scopes, &engagement_slug).await;
            RunnerResponse::ScopeRemoved { engagement_slug }
        }

        RunnerRequest::ApplyScopePolicy {
            engagement_slug,
            scope,
            dedicated_container,
            gateway,
        } => {
            if let Err(err) = workspace::validate_slug(&engagement_slug) {
                return RunnerResponse::Error {
                    code: "invalid_slug".into(),
                    message: err.to_string(),
                };
            }

            let mut scopes = scopes.lock().await;
            if let Some(known) = scopes.get_mut(&engagement_slug) {
                let mut policy = known.policy.write().await;
                if !policy.same_reach(&scope) {
                    // They were allowed for names that may be out of scope now.
                    if let Ok(mut looked_up) = known.looked_up.lock() {
                        looked_up.clear();
                    }
                }
                *policy = scope;
                drop(policy);
                known.dedicated = dedicated_container;
                known.gateway = gateway;
            } else {
                match Scope::start(&engagement_slug, scope, dedicated_container, gateway).await {
                    Ok(started) => {
                        scopes.insert(engagement_slug.clone(), started);
                    }
                    Err(err) => {
                        return RunnerResponse::Error {
                            code: "dns_start_error".into(),
                            message: err.to_string(),
                        };
                    }
                }
            }
            let Some(known) = scopes.get_mut(&engagement_slug) else {
                unreachable!("it was just added");
            };
            match known.load(&engagement_slug).await {
                Ok(allowed_cidrs_loaded) => RunnerResponse::ScopeApplied {
                    engagement_slug,
                    dns_listen_addr: known.dns_addr.to_string(),
                    allowed_cidrs_loaded,
                },
                Err(err) => RunnerResponse::Error {
                    code: "firewall_apply_error".into(),
                    message: err.to_string(),
                },
            }
        }

        RunnerRequest::RunFirewallSelfTest {
            engagement_slug,
            dedicated_container,
        } => {
            let policy = match scopes.lock().await.get(&engagement_slug) {
                Some(scope) => scope.policy.read().await.clone(),
                None => ScopePolicy::default(),
            };
            let report =
                firewall::run_fail_closed_self_test(&engagement_slug, &policy, dedicated_container);
            RunnerResponse::SelfTestResult { report }
        }

        RunnerRequest::WriteWorkspaceFile {
            engagement_slug,
            relative_path,
            mode,
            content_b64,
        } => match workspace::write_workspace_file(
            &engagement_slug,
            &relative_path,
            mode,
            &content_b64,
        ) {
            Ok((sha256, byte_len)) => RunnerResponse::FileWritten {
                relative_path,
                sha256,
                byte_len,
            },
            Err(err) => RunnerResponse::Error {
                code: "file_write_error".into(),
                message: err.to_string(),
            },
        },

        RunnerRequest::ReadWorkspaceFile {
            engagement_slug,
            relative_path,
        } => match workspace::read_workspace_file(&engagement_slug, &relative_path) {
            Ok((sha256, content_b64)) => RunnerResponse::FileContent {
                relative_path,
                sha256,
                content_b64,
            },
            Err(err) => RunnerResponse::Error {
                code: "file_read_error".into(),
                message: err.to_string(),
            },
        },

        RunnerRequest::DeleteWorkspaceFile {
            engagement_slug,
            relative_path,
        } => match workspace::delete_workspace_file(&engagement_slug, &relative_path) {
            Ok(()) => RunnerResponse::FileDeleted { relative_path },
            Err(err) => RunnerResponse::Error {
                code: "file_delete_error".into(),
                message: err.to_string(),
            },
        },

        RunnerRequest::CheckToolVersions { tools } => {
            let statuses = probe_tool_versions(tools).await;
            RunnerResponse::ToolVersionsResult { statuses }
        }
    }
}

fn arg_value(args: &[String], flag: &str) -> Option<String> {
    args.windows(2)
        .find(|w| w[0] == flag)
        .map(|w| w[1].clone())
}

async fn probe_tool_versions(tools: Vec<ToolVersionProbe>) -> Vec<ToolVersionStatus> {
    let mut out = Vec::with_capacity(tools.len());
    for tool in tools {
        let mut cmd = tokio::process::Command::new(&tool.binary);
        cmd.args(&tool.version_args);
        let result = tokio::time::timeout(
            std::time::Duration::from_secs(3),
            cmd.output(),
        )
        .await;
        let status = match result {
            Ok(Ok(output)) if output.status.success() || !output.stdout.is_empty() || !output.stderr.is_empty() => {
                let text = if !output.stdout.is_empty() {
                    String::from_utf8_lossy(&output.stdout).into_owned()
                } else {
                    String::from_utf8_lossy(&output.stderr).into_owned()
                };
                let first_line = text
                    .lines()
                    .map(str::trim)
                    .find(|l| !l.is_empty())
                    .map(|l| l.chars().take(80).collect::<String>());
                ToolVersionStatus {
                    tool_id: tool.tool_id,
                    available: true,
                    version: first_line,
                }
            }
            _ => ToolVersionStatus {
                tool_id: tool.tool_id,
                available: false,
                version: None,
            },
        };
        out.push(status);
    }
    out
}
