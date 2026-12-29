use std::path::{Component, Path, PathBuf};

use base64::engine::general_purpose::STANDARD as B64;
use base64::Engine;
use core_domain::WorkspaceInfo;
#[cfg(target_os = "linux")]
use sha2::{Digest, Sha256};
use thiserror::Error;

#[cfg(target_os = "linux")]
pub const WORKSPACES_ROOT: &str = "/workspaces";

#[derive(Debug, Error)]
pub enum WorkspaceError {
    #[error("invalid engagement slug '{0}'")]
    InvalidSlug(String),
    #[error("invalid relative workspace path '{0}'")]
    InvalidPath(String),
    #[cfg(target_os = "linux")]
    #[error("workspace operation failed: {0}")]
    CommandFailed(String),
    #[error("I/O error: {0}")]
    Io(#[from] std::io::Error),
    #[error("invalid base64 payload")]
    Base64,
    #[error("workspace isolation requires a Linux container environment")]
    UnsupportedPlatform,
}

pub fn validate_slug(slug: &str) -> Result<(), WorkspaceError> {
    if (4..=16).contains(&slug.len())
        && slug
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit())
    {
        Ok(())
    } else {
        Err(WorkspaceError::InvalidSlug(slug.to_string()))
    }
}

/// Deterministic unprivileged UID in 20000..59999 derived from the engagement slug.
#[allow(dead_code)]
pub fn uid_for_slug(slug: &str) -> u32 {
    let mut hash: u32 = 2166136261;
    for b in slug.bytes() {
        hash ^= b as u32;
        hash = hash.wrapping_mul(16777619);
    }
    20_000 + (hash % 40_000)
}

/// The Gateway's own Linux user, created when it is missing. Apart from the engagement's user, so
/// nothing that runs for the engagement can read its key or stop it.
#[cfg(target_os = "linux")]
pub fn ensure_gateway_user(slug: &str, home: &Path) -> Result<u32, WorkspaceError> {
    validate_slug(slug)?;
    resolve_or_create_user(&format!("gw_{slug}"), uid_for_slug(slug) + 40_000, home)
}

/// Returns the actual assigned Linux UID for `eng_<slug>` (handling any UID collision offset),
/// failing closed if the user has not been created yet.
#[cfg(target_os = "linux")]
pub fn resolve_assigned_uid(slug: &str) -> Result<u32, WorkspaceError> {
    use std::process::Command;

    validate_slug(slug)?;
    let username = format!("eng_{slug}");
    let out = Command::new("id").args(["-u", &username]).output()?;
    if !out.status.success() {
        return Err(WorkspaceError::CommandFailed(format!(
            "Linux user {username} does not exist yet"
        )));
    }
    String::from_utf8_lossy(&out.stdout)
        .trim()
        .parse::<u32>()
        .map_err(|e| WorkspaceError::CommandFailed(format!("invalid uid for {username}: {e}")))
}

#[cfg(not(target_os = "linux"))]
#[allow(dead_code)]
pub fn resolve_assigned_uid(slug: &str) -> Result<u32, WorkspaceError> {
    validate_slug(slug)?;
    Err(WorkspaceError::UnsupportedPlatform)
}

pub fn sanitize_relative_path(relative: &str) -> Result<PathBuf, WorkspaceError> {
    if relative.is_empty() || relative.contains('\0') {
        return Err(WorkspaceError::InvalidPath(relative.to_string()));
    }
    let path = Path::new(relative);
    let mut clean = PathBuf::new();
    for comp in path.components() {
        match comp {
            Component::Normal(part) => clean.push(part),
            Component::CurDir => {}
            Component::ParentDir | Component::RootDir | Component::Prefix(_) => {
                return Err(WorkspaceError::InvalidPath(relative.to_string()));
            }
        }
    }
    if clean.as_os_str().is_empty() {
        return Err(WorkspaceError::InvalidPath(relative.to_string()));
    }
    Ok(clean)
}

#[cfg(target_os = "linux")]
pub fn ensure_workspaces_root() -> Result<(), WorkspaceError> {
    use std::os::unix::fs::PermissionsExt;
    let root = Path::new(WORKSPACES_ROOT);
    std::fs::create_dir_all(root)?;
    // POSIX 0711 (drwx--x--x): non-root engagements can traverse to their own known
    // directory but get `Permission denied` on `ls /workspaces`.
    std::fs::set_permissions(root, std::fs::Permissions::from_mode(0o711))?;
    Ok(())
}

