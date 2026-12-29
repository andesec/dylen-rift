use std::collections::HashMap;
use std::sync::Arc;

use base64::engine::general_purpose::STANDARD as B64;
use base64::Engine;
use bollard::container::LogOutput;
use chrono::{DateTime, Utc};
use core_domain::{
    PtyClientMsg, PtyEvent, SlotUse, TerminalBlockOrigin, TerminalCommandBlock,
    TerminalSessionRecord, TrafficOrigin, TrafficSource, PTY_TAG_EVENT, PTY_TAG_RAW,
};
use futures_util::StreamExt;
use serde::Serialize;
use tauri::ipc::{Channel, InvokeResponseBody};
use tauri::State;
use tokio::sync::Mutex;
use uuid::Uuid;

use crate::ipc_stream::send_raw_bytes;
use crate::runs::{send_message, Frames, Pipe};
use crate::AppState;

const MAX_STORED_BLOCK_BYTES: usize = 256 * 1024;

/// Truncates `s` to at most `max_bytes` without ever splitting a multi-byte UTF-8 character.
fn truncate_utf8(s: &str, max_bytes: usize) -> &str {
    if s.len() <= max_bytes {
        return s;
    }
    let mut end = max_bytes;
    while end > 0 && !s.is_char_boundary(end) {
        end -= 1;
    }
    &s[..end]
}

struct LivePtyHandle {
    engagement_id: String,
    stdin: Pipe,
}

/// A command the user typed, while it runs.
struct TypedCommand {
    command: String,
    cwd: String,
    started_at: DateTime<Utc>,
    output: String,
}

#[derive(Default)]
pub struct PtyManager {
    handles: Mutex<HashMap<String, LivePtyHandle>>,
}

impl PtyManager {
    pub fn new() -> Self {
        Self::default()
    }

    pub async fn close_all_for_engagement(&self, engagement_id: &str) {
        let mut handles = self.handles.lock().await;
        let ids: Vec<String> = handles
            .iter()
            .filter(|(_, handle)| handle.engagement_id == engagement_id)
            .map(|(id, _)| id.clone())
            .collect();
        for id in ids {
            if let Some(handle) = handles.remove(&id) {
                let _ = send_message(&handle.stdin, &PtyClientMsg::Close).await;
            }
        }
    }

    async fn pipe(&self, session_id: &str) -> Result<Pipe, String> {
        self.handles
            .lock()
            .await
            .get(session_id)
            .map(|handle| Arc::clone(&handle.stdin))
            .ok_or_else(|| "Terminal tab is no longer active.".to_string())
    }
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct TerminalEventPayload {
    pub session_id: String,
    pub event: PtyEvent,
}

#[tauri::command]
pub async fn open_terminal_session(
    state: State<'_, AppState>,
    engagement_id: String,
    title: String,
    cols: u16,
    rows: u16,
    raw_channel: Channel<InvokeResponseBody>,
    event_channel: Channel<TerminalEventPayload>,
) -> Result<TerminalSessionRecord, String> {
    let engagement = state.storage.get_engagement(&engagement_id).map_err(|err| {
        tracing::error!("open_terminal_session engagement lookup error: {err}");
        "Could not find that engagement.".to_string()
    })?;
    let socket_override = state
        .storage
        .get_settings()
        .ok()
        .and_then(|s| s.container_socket_override);

    let origin = TrafficOrigin {
        source: TrafficSource::Shell,
        run_id: None,
        parent_id: None,
        login_label: None,
    };
    let door = state
        .runtime
        .take_door(&engagement, origin, None, SlotUse::default(), None, socket_override.as_deref())
        .await
        .map_err(|err| {
            tracing::error!("a terminal got no way out: {err}");
            err.to_string()
        })?;
    let (stdin_pipe, mut stdout_stream) = state
        .runtime
        .open_pty_exec_stream(&engagement, door.slot, cols, rows, socket_override.as_deref())
        .await
        .map_err(|err| {
            tracing::error!("open_pty_exec_stream error: {err}");
            err.to_string()
        })?;

    let session_id = Uuid::new_v4().to_string();
    let clean_title = if title.trim().is_empty() {
        "Shell".to_string()
    } else {
        title.trim().chars().take(32).collect()
    };
    let record = TerminalSessionRecord {
        id: session_id.clone(),
        engagement_id: engagement_id.clone(),
        title: clean_title,
        created_at: Utc::now(),
        closed_at: None,
    };

    state
        .storage
        .create_terminal_session(&record)
        .map_err(|err| {
            tracing::error!("create_terminal_session db error: {err}");
            "Could not record terminal session.".to_string()
        })?;

    state.pty_manager.handles.lock().await.insert(
        session_id.clone(),
        LivePtyHandle {
            engagement_id: engagement_id.clone(),
            stdin: Arc::new(Mutex::new(stdin_pipe)),
        },
    );

    let storage = Arc::clone(&state.storage);
    let vault = Arc::clone(&state.vault);
    let pty_manager = Arc::clone(&state.pty_manager);

    tokio::spawn(async move {
        // Its own until the shell ends.
        let _door = door;
        let mut frames = Frames::default();
        let mut typed: HashMap<String, TypedCommand> = HashMap::new();
        'stream: while let Some(chunk) = stdout_stream.next().await {
            match chunk {
                Ok(LogOutput::StdOut { message }) => frames.add(&message),
                Ok(LogOutput::StdErr { message }) => {
                    tracing::debug!(
                        "pty-session stderr: {}",
                        String::from_utf8_lossy(&message).trim()
                    );
                }
                Ok(_) => {}
                Err(err) => {
                    tracing::warn!("pty-session stream error: {err}");
                    break;
                }
            }
            loop {
                let (tag, body) = match frames.next() {
                    Ok(Some(frame)) => frame,
                    Ok(None) => break,
                    Err(err) => {
                        tracing::error!("closing a terminal: {err}");
                        break 'stream;
                    }
                };
                if tag == PTY_TAG_RAW {
                    let _ = send_raw_bytes(&raw_channel, body);
                    continue;
                }
                if tag != PTY_TAG_EVENT {
                    continue;
                }
                let Ok(event) = serde_json::from_slice::<PtyEvent>(&body) else {
                    continue;
                };
                match &event {
                    PtyEvent::BlockStarted {
                        command_id,
                        command,
                        cwd,
                    } => {
                        typed.insert(
                            command_id.clone(),
                            TypedCommand {
                                command: command.clone(),
                                cwd: cwd.clone(),
                                started_at: Utc::now(),
                                output: String::new(),
                            },
                        );
                    }
                    PtyEvent::BlockOutputChunk { command_id, chunk } => {
                        if let Some(running) = typed.get_mut(command_id) {
                            running.output.push_str(chunk);
                        }
                        // The window already has these bytes.
                        continue;
                    }
                    PtyEvent::BlockFinished {
                        command_id,
                        exit_code,
                        duration_ms,
                    } => {
                        if let Some(done) = typed.remove(command_id) {
                            // Always scrub known Vault secrets and tokens before SQLite write.
                            let known = vault
                                .list_secret_values_for_scrubber(Some(&engagement_id))
                                .unwrap_or_default();
                            let scrubber = core_security::BaseSecretScrubber::new(&known);
                            // Before clipping: half a secret can't be recognized anymore.
                            let clean = scrubber.scrub(&done.output);
                            let output_scrubbed = if clean.len() > MAX_STORED_BLOCK_BYTES {
                                format!(
                                    "{}\n[Output clipped for history preview]",
                                    truncate_utf8(&clean, MAX_STORED_BLOCK_BYTES)
                                )
                            } else {
                                clean
                            };
                            let _ = storage.upsert_terminal_block(&TerminalCommandBlock {
                                // The runner counts from 1 in every tab.
                                id: format!("{session_id}-{command_id}"),
                                session_id: session_id.clone(),
                                engagement_id: engagement_id.clone(),
                                origin: TerminalBlockOrigin::Human,
                                tool_id: None,
                                command: scrubber.scrub(&done.command),
                                cwd: done.cwd,
                                output_scrubbed,
                                exit_code: Some(*exit_code),
                                duration_ms: Some(*duration_ms),
                                started_at: done.started_at,
                                finished_at: Some(Utc::now()),
                            });
                        }
                    }
                    _ => {}
                }
                let _ = event_channel.send(TerminalEventPayload {
                    session_id: session_id.clone(),
                    event,
                });
            }
        }

        let _ = storage.close_terminal_session(&session_id);
        pty_manager.handles.lock().await.remove(&session_id);
        let _ = event_channel.send(TerminalEventPayload {
            session_id,
            event: PtyEvent::Exited { exit_code: None },
        });
    });

