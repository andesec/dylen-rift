use std::collections::HashMap;

use bollard::container::{
    Config, CreateContainerOptions, NetworkingConfig, RemoveContainerOptions, StartContainerOptions,
};
use bollard::image::CreateImageOptions;
use bollard::models::{EndpointSettings, HostConfig, PortBinding};
use bollard::network::CreateNetworkOptions;
use bollard::Docker;
use chrono::Utc;
use core_domain::{
    ContainerIsolationMode, Engagement, PracticeLabKind, PracticeLabRecord, PracticeLabStatus,
    ScopePolicy,
};
use futures_util::StreamExt;
use uuid::Uuid;

use crate::runtime::discovery::connect_local_runtime;
use crate::runtime::{engine_error_detail, LocalContainerBackend, RuntimeError};

pub const JUICE_SHOP_IMAGE: &str = "bkimminich/juice-shop:latest";
pub const JUICE_SHOP_SERVICE_ALIAS: &str = "juice-shop";
pub const JUICE_SHOP_INTERNAL_PORT: u16 = 3000;

pub fn lab_network_name(slug: &str) -> String {
    format!("rift-lab-juice-{slug}")
}

pub fn lab_container_name(slug: &str) -> String {
    format!("dylen-rift-lab-juice-{slug}")
}

pub struct LaunchedLab {
    pub record: PracticeLabRecord,
    pub updated_scope: ScopePolicy,
}

/// Launches OWASP Juice Shop strictly in a Dedicated Container paired with an isolated
/// Docker network (`rift-lab-juice-<slug>`). Never touches the Shared Container network.
pub async fn launch_juice_shop_lab(
    backend: &LocalContainerBackend,
    engagement: &Engagement,
    existing_record: Option<&PracticeLabRecord>,
    socket_override: Option<&str>,
    on_progress: &(dyn Fn(&str) + Send + Sync),
) -> Result<LaunchedLab, RuntimeError> {
    if engagement.container_mode != ContainerIsolationMode::Dedicated {
        return Err(RuntimeError::Container(
            "Practice Labs must run in a Dedicated Container on an isolated network.".into(),
        ));
    }

    let connected = connect_local_runtime(socket_override).await?;
    let docker = &connected.docker;
    let network_name = lab_network_name(&engagement.slug);
    let container_name = lab_container_name(&engagement.slug);

    on_progress("Preparing isolated Practice Lab network…");
    ensure_isolated_network(docker, &network_name).await?;

    on_progress("Checking OWASP Juice Shop image…");
    ensure_image_present(docker, JUICE_SHOP_IMAGE, on_progress).await?;

    on_progress("Starting OWASP Juice Shop (localhost-only preview)…");
    let (internal_ip, host_port) =
        ensure_juice_shop_container(docker, &container_name, &network_name).await?;

    let preview_url = format!("http://127.0.0.1:{host_port}");
    let internal_target = format!("{JUICE_SHOP_SERVICE_ALIAS}:{JUICE_SHOP_INTERNAL_PORT}");

    let mut updated_scope = engagement.scope.clone();
    updated_scope.allowed_targets = vec![internal_target.clone()];
    if let Some(ref ip) = internal_ip {
        updated_scope
            .allowed_targets
            .push(format!("{ip}:{JUICE_SHOP_INTERNAL_PORT}"));
    }

    let mut scoped_engagement = engagement.clone();
    scoped_engagement.scope = updated_scope.clone();

    on_progress("Starting Dedicated Lab Toolbox container on the isolated network…");
    backend
        .provision_for_engagement_on_network(
            &scoped_engagement,
            Some(&network_name),
            socket_override,
            on_progress,
        )
        .await?;

    let now = Utc::now();
    let record = PracticeLabRecord {
        id: existing_record
            .map(|r| r.id.clone())
            .unwrap_or_else(|| Uuid::new_v4().to_string()),
        engagement_id: engagement.id.clone(),
        kind: PracticeLabKind::JuiceShop,
        container_name,
        network_name,
        internal_target,
        internal_ip,
        host_port: Some(host_port),
        preview_url: Some(preview_url),
        status: PracticeLabStatus::Running,
        last_message: "OWASP Juice Shop is running on an isolated lab network.".into(),
        created_at: existing_record.map(|r| r.created_at).unwrap_or(now),
        updated_at: now,
    };

    Ok(LaunchedLab {
        record,
        updated_scope,
    })
}

/// Recreates the Juice Shop container cleanly on its isolated network while keeping
/// the engagement scope and dedicated lab container intact.
pub async fn reset_juice_shop_lab(
    backend: &LocalContainerBackend,
    engagement: &Engagement,
    existing_record: Option<&PracticeLabRecord>,
    socket_override: Option<&str>,
    on_progress: &(dyn Fn(&str) + Send + Sync),
) -> Result<LaunchedLab, RuntimeError> {
    let connected = connect_local_runtime(socket_override).await?;
    let container_name = lab_container_name(&engagement.slug);
    on_progress("Removing previous OWASP Juice Shop state…");
    let _ = connected
        .docker
        .remove_container(
            &container_name,
            Some(RemoveContainerOptions {
                force: true,
                v: true,
                ..Default::default()
            }),
        )
        .await;

    launch_juice_shop_lab(backend, engagement, existing_record, socket_override, on_progress).await
}