#[cfg(not(target_os = "linux"))]
#[allow(dead_code)]
pub fn ensure_workspaces_root() -> Result<(), WorkspaceError> {
    Err(WorkspaceError::UnsupportedPlatform)
}

#[cfg(target_os = "linux")]
pub fn ensure_engagement_workspace(slug: &str) -> Result<WorkspaceInfo, WorkspaceError> {
    use std::os::unix::fs::PermissionsExt;
    use std::process::Command;

    validate_slug(slug)?;
    ensure_workspaces_root()?;

    let username = format!("eng_{slug}");
    let ws_dir = PathBuf::from(WORKSPACES_ROOT).join(&username);
    let uid = resolve_or_create_user(&username, uid_for_slug(slug), &ws_dir)?;

    for sub in ["", "uploads", "artifacts", ".tmp"] {
        let dir = if sub.is_empty() {
            ws_dir.clone()
        } else {
            ws_dir.join(sub)
        };
        std::fs::create_dir_all(&dir)?;
        std::fs::set_permissions(&dir, std::fs::Permissions::from_mode(0o700))?;
    }

    let owner_spec = format!("{uid}:{uid}");
    let status = Command::new("chown")
        .args(["-R", &owner_spec, &ws_dir.to_string_lossy()])
        .status()?;
    if !status.success() {
        return Err(WorkspaceError::CommandFailed(format!(
            "chown failed for {}",
            ws_dir.display()
        )));
    }

    Ok(WorkspaceInfo {
        username,
        uid,
        workspace_dir: ws_dir.to_string_lossy().into_owned(),
    })
}

#[cfg(target_os = "linux")]
fn resolve_or_create_user(
    username: &str,
    preferred_uid: u32,
    home_dir: &Path,
) -> Result<u32, WorkspaceError> {
    use std::process::Command;

    let id_out = Command::new("id").args(["-u", username]).output()?;
    if id_out.status.success() {
        let parsed = String::from_utf8_lossy(&id_out.stdout)
            .trim()
            .parse::<u32>()
            .map_err(|e| WorkspaceError::CommandFailed(format!("invalid uid: {e}")))?;
        return Ok(parsed);
    }

    // Try preferred UID, stepping forward on rare hash collisions.
    for offset in 0..32_u32 {
        let candidate = preferred_uid + offset;
        let out = Command::new("useradd")
            .args([
                "-M",
                "-u",
                &candidate.to_string(),
                "-d",
                &home_dir.to_string_lossy(),
                "-s",
                "/bin/bash",
                username,
            ])
            .output()?;
        if out.status.success() {
            return Ok(candidate);
        }
    }

    Err(WorkspaceError::CommandFailed(format!(
        "could not allocate dedicated Linux user {username}"
    )))
}

#[cfg(not(target_os = "linux"))]
pub fn ensure_engagement_workspace(slug: &str) -> Result<WorkspaceInfo, WorkspaceError> {
    validate_slug(slug)?;
    Err(WorkspaceError::UnsupportedPlatform)
}

#[cfg(target_os = "linux")]
pub fn remove_engagement_workspace(slug: &str) -> Result<(), WorkspaceError> {
    use std::process::Command;

    validate_slug(slug)?;
    let username = format!("eng_{slug}");
    let ws_dir = PathBuf::from(WORKSPACES_ROOT).join(&username);
    if ws_dir.exists() {
        std::fs::remove_dir_all(&ws_dir)?;
    }
    for user in [username, format!("gw_{slug}")] {
        let _ = Command::new("userdel").arg(&user).status();
    }
    Ok(())
}

#[cfg(not(target_os = "linux"))]
pub fn remove_engagement_workspace(slug: &str) -> Result<(), WorkspaceError> {
    validate_slug(slug)?;
    Err(WorkspaceError::UnsupportedPlatform)
}

