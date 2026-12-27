//! Accepts messages, and runs a model until it has answered.

use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use chrono::Utc;
use core_ai::{
    send, ChatRequest, Endpoint, ErrorKind, Failure, Finish, HttpClients, ModelTarget, Outgoing,
    Part, Reply, RetryPolicy, SendRules, StreamEvent, ThinkingSetting,
};
use core_domain::{
    AiCall, AiCallPurpose, AiCallStatus, AiConnection, AiModel, ChatThread, ChatTurn, Engagement,
    RunsOn, ThreadCheckpoint, TurnRole, TurnStatus, Usage,
};
use core_security::{EncryptedVault, OutboundScrubber, VaultError};
use core_storage::{Storage, StorageError};
use serde::Serialize;
use tokio_util::sync::CancellationToken;
use uuid::Uuid;
use zeroize::Zeroizing;

use crate::history::{forget_thinking, hide, History};
use crate::lookups::{
    definitions, describe_engagement, describe_scope, one_line, Lookups, Mention, WorkspaceFiles,
};
use crate::records::RunLog;

/// How often an answer that is still arriving is saved.
const SAVE_EVERY: Duration = Duration::from_secs(1);
const TITLE_CHARS: usize = 60;
const STOPPED_EARLY: &str = "Stopped before there was an answer.";

/// A thread is shortened once it fills this much of what the model can read.
const SHORTEN_AT_PERCENT: u64 = 75;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum ChatErrorKind {
    LocalAiOnly,
    LoginsLocked,
    /// No model is chosen, or it is gone.
    NoModel,
    Other,
}

/// Why a message wasn't accepted. `message` is written for the user.
#[derive(Debug, Clone, Serialize)]
pub struct ChatError {
    pub kind: ChatErrorKind,
    pub message: String,
}

impl ChatError {
    pub fn new(kind: ChatErrorKind, message: impl Into<String>) -> Self {
        Self {
            kind,
            message: message.into(),
        }
    }

    pub fn other(message: impl Into<String>) -> Self {
        Self::new(ChatErrorKind::Other, message)
    }
}

/// Follows an answer while it is being written.
pub trait ChatObserver: Send + Sync {
    /// A turn is new or has changed.
    fn turn(&self, turn: &ChatTurn);
    fn text(&self, turn_id: &str, more: &str);
    fn thinking(&self, turn_id: &str);
    /// Trying again by itself after `wait`.
    fn waiting(&self, turn_id: &str, wait: Duration, reason: &str);
    /// The start of the thread is being summarized before the answer.
    fn shortening(&self);
}

pub struct NewMessage {
    /// Chosen by the sender, so sending the same message twice adds it once.
    pub id: String,
    pub text: String,
    pub mentions: Vec<Mention>,
}

pub struct ChatEngine {
    pub storage: Arc<Storage>,
    pub vault: Arc<EncryptedVault>,
    pub clients: HttpClients,
    pub files: Arc<dyn WorkspaceFiles>,
    pub policy: RetryPolicy,
    /// Held while an engagement's privacy key is made, so two threads can't make two.
    pub key_guard: Mutex<()>,
}

/// Everything one request needs, as it is right now.
struct Step {
    thread: ChatThread,
    engagement: Engagement,
    model: AiModel,
    connection: AiConnection,
    target: ModelTarget,
    rules: SendRules,
}

impl ChatEngine {
    /// A new thread. It is saved with its first message.
    pub fn new_thread(
        &self,
        engagement: &Engagement,
        connection_id: &str,
        model_id: &str,
    ) -> ChatThread {
        let id = Uuid::new_v4().to_string();
        let now = Utc::now();
        ChatThread {
            cache_key: id.clone(),
            id,
            engagement_id: engagement.id.clone(),
            parent_thread_id: None,
            title: String::new(),
            connection_id: Some(connection_id.to_string()),
            model_id: Some(model_id.to_string()),
            level: None,
            context_text: describe_engagement(engagement),
            told_scope: describe_scope(&engagement.scope),
            created_at: now,
            updated_at: now,
        }
    }

