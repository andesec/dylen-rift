use tauri::ipc::{Channel, InvokeResponseBody};

/// Streams raw bytes across Tauri v2 IPC using `InvokeResponseBody::Raw` so the frontend
/// receives a native `ArrayBuffer` (avoiding `Channel<Vec<u8>>` JSON integer-array bloat).
pub fn send_raw_bytes(
    channel: &Channel<InvokeResponseBody>,
    bytes: Vec<u8>,
) -> Result<(), tauri::Error> {
    channel.send(InvokeResponseBody::Raw(bytes))
}

pub fn send_utf8_line(
    channel: &Channel<InvokeResponseBody>,
    line: &str,
) -> Result<(), tauri::Error> {
    send_raw_bytes(channel, line.as_bytes().to_vec())
}