#[cfg(target_os = "linux")]
pub fn write_workspace_file(
    slug: &str,
    relative_path: &str,
    mode: u32,
    content_b64: &str,
) -> Result<(String, u64), WorkspaceError> {
    use std::os::unix::fs::PermissionsExt;
    use std::process::Command;

    let info = ensure_engagement_workspace(slug)?;
    let rel = sanitize_relative_path(relative_path)?;
    let bytes = B64
        .decode(content_b64)
        .map_err(|_| WorkspaceError::Base64)?;

    let full_path = Path::new(&info.workspace_dir).join(&rel);
    if let Some(parent) = full_path.parent() {
        std::fs::create_dir_all(parent)?;
    }
    std::fs::write(&full_path, &bytes)?;
    let safe_mode = mode & 0o700; // never grant group/world read or execute
    std::fs::set_permissions(&full_path, std::fs::Permissions::from_mode(safe_mode))?;
    let owner_spec = format!("{}:{}", info.uid, info.uid);
    let _ = Command::new("chown")
        .args([owner_spec.as_str(), &full_path.to_string_lossy()])
        .status();

    let mut hasher = Sha256::new();
    hasher.update(&bytes);
    let sha256 = hex::encode(hasher.finalize());
    Ok((sha256, bytes.len() as u64))
}

#[cfg(not(target_os = "linux"))]
pub fn write_workspace_file(
    slug: &str,
    relative_path: &str,
    _mode: u32,
    content_b64: &str,
) -> Result<(String, u64), WorkspaceError> {
    validate_slug(slug)?;
    let _ = sanitize_relative_path(relative_path)?;
    let _ = B64.decode(content_b64).map_err(|_| WorkspaceError::Base64)?;
    Err(WorkspaceError::UnsupportedPlatform)
}

#[cfg(target_os = "linux")]
pub fn read_workspace_file(slug: &str, relative_path: &str) -> Result<(String, String), WorkspaceError> {
    validate_slug(slug)?;
    let rel = sanitize_relative_path(relative_path)?;
    let ws_root = PathBuf::from(WORKSPACES_ROOT).join(format!("eng_{slug}"));
    let full_path = ws_root.join(&rel);

    let canonical_root = std::fs::canonicalize(&ws_root)?;
    let canonical_file = std::fs::canonicalize(&full_path)?;
    if !canonical_file.starts_with(&canonical_root) {
        return Err(WorkspaceError::InvalidPath(relative_path.to_string()));
    }

    let bytes = std::fs::read(&canonical_file)?;
    let mut hasher = Sha256::new();
    hasher.update(&bytes);
    let sha256 = hex::encode(hasher.finalize());
    Ok((sha256, B64.encode(&bytes)))
}

#[cfg(not(target_os = "linux"))]
pub fn read_workspace_file(slug: &str, relative_path: &str) -> Result<(String, String), WorkspaceError> {
    validate_slug(slug)?;
    let _ = sanitize_relative_path(relative_path)?;
    Err(WorkspaceError::UnsupportedPlatform)
}

#[cfg(target_os = "linux")]
pub fn delete_workspace_file(slug: &str, relative_path: &str) -> Result<(), WorkspaceError> {
    validate_slug(slug)?;
    let rel = sanitize_relative_path(relative_path)?;
    let ws_root = PathBuf::from(WORKSPACES_ROOT).join(format!("eng_{slug}"));
    let full_path = ws_root.join(&rel);
    if !full_path.exists() {
        return Ok(());
    }
    let canonical_root = std::fs::canonicalize(&ws_root)?;
    let canonical_file = std::fs::canonicalize(&full_path)?;
    if !canonical_file.starts_with(&canonical_root) {
        return Err(WorkspaceError::InvalidPath(relative_path.to_string()));
    }
    if canonical_file.is_file() {
        std::fs::remove_file(canonical_file)?;
    }
    Ok(())
}

#[cfg(not(target_os = "linux"))]
pub fn delete_workspace_file(slug: &str, relative_path: &str) -> Result<(), WorkspaceError> {
    validate_slug(slug)?;
    let _ = sanitize_relative_path(relative_path)?;
    Err(WorkspaceError::UnsupportedPlatform)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn slug_and_path_validation_rejects_traversal() {
        assert!(validate_slug("a1b2c3d4").is_ok());
        assert!(validate_slug("../etc").is_err());
        assert!(validate_slug("eng;id").is_err());

        assert!(sanitize_relative_path("uploads/openapi.yaml").is_ok());
        assert!(sanitize_relative_path("../eng_other/secret").is_err());
        assert!(sanitize_relative_path("/etc/passwd").is_err());
    }
}