    /// Copies a thread up to and including one of its turns, to try something else from there.
    pub fn fork(&self, thread_id: &str, turn_id: &str) -> Result<ChatThread, ChatError> {
        let source = self.storage.get_chat_thread(thread_id).map_err(stored)?;
        let turns = self.storage.list_chat_turns(thread_id).map_err(stored)?;
        let at = turns
            .iter()
            .find(|turn| turn.id == turn_id)
            .ok_or_else(|| ChatError::other("That message is no longer there."))?;
        let now = Utc::now();
        let fork = ChatThread {
            id: Uuid::new_v4().to_string(),
            parent_thread_id: Some(source.id.clone()),
            title: format!("Fork of {}", source.title),
            created_at: now,
            updated_at: now,
            ..source
        };
        self.storage
            .fork_chat_thread(thread_id, &fork, at.seq)
            .map_err(stored)?;
        Ok(fork)
    }

    /// Checks that a message could be sent right now, before it leaves the message box.
    fn check(
        &self,
        engagement: &Engagement,
        thread: &ChatThread,
    ) -> Result<SendRules, ChatError> {
        let (connection, model) = self.model_of(thread)?;
        let runs_on = connection.runs_on_for(&model.reported);
        let rules = self.rules(engagement, runs_on);
        rules.allow(runs_on).map_err(|err| {
            let kind = if engagement.scope.local_ai_only {
                ChatErrorKind::LocalAiOnly
            } else {
                ChatErrorKind::LoginsLocked
            };
            ChatError::new(kind, err.message)
        })?;
        Ok(rules)
    }

    /// Adds the user's message to its thread. Returns the thread and the new turn.
    pub async fn add_message(
        &self,
        mut thread: ChatThread,
        message: NewMessage,
    ) -> Result<(ChatThread, ChatTurn), ChatError> {
        let text = message.text.trim();
        if text.is_empty() && message.mentions.is_empty() {
            return Err(ChatError::other("Write a message first."));
        }
        let engagement = self
            .storage
            .get_engagement(&thread.engagement_id)
            .map_err(stored)?;
        let rules = self.check(&engagement, &thread)?;
        let scrubber = rules.scrubber.as_deref();
        let hidden = |text: &str| hide(scrubber, text).map_err(unhidden);
        let hide_all = |text: &str| hide(scrubber, text);

        let mut parts = Vec::new();
        let scope = describe_scope(&engagement.scope);
        if scope != thread.told_scope {
            parts.push(Part::Text {
                text: hidden(&format!("Note from Rift: the scope has changed. It is now:\n{scope}"))?,
            });
            thread.told_scope = scope;
        }
        let lookups = self.lookups(&engagement, &hide_all);
        let mut labels = Vec::new();
        for mention in &message.mentions {
            let (block, label) = lookups.mention(mention).await.map_err(ChatError::other)?;
            parts.push(Part::Text {
                text: hidden(&block)?,
            });
            labels.push(hidden(&label)?);
        }
        let content = hidden(text)?;
        if !content.is_empty() {
            parts.push(Part::Text {
                text: content.clone(),
            });
        }

        if thread.title.is_empty() {
            let title = if content.is_empty() { &labels[0] } else { &content };
            thread.title = one_line(title, TITLE_CHARS);
        }
        thread.updated_at = Utc::now();
        let turn = ChatTurn {
            id: message.id,
            thread_id: thread.id.clone(),
            seq: 0,
            role: TurnRole::User,
            status: TurnStatus::Complete,
            content,
            parts_json: to_json(&parts),
            mentions: labels,
            model: None,
            notice: None,
            created_at: Utc::now(),
        };
        let turn = self
            .storage
            .add_chat_message(&thread, &turn)
            .map_err(stored)?;
        Ok((thread, turn))
    }

    /// Sets aside an unfinished answer, so `answer` asks for it again. Returns what changed.
    pub fn prepare_retry(&self, thread_id: &str) -> Result<Vec<ChatTurn>, ChatError> {
        let thread = self.storage.get_chat_thread(thread_id).map_err(stored)?;
        let engagement = self
            .storage
            .get_engagement(&thread.engagement_id)
            .map_err(stored)?;
        self.check(&engagement, &thread)?;
        let turns = self.storage.list_chat_turns(thread_id).map_err(stored)?;
        let replaced: Vec<ChatTurn> = turns
            .into_iter()
            .rev()
            .take_while(|turn| {
                // Nothing is running here, so one that says it is streaming was left behind.
                turn.role == TurnRole::Assistant && turn.status != TurnStatus::Complete
            })
            .map(|turn| ChatTurn {
                status: TurnStatus::Replaced,
                ..turn
            })
            .collect();
        self.storage.update_chat_turns(&replaced).map_err(stored)?;
        Ok(replaced)
    }