/// Removes the Juice Shop container and isolated Docker network when a lab engagement is deleted.
pub async fn cleanup_practice_lab(
    slug: &str,
    socket_override: Option<&str>,
) -> Result<(), RuntimeError> {
    let Ok(connected) = connect_local_runtime(socket_override).await else {
        return Ok(());
    };
    let docker = &connected.docker;
    let container_name = lab_container_name(slug);
    let network_name = lab_network_name(slug);

    let _ = docker
        .remove_container(
            &container_name,
            Some(RemoveContainerOptions {
                force: true,
                v: true,
                ..Default::default()
            }),
        )
        .await;

    let _ = docker.remove_network(&network_name).await;
    Ok(())
}

async fn ensure_isolated_network(docker: &Docker, network_name: &str) -> Result<(), RuntimeError> {
    if docker.inspect_network::<String>(network_name, None).await.is_ok() {
        return Ok(());
    }
    let opts = CreateNetworkOptions {
        name: network_name.to_string(),
        check_duplicate: true,
        driver: "bridge".to_string(),
        ..Default::default()
    };
    docker
        .create_network(opts)
        .await
        .map_err(|e| RuntimeError::Container(format!("could not create isolated lab network: {e}")))?;
    Ok(())
}

async fn ensure_image_present(
    docker: &Docker,
    image: &str,
    on_progress: &(dyn Fn(&str) + Send + Sync),
) -> Result<(), RuntimeError> {
    if docker.inspect_image(image).await.is_ok() {
        return Ok(());
    }
    let (repo, tag) = image.rsplit_once(':').unwrap_or((image, "latest"));
    on_progress(&format!("Pulling {image} (one-time download)…"));
    let mut stream = docker.create_image(
        Some(CreateImageOptions {
            from_image: repo,
            tag,
            ..Default::default()
        }),
        None,
        None,
    );
    while let Some(chunk) = stream.next().await {
        match chunk {
            Ok(info) => {
                if let Some(err) = info.error {
                    return Err(RuntimeError::Build(format!("could not pull {image}: {err}")));
                }
                if let Some(status) = info.status {
                    let clean = status.trim();
                    if !clean.is_empty() {
                        on_progress(clean);
                    }
                }
            }
            Err(e) => {
                tracing::error!("could not pull {image}: {}", engine_error_detail(&e));
                return Err(RuntimeError::Build(format!(
                    "could not pull {image}: {e}"
                )));
            }
        }
    }
    Ok(())
}

async fn ensure_juice_shop_container(
    docker: &Docker,
    container_name: &str,
    network_name: &str,
) -> Result<(Option<String>, u16), RuntimeError> {
    if let Ok(info) = docker.inspect_container(container_name, None).await {
        let running = info.state.and_then(|s| s.running).unwrap_or(false);
        if !running {
            docker
                .start_container(container_name, None::<StartContainerOptions<String>>)
                .await
                .map_err(|e| RuntimeError::Container(format!("start lab failed: {e}")))?;
        }
        return inspect_lab_endpoints(docker, container_name, network_name).await;
    }

    let mut exposed_ports = HashMap::new();
    exposed_ports.insert(format!("{JUICE_SHOP_INTERNAL_PORT}/tcp"), HashMap::new());

    // Bind strictly to loopback 127.0.0.1:<ephemeral> — never expose vulnerable lab to LAN.
    let mut port_bindings = HashMap::new();
    port_bindings.insert(
        format!("{JUICE_SHOP_INTERNAL_PORT}/tcp"),
        Some(vec![PortBinding {
            host_ip: Some("127.0.0.1".to_string()),
            host_port: Some("0".to_string()),
        }]),
    );

    let mut endpoints_config = HashMap::new();
    endpoints_config.insert(
        network_name.to_string(),
        EndpointSettings {
            aliases: Some(vec![JUICE_SHOP_SERVICE_ALIAS.to_string()]),
            ..Default::default()
        },
    );

    let config = Config {
        image: Some(JUICE_SHOP_IMAGE.to_string()),
        exposed_ports: Some(exposed_ports),
        host_config: Some(HostConfig {
            port_bindings: Some(port_bindings),
            ..Default::default()
        }),
        networking_config: Some(NetworkingConfig { endpoints_config }),
        ..Default::default()
    };

    docker
        .create_container(
            Some(CreateContainerOptions {
                name: container_name,
                platform: None,
            }),
            config,
        )
        .await
        .map_err(|e| RuntimeError::Container(format!("create lab container failed: {e}")))?;

    docker
        .start_container(container_name, None::<StartContainerOptions<String>>)
        .await
        .map_err(|e| RuntimeError::Container(format!("start lab container failed: {e}")))?;

    inspect_lab_endpoints(docker, container_name, network_name).await
}

async fn inspect_lab_endpoints(
    docker: &Docker,
    container_name: &str,
    network_name: &str,
) -> Result<(Option<String>, u16), RuntimeError> {
    let info = docker
        .inspect_container(container_name, None)
        .await
        .map_err(|e| RuntimeError::Container(format!("inspect lab container failed: {e}")))?;

    let net_settings = info.network_settings.unwrap_or_default();
    let internal_ip = net_settings
        .networks
        .and_then(|nets| nets.get(network_name).cloned())
        .and_then(|ep| ep.ip_address)
        .filter(|s| !s.is_empty());

    let port_key = format!("{JUICE_SHOP_INTERNAL_PORT}/tcp");
    let host_port = net_settings
        .ports
        .and_then(|ports| ports.get(&port_key).cloned().flatten())
        .and_then(|bindings| bindings.into_iter().next())
        .and_then(|b| b.host_port)
        .and_then(|p| p.parse::<u16>().ok())
        .ok_or_else(|| {
            RuntimeError::Container("could not determine localhost preview port for Juice Shop".into())
        })?;

    Ok((internal_ip, host_port))
}
