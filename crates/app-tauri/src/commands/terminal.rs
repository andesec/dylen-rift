use std::collections::HashMap;
use std::pin::Pin;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;

use base64::engine::general_purpose::STANDARD as B64;
use base64::Engine;
use bollard::container::LogOutput;
use chrono::Utc;
use core_domain::{
    AuditOutcome, PlanCheckStatus, PtyClientMsg, PtyEvent, RunnerRequest, RunnerResponse,
    SecretKind, TerminalBlockOrigin, TerminalCommandBlock, TerminalSessionRecord, PTY_TAG_EVENT,
    PTY_TAG_RAW,
};
use core_security::ScopeEnforcer;
use core_skills::{extract_command_targets, parse_tool_output, SkillOutputFormat};
use futures_util::StreamExt;
use serde::Serialize;
use tauri::ipc::{Channel, InvokeResponseBody};
use tauri::State;
use tokio::io::{AsyncWrite, AsyncWriteExt};
use tokio::sync::Mutex;
use uuid::Uuid;

use crate::ipc_stream::send_raw_bytes;
use crate::runtime::ExecutionBackend;
use crate::AppState;

const MAX_TOOL_PARSE_BYTES: usize = 2 * 1024 * 1024;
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
    stdin: Arc<Mutex<Pin<Box<dyn AsyncWrite + Send>>>>,
    dispatches: Arc<Mutex<HashMap<String, ActiveDispatchMeta>>>,
    paused: Arc<AtomicBool>,
}

struct ActiveDispatchMeta {
    tool_id: Option<String>,
    output_format: Option<SkillOutputFormat>,
    plan_check_id: Option<String>,
    command: String,
    cwd: String,
    started_at: chrono::DateTime<Utc>,
    raw_output: String,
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
        let ids: Vec<String> = {
            let map = self.handles.lock().await;
            map.iter()
                .filter(|(_, h)| h.engagement_id == engagement_id)
                .map(|(k, _)| k.clone())
                .collect()
        };
        for id in ids {
            if let Some(handle) = self.handles.lock().await.remove(&id) {
                let _ = write_pty_client_msg(&handle.stdin, &PtyClientMsg::Close).await;
            }
        }
    }
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct TerminalEventPayload {
    pub session_id: String,
    pub event: PtyEvent,
    pub assets_ingested: Option<usize>,
}