    /// Runs the thread's model until it has answered, stopped or failed. Everything that happens is
    /// stored in the thread, also what goes wrong.
    pub async fn answer(
        &self,
        thread_id: &str,
        cancel: &CancellationToken,
        observer: &dyn ChatObserver,
    ) {
        let run_id = Uuid::new_v4().to_string();
        let mut notice = None;
        let mut steps = 0u32;
        loop {
            if cancel.is_cancelled() {
                let notice = STOPPED_EARLY.to_string();
                self.report(thread_id, TurnStatus::Stopped, notice, observer);
                return;
            }
            let step = match self.step(thread_id) {
                Ok(step) => step,
                Err(err) => {
                    self.report_failure(thread_id, err.message, observer);
                    return;
                }
            };
            if steps == 0 {
                notice = self.shorten(&step, &run_id, cancel, observer).await;
            }
            steps += 1;
            match self.one_answer(&step, &run_id, notice.take(), cancel, observer).await {
                Ok(calls) if !calls.is_empty() => {
                    let limit = step.engagement.scope.auto_pause_steps;
                    let stored = self.look_up(&step, calls, observer).await;
                    if let Err(err) = stored {
                        self.report_failure(thread_id, err, observer);
                        return;
                    }
                    if limit.is_some_and(|limit| steps >= limit) {
                        self.report(
                            thread_id,
                            TurnStatus::Stopped,
                            format!("Paused after {steps} rounds of lookups. Send a message to go on."),
                            observer,
                        );
                        return;
                    }
                }
                Ok(_) => return,
                Err(err) => {
                    self.report_failure(thread_id, err, observer);
                    return;
                }
            }
        }
    }

