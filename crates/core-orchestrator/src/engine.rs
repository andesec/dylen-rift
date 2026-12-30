//! Accepts messages, and runs a model until it has answered.

use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use chrono::Utc;
use core_ai::{
    send, ChatRequest, Endpoint, ErrorKind, Failure, Finish, HttpClients, ModelTarget, Outgoing,
    Part, Reply, RetryPolicy, SendRules, StreamEvent, ThinkingSetting,
};
use core_domain::{
    AiCall, AiCallPurpose, AiCallStatus, AiConnection, AiModel, ChatThread, ChatTurn, Engagement,
    QueueState, RunsOn, ThreadCheckpoint, TurnRole, TurnStatus, Usage,
};
use core_security::{EncryptedVault, OutboundScrubber, PersonalData};
use core_storage::{Storage, StorageError};
use serde::Serialize;
use tokio_util::sync::CancellationToken;
use uuid::Uuid;
use zeroize::Zeroizing;

use crate::actions::{act, definitions, Acted, Caller};
use crate::history::{forget_thinking, hide, History};
use crate::lookups::{
    describe_engagement, describe_scope, one_line, Lookup, Lookups, Mention, Side, WorkspaceFiles,
};
use crate::queue::{told_to_agent, told_to_user, Queue};
use crate::requests::SavedTraffic;
use crate::records::RunLog;

/// How often an answer that is still arriving is saved.
const SAVE_EVERY: Duration = Duration::from_secs(1);
const TITLE_CHARS: usize = 60;
const STOPPED_EARLY: &str = "Stopped before there was an answer.";
const STOPPED: &str = "Stopped.";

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
    /// The user paused the agent, or let it go on.
    fn paused(&self, paused: bool);
}

#[derive(Clone)]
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
    pub traffic: Arc<dyn SavedTraffic>,
    pub policy: RetryPolicy,
    pub queue: Arc<Queue>,
    /// What the user wrote while an answer was running, by thread. Taken between two steps.
    pub offered: Mutex<HashMap<String, Vec<NewMessage>>>,
}

/// A tool call: its ID, name and arguments.
type Call = (String, String, String);

/// What became of a call.
struct Settled {
    call_id: String,
    /// The run it was, or the number of the request, so the user can look at it.
    run: Option<String>,
    request: Option<i64>,
    found: Lookup,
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
        let personal = self.queue.privacy.personal(&engagement);
        let hide_secrets = |text: &str| hide(scrubber, text);
        let hide_all = |text: &str| hide_target_data(scrubber, personal.as_ref(), text);
        let lookups = self.lookups(&engagement, &hide_secrets, &hide_all);
        self.close_open_calls(&thread, scrubber, &lookups).await.map_err(ChatError::other)?;