async fn write_pty_client_msg(
    stdin: &Arc<Mutex<Pin<Box<dyn AsyncWrite + Send>>>>,
    msg: &PtyClientMsg,
) -> Result<(), String> {
    let body = serde_json::to_vec(msg).map_err(|e| format!("encode pty message: {e}"))?;
    let mut guard = stdin.lock().await;
    guard
        .write_all(&(body.len() as u32).to_be_bytes())
        .await
        .map_err(|e| format!("terminal write failed: {e}"))?;
    guard
        .write_all(&body)
        .await
        .map_err(|e| format!("terminal write failed: {e}"))?;
    guard
        .flush()
        .await
        .map_err(|e| format!("terminal flush failed: {e}"))?;
    Ok(())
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

    let (stdin_pipe, mut stdout_stream) = state
        .runtime
        .open_pty_exec_stream(&engagement, cols, rows, socket_override.as_deref())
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

    let dispatches: Arc<Mutex<HashMap<String, ActiveDispatchMeta>>> =
        Arc::new(Mutex::new(HashMap::new()));
    let stdin_arc = Arc::new(Mutex::new(stdin_pipe));
    let paused_flag = Arc::new(AtomicBool::new(false));

    state.pty_manager.handles.lock().await.insert(
        session_id.clone(),
        LivePtyHandle {
            engagement_id: engagement_id.clone(),
            stdin: Arc::clone(&stdin_arc),
            dispatches: Arc::clone(&dispatches),
            paused: Arc::clone(&paused_flag),
        },
    );

    let storage = Arc::clone(&state.storage);
    let vault = Arc::clone(&state.vault);
    let pty_manager = Arc::clone(&state.pty_manager);
    let eng_id_bg = engagement_id.clone();
    let sess_id_bg = session_id.clone();
    let default_cwd = engagement.workspace_dir();

    tokio::spawn(async move {
        let mut buf: Vec<u8> = Vec::with_capacity(32768);
        let mut block_texts: HashMap<String, (bool, String, String, chrono::DateTime<Utc>, String)> =
            HashMap::new();

        'stream: while let Some(chunk) = stdout_stream.next().await {
            match chunk {
                Ok(LogOutput::StdOut { message }) => {
                    buf.extend_from_slice(&message);
                    while buf.len() >= 4 {
                        let frame_len =
                            u32::from_be_bytes([buf[0], buf[1], buf[2], buf[3]]) as usize;
                        if frame_len == 0 || frame_len > 16 * 1024 * 1024 {
                            tracing::error!("invalid pty frame size {frame_len}; closing stream");
                            break 'stream;
                        }
                        if buf.len() < 4 + frame_len {
                            break;
                        }
                        let payload: Vec<u8> = buf.drain(..4 + frame_len).skip(4).collect();
                        let Some((&tag, body)) = payload.split_first() else {
                            continue;
                        };
                        match tag {
                            PTY_TAG_RAW => {
                                // Zero JSON overhead — raw bytes arrive in JS as native ArrayBuffer.
                                let _ = send_raw_bytes(&raw_channel, body.to_vec());
                            }
                            PTY_TAG_EVENT => {
                                let Ok(ev) = serde_json::from_slice::<PtyEvent>(body) else {
                                    continue;
                                };
                                let mut assets_ingested = None;
                                match &ev {
                                    PtyEvent::BlockStarted {
                                        command_id,
                                        is_dispatch,
                                        command,
                                        cwd,
                                    } => {
                                        block_texts.insert(
                                            command_id.clone(),
                                            (
                                                *is_dispatch,
                                                command.clone(),
                                                cwd.clone(),
                                                Utc::now(),
                                                String::new(),
                                            ),
                                        );
                                    }
                                    PtyEvent::BlockOutputChunk { command_id, chunk } => {
                                        if let Some(entry) = block_texts.get_mut(command_id) {
                                            if entry.4.len() < MAX_TOOL_PARSE_BYTES {
                                                let rem = MAX_TOOL_PARSE_BYTES - entry.4.len();
                                                entry.4.push_str(truncate_utf8(chunk, rem));
                                            }
                                        }
                                        if let Some(d) = dispatches.lock().await.get_mut(command_id)
                                        {
                                            if d.raw_output.len() < MAX_TOOL_PARSE_BYTES {
                                                let rem =
                                                    MAX_TOOL_PARSE_BYTES - d.raw_output.len();
                                                d.raw_output
                                                    .push_str(truncate_utf8(chunk, rem));
                                            }
                                        }
                                        // Do not flood the event channel with every captured text chunk.
                                        continue;
                                    }
                                    PtyEvent::BlockFinished {
                                        command_id,
                                        exit_code,
                                        duration_ms,
                                    } => {
                                        let dispatch_meta =
                                            dispatches.lock().await.remove(command_id);
                                        let tracked = block_texts.remove(command_id);

                                        let (is_dispatch, cmd_text, cwd, started_at, raw_text) =
                                            if let Some(ref d) = dispatch_meta {
                                                (
                                                    true,
                                                    d.command.clone(),
                                                    d.cwd.clone(),
                                                    d.started_at,
                                                    d.raw_output.clone(),
                                                )
                                            } else if let Some(t) = tracked {
                                                t
                                            } else {
                                                (
                                                    false,
                                                    "Shell command".into(),
                                                    default_cwd.clone(),
                                                    Utc::now(),
                                                    String::new(),
                                                )
                                            };

                                        // Parse structured tool output deterministically into Assets.
                                        if let Some(ref d) = dispatch_meta {
                                            if let Some(fmt) = d.output_format {
                                                let parsed =
                                                    parse_tool_output(&eng_id_bg, fmt, &raw_text);
                                                if !parsed.is_empty() {
                                                    if let Ok(n) =
                                                        storage.upsert_assets_batch(&parsed)
                                                    {
                                                        assets_ingested = Some(n);
                                                    }
                                                }
                                            }
                                        }

                                        // Always scrub known Vault secrets and tokens before SQLite write.
                                        let known = vault
                                            .list_secret_values_for_scrubber(Some(&eng_id_bg))
                                            .unwrap_or_default();
                                        let scrubber = core_security::BaseSecretScrubber::new(&known);
                                        // Before clipping: half a secret can't be recognized anymore.
                                        let clean = scrubber.scrub(&raw_text);
                                        let output_scrubbed = if clean.len() > MAX_STORED_BLOCK_BYTES {
                                            format!(
                                                "{}\n[Output clipped for history preview]",
                                                truncate_utf8(&clean, MAX_STORED_BLOCK_BYTES)
                                            )
                                        } else {
                                            clean
                                        };
                                        let block = TerminalCommandBlock {
                                            id: command_id.clone(),
                                            session_id: sess_id_bg.clone(),
                                            engagement_id: eng_id_bg.clone(),
                                            origin: if is_dispatch {
                                                TerminalBlockOrigin::Dispatch
                                            } else {
                                                TerminalBlockOrigin::Human
                                            },
                                            tool_id: dispatch_meta
                                                .as_ref()
                                                .and_then(|d| d.tool_id.clone()),
                                            command: scrubber.scrub(&cmd_text),
                                            cwd,
                                            output_scrubbed,
                                            exit_code: Some(*exit_code),
                                            duration_ms: Some(*duration_ms),
                                            started_at,
                                            finished_at: Some(Utc::now()),
                                        };
                                        let _ = storage.upsert_terminal_block(&block);

                                        if let Some(ref d) = dispatch_meta {
                                            if let Some(ref check_id) = d.plan_check_id {
                                                let next_status = if *exit_code == 0 {
                                                    PlanCheckStatus::Done
                                                } else {
                                                    PlanCheckStatus::Queued
                                                };
                                                let _ = storage.link_plan_check_block(
                                                    &eng_id_bg,
                                                    check_id,
                                                    command_id,
                                                    next_status,
                                                );
                                            }
                                        }
                                    }
                                    PtyEvent::PausedChanged { paused } => {
                                        paused_flag.store(*paused, Ordering::Relaxed);
                                    }
                                    _ => {}
                                }

                                let _ = event_channel.send(TerminalEventPayload {
                                    session_id: sess_id_bg.clone(),
                                    event: ev,
                                    assets_ingested,
                                });
                            }
                            _ => {}
                        }
                    }
                }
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
        }

        // Reset any still-running checklist steps back to queued if the terminal disconnected mid-run.
        let orphaned: Vec<ActiveDispatchMeta> = dispatches
            .lock()
            .await
            .drain()
            .map(|(_, v)| v)
            .collect();
        for d in orphaned {
            if let Some(check_id) = d.plan_check_id {
                let _ = storage.update_plan_check_status(
                    &eng_id_bg,
                    &check_id,
                    PlanCheckStatus::Queued,
                );
            }
        }

        let _ = storage.close_terminal_session(&sess_id_bg);
        pty_manager.handles.lock().await.remove(&sess_id_bg);
        let _ = event_channel.send(TerminalEventPayload {
            session_id: sess_id_bg,
            event: PtyEvent::Exited { exit_code: None },
            assets_ingested: None,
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
    let stdin = {
        let map = state.pty_manager.handles.lock().await;
        map.get(&session_id)
            .map(|h| Arc::clone(&h.stdin))
            .ok_or_else(|| "Terminal tab is no longer active.".to_string())?
    };
    write_pty_client_msg(
        &stdin,
        &PtyClientMsg::Input {
            data_b64: B64.encode(data.as_bytes()),
        },
    )
    .await
}

#[tauri::command]
pub async fn resize_terminal(
    state: State<'_, AppState>,
    session_id: String,
    cols: u16,
    rows: u16,
) -> Result<(), String> {
    let stdin = {
        let map = state.pty_manager.handles.lock().await;
        map.get(&session_id)
            .map(|h| Arc::clone(&h.stdin))
            .ok_or_else(|| "Terminal tab is no longer active.".to_string())?
    };
    write_pty_client_msg(&stdin, &PtyClientMsg::Resize { cols, rows }).await
}

#[tauri::command]
pub async fn interrupt_terminal(
    state: State<'_, AppState>,
    session_id: String,
) -> Result<(), String> {
    let stdin = {
        let map = state.pty_manager.handles.lock().await;
        map.get(&session_id)
            .map(|h| Arc::clone(&h.stdin))
            .ok_or_else(|| "Terminal tab is no longer active.".to_string())?
    };
    write_pty_client_msg(&stdin, &PtyClientMsg::Interrupt).await
}

#[tauri::command]
pub async fn pause_terminal(
    state: State<'_, AppState>,
    session_id: String,
) -> Result<(), String> {
    let (stdin, paused) = {
        let map = state.pty_manager.handles.lock().await;
        map.get(&session_id)
            .map(|h| (Arc::clone(&h.stdin), Arc::clone(&h.paused)))
            .ok_or_else(|| "Terminal tab is no longer active.".to_string())?
    };
    paused.store(true, Ordering::Relaxed);
    write_pty_client_msg(&stdin, &PtyClientMsg::Pause).await
}

#[tauri::command]
pub async fn resume_terminal(
    state: State<'_, AppState>,
    session_id: String,
) -> Result<(), String> {
    let (stdin, paused) = {
        let map = state.pty_manager.handles.lock().await;
        map.get(&session_id)
            .map(|h| (Arc::clone(&h.stdin), Arc::clone(&h.paused)))
            .ok_or_else(|| "Terminal tab is no longer active.".to_string())?
    };
    paused.store(false, Ordering::Relaxed);
    write_pty_client_msg(&stdin, &PtyClientMsg::Resume).await
}

#[tauri::command]
pub async fn close_terminal_session(
    state: State<'_, AppState>,
    session_id: String,
) -> Result<(), String> {
    if let Some(handle) = state.pty_manager.handles.lock().await.remove(&session_id) {
        let _ = write_pty_client_msg(&handle.stdin, &PtyClientMsg::Close).await;
    }
    let _ = state.storage.close_terminal_session(&session_id);
    Ok(())
}

#[tauri::command]
pub async fn run_dispatch_in_terminal(
    state: State<'_, AppState>,
    engagement_id: String,
    session_id: String,
    tool_id: Option<String>,
    command: String,
    secret_id: Option<String>,
    plan_check_id: Option<String>,
) -> Result<String, String> {
    let engagement = state.storage.get_engagement(&engagement_id).map_err(|err| {
        tracing::error!("run_dispatch_in_terminal lookup error: {err}");
        "Could not find that engagement.".to_string()
    })?;

    // Re-validate every extracted target token deterministically against Scope Policy
    // so edited commands can never bypass Scope & Rules.
    for target in extract_command_targets(&command) {
        let decision = ScopeEnforcer::check_target(&engagement.scope, &target);
        if !decision.allowed {
            state.record_scrubbed_audit(
                &engagement_id,
                AuditOutcome::BlockedByScope,
                tool_id.clone(),
                Some(target),
                &decision.reason,
            );
            return Err(format!("Blocked by Scope: {}", decision.reason));
        }
    }

    let (stdin, dispatches, paused) = {
        let map = state.pty_manager.handles.lock().await;
        let handle = map
            .get(&session_id)
            .ok_or_else(|| "Open a Shared Terminal tab before running a command.".to_string())?;
        if handle.engagement_id != engagement_id {
            return Err("That terminal tab belongs to a different engagement.".into());
        }
        (
            Arc::clone(&handle.stdin),
            Arc::clone(&handle.dispatches),
            Arc::clone(&handle.paused),
        )
    };

    if paused.load(Ordering::Relaxed) {
        return Err("Terminal is paused. Resume the shell before running a command.".into());
    }

    let supports_auth = tool_id
        .as_deref()
        .and_then(|id| state.skills.get(id))
        .map(|m| m.supports_auth_env)
        .unwrap_or(false);

    // If a saved Vault login/token was selected for a tool that accepts auth headers,
    // write an ephemeral 0600 env file inside `/workspaces/eng_<slug>/.tmp/` over runner RPC.
    let mut ephemeral_env_file: Option<String> = None;
    if supports_auth {
        if let Some(ref sid) = secret_id {
            let metas = state.storage.list_vault_meta(&engagement_id).map_err(|err| {
                tracing::error!("dispatch vault ownership error: {err}");
                "Could not verify saved credential ownership.".to_string()
            })?;
            let owned = metas.iter().find(|m| m.id == *sid).ok_or_else(|| {
                "That saved login does not belong to the active engagement.".to_string()
            })?;
            let secret_val = state.vault.get_secret(sid).map_err(|err| {
                tracing::error!("dispatch vault unlock error: {err}");
                "Could not unlock saved credential from vault.".to_string()
            })?;

            let raw_secret = (*secret_val).trim();
            if raw_secret.contains('\r') || raw_secret.contains('\n') {
                return Err(
                    "Saved credential contains newline characters and cannot be used as an HTTP header."
                        .into(),
                );
            }
            let header_value = match owned.kind {
                SecretKind::SessionCookie => format!("Cookie: {raw_secret}"),
                _ => format!("Authorization: Bearer {raw_secret}"),
            };
            let env_body = format!(
                "RIFT_AUTH_HEADER={}\n",
                core_skills::posix_single_quote(&header_value)
            );
            let rel = format!(".tmp/auth_{}.env", Uuid::new_v4().simple());
            let socket_override = state
                .storage
                .get_settings()
                .ok()
                .and_then(|s| s.container_socket_override);
            let resp = state
                .runtime
                .send_rpc(
                    &engagement,
                    RunnerRequest::WriteWorkspaceFile {
                        engagement_slug: engagement.slug.clone(),
                        relative_path: rel.clone(),
                        mode: 0o600,
                        content_b64: B64.encode(env_body.as_bytes()),
                    },
                    socket_override.as_deref(),
                )
                .await
                .map_err(|err| format!("Could not prepare temporary credential file: {err}"))?;
            if let RunnerResponse::Error { message, .. } = resp {
                return Err(format!("Could not prepare temporary credential file: {message}"));
            }
            state.record_scrubbed_audit(
                &engagement_id,
                AuditOutcome::SecretAccessed,
                tool_id.clone(),
                Some(owned.handle.clone()),
                &format!("Injected '{}' via ephemeral environment file", owned.label),
            );
            ephemeral_env_file = Some(rel);
        }
    }

    let output_format = tool_id
        .as_deref()
        .and_then(|id| state.skills.get(id))
        .map(|m| m.output_format);

    let command_id = Uuid::new_v4().to_string();
    dispatches.lock().await.insert(
        command_id.clone(),
        ActiveDispatchMeta {
            tool_id: tool_id.clone(),
            output_format,
            plan_check_id: plan_check_id.clone(),
            command: command.clone(),
            cwd: engagement.workspace_dir(),
            started_at: Utc::now(),
            raw_output: String::new(),
        },
    );

    if let Some(ref check_id) = plan_check_id {
        let _ = state.storage.link_plan_check_block(
            &engagement_id,
            check_id,
            &command_id,
            PlanCheckStatus::Running,
        );
    }

    if let Err(err) = write_pty_client_msg(
        &stdin,
        &PtyClientMsg::RunCommand {
            command_id: command_id.clone(),
            command,
            ephemeral_env_file,
        },
    )
    .await
    {
        dispatches.lock().await.remove(&command_id);
        if let Some(ref check_id) = plan_check_id {
            let _ = state.storage.update_plan_check_status(
                &engagement_id,
                check_id,
                PlanCheckStatus::Queued,
            );
        }
        return Err(err);
    }

    Ok(command_id)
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