    /// Asks the model once. Returns the lookups it wants, or none when it is finished.
    async fn one_answer(
        &self,
        step: &Step,
        run_id: &str,
        notice: Option<String>,
        cancel: &CancellationToken,
        observer: &dyn ChatObserver,
    ) -> Result<Vec<(String, String, String)>, String> {
        let request = self.request(step)?;
        let mut turn = self
            .storage
            .add_chat_turn(&ChatTurn {
                id: Uuid::new_v4().to_string(),
                thread_id: step.thread.id.clone(),
                seq: 0,
                role: TurnRole::Assistant,
                status: TurnStatus::Streaming,
                content: String::new(),
                parts_json: "[]".into(),
                mentions: Vec::new(),
                model: Some(step.model.name().to_string()),
                notice,
                created_at: Utc::now(),
            })
            .map_err(|err| stored(err).message)?;
        observer.turn(&turn);

        let mut arriving = turn.clone();
        let mut saved = Instant::now();
        let result = self
            .send(step, &request, run_id, AiCallPurpose::Chat, cancel, &mut |event| match event {
                StreamEvent::Text(more) => {
                    arriving.content.push_str(&more);
                    observer.text(&arriving.id, &more);
                    if saved.elapsed() >= SAVE_EVERY {
                        saved = Instant::now();
                        self.save_arriving(&arriving, step);
                    }
                }
                StreamEvent::Thinking(_) => observer.thinking(&arriving.id),
                StreamEvent::ToolCall { .. } => {}
                StreamEvent::Waiting { wait, reason } => {
                    observer.waiting(&arriving.id, wait, &reason);
                }
            })
            .await;

        let (reply, status, notice) = match result {
            Ok(reply) => {
                let (status, notice) = match &reply.finish {
                    Some(Finish::Refused { reason }) => (
                        TurnStatus::Refused,
                        Some(match reason {
                            Some(reason) => format!(
                                "{} declined to answer: {reason}",
                                step.model.name()
                            ),
                            None => format!(
                                "{} declined to answer. Another model may take it.",
                                step.model.name()
                            ),
                        }),
                    ),
                    Some(Finish::Length) => (
                        TurnStatus::Complete,
                        Some("The answer reached the model's length limit. Ask it to continue.".into()),
                    ),
                    Some(Finish::Complete) if !has_text(&reply) => (
                        TurnStatus::Failed,
                        Some(format!("{} sent an empty answer.", step.model.name())),
                    ),
                    _ => (TurnStatus::Complete, None),
                };
                (reply, status, notice)
            }
            Err(Failure { error, partial }) => {
                let status = match (&error.kind, &partial) {
                    (ErrorKind::Cancelled, _) => TurnStatus::Stopped,
                    (ErrorKind::Refused, None) => TurnStatus::Refused,
                    (_, Some(_)) => TurnStatus::CutOff,
                    (_, None) => TurnStatus::Failed,
                };
                let notice = if error.kind == ErrorKind::Cancelled {
                    if self.turned_local_only(step) {
                        Some("Stopped, because Local AI only was turned on for this engagement.".into())
                    } else {
                        partial.is_none().then(|| STOPPED_EARLY.to_string())
                    }
                } else {
                    Some(error.message)
                };
                let empty = Reply {
                    parts: Vec::new(),
                    finish: None,
                    usage: Usage::default(),
                    host: None,
                };
                (partial.unwrap_or(empty), status, notice)
            }
        };

        let scrubber = step.rules.scrubber.as_deref();
        let mut parts = reply.parts;
        if status != TurnStatus::Complete {
            forget_thinking(&mut parts);
        }
        let mut texts = Vec::new();
        for part in &mut parts {
            if let Part::Text { text } = part {
                *text = hide(scrubber, text).unwrap_or_else(|err| {
                    tracing::error!("hiding secrets in an answer failed: {err}");
                    "[Not kept: Rift couldn't check this answer for your saved logins.]".into()
                });
                texts.push(text.clone());
            }
        }
        turn.content = texts.join("\n\n");
        turn.parts_json = to_json(&parts);
        turn.status = status;
        turn.notice = match (turn.notice, notice) {
            (Some(first), Some(second)) => Some(format!("{first} {second}")),
            (first, second) => first.or(second),
        };
        self.storage
            .update_chat_turns(std::slice::from_ref(&turn))
            .map_err(|err| stored(err).message)?;
        observer.turn(&turn);

        if reply.finish != Some(Finish::ToolCalls) {
            return Ok(Vec::new());
        }
        Ok(parts
            .into_iter()
            .filter_map(|part| match part {
                Part::ToolCall {
                    id,
                    name,
                    arguments,
                } => Some((id, name, arguments)),
                _ => None,
            })
            .collect())
    }

    /// Runs the lookups a model asked for, and stores the results together.
    async fn look_up(
        &self,
        step: &Step,
        calls: Vec<(String, String, String)>,
        observer: &dyn ChatObserver,
    ) -> Result<(), String> {
        let scrubber = step.rules.scrubber.as_deref();
        let hide_all = |text: &str| hide(scrubber, text);
        let lookups = self.lookups(&step.engagement, &hide_all);
        let mut parts = Vec::new();
        let mut summaries = Vec::new();
        for (call_id, name, arguments) in calls {
            let found = lookups.run(&name, &arguments).await;
            let summary = hide(scrubber, &found.summary)?;
            summaries.push(summary.clone());
            parts.push(Part::ToolResult {
                call_id,
                content: hide(scrubber, &found.content)?,
                is_error: found.is_error,
                summary,
            });
        }
        let turn = self
            .storage
            .add_chat_turn(&ChatTurn {
                id: Uuid::new_v4().to_string(),
                thread_id: step.thread.id.clone(),
                seq: 0,
                role: TurnRole::Tool,
                status: TurnStatus::Complete,
                content: summaries.join("\n"),
                parts_json: to_json(&parts),
                mentions: Vec::new(),
                model: None,
                notice: None,
                created_at: Utc::now(),
            })
            .map_err(|err| stored(err).message)?;
        observer.turn(&turn);
        Ok(())
    }