        let mut parts = Vec::new();
        let scope = describe_scope(&engagement.scope);
        if scope != thread.told_scope {
            parts.push(Part::Text {
                text: hidden(&format!("Note from Rift: the scope has changed. It is now:\n{scope}"))?,
            });
            thread.told_scope = scope;
        }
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
        let mut may_shorten = true;
        loop {
            self.wait_while_paused(thread_id, cancel, observer).await;
            if cancel.is_cancelled() {
                let notice = if steps == 0 { STOPPED_EARLY } else { STOPPED };
                self.report(thread_id, TurnStatus::Stopped, notice.to_string(), observer);
                return;
            }
            let step = match self.step(thread_id) {
                Ok(step) => step,
                Err(err) => {
                    self.report_failure(thread_id, err.message, observer);
                    return;
                }
            };
            // Also finishes what was under way when Rift last closed.
            match self.open_calls(thread_id) {
                Ok(Some((turn_id, calls))) => {
                    let done = self.carry_out(&step, &turn_id, calls, cancel, observer).await;
                    if let Err(err) = done {
                        self.report_failure(thread_id, err, observer);
                        return;
                    }
                    self.take_offered(thread_id, observer).await;
                    continue;
                }
                Ok(None) => {}
                Err(err) => {
                    self.report_failure(thread_id, err, observer);
                    return;
                }
            }
            if let Some(limit) = self.limit_reached(&step, &run_id, steps) {
                self.report(thread_id, TurnStatus::Paused, limit, observer);
                return;
            }
            if may_shorten {
                if let Some((told, worked)) = self.shorten(&step, &run_id, cancel, observer).await {
                    notice = Some(told);
                    may_shorten = worked;
                }
            }
            steps += 1;
            match self.one_answer(&step, &run_id, notice.take(), cancel, observer).await {
                Ok(true) => {}
                Ok(false) => {
                    if self.take_offered(thread_id, observer).await == 0 {
                        return;
                    }
                }
                Err(err) => {
                    self.report_failure(thread_id, err, observer);
                    return;
                }
            }
        }
    }

    /// Why the agent should stop and let the user look, if it should.
    fn limit_reached(&self, step: &Step, run_id: &str, steps: u32) -> Option<String> {
        let scope = &step.engagement.scope;
        if let Some(limit) = scope.auto_pause_steps.filter(|limit| steps >= *limit) {
            return Some(format!("Paused after {limit} steps, the limit in Scope & rules."));
        }
        let limit = f64::from(scope.auto_pause_spend_usd?) / 100.0;
        // An unknown cost can't be counted. The steps still are.
        let (spent, _) = self.storage.run_cost(run_id).ok()?;
        (spent >= limit).then(|| {
            format!("Paused after spending ${spent:.2} on this message. The limit in Scope & rules is ${limit:.2}.")
        })
    }

    /// Keeps what the user has written so far, to be read at the next pause between two steps.
    /// Replaces what was kept for the thread before.
    pub fn offer(&self, thread_id: &str, messages: Vec<NewMessage>) {
        if let Ok(mut offered) = self.offered.lock() {
            if messages.is_empty() {
                offered.remove(thread_id);
            } else {
                offered.insert(thread_id.to_string(), messages);
            }
        }
    }

    /// Adds what the user wrote meanwhile. Returns how many messages that were.
    async fn take_offered(&self, thread_id: &str, observer: &dyn ChatObserver) -> usize {
        let messages = self
            .offered
            .lock()
            .ok()
            .and_then(|mut offered| offered.remove(thread_id))
            .unwrap_or_default();
        let mut added = 0;
        for message in messages {
            let thread = match self.storage.get_chat_thread(thread_id) {
                Ok(thread) => thread,
                Err(_) => return added,
            };
            match self.add_message(thread, message).await {
                Ok((_, turn)) => {
                    added += 1;
                    observer.turn(&turn);
                }
                // It is still in the window, which sends it when the answer ends and shows why
                // it can't.
                Err(err) => tracing::warn!("a waiting message wasn't taken: {}", err.message),
            }
        }
        added
    }

    async fn wait_while_paused(
        &self,
        thread_id: &str,
        cancel: &CancellationToken,
        observer: &dyn ChatObserver,
    ) {
        let Ok(thread) = self.storage.get_chat_thread(thread_id) else {
            return;
        };
        let paused = || self.queue.is_agent_paused(&thread.engagement_id);
        if !paused() {
            return;
        }
        observer.paused(true);
        tokio::select! {
            () = self.queue.wait_until(|| !paused()) => {}
            () = cancel.cancelled() => {}
        }
        observer.paused(false);
    }

    /// Asks the model once. Returns whether it wants something done before it goes on.
    async fn one_answer(
        &self,
        step: &Step,
        run_id: &str,
        notice: Option<String>,
        cancel: &CancellationToken,
        observer: &dyn ChatObserver,
    ) -> Result<bool, String> {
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
        let wants_more = reply.finish == Some(Finish::ToolCalls);
        if !wants_more {
            // Its calls may be cut short, so they are neither run nor sent back.
            parts.retain(|part| !matches!(part, Part::ToolCall { .. }));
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

        Ok(wants_more && parts.iter().any(|part| matches!(part, Part::ToolCall { .. })))
    }

    /// The calls at the end of a thread that have no results yet, with their turn.
    fn open_calls(&self, thread_id: &str) -> Result<Option<(String, Vec<Call>)>, String> {
        let turns = self
            .storage
            .list_chat_turns(thread_id)
            .map_err(|err| stored(err).message)?;
        let Some(last) = turns
            .iter()
            .rfind(|turn| !matches!(turn.status, TurnStatus::Replaced | TurnStatus::Paused))
            .filter(|turn| {
                turn.role == TurnRole::Assistant && turn.status == TurnStatus::Complete
            })
        else {
            return Ok(None);
        };
        let calls: Vec<Call> = open_calls_in(&last.parts_json);
        Ok((!calls.is_empty()).then(|| (last.id.clone(), calls)))
    }

    /// Does what a model asked for, waits until all of it is over, and stores the results together.
    async fn carry_out(
        &self,
        step: &Step,
        turn_id: &str,
        calls: Vec<Call>,
        cancel: &CancellationToken,
        observer: &dyn ChatObserver,
    ) -> Result<(), String> {
        let scrubber = step.rules.scrubber.as_deref();
        let personal = self.queue.privacy.personal(&step.engagement);
        let hide_secrets = |text: &str| hide(scrubber, text);
        let hide_all = |text: &str| hide_target_data(scrubber, personal.as_ref(), text);
        let lookups = self.lookups(&step.engagement, &hide_secrets, &hide_all);
        let (engagement_id, thread_id) = (&step.engagement.id, &step.thread.id);
        let mut results = Vec::new();
        for (call_id, name, arguments) in calls {
            let caller = Caller {
                engagement_id,
                thread_id,
                turn_id,
                call_id: &call_id,
            };
            let acted =
                act(&self.queue, self.traffic.as_ref(), &caller, &name, &arguments).await;
            let result = match acted {
                Some(acted) => acted,
                None => Acted::Answered(lookups.run(&name, &arguments).await),
            };
            results.push((call_id, result));
        }
        let waiting: Vec<String> = results
            .iter()
            .filter_map(|(_, result)| match result {
                Acted::Queued(item_id) => Some(item_id.clone()),
                Acted::Answered(_) => None,
            })
            .collect();
        let all_over = || waiting.iter().all(|id| self.is_over(id));
        let stopped = tokio::select! {
            () = self.queue.wait_until(all_over) => false,
            () = cancel.cancelled() => true,
        };
        if stopped {
            self.queue.stop_thread(engagement_id, thread_id);
            self.queue.wait_until(all_over).await;
        }
        let mut settled = Vec::new();
        for (call_id, result) in results {
            settled.push(match result {
                Acted::Queued(item_id) => self.outcome(call_id, &item_id, &lookups).await,
                Acted::Answered(found) => Settled { call_id, run: None, request: None, found },
            });
        }
        self.store_results(thread_id, settled, scrubber, Some(observer))
    }

    fn is_over(&self, item_id: &str) -> bool {
        // One that is gone went with its engagement.
        self.storage
            .get_queue_item(item_id)
            .map_or(true, |item| item.state.is_over())
    }

    async fn outcome(&self, call_id: String, item_id: &str, lookups: &Lookups<'_>) -> Settled {
        let Ok(item) = self.storage.get_queue_item(item_id) else {
            return Settled { call_id, run: None, request: None, found: not_done() };
        };
        let (mut content, is_error) = told_to_agent(&item);
        if item.request.is_some() {
            // Its path comes from the target.
            content = (lookups.hide)(&content).unwrap_or_else(|_| "It can't be shown.".into());
        }
        if let Some(id) = item.sent_as.filter(|_| item.state == QueueState::Finished) {
            match lookups.request(id, Side::Answer, 1).await {
                Ok((answer, _)) => content = format!("{content}\n{answer}"),
                Err(reason) => content = format!("{content}\nIts answer can't be read: {reason}"),
            }
        }
        Settled {
            call_id,
            run: item.request.is_none().then(|| item.id.clone()),
            request: item.sent_as,
            found: Lookup { content, summary: told_to_user(&item), is_error },
        }
    }

    /// The user writes something else instead of letting an interrupted run go on. What it was
    /// waiting for is taken out of the queue, and what is known is kept.
    async fn close_open_calls(
        &self,
        thread: &ChatThread,
        scrubber: Option<&OutboundScrubber>,
        lookups: &Lookups<'_>,
    ) -> Result<(), String> {
        let Some((turn_id, calls)) = self.open_calls(&thread.id)? else {
            return Ok(());
        };
        let items = self
            .storage
            .queue_items_of_turn(&turn_id)
            .map_err(|err| stored(err).message)?;
        for item in items.iter().filter(|item| !item.state.is_over()) {
            self.queue.stop(&item.id)?;
        }
        self.queue
            .wait_until(|| items.iter().all(|item| self.is_over(&item.id)))
            .await;
        let mut settled = Vec::new();
        for (call_id, _, _) in calls {
            let item = items.iter().find(|item| item.call_id.as_ref() == Some(&call_id));
            settled.push(match item {
                Some(item) => self.outcome(call_id, &item.id, lookups).await,
                None => Settled { call_id, run: None, request: None, found: not_done() },
            });
        }
        self.store_results(&thread.id, settled, scrubber, None)
    }

    fn store_results(
        &self,
        thread_id: &str,
        settled: Vec<Settled>,
        scrubber: Option<&OutboundScrubber>,
        observer: Option<&dyn ChatObserver>,
    ) -> Result<(), String> {
        let mut parts = Vec::new();
        let mut summaries = Vec::new();
        for Settled { call_id, run, request, found } in settled {
            let summary = hide(scrubber, &found.summary)?;
            summaries.push(summary.clone());
            parts.push(Part::ToolResult {
                call_id,
                content: hide(scrubber, &found.content)?,
                is_error: found.is_error,
                summary,
                run,
                request,
            });
        }
        let turn = self
            .storage
            .add_chat_turn(&ChatTurn {
                id: Uuid::new_v4().to_string(),
                thread_id: thread_id.to_string(),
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
        if let Some(observer) = observer {
            observer.turn(&turn);
        }
        Ok(())
    }

    /// Summarizes the start of a thread that has nearly filled what its model can read. Returns
    /// what to tell the user about it, and whether it worked.
    async fn shorten(
        &self,
        step: &Step,
        run_id: &str,
        cancel: &CancellationToken,
        observer: &dyn ChatObserver,
    ) -> Option<(String, bool)> {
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
            return Some((
                format!(
                    "This chat is longer than {} can read. If it doesn't answer, choose a model that reads more, or start a new chat.",
                    step.model.name()
                ),
                false,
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
                return Some((
                    format!(
                        "This chat is getting long, but its start couldn't be summarized: {}",
                        failure.error.message
                    ),
                    false,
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
        let told = if saved {
            "The start of this chat was summarized for the model to make room. You can still read all of it.".into()
        } else {
            "This chat is getting long, but the model gave no usable summary of its start.".into()
        };
        Some((told, saved))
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
            self.queue
                .privacy
                .scrubber(&engagement.id)
                .map_err(|err| tracing::warn!("saved logins can't be hidden: {err}"))
                .ok()
        };
        SendRules {
            local_ai_only: engagement.scope.local_ai_only,
            scrubber,
        }
    }

    fn lookups<'a>(
        &'a self,
        engagement: &'a Engagement,
        hide_secrets: &'a (dyn Fn(&str) -> Result<String, String> + Send + Sync),
        hide: &'a (dyn Fn(&str) -> Result<String, String> + Send + Sync),
    ) -> Lookups<'a> {
        Lookups {
            storage: &self.storage,
            files: self.files.as_ref(),
            traffic: self.traffic.as_ref(),
            engagement,
            hide_secrets,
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

/// The tool calls in a stored turn. Empty when it has none.
fn open_calls_in(parts_json: &str) -> Vec<Call> {
    serde_json::from_str::<Vec<Part>>(parts_json)
        .unwrap_or_default()
        .into_iter()
        .filter_map(|part| match part {
            Part::ToolCall {
                id,
                name,
                arguments,
            } => Some((id, name, arguments)),
            _ => None,
        })
        .collect()
}

fn not_done() -> Lookup {
    Lookup {
        content: "This wasn't done, because the person went on with something else.".into(),
        summary: "Not done".into(),
        is_error: true,
    }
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

/// What comes from a target can hold data of other people, too. Secrets first: a password can look
/// like an email address.
fn hide_target_data(
    scrubber: Option<&OutboundScrubber>,
    personal: Option<&PersonalData>,
    text: &str,
) -> Result<String, String> {
    let clean = hide(scrubber, text)?;
    Ok(personal.map_or_else(|| clean.clone(), |personal| personal.hide(&clean)))
}

fn unhidden(detail: String) -> ChatError {
    tracing::error!("hiding secrets in a message failed: {detail}");
    ChatError::other("Rift couldn't check this message for your saved logins, so it wasn't sent.")
}
