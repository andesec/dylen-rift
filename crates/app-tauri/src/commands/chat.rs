use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use base64::engine::general_purpose::STANDARD as B64;
use base64::Engine;
use core_ai::Part;
use core_domain::{
    ChatThread, ChatTurn, Engagement, RunnerRequest, RunnerResponse, RunsOn, ThinkingLevel, TurnRole,
    TurnStatus,
};
use core_orchestrator::{ChatError, ChatObserver, Mention, NewMessage, WorkspaceFiles};
use core_storage::Storage;
use futures_util::future::BoxFuture;
use futures_util::FutureExt;
use serde::{Deserialize, Serialize};
use tauri::{AppHandle, Emitter, Manager, State, Url};
use tokio::sync::Notify;
use tokio_util::sync::CancellationToken;

use crate::commands::labs::open_in_system_browser;
use crate::runtime::{ExecutionBackend, LocalContainerBackend};
use crate::AppState;

const EVENT: &str = "chat-event";
/// Text is sent to the window at most this often.
const FRAME: Duration = Duration::from_millis(16);

struct Run {
    engagement_id: String,
    runs_on: Option<RunsOn>,
    cancel: CancellationToken,
}

/// The answers being written right now. At most one per thread.
#[derive(Default)]
pub struct ChatRuns(Mutex<HashMap<String, Run>>);

impl ChatRuns {
    fn with<T>(&self, action: impl FnOnce(&mut HashMap<String, Run>) -> T) -> T {
        // The map is whole after every change, so a panic elsewhere doesn't make it wrong.
        action(&mut self.0.lock().unwrap_or_else(|poisoned| poisoned.into_inner()))
    }

    /// Takes the thread for one run. `None` when it already has one.
    fn start(&self, thread: &ChatThread, runs_on: Option<RunsOn>) -> Option<CancellationToken> {
        self.with(|runs| {
            if runs.contains_key(&thread.id) {
                return None;
            }
            let cancel = CancellationToken::new();
            runs.insert(
                thread.id.clone(),
                Run {
                    engagement_id: thread.engagement_id.clone(),
                    runs_on,
                    cancel: cancel.clone(),
                },
            );
            Some(cancel)
        })
    }

    fn end(&self, thread_id: &str) {
        self.with(|runs| runs.remove(thread_id));
    }

    fn is_running(&self, thread_id: &str) -> bool {
        self.with(|runs| runs.contains_key(thread_id))
    }

    fn stop(&self, thread_id: &str) {
        self.with(|runs| {
            if let Some(run) = runs.get(thread_id) {
                run.cancel.cancel();
            }
        });
    }

    pub fn stop_all(&self, engagement_id: &str) {
        self.with(|runs| {
            for run in runs.values().filter(|r| r.engagement_id == engagement_id) {
                run.cancel.cancel();
            }
        });
    }

    /// Stops every answer that isn't known to come from the user's own device.
    pub fn stop_cloud(&self, engagement_id: &str) {
        self.with(|runs| {
            for run in runs.values() {
                if run.engagement_id == engagement_id && run.runs_on != Some(RunsOn::OwnDevice) {
                    run.cancel.cancel();
                }
            }
        });
    }
}

/// Reads uploaded files through the engagement's container.
pub struct ContainerFiles {
    pub runtime: Arc<LocalContainerBackend>,
    pub storage: Arc<Storage>,
}