    /// Summarizes the start of a thread that has nearly filled what its model can read. Returns
    /// what to tell the user about it.
    async fn shorten(
        &self,
        step: &Step,
        run_id: &str,
        cancel: &CancellationToken,
        observer: &dyn ChatObserver,
    ) -> Option<String> {
        let context = step.model.context()?;
        let scrubber = step.rules.scrubber.as_deref();
        let history = History::load(&self.storage, &step.thread.id, scrubber).ok()?;
        let since = history.checkpoint().map(|c| c.created_at);
        let counted = self
            .storage
            .last_counted_tokens(&step.thread.id, since)
            .ok()?;
        let size = match counted {
            Some(counted) => counted + history.estimated_tokens(history.last_seq()),
            None => history.estimated_tokens(0),
        };
        if size * 100 < context * SHORTEN_AT_PERCENT {
            return None;
        }
        if size > context {
            // It can't read the thread to summarize it either, for example after a switch from a
            // model that reads more.
            return Some(format!(
                "This chat is longer than {} can read. If it doesn't answer, choose a model that reads more, or start a new chat.",
                step.model.name()
            ));
        }
        let request = self.request(step).ok()?;
        let (request, upto_seq) = history.summary_request(&request)?;
        observer.shortening();
        let result = self
            .send(step, &request, run_id, AiCallPurpose::Summary, cancel, &mut |_| {})
            .await;
        let summary = match result {
            Ok(Reply {
                parts,
                finish: Some(Finish::Complete),
                ..
            }) => parts
                .iter()
                .filter_map(|part| match part {
                    Part::Text { text } => Some(text.as_str()),
                    _ => None,
                })
                .collect::<Vec<_>>()
                .join("\n\n"),
            Ok(_) => String::new(),
            Err(failure) if failure.error.kind == ErrorKind::Cancelled => return None,
            Err(failure) => {
                return Some(format!(
                    "This chat is getting long, but its start couldn't be summarized: {}",
                    failure.error.message
                ));
            }
        };
        let saved = hide(scrubber, &summary).ok().filter(|s| !s.trim().is_empty());
        let saved = saved.is_some_and(|summary| {
            self.storage
                .save_checkpoint(&ThreadCheckpoint {
                    thread_id: step.thread.id.clone(),
                    upto_seq,
                    made_at_seq: history.last_seq(),
                    summary,
                    created_at: Utc::now(),
                })
                .is_ok()
        });
        Some(if saved {
            "The start of this chat was summarized for the model to make room. You can still read all of it.".into()
        } else {
            "This chat is getting long, but the model gave no usable summary of its start.".into()
        })
    }

    async fn send(
        &self,
        step: &Step,
        request: &ChatRequest,
        run_id: &str,
        purpose: AiCallPurpose,
        cancel: &CancellationToken,
        on_event: &mut (dyn FnMut(StreamEvent) + Send),
    ) -> Result<Reply, Failure> {
        let log = RunLog {
            storage: self.storage.clone(),
            call: AiCall {
                id: String::new(),
                engagement_id: step.engagement.id.clone(),
                thread_id: Some(step.thread.id.clone()),
                run_id: run_id.to_string(),
                purpose,
                connection_name: step.connection.name.clone(),
                model_name: step.model.name().to_string(),
                host: None,
                runs_on: step.target.runs_on,
                level: step.target.thinking.as_ref().and_then(|t| t.level),
                status: AiCallStatus::Pending,
                error: None,
                usage: Usage::default(),
                calculated_cost: None,
                started_at: Utc::now(),
                first_output_ms: None,
                duration_ms: None,
            },
            prices: step.model.reported.prices.clone(),
        };
        let rules = || match self.storage.get_engagement(&step.engagement.id) {
            Ok(engagement) => self.rules(&engagement, step.target.runs_on),
            // Deleted meanwhile, or unreadable: nothing may leave for a cloud.
            Err(_) => SendRules {
                local_ai_only: true,
                scrubber: None,
            },
        };
        let out = Outgoing {
            clients: &self.clients,
            rules: &rules,
            log: &log,
            policy: self.policy,
        };
        send(out, &step.target, request, cancel, on_event).await
    }

    fn request(&self, step: &Step) -> Result<ChatRequest, String> {
        let scrubber = step.rules.scrubber.as_deref();
        let tools = if step.model.uses_tools() {
            definitions()
        } else {
            Vec::new()
        };
        History::load(&self.storage, &step.thread.id, scrubber)?.request(
            &step.thread,
            tools,
            scrubber,
        )
    }

