#[cfg(unix)]
use std::path::Path;

use bollard::{Docker, API_DEFAULT_VERSION};
use serde::{Deserialize, Serialize};

use crate::runtime::RuntimeError;

pub const TOOLBOX_IMAGE_REPO: &str = "dylen-rift-toolbox";

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct RuntimeDiscoveryStatus {
    pub available: bool,
    pub runtime_label: String,
    pub socket_path: Option<String>,
    pub image_ready: bool,
    pub message: String,
}

pub struct ConnectedRuntime {
    pub docker: Docker,
    pub runtime_label: String,
    pub socket_path: String,
}

/// Connects to the local container runtime using a deterministic cross-platform probe order:
/// 1. Explicit Settings override
/// 2. `$DOCKER_HOST`
/// 3. `bollard::Docker::connect_with_local_defaults()` (Docker Desktop / OrbStack / Windows named pipe)
/// 4. Well-known macOS Docker Desktop & OrbStack sockets
/// 5. Linux rootless/system Podman (`connect_with_podman_defaults` + `$XDG_RUNTIME_DIR/podman/podman.sock`)
/// 6. macOS Podman Machine API forwarding socket (`podman machine inspect`)
pub async fn connect_local_runtime(
    socket_override: Option<&str>,
) -> Result<ConnectedRuntime, RuntimeError> {
    if let Some(override_uri) = socket_override.map(str::trim).filter(|s| !s.is_empty()) {
        let docker = connect_socket_uri(override_uri)?;
        docker
            .ping()
            .await
            .map_err(|e| RuntimeError::Unavailable(format!("Custom socket failed ping: {e}")))?;
        return Ok(ConnectedRuntime {
            docker,
            runtime_label: "Custom Container Runtime".into(),
            socket_path: override_uri.to_string(),
        });
    }

    if let Ok(env_host) = std::env::var("DOCKER_HOST") {
        let trimmed = env_host.trim();
        if !trimmed.is_empty() {
            if let Ok(docker) = connect_socket_uri(trimmed) {
                if docker.ping().await.is_ok() {
                    return Ok(ConnectedRuntime {
                        docker,
                        runtime_label: "Container Runtime ($DOCKER_HOST)".into(),
                        socket_path: trimmed.to_string(),
                    });
                }
            }
        }
    }

    if let Ok(docker) = Docker::connect_with_local_defaults() {
        if docker.ping().await.is_ok() {
            let label = detect_runtime_brand(&docker).await;
            #[cfg(windows)]
            let default_path = "npipe:////./pipe/docker_engine".to_string();
            #[cfg(not(windows))]
            let default_path = "/var/run/docker.sock".to_string();
            return Ok(ConnectedRuntime {
                docker,
                runtime_label: label,
                socket_path: default_path,
            });
        }
    }

    #[cfg(unix)]
    {
        for (label, path) in unix_candidate_sockets().await {
            if !Path::new(&path).exists() {
                continue;
            }
            if let Ok(docker) = Docker::connect_with_unix(&path, 120, API_DEFAULT_VERSION) {
                if docker.ping().await.is_ok() {
                    let detected = detect_runtime_brand(&docker).await;
                    return Ok(ConnectedRuntime {
                        docker,
                        runtime_label: if detected == "Docker" {
                            label
                        } else {
                            detected
                        },
                        socket_path: format!("unix://{path}"),
                    });
                }
            }
        }
    }

    Err(RuntimeError::Unavailable(
        "No running Docker Desktop, OrbStack, WSL2 Docker, or Podman runtime was found. Start your container engine or set a custom socket path in Settings.".into(),
    ))
}

pub async fn discover_container_runtime(
    socket_override: Option<&str>,
    toolbox_image: &str,
) -> RuntimeDiscoveryStatus {
    match connect_local_runtime(socket_override).await {
        Ok(connected) => {
            let image_ready = connected
                .docker
                .inspect_image(toolbox_image)
                .await
                .is_ok();
            let message = if image_ready {
                "Local container runtime is ready and the security toolbox image is built.".into()
            } else {
                "Local container runtime is ready. The base security toolbox image will build automatically on first engagement start.".into()
            };
            RuntimeDiscoveryStatus {
                available: true,
                runtime_label: connected.runtime_label,
                socket_path: Some(connected.socket_path),
                image_ready,
                message,
            }
        }
        Err(err) => RuntimeDiscoveryStatus {
            available: false,
            runtime_label: "Container Runtime".into(),
            socket_path: socket_override.map(str::to_string),
            image_ready: false,
            message: err.to_string(),
        },
    }
}

fn connect_socket_uri(uri: &str) -> Result<Docker, RuntimeError> {
    #[cfg(unix)]
    {
        let stripped = uri.strip_prefix("unix://").unwrap_or(uri);
        if stripped.starts_with('/') {
            return Docker::connect_with_unix(stripped, 120, API_DEFAULT_VERSION)
                .map_err(|e| RuntimeError::Unavailable(e.to_string()));
        }
    }
    #[cfg(windows)]
    {
        if uri.starts_with("npipe://") || uri.starts_with(r"\\.\pipe\") {
            return Docker::connect_with_named_pipe(uri, 120, API_DEFAULT_VERSION)
                .map_err(|e| RuntimeError::Unavailable(e.to_string()));
        }
    }
    Docker::connect_with_http(uri, 120, API_DEFAULT_VERSION)
        .map_err(|e| RuntimeError::Unavailable(e.to_string()))
}

async fn detect_runtime_brand(docker: &Docker) -> String {
    if let Ok(info) = docker.info().await {
        let joined = format!(
            "{} {}",
            info.name.unwrap_or_default(),
            info.operating_system.unwrap_or_default()
        )
        .to_ascii_lowercase();
        if joined.contains("orbstack") {
            return "OrbStack".into();
        }
        if joined.contains("podman") {
            return "Podman".into();
        }
        if joined.contains("docker desktop") {
            return "Docker Desktop".into();
        }
    }
    "Docker".into()
}

#[cfg(unix)]
async fn unix_candidate_sockets() -> Vec<(String, String)> {
    let mut list = Vec::new();
    if let Some(home) = dirs::home_dir() {
        list.push((
            "OrbStack".into(),
            home.join(".orbstack/run/docker.sock")
                .to_string_lossy()
                .into_owned(),
        ));
        list.push((
            "Docker Desktop".into(),
            home.join(".docker/run/docker.sock")
                .to_string_lossy()
                .into_owned(),
        ));
    }
    if let Ok(xdg) = std::env::var("XDG_RUNTIME_DIR") {
        list.push((
            "Podman (Rootless)".into(),
            format!("{xdg}/podman/podman.sock"),
        ));
    }
    list.push(("Podman".into(), "/run/podman/podman.sock".into()));

    // On macOS, inspect active Podman machine socket asynchronously with a 2s timeout.
    #[cfg(target_os = "macos")]
    {
        let inspect = tokio::time::timeout(
            std::time::Duration::from_secs(2),
            tokio::process::Command::new("podman")
                .args([
                    "machine",
                    "inspect",
                    "--format",
                    "{{.ConnectionInfo.PodmanSocket.Path}}",
                ])
                .output(),
        )
        .await;
        if let Ok(Ok(out)) = inspect {
            if out.status.success() {
                let path = String::from_utf8_lossy(&out.stdout).trim().to_string();
                if !path.is_empty() && Path::new(&path).exists() {
                    list.push(("Podman Machine".into(), path));
                }
            }
        }
    }

    list
}