impl WorkspaceFiles for ContainerFiles {
    fn read<'a>(
        &'a self,
        engagement: &'a Engagement,
        relative_path: &'a str,
    ) -> BoxFuture<'a, Result<Vec<u8>, String>> {
        async move {
            let socket_override = self
                .storage
                .get_settings()
                .ok()
                .and_then(|s| s.container_socket_override);
            let response = self
                .runtime
                .send_rpc(
                    engagement,
                    RunnerRequest::ReadWorkspaceFile {
                        engagement_slug: engagement.slug.clone(),
                        relative_path: relative_path.to_string(),
                    },
                    socket_override.as_deref(),
                )
                .await
                .map_err(|err| {
                    tracing::warn!("reading a workspace file failed: {err}");
                    "Uploaded files can only be read while the engagement's container is running."
                        .to_string()
                })?;
            match response {
                RunnerResponse::FileContent { content_b64, .. } => {
                    B64.decode(content_b64).map_err(|err| {
                        tracing::error!("the runner sent a broken file: {err}");
                        "That file could not be read.".to_string()
                    })
                }
                other => {
                    tracing::warn!("the runner didn't send the file: {other:?}");
                    Err("That file is no longer in the engagement's workspace.".to_string())
                }
            }
        }
        .boxed()
    }
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct LookupView {
    summary: String,
    /// Exactly what the model got to read.
    content: String,
    is_error: bool,
    /// The queue item it came from.
    run: Option<String>,
    /// The number of the request it came from.
    request: Option<i64>,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ChatTurnView {
    #[serde(flatten)]
    turn: ChatTurn,
    lookups: Vec<LookupView>,
    /// It asked for something to be done. Without a turn after it, that was interrupted.
    has_calls: bool,
}

impl From<&ChatTurn> for ChatTurnView {
    fn from(turn: &ChatTurn) -> Self {
        let parts: Vec<Part> = match turn.role {
            TurnRole::User => Vec::new(),
            _ => serde_json::from_str(&turn.parts_json).unwrap_or_default(),
        };
        Self {
            has_calls: parts.iter().any(|part| matches!(part, Part::ToolCall { .. })),
            lookups: parts
                .into_iter()
                .filter_map(|part| match part {
                    Part::ToolResult {
                        content,
                        is_error,
                        summary,
                        run,
                        request,
                        ..
                    } => Some(LookupView {
                        summary,
                        content,
                        is_error,
                        run,
                        request,
                    }),
                    _ => None,
                })
                .collect(),
            turn: turn.clone(),
        }
    }
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ChatThreadView {
    #[serde(flatten)]
    thread: ChatThread,
    running: bool,
}

#[derive(Clone, Serialize)]
#[serde(rename_all = "camelCase")]
struct ChatEvent<'a> {
    thread_id: &'a str,
    engagement_id: &'a str,
    #[serde(flatten)]
    what: What<'a>,
}

#[derive(Clone, Serialize)]
#[serde(tag = "type", rename_all = "snake_case", rename_all_fields = "camelCase")]
enum What<'a> {
    /// A turn is new or has changed.
    Turn { turn: ChatTurnView },
    Text { turn_id: &'a str, text: &'a str },
    Thinking { turn_id: &'a str },
    Waiting { turn_id: &'a str, seconds: u64, reason: &'a str },
    Shortening,
    Paused { paused: bool },
    Ended,
}

#[derive(Default)]
struct Pending {
    turn_id: String,
    text: String,
    thinking: bool,
}

/// Sends an answer to the window as it is written.
struct Window {
    app: AppHandle,
    thread_id: String,
    engagement_id: String,
    pending: Mutex<Pending>,
    wake: Notify,
    /// The last turn, once this answer has run something: only then is its end worth an alert.
    worked: Mutex<Option<(String, bool)>>,
}

impl Window {
    fn emit(&self, what: What<'_>) {
        let event = ChatEvent {
            thread_id: &self.thread_id,
            engagement_id: &self.engagement_id,
            what,
        };
        if let Err(err) = self.app.emit(EVENT, event) {
            tracing::warn!("could not send a chat event: {err}");
        }
    }

    fn hold(&self, turn_id: &str, change: impl FnOnce(&mut Pending)) {
        if let Ok(mut pending) = self.pending.lock() {
            if pending.turn_id != turn_id {
                pending.turn_id = turn_id.to_string();
            }
            change(&mut pending);
        }
        self.wake.notify_one();
    }

    fn flush(&self) {
        let Ok(mut pending) = self.pending.lock() else {
            return;
        };
        let held = std::mem::take(&mut *pending);
        // Sent under the lock, so later text can't overtake it.
        if held.thinking {
            self.emit(What::Thinking {
                turn_id: &held.turn_id,
            });
        }
        if !held.text.is_empty() {
            self.emit(What::Text {
                turn_id: &held.turn_id,
                text: &held.text,
            });
        }
    }
}

impl ChatObserver for Window {
    fn turn(&self, turn: &ChatTurn) {
        self.flush();
        let view = ChatTurnView::from(turn);
        if let Ok(mut worked) = self.worked.lock() {
            let did_something =
                |lookup: &LookupView| lookup.run.is_some() || lookup.request.is_some();
            if worked.is_some() || view.lookups.iter().any(did_something) {
                *worked = Some((turn.id.clone(), turn.status == TurnStatus::Paused));
            }
        }
        self.emit(What::Turn { turn: view });
    }

    fn text(&self, turn_id: &str, more: &str) {
        self.hold(turn_id, |pending| {
            pending.text.push_str(more);
            pending.thinking = false;
        });
    }

    fn thinking(&self, turn_id: &str) {
        self.hold(turn_id, |pending| pending.thinking = pending.text.is_empty());
    }

    fn waiting(&self, turn_id: &str, wait: Duration, reason: &str) {
        self.flush();
        self.emit(What::Waiting {
            turn_id,
            seconds: wait.as_secs().max(1),
            reason,
        });
    }

    fn shortening(&self) {
        self.emit(What::Shortening);
    }

    fn paused(&self, paused: bool) {
        self.emit(What::Paused { paused });
    }
}

/// Lets the thread's model answer in the background. The caller has taken the thread already.
fn run(app: AppHandle, thread: &ChatThread, cancel: CancellationToken) {
    let window = Arc::new(Window {
        app: app.clone(),
        thread_id: thread.id.clone(),
        engagement_id: thread.engagement_id.clone(),
        pending: Mutex::default(),
        wake: Notify::new(),
        worked: Mutex::default(),
    });
    let sender = window.clone();
    let frames: tauri::async_runtime::JoinHandle<()> = tauri::async_runtime::spawn(async move {
        loop {
            sender.wake.notified().await;
            tokio::time::sleep(FRAME).await;
            sender.flush();
        }
    });
    tauri::async_runtime::spawn(async move {
        let running = Running { window, frames };
        let state = app.state::<AppState>();
        state
            .chat
            .answer(&running.window.thread_id, &cancel, running.window.as_ref())
            .await;
    });
}

/// Frees the thread when its answer ends, however it ends. Otherwise a crash in one answer would
/// leave the thread busy until Rift is restarted.
struct Running {
    window: Arc<Window>,
    frames: tauri::async_runtime::JoinHandle<()>,
}

impl Drop for Running {
    fn drop(&mut self) {
        self.frames.abort();
        self.window.flush();
        let state = self.window.app.state::<AppState>();
        state.chat.offer(&self.window.thread_id, Vec::new());
        state.chat_runs.end(&self.window.thread_id);
        self.window.emit(What::Ended);
        let worked = self.window.worked.lock().ok().and_then(|worked| worked.clone());
        if let Some((turn_id, paused)) = worked {
            let Window { app, engagement_id, .. } = self.window.as_ref();
            state.alerts.agent_done(app, engagement_id, &turn_id, paused);
        }
    }
}

fn failed(err: core_storage::StorageError) -> ChatError {
    tracing::error!("chat storage error: {err}");
    ChatError::other(match err {
        core_storage::StorageError::NotFound(_) => "That chat no longer exists.",
        _ => "Rift couldn't read or save this chat.",
    })
}

#[tauri::command]
pub fn list_chat_threads(
    state: State<'_, AppState>,
    engagement_id: String,
) -> Result<Vec<ChatThreadView>, ChatError> {
    let threads = state.storage.list_chat_threads(&engagement_id).map_err(failed)?;
    Ok(threads
        .into_iter()
        .map(|thread| ChatThreadView {
            running: state.chat_runs.is_running(&thread.id),
            thread,
        })
        .collect())
}

#[tauri::command]
pub fn get_chat_turns(
    state: State<'_, AppState>,
    thread_id: String,
) -> Result<Vec<ChatTurnView>, ChatError> {
    let turns = state.storage.list_chat_turns(&thread_id).map_err(failed)?;
    Ok(turns
        .iter()
        .filter(|turn| turn.status != TurnStatus::Replaced)
        .map(ChatTurnView::from)
        .collect())
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SendChatInput {
    engagement_id: String,
    /// `None` starts a new thread.
    thread_id: Option<String>,
    /// Made by the window, so a message can't be added twice.
    message_id: String,
    text: String,
    mentions: Vec<Mention>,
    connection_id: String,
    model_id: String,
    level: Option<ThinkingLevel>,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct SentChat {
    thread: ChatThreadView,
    turn: ChatTurnView,
}

#[tauri::command]
pub async fn send_chat_message(
    app: AppHandle,
    state: State<'_, AppState>,
    input: SendChatInput,
) -> Result<SentChat, ChatError> {
    let thread = match &input.thread_id {
        Some(id) => {
            let mut thread = state.storage.get_chat_thread(id).map_err(failed)?;
            thread.connection_id = Some(input.connection_id);
            thread.model_id = Some(input.model_id);
            thread
        }
        None => {
            let engagement = state
                .storage
                .get_engagement(&input.engagement_id)
                .map_err(failed)?;
            state
                .chat
                .new_thread(&engagement, &input.connection_id, &input.model_id)
        }
    };
    let thread = ChatThread {
        level: input.level,
        ..thread
    };
    let cancel = take(&state, &thread)?;
    let message = NewMessage {
        id: input.message_id,
        text: input.text,
        mentions: input.mentions,
    };
    let thread_id = thread.id.clone();
    match state.chat.add_message(thread, message).await {
        Ok((thread, turn)) => {
            run(app.clone(), &thread, cancel);
            Ok(SentChat {
                turn: (&turn).into(),
                thread: ChatThreadView {
                    thread,
                    running: true,
                },
            })
        }
        Err(err) => {
            state.chat_runs.end(&thread_id);
            Err(err)
        }
    }
}

fn take(state: &AppState, thread: &ChatThread) -> Result<CancellationToken, ChatError> {
    state
        .chat_runs
        .start(thread, state.chat.runs_on(thread))
        .ok_or_else(|| ChatError::other("This chat is still being answered."))
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct OfferedMessage {
    message_id: String,
    text: String,
    mentions: Vec<Mention>,
}

/// Tells a running answer what the user has written meanwhile, so it reads that between two steps.
/// The window keeps the messages too, and sends what wasn't read when the answer ends.
#[tauri::command]
pub fn offer_chat_messages(
    state: State<'_, AppState>,
    thread_id: String,
    messages: Vec<OfferedMessage>,
) {
    if state.chat_runs.is_running(&thread_id) {
        let messages = messages
            .into_iter()
            .map(|message| NewMessage {
                id: message.message_id,
                text: message.text,
                mentions: message.mentions,
            })
            .collect();
        state.chat.offer(&thread_id, messages);
    }
}

/// Goes on with an answer that was interrupted, stopped, paused or failed.
#[tauri::command]
pub fn retry_chat_answer(
    app: AppHandle,
    state: State<'_, AppState>,
    thread_id: String,
    connection_id: String,
    model_id: String,
    level: Option<ThinkingLevel>,
) -> Result<Vec<ChatTurnView>, ChatError> {
    let mut thread = state.storage.get_chat_thread(&thread_id).map_err(failed)?;
    thread.connection_id = Some(connection_id);
    thread.model_id = Some(model_id);
    thread.level = level;
    let cancel = take(&state, &thread)?;
    let prepared = state
        .storage
        .save_chat_thread(&thread)
        .map_err(failed)
        .and_then(|()| {
            state
                .queue
                .undo_restart_pause(&thread.engagement_id)
                .map_err(ChatError::other)
        })
        .and_then(|()| state.chat.prepare_retry(&thread_id));
    if let Err(err) = prepared {
        state.chat_runs.end(&thread_id);
        return Err(err);
    }
    run(app, &thread, cancel);
    get_chat_turns(state, thread_id)
}

#[tauri::command]
pub fn stop_chat_answer(state: State<'_, AppState>, thread_id: String) {
    state.chat_runs.stop(&thread_id);
}

#[tauri::command]
pub fn fork_chat_thread(
    state: State<'_, AppState>,
    thread_id: String,
    turn_id: String,
) -> Result<ChatThreadView, ChatError> {
    Ok(ChatThreadView {
        thread: state.chat.fork(&thread_id, &turn_id)?,
        running: false,
    })
}

#[tauri::command]
pub fn delete_chat_thread(
    state: State<'_, AppState>,
    thread_id: String,
) -> Result<(), ChatError> {
    state.chat_runs.stop(&thread_id);
    let thread = state.storage.get_chat_thread(&thread_id).map_err(failed)?;
    state.queue.stop_thread(&thread.engagement_id, &thread_id);
    state.storage.delete_chat_thread(&thread_id).map_err(failed)
}

/// Asks the computer's key store again, after the user turned it down.
#[tauri::command]
pub async fn unlock_saved_logins(
    state: State<'_, AppState>,
    engagement_id: String,
) -> Result<(), String> {
    let chat = state.chat.clone();
    // The system's own prompt can stay open for a long time.
    state.vault.ask_again();
    let unlocked = tauri::async_runtime::spawn_blocking(move || {
        chat.queue.privacy.scrubber(&engagement_id).map(|_| ())
    })
    .await;
    match unlocked {
        Ok(Ok(())) => Ok(()),
        other => {
            tracing::warn!("unlocking saved logins failed: {other:?}");
            Err("Your saved logins are still locked. Your computer's key store has to allow it.".into())
        }
    }
}

/// Opens a link from an answer. Only called for a click, never by itself: an address can carry
/// data to whoever wrote it.
#[tauri::command]
pub fn open_link(url: String) -> Result<(), String> {
    let parsed = Url::parse(url.trim())
        .ok()
        .filter(|url| matches!(url.scheme(), "http" | "https") && url.host_str().is_some())
        .ok_or("Only web addresses can be opened.")?;
    open_in_system_browser(parsed.as_str())
}