    /// Reads everything anew, because the user can change it while an answer is being written.
    fn step(&self, thread_id: &str) -> Result<Step, ChatError> {
        let thread = self.storage.get_chat_thread(thread_id).map_err(stored)?;
        let engagement = self
            .storage
            .get_engagement(&thread.engagement_id)
            .map_err(stored)?;
        let rules = self.check(&engagement, &thread)?;
        let (connection, model) = self.model_of(&thread)?;
        let reported = &model.reported;
        let format = connection.format_for(reported).ok_or_else(|| {
            ChatError::new(
                ChatErrorKind::NoModel,
                format!("{} needs a newer version of Rift. Choose another model.", model.name()),
            )
        })?;
        let key = self
            .connection_key(&connection)
            .map_err(|message| ChatError::new(ChatErrorKind::LoginsLocked, message))?;
        let target = ModelTarget {
            endpoint: Endpoint {
                name: connection.name.clone(),
                kind: connection.kind,
                base_url: connection.base_url.clone(),
                key,
            },
            format,
            runs_on: connection.runs_on_for(reported),
            model_id: reported.id.clone(),
            request_model: reported.request_model.clone().unwrap_or_else(|| reported.id.clone()),
            thinking: model.thinking().map(|kind| ThinkingSetting {
                kind: kind.clone(),
                level: model.level_for(thread.level),
                style: reported.thinking_style,
                off: reported.thinking_off.clone(),
            }),
            max_output: reported.max_output,
            purpose: "chat".into(),
        };
        Ok(Step {
            thread,
            engagement,
            model,
            connection,
            target,
            rules,
        })
    }

    fn model_of(&self, thread: &ChatThread) -> Result<(AiConnection, AiModel), ChatError> {
        let gone = || ChatError::new(ChatErrorKind::NoModel, "Choose a model for this chat first.");
        let (Some(connection_id), Some(model_id)) = (&thread.connection_id, &thread.model_id) else {
            return Err(gone());
        };
        let connection = match self.storage.get_ai_connection(connection_id) {
            Err(StorageError::NotFound(_)) => return Err(gone()),
            other => other.map_err(stored)?,
        };
        let model = self
            .storage
            .list_ai_models()
            .map_err(stored)?
            .into_iter()
            .find(|m| &m.connection_id == connection_id && &m.reported.id == model_id && m.chosen)
            .ok_or_else(gone)?;
        Ok((connection, model))
    }

    /// Where a thread's model runs, or `None` when it has none.
    pub fn runs_on(&self, thread: &ChatThread) -> Option<RunsOn> {
        let (connection, model) = self.model_of(thread).ok()?;
        Some(connection.runs_on_for(&model.reported))
    }

    /// The key saved for a connection, or `None` when it has none.
    pub fn connection_key(
        &self,
        connection: &AiConnection,
    ) -> Result<Option<Zeroizing<String>>, String> {
        if !connection.has_key {
            return Ok(None);
        }
        self.vault
            .get_secret(&connection_secret_id(&connection.id))
            .map(Some)
            .map_err(|err| {
                tracing::error!("reading a connection key failed: {err}");
                format!(
                    "Could not unlock the key for {}. Your computer's key store has to allow it.",
                    connection.name
                )
            })
    }

    fn rules(&self, engagement: &Engagement, runs_on: RunsOn) -> SendRules {
        // With nothing saved there is nothing to hide, and asking the key store would prompt
        // someone who only uses models on their own device.
        let nothing_saved = self.vault.sealed_by().is_none();
        let scrubber = if runs_on == RunsOn::OwnDevice && nothing_saved {
            None
        } else {
            self.scrubber(&engagement.id)
                .map_err(|err| tracing::warn!("saved logins can't be hidden: {err}"))
                .ok()
        };
        SendRules {
            local_ai_only: engagement.scope.local_ai_only,
            scrubber,
        }
    }

