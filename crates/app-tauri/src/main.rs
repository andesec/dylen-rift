#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    apply_linux_webkit_compat_shim();
    dylen_rift_lib::run();
}

/// Applies the WebKitGTK DMABUF fallback on ChromeOS Crostini and Linux Wayland
/// environments (or when opted-in via Settings) BEFORE Tauri initializes WebKitGTK.
#[cfg(target_os = "linux")]
fn apply_linux_webkit_compat_shim() {
    if std::env::var_os("WEBKIT_DISABLE_DMABUF_RENDERER").is_some() {
        return;
    }
    let is_crostini = std::path::Path::new("/dev/.cros_milestone").exists()
        || std::env::var_os("SOMMELIER_ACCELERATORS").is_some();
    let user_requested = dylen_rift_lib::app_data_dir()
        .join("disable_webkit_dmabuf")
        .exists();
    if is_crostini || user_requested {
        std::env::set_var("WEBKIT_DISABLE_DMABUF_RENDERER", "1");
    }
}

#[cfg(not(target_os = "linux"))]
fn apply_linux_webkit_compat_shim() {}