    Ok(record)
}

#[tauri::command]
pub async fn send_terminal_input(
    state: State<'_, AppState>,
    session_id: String,
    data: String,
) -> Result<(), String> {
    let pipe = state.pty_manager.pipe(&session_id).await?;
    let data_b64 = B64.encode(data.as_bytes());
    send_message(&pipe, &PtyClientMsg::Input { data_b64 }).await
}

#[tauri::command]
pub async fn resize_terminal(
    state: State<'_, AppState>,
    session_id: String,
    cols: u16,
    rows: u16,
) -> Result<(), String> {
    let pipe = state.pty_manager.pipe(&session_id).await?;
    send_message(&pipe, &PtyClientMsg::Resize { cols, rows }).await
}

#[tauri::command]
pub async fn close_terminal_session(
    state: State<'_, AppState>,
    session_id: String,
) -> Result<(), String> {
    if let Some(handle) = state.pty_manager.handles.lock().await.remove(&session_id) {
        let _ = send_message(&handle.stdin, &PtyClientMsg::Close).await;
    }
    let _ = state.storage.close_terminal_session(&session_id);
    Ok(())
}

#[tauri::command]
pub fn list_terminal_sessions(
    state: State<'_, AppState>,
    engagement_id: String,
) -> Result<Vec<TerminalSessionRecord>, String> {
    state
        .storage
        .list_terminal_sessions(&engagement_id)
        .map_err(|err| {
            tracing::error!("list_terminal_sessions error: {err}");
            "Could not load terminal sessions.".to_string()
        })
}

#[tauri::command]
pub fn list_terminal_blocks(
    state: State<'_, AppState>,
    engagement_id: String,
    session_id: Option<String>,
    limit: Option<usize>,
) -> Result<Vec<TerminalCommandBlock>, String> {
    state
        .storage
        .list_terminal_blocks(&engagement_id, session_id.as_deref(), limit.unwrap_or(50).min(200))
        .map_err(|err| {
            tracing::error!("list_terminal_blocks error: {err}");
            "Could not load terminal history.".to_string()
        })
}

#[tauri::command]
pub fn get_terminal_block(
    state: State<'_, AppState>,
    engagement_id: String,
    block_id: String,
) -> Result<TerminalCommandBlock, String> {
    state
        .storage
        .get_terminal_block(&engagement_id, &block_id)
        .map_err(|err| {
            tracing::error!("get_terminal_block error: {err}");
            "Could not load that command block.".to_string()
        })
}