    /// Knows every secret to hide in an engagement. Fails while the saved logins are locked.
    pub fn scrubber(&self, engagement_id: &str) -> Result<Arc<OutboundScrubber>, String> {
        let key = self.privacy_key(engagement_id).map_err(|e| e.to_string())?;
        let secrets = self
            .vault
            .list_secret_values_for_scrubber(Some(engagement_id))
            .map_err(|e| e.to_string())?;
        let storage = self.storage.clone();
        let engagement = engagement_id.to_string();
        let numbers = Arc::new(move |fingerprint: &str| {
            storage
                .secret_number(&engagement, fingerprint)
                .map_err(|err| tracing::error!("could not number a secret: {err}"))
                .ok()
        });
        OutboundScrubber::new(&secrets, Zeroizing::new(key.as_bytes().to_vec()), numbers)
            .map(Arc::new)
            .map_err(|e| e.to_string())
    }

    /// The key behind an engagement's stand-ins. Belongs to the engagement and is wiped with it.
    fn privacy_key(&self, engagement_id: &str) -> Result<Zeroizing<String>, VaultError> {
        let _guard = self.key_guard.lock().map_err(|_| VaultError::LockPoisoned)?;
        let id = format!("ai-privacy:{engagement_id}");
        match self.vault.get_secret(&id) {
            Err(VaultError::SecretNotFound(_)) => {
                let key = Zeroizing::new(format!(
                    "{}{}",
                    Uuid::new_v4().simple(),
                    Uuid::new_v4().simple()
                ));
                self.vault
                    .set_secret(&id, Some(engagement_id.to_string()), key.to_string())?;
                Ok(key)
            }
            other => other,
        }
    }

    fn lookups<'a>(
        &'a self,
        engagement: &'a Engagement,
        hide: &'a (dyn Fn(&str) -> Result<String, String> + Send + Sync),
    ) -> Lookups<'a> {
        Lookups {
            storage: &self.storage,
            files: self.files.as_ref(),
            engagement,
            hide,
        }
    }

    fn turned_local_only(&self, step: &Step) -> bool {
        step.target.runs_on == RunsOn::Cloud
            && self
                .storage
                .get_engagement(&step.engagement.id)
                .is_ok_and(|now| now.scope.local_ai_only)
    }

    fn save_arriving(&self, turn: &ChatTurn, step: &Step) {
        let Ok(content) = hide(step.rules.scrubber.as_deref(), &turn.content) else {
            return;
        };
        let parts = [Part::Text {
            text: content.clone(),
        }];
        let turn = ChatTurn {
            parts_json: to_json(&parts),
            content,
            ..turn.clone()
        };
        if let Err(err) = self.storage.update_chat_turns(&[turn]) {
            tracing::warn!("could not save an answer while it arrived: {err}");
        }
    }

    fn report_failure(&self, thread_id: &str, message: String, observer: &dyn ChatObserver) {
        self.report(thread_id, TurnStatus::Failed, message, observer);
    }

    /// Ends a run with something the user should know, when no answer is there to carry it.
    fn report(
        &self,
        thread_id: &str,
        status: TurnStatus,
        notice: String,
        observer: &dyn ChatObserver,
    ) {
        let turn = ChatTurn {
            id: Uuid::new_v4().to_string(),
            thread_id: thread_id.to_string(),
            seq: 0,
            role: TurnRole::Assistant,
            status,
            content: String::new(),
            parts_json: "[]".into(),
            mentions: Vec::new(),
            model: None,
            notice: Some(notice),
            created_at: Utc::now(),
        };
        match self.storage.add_chat_turn(&turn) {
            Ok(turn) => observer.turn(&turn),
            // The thread was deleted while its answer was on the way.
            Err(err) => tracing::warn!("could not report the end of an answer: {err}"),
        }
    }
}

pub fn connection_secret_id(connection_id: &str) -> String {
    format!("ai-connection:{connection_id}")
}

fn has_text(reply: &Reply) -> bool {
    reply
        .parts
        .iter()
        .any(|part| matches!(part, Part::Text { text } if !text.trim().is_empty()))
}

fn to_json(parts: &[Part]) -> String {
    serde_json::to_string(parts).expect("parts are plain data")
}

fn stored(err: StorageError) -> ChatError {
    tracing::error!("chat storage error: {err}");
    ChatError::other(match err {
        StorageError::NotFound(_) => "That chat no longer exists.",
        _ => "Rift couldn't read or save this chat.",
    })
}

fn unhidden(detail: String) -> ChatError {
    tracing::error!("hiding secrets in a message failed: {detail}");
    ChatError::other("Rift couldn't check this message for your saved logins, so it wasn't sent.")
}
