mod dns_scope;
mod firewall;
mod pty;
mod workspace;

use std::collections::HashMap;
use std::net::{IpAddr, Ipv4Addr, SocketAddr};
use std::sync::Arc;

use core_domain::{
    MAX_RPC_FRAME_BYTES, RpcEnvelope, RunnerRequest, RunnerResponse, ScopePolicy,
    ToolVersionProbe, ToolVersionStatus,
};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::sync::RwLock;

struct RunnerState {
    policies: HashMap<String, Arc<RwLock<ScopePolicy>>>,
    dns_servers: HashMap<String, (SocketAddr, tokio::task::JoinHandle<()>)>,
}

impl RunnerState {
    fn new() -> Self {
        Self {
            policies: HashMap::new(),
            dns_servers: HashMap::new(),
        }
    }

    fn teardown_scope(&mut self, slug: &str) {
        self.policies.remove(slug);
        if let Some((_, handle)) = self.dns_servers.remove(slug) {
            handle.abort();
        }
        firewall::remove_container_firewall(slug);
    }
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
        "pty-session" => {
            let args: Vec<String> = std::env::args().collect();
            let slug = arg_value(&args, "--slug").unwrap_or_default();
            let cols = arg_value(&args, "--cols")
                .and_then(|s| s.parse::<u16>().ok())
                .unwrap_or(100);
            let rows = arg_value(&args, "--rows")
                .and_then(|s| s.parse::<u16>().ok())
                .unwrap_or(30);
            if let Err(err) = pty::run_pty_session(&slug, cols, rows).await {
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

    // Stay alive cleanly as the container's lightweight supervisor until stopped.
    let mut interval = tokio::time::interval(std::time::Duration::from_secs(60));
    loop {
        tokio::select! {
            _ = interval.tick() => {}
            _ = tokio::signal::ctrl_c() => break,
        }
    }
}

async fn run_stdio_rpc() -> std::io::Result<()> {
    let mut stdin = tokio::io::stdin();
    let mut stdout = tokio::io::stdout();
    let mut state = RunnerState::new();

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

        let response = handle_request(&mut state, envelope.payload).await;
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

async fn handle_request(state: &mut RunnerState, req: RunnerRequest) -> RunnerResponse {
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
            state.teardown_scope(&engagement_slug);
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
            state.teardown_scope(&engagement_slug);
            RunnerResponse::ScopeRemoved { engagement_slug }
        }

        RunnerRequest::ApplyScopePolicy {
            engagement_slug,
            scope,
            dedicated_container,
        } => {
            if let Err(err) = workspace::validate_slug(&engagement_slug) {
                return RunnerResponse::Error {
                    code: "invalid_slug".into(),
                    message: err.to_string(),
                };
            }

            let policy_lock = if let Some(existing) = state.policies.get(&engagement_slug) {
                *existing.write().await = scope.clone();
                Arc::clone(existing)
            } else {
                let lock = Arc::new(RwLock::new(scope.clone()));
                state
                    .policies
                    .insert(engagement_slug.clone(), Arc::clone(&lock));
                lock
            };

            let dns_addr = if let Some((addr, _)) = state.dns_servers.get(&engagement_slug) {
                *addr
            } else {
                let slug_for_cb = engagement_slug.clone();
                let policy_for_cb = Arc::clone(&policy_lock);
                let bind = SocketAddr::new(IpAddr::V4(Ipv4Addr::LOCALHOST), 0);
                match dns_scope::spawn_scoped_dns_forwarder(
                    bind,
                    policy_lock,
                    Arc::new(move |ip| {
                        let skip = policy_for_cb
                            .try_read()
                            .map(|p| firewall::is_ip_strictly_port_pinned(&p, ip))
                            .unwrap_or(true);
                        if !skip {
                            firewall::add_dynamic_allowed_ip(&slug_for_cb, ip);
                        }
                    }),
                )
                .await
                {
                    Ok((addr, handle)) => {
                        state
                            .dns_servers
                            .insert(engagement_slug.clone(), (addr, handle));
                        addr
                    }
                    Err(err) => {
                        return RunnerResponse::Error {
                            code: "dns_start_error".into(),
                            message: err.to_string(),
                        };
                    }
                }
            };

            match firewall::apply_container_firewall(
                &engagement_slug,
                &scope,
                dedicated_container,
                dns_addr.port(),
            )
            {
                Ok(allowed_cidrs_loaded) => RunnerResponse::ScopeApplied {
                    engagement_slug,
                    dns_listen_addr: dns_addr.to_string(),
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
            let policy = if let Some(lock) = state.policies.get(&engagement_slug) {
                lock.read().await.clone()
            } else {
                ScopePolicy::default()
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
