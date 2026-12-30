//! Decides what runs in an engagement, and when.
//!
//! Every tool and command goes through here, whoever asked for it. Scope, approval, testing hours
//! and the container's firewall are all checked again right before something starts, because any of
//! them can change while it waits. Runs go one after the other, unless the user lets one start beside
//! the others. The Gateway keeps all of them together to the speed limit.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::panic::AssertUnwindSafe;
use std::sync::{Arc, Mutex, MutexGuard, OnceLock};
use std::time::{Duration, Instant};

use chrono::{DateTime, Utc};
use core_domain::{
    terminal_text, AgentRequest, AskedBy, Asset, AuditEntry, AuditOutcome, CapabilityTier, Engagement,
    HttpOutcome, HttpRow, PermissionDecision, PlanCheckStatus, QueueItem, QueueState,
    QueueSwitches, RequestEffect, RunOutcome, RunResult, SecretKind, SlotUse, TerminalBlockOrigin, TerminalCommandBlock,
    TerminalSessionRecord, TierPolicyDefault, Trouble, VaultSecretMeta, LOGIN_HEADER_VAR,
};
use core_security::{
    stand_in_in, BaseSecretScrubber, EncryptedVault, GateEvaluation, PermissionGate, PersonalData,
    ScopeEnforcer,
};
use core_skills::{extract_command_targets, read_run, SkillError, SkillRegistry};
use core_storage::{Storage, StorageError};
use futures_util::future::BoxFuture;
use futures_util::FutureExt;
use serde::Serialize;
use serde_json::Value;
use tokio::sync::{mpsc, watch};
use uuid::Uuid;

use crate::privacy::Privacy;
use crate::requests::{written_by_agent, Composed, LoginHeader};
use crate::lookups::{asset_facts, kind_name, one_line, page_of, plural, wrap};

const TITLE_CHARS: usize = 80;
const STORED_OUTPUT_BYTES: usize = 256 * 1024;
const NEW_THINGS_TOLD: usize = 40;
const PAST_SHOWN: usize = 20;
/// How often waiting for the container or the testing hours is looked at again.
const TICK: Duration = Duration::from_secs(5);
/// How long a target may take to answer a tool. The tools themselves give up after 30 seconds.
const TOOL_PATIENCE_SECS: u32 = 25;
/// The terminal session that saved runs belong to.
const RUNS_TITLE: &str = "Runs";

/// Why nothing starts, although something waits.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
#[serde(tag = "kind", content = "reason", rename_all = "snake_case")]
pub enum Hold {
    ContainerOff,
    /// The firewall couldn't be checked, or failed.
    Unsafe(String),
    TestingHours,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Signal {
    Run,
    /// Go on, and don't hold it again because of its target.
    RunAnyway,
    /// Freeze it.
    Hold,
    Stop,
}

/// What to run. Not `Debug`: the environment can hold a login.
pub struct Job {
    pub command: String,
    pub env: Vec<(String, String)>,
    pub usage: SlotUse,
}

/// What happens to a run while it runs.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum News {
    /// How many requests it has sent.
    Requests(u64),
    /// Its target stopped answering. It should be frozen until that is over.
    Trouble(Trouble),
    /// The target answers again.
    Back,
    /// Nobody looks anymore whether the target is back.
    GaveUp,
}

/// How a run ended.
#[derive(Debug, Default, Clone)]
pub struct Ran {
    /// `None` when a signal ended it.
    pub exit_code: Option<i32>,
    /// What the terminal received.
    pub output: Vec<u8>,
    /// What the tool wrote for Rift.
    pub results: Vec<u8>,
    pub results_complete: bool,
    /// Requests that got an answer, and that got none.
    pub answered: u64,
    pub unanswered: u64,
    /// Requests Rift didn't send, because it couldn't read them for certain.
    pub unreadable: u64,
    /// The container or the connection to it went away.
    pub broke_off: Option<String>,
}

/// Runs commands in an engagement's container.
pub trait Runner: Send + Sync {
    /// Checks that the container runs and its firewall holds the scope.
    fn ready<'a>(&'a self, engagement: &'a Engagement) -> BoxFuture<'a, Result<(), Hold>>;
    /// Runs to the end, following `signal` and telling `news`.
    fn run<'a>(
        &'a self,
        engagement: &'a Engagement,
        item: &'a QueueItem,
        job: Job,
        signal: watch::Receiver<Signal>,
        news: mpsc::UnboundedSender<News>,
    ) -> BoxFuture<'a, Ran>;
    /// Sends one request of the agent, and returns how HTTP lists it. The error is written for the
    /// user and the model. Dropping it takes the request back.
    fn send<'a>(
        &'a self,
        engagement: &'a Engagement,
        item: &'a QueueItem,
        request: &'a AgentRequest,
        login: Option<LoginHeader>,
    ) -> BoxFuture<'a, Result<HttpRow, String>>;
}

/// What an approval for a request of the agent is for.
const REQUEST: &str = "request";
const REQUEST_CHANGE: &str = "request_change";

pub enum What {
    Tool {
        tool_id: String,
        target: String,
        options: BTreeMap<String, Value>,
    },
    Command(String),
    /// A single web request, and what became of it when it was put together.
    Request(Box<(AgentRequest, Composed)>),
}

pub struct Ask {
    pub what: What,
    pub asked_by: AskedBy,
    /// Its chat, turn and call, when the agent asks.
    pub call: Option<(String, String, String)>,
    pub plan_check_id: Option<String>,
    /// The ID or name of a saved login.
    pub login: Option<String>,
    pub reason: Option<String>,
    pub stop_after_seconds: Option<u64>,
}

impl Ask {
    pub fn by_user(what: What) -> Self {
        Self {
            what,
            asked_by: AskedBy::User,
            call: None,
            plan_check_id: None,
            login: None,
            reason: None,
            stop_after_seconds: None,
        }
    }
}

/// Everything the window shows about an engagement's queue.
#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct QueueView {
    pub engagement_id: String,
    pub open: Vec<QueueItem>,
    pub past: Vec<QueueItem>,
    pub switches: QueueSwitches,
    pub hold: Option<Hold>,
    pub hours_open: bool,
    /// When testing hours end, or start again.
    pub hours_change_at: Option<DateTime<Utc>>,
    /// The held scan goes on by itself when testing hours start.
    pub resumes_by_itself: bool,
}

/// What goes on in one engagement.
#[derive(Default)]
struct Slot {
    /// Someone is looking for what can start.
    is_looked_at: bool,
    /// Something changed meanwhile.
    again: bool,
    running: Vec<Running>,
}

impl Slot {
    fn of(&mut self, item_id: &str) -> Option<&mut Running> {
        self.running.iter_mut().find(|running| running.item_id == item_id)
    }
}

struct Running {
    item_id: String,
    /// Which of the Runs tabs shows it.
    lane: u8,
    /// A single request, which nothing else has to wait for.
    is_request: bool,
    signal: watch::Sender<Signal>,
    stop_requested: bool,
    scope_changed: bool,
    held: bool,
    resume_when_open: bool,
    /// Its target stopped answering.
    waits_for_target: bool,
    /// The user said to go on whatever the target does.
    anyway: bool,
}

impl Running {
    /// Tells the program what the reasons to hold it add up to, and returns the state that shows.
    fn follow(&self) -> QueueState {
        let (signal, state) = match (self.held, self.waits_for_target, self.anyway) {
            (true, _, _) => (Signal::Hold, QueueState::HeldByHours),
            (_, true, _) => (Signal::Hold, QueueState::HeldByTarget),
            (_, _, true) => (Signal::RunAnyway, QueueState::Running),
            _ => (Signal::Run, QueueState::Running),
        };
        if !self.stop_requested {
            let _ = self.signal.send(signal);
        }
        state
    }
}

pub struct Queue {
    pub storage: Arc<Storage>,
    pub vault: Arc<EncryptedVault>,
    pub skills: Arc<SkillRegistry>,
    pub privacy: Arc<Privacy>,
    runner: Arc<dyn Runner>,
    clock: Box<dyn Fn() -> DateTime<Utc> + Send + Sync>,
    tasks: tokio::runtime::Handle,
    slots: Mutex<HashMap<String, Slot>>,
    holds: Mutex<HashMap<String, Hold>>,
    changes: watch::Sender<u64>,
    listener: OnceLock<Box<dyn Fn(&str) + Send + Sync>>,
}

fn locked<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    // Everything behind these locks is whole after every change.
    mutex.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
}

impl Queue {
    pub fn new(
        storage: Arc<Storage>,
        vault: Arc<EncryptedVault>,
        skills: Arc<SkillRegistry>,
        runner: Arc<dyn Runner>,
        clock: Box<dyn Fn() -> DateTime<Utc> + Send + Sync>,
        tasks: tokio::runtime::Handle,
    ) -> Arc<Self> {
        Arc::new(Self {
            privacy: Privacy::new(storage.clone(), vault.clone()),
            storage,
            vault,
            skills,
            runner,
            clock,
            tasks,
            slots: Mutex::default(),
            holds: Mutex::default(),
            changes: watch::channel(0).0,
            listener: OnceLock::new(),
        })
    }

    /// Calls `listener` with the engagement whenever something about its queue changes.
    pub fn on_change(&self, listener: impl Fn(&str) + Send + Sync + 'static) {
        let _ = self.listener.set(Box::new(listener));
    }

    /// Follows the clock and the container. Runs as long as Rift does.
    pub fn watch_the_clock(self: &Arc<Self>) {
        let queue = Arc::downgrade(self);
        self.tasks.spawn(async move {
            let mut tick = tokio::time::interval(TICK);
            loop {
                tick.tick().await;
                let Some(queue) = queue.upgrade() else { return };
                queue.look_again();
            }
        });
    }

    /// Whatever was running when Rift closed was stopped with it. Only for the start of the app.
    pub fn recover(&self) -> Result<(), StorageError> {
        for engagement in self.storage.list_engagements()? {
            let mut waits = false;
            for item in self.storage.open_queue_items(&engagement.id)? {
                waits |= item.state == QueueState::Waiting;
                if QueueState::ACTIVE.contains(&item.state) {
                    self.end(
                        &item,
                        QueueState::Interrupted,
                        Some("Rift was closed while this ran.".into()),
                    );
                }
            }
            let mut switches = self.storage.queue_switches(&engagement.id)?;
            if waits && !switches.queue_paused {
                switches.queue_paused = true;
                switches.paused_by_restart = true;
                self.storage.save_queue_switches(&engagement.id, &switches)?;
            }
        }
        Ok(())
    }

    // --- Asking ---

    /// Adds something to the queue. The error is written for the user and the model. An action
    /// outside the scope is added as blocked, so it can be seen.
    pub fn submit(
        self: &Arc<Self>,
        engagement_id: &str,
        ask: Ask,
    ) -> Result<QueueItem, String> {
        let engagement = self.storage.get_engagement(engagement_id).map_err(failed)?;
        let login = ask
            .login
            .as_deref()
            .map(str::trim)
            .filter(|login| !login.is_empty())
            .map(|login| self.login(engagement_id, login))
            .transpose()?;
        let mut item = QueueItem {
            id: Uuid::new_v4().to_string(),
            engagement_id: engagement_id.to_string(),
            position: 0,
            asked_by: ask.asked_by,
            thread_id: ask.call.as_ref().map(|call| call.0.clone()),
            turn_id: ask.call.as_ref().map(|call| call.1.clone()),
            call_id: ask.call.as_ref().map(|call| call.2.clone()),
            plan_check_id: ask.plan_check_id,
            tool_id: None,
            tier: CapabilityTier::Tier2ActiveScan,
            once_only: true,
            title: String::new(),
            command: String::new(),
            request: None,
            sent_as: None,
            edited: false,
            target: None,
            login_id: login.as_ref().map(|login| login.id.clone()),
            login_label: login.map(|login| login.label),
            reason: ask.reason.map(|reason| one_line(&reason, 400)).filter(|r| !r.is_empty()),
            warning: None,
            stop_after_seconds: ask.stop_after_seconds.filter(|seconds| *seconds > 0),
            approved: false,
            state: QueueState::Waiting,
            note: None,
            result: None,
            requests: None,
            troubles: Vec::new(),
            alongside: false,
            lane: 0,
            created_at: (self.clock)(),
            started_at: None,
            finished_at: None,
        };
        let mut refused = None;
        match ask.what {
            What::Tool {
                tool_id,
                target,
                options,
            } => {
                let name = self
                    .skills
                    .get(&tool_id)
                    .map_or_else(|| tool_id.clone(), |skill| skill.name.clone());
                item.title = format!("{name} on {}", one_line(&target, TITLE_CHARS));
                item.target = Some(target.clone());
                let built = self.skills.build_command(
                    &tool_id,
                    &target,
                    &options,
                    &engagement.scope,
                    item.login_id.is_some(),
                );
                match built {
                    Ok(built) => {
                        item.title = format!("{name} on {}", built.target);
                        item.target = Some(built.target_display);
                        item.command = built.command;
                        item.tier = built.tier;
                        item.once_only = item.tier == CapabilityTier::Tier3HighImpact;
                    }
                    Err(SkillError::ScopeDenied(reason)) => refused = Some(reason),
                    Err(err) => return Err(err.to_string()),
                }
                item.tool_id = Some(tool_id);
            }
            What::Command(command) => {
                let command = command.trim().to_string();
                if command.is_empty() {
                    return Err("There is no command to run.".into());
                }
                item.title = one_line(&command, TITLE_CHARS);
                plainly_written(&command)?;
                refused = refused_target(&engagement, &command);
                item.warning = tries_ports(&command).then(|| FALSE_PORTS.to_string());
                item.command = command;
            }
            What::Request(ask) => {
                let (request, composed) = *ask;
                self.nothing_hidden_in(engagement_id, &request)?;
                if let Some(label) = composed.keeps_login.as_deref().filter(|_| item.login_id.is_none())
                {
                    let login = self.login(engagement_id, label)?;
                    item.login_id = Some(login.id);
                    item.login_label = Some(login.label);
                }
                let changes = matches!(composed.effect, RequestEffect::Changes | RequestEffect::Deletes);
                let mut approval = if changes { REQUEST_CHANGE } else { REQUEST }.to_string();
                // Each login is allowed for itself, and so is a cookie or token of the original.
                if let Some(id) = &item.login_id {
                    approval.push_str(&format!("@{id}"));
                }
                if composed.carries_token {
                    approval.push_str("@kept");
                }
                item.tool_id = Some(approval);
                item.tier = composed.tier();
                item.once_only = composed.effect == RequestEffect::Deletes;
                let path = self.scrub(engagement_id, composed.path());
                let title = format!("{} {path} on {}:{}", composed.method, composed.host, composed.port);
                item.title = one_line(&title, 2 * TITLE_CHARS);
                item.target = Some(composed.place());
                let address = format!("{}{}", composed.place(), composed.target);
                let decision = ScopeEnforcer::check_target(&engagement.scope, &address);
                refused = (!decision.allowed).then_some(decision.reason);
                item.request = Some(request);
            }
        }
        self.free_of_secrets(engagement_id, &item.command)?;

        if let Some(reason) = refused {
            item.state = QueueState::Blocked;
            item.note = Some(reason);
            item.finished_at = Some(item.created_at);
        } else if self.allowed(&engagement, &item).is_none() {
            item.state = QueueState::NeedsApproval;
        }
        let item = self.storage.add_queue_item(&item).map_err(failed)?;
        match item.state {
            QueueState::Blocked => {
                self.audit(&item, AuditOutcome::BlockedByScope, item.note.as_deref())
            }
            QueueState::NeedsApproval => self.show_in_plan(&item, PlanCheckStatus::NeedsApproval),
            _ => {}
        }
        self.changed(engagement_id);
        self.kick(engagement_id);
        Ok(item)
    }

    /// Finds a saved login a tool can use.
    fn login(&self, engagement_id: &str, wanted: &str) -> Result<VaultSecretMeta, String> {
        let logins = self.storage.list_vault_meta(engagement_id).map_err(failed)?;
        let usable = |login: &VaultSecretMeta| {
            matches!(login.kind, SecretKind::ApiToken | SecretKind::SessionCookie)
        };
        let Some(login) = logins
            .iter()
            .find(|login| login.id == wanted || login.label.eq_ignore_ascii_case(wanted))
        else {
            let names: Vec<&str> =
                logins.iter().filter(|l| usable(l)).map(|l| l.label.as_str()).collect();
            return Err(if names.is_empty() {
                "This engagement has no saved token or cookie that a tool could use.".into()
            } else {
                format!("There is no saved login called {wanted}. There are: {}.", names.join(", "))
            });
        };
        if !usable(login) {
            return Err(format!(
                "{} is a password, and tools can only use a token or a cookie. Save one of those in Files & logins.",
                login.label
            ));
        }
        Ok(login.clone())
    }

    /// Commands are saved and shown, so a login must not be written into one.
    fn free_of_secrets(&self, engagement_id: &str, command: &str) -> Result<(), String> {
        if let Some(stand_in) = stand_in_in(command) {
            return Err(if stand_in.starts_with("[TOKEN") {
                format!("{stand_in} is a stand-in, not the real secret. Name the saved login instead, and use $RIFT_AUTH_HEADER in the command.")
            } else {
                format!("{stand_in} is a stand-in for someone's personal data, not the real value, so a command can't use it. Use made-up data instead.")
            });
        }
        if self.scrub(engagement_id, command) != command {
            return Err(
                "This command contains a saved password or token, and commands are saved. Choose the login instead, and use $RIFT_AUTH_HEADER in the command."
                    .into(),
            );
        }
        Ok(())
    }

    /// What the agent wants to change is saved with the queue, and a stand-in isn't the value.
    fn nothing_hidden_in(&self, engagement_id: &str, request: &AgentRequest) -> Result<(), String> {
        for text in written_by_agent(request) {
            if let Some(stand_in) = stand_in_in(&text) {
                return Err(format!(
                    "{stand_in} is a stand-in, not the real value, so it can't be sent. Start from the saved request that has the real value, and only change other parts of it."
                ));
            }
            if self.scrub(engagement_id, &text) != text {
                return Err(
                    "This contains a password or token. Name the saved login in `login` instead, or start from the request that has it and set `keep_login`."
                        .into(),
                );
            }
        }
        Ok(())
    }

    /// Why this may run without asking now, or `None` when it has to ask.
    fn allowed(&self, engagement: &Engagement, item: &QueueItem) -> Option<String> {
        if item.approved {
            return Some("Allowed by you".into());
        }
        let tool_id = item.tool_id.as_deref()?;
        if item.once_only {
            return None;
        }
        let mut scope = engagement.scope.clone();
        let signs_in =
            item.login_id.is_some() || (item.request.is_some() && tool_id.contains('@'));
        if item.asked_by == AskedBy::Agent && signs_in {
            // Signing in as someone is the user's decision, however harmless the tool.
            scope.discovery_policy = TierPolicyDefault::AskFirst;
            scope.active_scan_policy = TierPolicyDefault::AskFirst;
        }
        let grants = self
            .storage
            .list_grants_for_engagement(&engagement.id)
            .map_err(|err| tracing::error!("could not read approvals: {err}"))
            .ok()?;
        match PermissionGate::evaluate_action(
            &scope,
            &grants,
            &engagement.id,
            tool_id,
            item.tier,
            false,
        ) {
            GateEvaluation::ApprovedAutomatically { reason } => Some(reason),
            GateEvaluation::NeedsUserApproval => None,
        }
    }

    // --- The user's decisions ---

    /// Answers a request for approval. `edited` replaces the command; `message` goes back to the
    /// agent when the answer is no.
    pub fn decide(
        self: &Arc<Self>,
        item_id: &str,
        decision: PermissionDecision,
        edited: Option<String>,
        message: Option<String>,
    ) -> Result<(), String> {
        let gone = || "That request was answered already.".to_string();
        let item = self.storage.get_queue_item(item_id).map_err(|_| gone())?;
        let engagement = self.storage.get_engagement(&item.engagement_id).map_err(failed)?;
        if decision == PermissionDecision::Deny {
            let message = message.map(|m| m.trim().to_string()).filter(|m| !m.is_empty());
            let now = (self.clock)();
            let denied = self
                .storage
                .change_queue_item(item_id, &[QueueState::NeedsApproval], |item| {
                    item.state = QueueState::Denied;
                    item.note = message;
                    item.finished_at = Some(now);
                })
                .map_err(failed)?
                .ok_or_else(gone)?;
            self.audit(&denied, AuditOutcome::DeniedByUser, None);
            self.show_in_plan(&denied, PlanCheckStatus::Queued);
            self.changed(&item.engagement_id);
            return Ok(());
        }

        if item.request.is_some() && decision == PermissionDecision::AllowAlwaysInScope {
            return Err("Requests of the agent can only be allowed for one engagement.".into());
        }
        let edited = edited
            .filter(|_| item.request.is_none())
            .map(|command| command.trim().to_string())
            .filter(|command| !command.is_empty() && *command != item.command);
        if let Some(command) = &edited {
            plainly_written(command)?;
            self.free_of_secrets(&item.engagement_id, command)?;
            if let Some(reason) = refused_target(&engagement, command) {
                self.audit(&item, AuditOutcome::BlockedByScope, Some(&reason));
                return Err(format!("Blocked by scope: {reason}"));
            }
        }
        let grant = PermissionGate::grant_for(
            decision,
            &item.engagement_id,
            item.tool_id.as_deref().unwrap_or_default(),
            item.tier,
            item.once_only,
        )
        .map_err(|err| err.to_string())?;
        let approved = self
            .storage
            .change_queue_item(item_id, &[QueueState::NeedsApproval], |item| {
                if let Some(command) = edited {
                    item.command = command;
                    item.edited = true;
                }
                item.approved = true;
                item.state = QueueState::Waiting;
                item.note = None;
            })
            .map_err(failed)?
            .ok_or_else(gone)?;
        self.audit(&approved, AuditOutcome::Allowed, Some("Allowed by you"));
        self.show_in_plan(&approved, PlanCheckStatus::Queued);
        if let Some(grant) = grant {
            self.storage.insert_grant(&grant).map_err(failed)?;
            self.audit(&approved, AuditOutcome::GrantCreated, None);
            self.release_allowed(&engagement);
        }
        self.changed(&item.engagement_id);
        self.kick(&item.engagement_id);
        Ok(())
    }

    /// A lasting approval also answers what already waits for the same one.
    fn release_allowed(&self, engagement: &Engagement) {
        for item in self.storage.open_queue_items(&engagement.id).unwrap_or_default() {
            if item.state == QueueState::NeedsApproval && self.allowed(engagement, &item).is_some()
            {
                let _ = self.storage.change_queue_item(
                    &item.id,
                    &[QueueState::NeedsApproval],
                    |item| item.state = QueueState::Waiting,
                );
            }
        }
    }

    /// Ends what runs, or takes out what waits.
    pub fn stop(self: &Arc<Self>, item_id: &str) -> Result<(), String> {
        let item = self.storage.get_queue_item(item_id).map_err(failed)?;
        let now = (self.clock)();
        let removed = self
            .storage
            .change_queue_item(
                item_id,
                &[QueueState::NeedsApproval, QueueState::Waiting],
                |item| {
                    item.state = QueueState::Removed;
                    item.finished_at = Some(now);
                },
            )
            .map_err(failed)?;
        match removed {
            Some(removed) => self.show_in_plan(&removed, PlanCheckStatus::Queued),
            None => {
                if let Some(running) = locked(&self.slots)
                    .get_mut(&item.engagement_id)
                    .and_then(|slot| slot.of(item_id))
                {
                    running.stop_requested = true;
                    let _ = running.signal.send(Signal::Stop);
                }
            }
        }
        self.changed(&item.engagement_id);
        self.kick(&item.engagement_id);
        Ok(())
    }

    /// Ends everything a chat has going.
    pub fn stop_thread(self: &Arc<Self>, engagement_id: &str, thread_id: &str) {
        for item in self.storage.open_queue_items(engagement_id).unwrap_or_default() {
            if item.thread_id.as_deref() == Some(thread_id) {
                if let Err(err) = self.stop(&item.id) {
                    tracing::warn!("could not stop a run: {err}");
                }
            }
        }
    }

    /// Ends everything in an engagement that is about to be deleted.
    pub fn stop_all(self: &Arc<Self>, engagement_id: &str) {
        for item in self.storage.open_queue_items(engagement_id).unwrap_or_default() {
            let _ = self.stop(&item.id);
        }
    }

    /// Lets something that waits start beside what runs now. Only the user decides that.
    pub fn run_alongside(self: &Arc<Self>, item_id: &str) -> Result<(), String> {
        let item = self
            .storage
            .change_queue_item(item_id, &[QueueState::Waiting], |item| item.alongside = true)
            .map_err(failed)?
            .ok_or("It isn't waiting anymore.")?;
        self.changed(&item.engagement_id);
        self.kick(&item.engagement_id);
        Ok(())
    }

    pub fn move_up(&self, item_id: &str) -> Result<(), String> {
        let movable = [QueueState::NeedsApproval, QueueState::Waiting];
        let item = self.storage.get_queue_item(item_id).map_err(failed)?;
        let items = self.storage.open_queue_items(&item.engagement_id).map_err(failed)?;
        let waiting: Vec<&QueueItem> =
            items.iter().filter(|i| movable.contains(&i.state)).collect();
        let at = waiting.iter().position(|i| i.id == item_id);
        if let Some(before) = at.and_then(|at| at.checked_sub(1)).map(|at| waiting[at]) {
            for (id, position) in [(item_id, before.position), (&before.id, item.position)] {
                self.storage
                    .change_queue_item(id, &movable, |item| item.position = position)
                    .map_err(failed)?;
            }
            self.changed(&item.engagement_id);
        }
        Ok(())
    }

    pub fn pause_queue(self: &Arc<Self>, engagement_id: &str, paused: bool) -> Result<(), String> {
        self.switch(engagement_id, |switches| {
            switches.queue_paused = paused;
            switches.paused_by_restart = false;
        })
    }

    pub fn pause_agent(self: &Arc<Self>, engagement_id: &str, paused: bool) -> Result<(), String> {
        self.switch(engagement_id, |switches| switches.agent_paused = paused)
    }

    /// Going on with a chat also goes on with what a restart left waiting.
    pub fn undo_restart_pause(self: &Arc<Self>, engagement_id: &str) -> Result<(), String> {
        self.switch(engagement_id, |switches| {
            if std::mem::take(&mut switches.paused_by_restart) {
                switches.queue_paused = false;
            }
        })
    }

    fn switch(
        self: &Arc<Self>,
        engagement_id: &str,
        change: impl FnOnce(&mut QueueSwitches),
    ) -> Result<(), String> {
        let mut switches = self.storage.queue_switches(engagement_id).map_err(failed)?;
        change(&mut switches);
        self.storage
            .save_queue_switches(engagement_id, &switches)
            .map_err(failed)?;
        self.changed(engagement_id);
        self.kick(engagement_id);
        Ok(())
    }

    /// Lets a scan go on that testing hours stopped: now, or as soon as they start again.
    pub fn resume_held(self: &Arc<Self>, engagement_id: &str) {
        if let Some(slot) = locked(&self.slots).get_mut(engagement_id) {
            for running in &mut slot.running {
                running.resume_when_open = true;
            }
        }
        self.look_again();
        self.changed(engagement_id);
    }

    /// The scope or the testing hours were edited.
    /// `reach` says that other traffic is let through now, which a running scan notices.
    pub fn scope_changed(self: &Arc<Self>, engagement_id: &str, reach: bool) {
        if let Some(slot) = locked(&self.slots).get_mut(engagement_id) {
            for running in &mut slot.running {
                running.scope_changed |= reach;
            }
        }
        if let Ok(engagement) = self.storage.get_engagement(engagement_id) {
            self.release_allowed(&engagement);
        }
        self.look_again();
        self.changed(engagement_id);
        self.kick(engagement_id);
    }

    // --- Looking ---

    pub fn view(&self, engagement_id: &str) -> Result<QueueView, StorageError> {
        let engagement = self.storage.get_engagement(engagement_id)?;
        let now = (self.clock)();
        let hours = &engagement.scope.testing_hours;
        let open = self.storage.open_queue_items(engagement_id)?;
        let waits = open.iter().any(|item| item.state == QueueState::Waiting);
        Ok(QueueView {
            engagement_id: engagement_id.to_string(),
            past: self.storage.past_queue_items(engagement_id, PAST_SHOWN)?,
            switches: self.storage.queue_switches(engagement_id)?,
            hold: locked(&self.holds).get(engagement_id).cloned().filter(|_| waits),
            hours_open: hours.is_open(now),
            hours_change_at: hours.next_change(now),
            resumes_by_itself: locked(&self.slots).get(engagement_id).is_some_and(|slot| {
                let mut held = slot.running.iter().filter(|running| running.held).peekable();
                held.peek().is_some() && held.all(|running| running.resume_when_open)
            }),
            open,
        })
    }

    pub fn is_agent_paused(&self, engagement_id: &str) -> bool {
        self.storage
            .queue_switches(engagement_id)
            .is_ok_and(|switches| switches.agent_paused)
    }

    /// Waits until `done` says so. It is asked after every change to any queue.
    pub async fn wait_until(&self, mut done: impl FnMut() -> bool) {
        let mut changes = self.changes.subscribe();
        while !done() {
            if changes.changed().await.is_err() {
                return;
            }
        }
    }

    // --- Running ---

    /// Makes sure someone looks at this engagement's queue.
    pub fn kick(self: &Arc<Self>, engagement_id: &str) {
        {
            let mut slots = locked(&self.slots);
            let slot = slots.entry(engagement_id.to_string()).or_default();
            if std::mem::replace(&mut slot.is_looked_at, true) {
                slot.again = true;
                return;
            }
        }
        let queue = self.clone();
        let engagement_id = engagement_id.to_string();
        self.tasks.spawn(async move { queue.work(&engagement_id).await });
    }

    /// Starts what may start, until nothing else can.
    async fn work(self: &Arc<Self>, engagement_id: &str) {
        loop {
            if let Some((engagement, item, signal)) = self.next(engagement_id).await {
                let queue = self.clone();
                self.tasks.spawn(async move {
                    queue.run(&engagement, &item, signal).await;
                    queue.take_running(&engagement.id, &item.id);
                    // Its place is free.
                    queue.kick(&engagement.id);
                });
                continue;
            }
            let mut slots = locked(&self.slots);
            let Some(slot) = slots.get_mut(engagement_id) else { return };
            if std::mem::take(&mut slot.again) {
                continue;
            }
            slot.is_looked_at = false;
            if slot.running.is_empty() {
                slots.remove(engagement_id);
            }
            return;
        }
    }

    /// Takes the next item that may start right now.
    async fn next(
        &self,
        engagement_id: &str,
    ) -> Option<(Engagement, QueueItem, watch::Receiver<Signal>)> {
        let mut passed_over = HashSet::new();
        loop {
            let switches = self.storage.queue_switches(engagement_id).ok()?;
            if switches.queue_paused {
                return None;
            }
            let engagement = self.storage.get_engagement(engagement_id).ok()?;
            let is_free = locked(&self.slots)
                .get(engagement_id)
                .is_none_or(|slot| slot.running.iter().all(|running| running.is_request));
            let item = self
                .storage
                .open_queue_items(engagement_id)
                .ok()?
                .into_iter()
                .find(|item| {
                    item.state == QueueState::Waiting
                        && (is_free || item.alongside || item.request.is_some())
                        && !passed_over.contains(&item.id)
                        && !(switches.agent_paused && item.asked_by == AskedBy::Agent)
                })?;

            let refused_tool = match (&item.tool_id, &item.target) {
                (Some(tool), Some(target)) => {
                    self.skills.refused_target(tool, target, &engagement.scope)
                }
                _ => None,
            };
            // What a tool's command contains was checked piece by piece when it was built.
            let typed = item.request.is_none() && (item.tool_id.is_none() || item.edited);
            let refused = refused_tool.or_else(|| {
                typed.then(|| refused_target(&engagement, &item.command)).flatten()
            });
            if let Some(reason) = refused {
                self.audit(&item, AuditOutcome::BlockedByScope, Some(&reason));
                self.end(&item, QueueState::Blocked, Some(reason));
                continue;
            }
            let Some(allowed) = self.allowed(&engagement, &item) else {
                let _ = self
                    .storage
                    .change_queue_item(&item.id, &[QueueState::Waiting], |item| {
                        item.state = QueueState::NeedsApproval;
                    });
                self.show_in_plan(&item, PlanCheckStatus::NeedsApproval);
                self.changed(engagement_id);
                continue;
            };
            if !engagement.scope.testing_hours.is_open((self.clock)()) {
                self.hold(engagement_id, Some(Hold::TestingHours));
                return None;
            }
            if let Err(hold) = self.runner.ready(&engagement).await {
                self.hold(engagement_id, Some(hold));
                return None;
            }
            self.hold(engagement_id, None);

            // Checking the container took a moment. Anything the user changed meanwhile counts.
            let now = self.storage.get_engagement(engagement_id).ok()?;
            let paused = self.storage.queue_switches(engagement_id).ok()?;
            if now.scope != engagement.scope || paused != switches {
                continue;
            }
            let (signal, follow) = watch::channel(Signal::Run);
            let lane = {
                let mut slots = locked(&self.slots);
                let slot = slots.entry(engagement_id.to_string()).or_default();
                let is_taken = |lane: &u8| {
                    slot.running.iter().any(|running| !running.is_request && running.lane == *lane)
                };
                let lane = (0..=u8::MAX).find(|lane| !is_taken(lane)).unwrap_or_default();
                slot.running.push(Running {
                    item_id: item.id.clone(),
                    lane,
                    is_request: item.request.is_some(),
                    signal,
                    stop_requested: false,
                    scope_changed: false,
                    held: false,
                    resume_when_open: false,
                    waits_for_target: false,
                    anyway: false,
                });
                lane
            };
            let started = (self.clock)();
            let claimed =
                self.storage
                    .change_queue_item(&item.id, &[QueueState::Waiting], |item| {
                        item.state = QueueState::Running;
                        item.lane = lane;
                        item.started_at = Some(started);
                    });
            match claimed {
                Ok(Some(item)) => {
                    if !item.approved {
                        self.audit(&item, AuditOutcome::Allowed, Some(&allowed));
                    }
                    self.show_in_plan(&item, PlanCheckStatus::Running);
                    self.changed(engagement_id);
                    return Some((engagement, item, follow));
                }
                // It was removed at the last moment.
                _ => {
                    self.take_running(engagement_id, &item.id);
                    passed_over.insert(item.id);
                }
            }
        }
    }

    /// Lets a run go on although its target didn't answer.
    pub fn resume_held_by_target(
        self: &Arc<Self>,
        item_id: &str,
        dont_hold_again: bool,
    ) -> Result<(), String> {
        let item = self.storage.get_queue_item(item_id).map_err(failed)?;
        self.with_running(&item, |running| {
            running.waits_for_target = false;
            running.anyway |= dont_hold_again;
        });
        Ok(())
    }

    /// Changes what holds a run, and shows the state it gets by that.
    fn with_running(&self, item: &QueueItem, change: impl FnOnce(&mut Running)) {
        let state = {
            let mut slots = locked(&self.slots);
            let running = slots.get_mut(&item.engagement_id).and_then(|slot| slot.of(&item.id));
            let Some(running) = running else { return };
            change(running);
            running.follow()
        };
        self.change_active(&item.id, |item| {
            item.state = state;
            if state == QueueState::Running {
                item.note = None;
            }
        });
        self.changed(&item.engagement_id);
    }

    fn change_active(&self, item_id: &str, change: impl FnOnce(&mut QueueItem)) {
        if let Err(err) = self.storage.change_queue_item(item_id, &QueueState::ACTIVE, change) {
            tracing::error!("could not save what a run is doing: {err}");
        }
    }

    /// Follows what a run tells. Returns whether it should end.
    fn heard(&self, item: &QueueItem, news: News) -> bool {
        match news {
            News::Requests(count) => {
                self.change_active(&item.id, |item| item.requests = Some(count));
                self.changed(&item.engagement_id);
            }
            News::Trouble(trouble) => {
                let words = trouble.in_words();
                tracing::info!("a run is held: its target gives {:?}", trouble.cause);
                self.change_active(&item.id, |item| {
                    item.troubles.push(trouble);
                    item.note = Some(words);
                });
                self.with_running(item, |running| running.waits_for_target = true);
            }
            News::Back => {
                self.change_active(&item.id, |item| {
                    if let Some(trouble) = item.troubles.last_mut() {
                        trouble.came_back = true;
                    }
                });
                self.with_running(item, |running| running.waits_for_target = false);
            }
            // The agent can look into it, instead of waiting for someone to come back.
            News::GaveUp => return item.asked_by == AskedBy::Agent,
        }
        false
    }

    async fn run(
        &self,
        engagement: &Engagement,
        item: &QueueItem,
        signal: watch::Receiver<Signal>,
    ) {
        if let Some(request) = &item.request {
            return self.send(engagement, item, request, signal).await;
        }
        let since = Instant::now();
        let mut gave_up = false;
        let mut timed_out = false;
        let ran = match self.job(item) {
            Ok(job) => {
                let (tell, mut news) = mpsc::unbounded_channel();
                let mut run = AssertUnwindSafe(self.runner.run(engagement, item, job, signal, tell))
                    .catch_unwind();
                let limit = async {
                    match item.stop_after_seconds {
                        Some(seconds) => tokio::time::sleep(Duration::from_secs(seconds)).await,
                        None => std::future::pending().await,
                    }
                };
                tokio::pin!(limit);
                let first = loop {
                    tokio::select! {
                        ran = &mut run => break Some(ran),
                        () = &mut limit => {
                            timed_out = true;
                            break None;
                        }
                        Some(news) = news.recv() => {
                            if self.heard(item, news) {
                                gave_up = true;
                                break None;
                            }
                        }
                    }
                };
                let ran = match first {
                    Some(ran) => ran,
                    None => {
                        if let Some(running) = locked(&self.slots)
                            .get_mut(&engagement.id)
                            .and_then(|slot| slot.of(&item.id))
                        {
                            let _ = running.signal.send(Signal::Stop);
                        }
                        run.await
                    }
                };
                // What it told while it was ending.
                while let Ok(news) = news.try_recv() {
                    match news {
                        News::Requests(count) => {
                            self.change_active(&item.id, |item| item.requests = Some(count));
                        }
                        News::Trouble(trouble) => {
                            self.change_active(&item.id, |item| item.troubles.push(trouble));
                        }
                        News::Back | News::GaveUp => {}
                    }
                }
                ran.unwrap_or_else(|_| Ran {
                    broke_off: Some("Something went wrong in Rift.".into()),
                    ..Ran::default()
                })
            }
            Err(reason) => {
                self.end(item, QueueState::Failed, Some(reason));
                return;
            }
        };
        let (stop_requested, scope_changed) = locked(&self.slots)
            .get_mut(&engagement.id)
            .and_then(|slot| slot.of(&item.id))
            .map(|running| (running.stop_requested, running.scope_changed))
            .unwrap_or_default();
        let how = How {
            stopped: timed_out || gave_up || stop_requested,
            timed_out,
            gave_up,
            scope_changed,
            took: since.elapsed(),
        };
        self.save(engagement, item, ran, how);
    }

    /// Sends a single request of the agent, and saves how it went.
    async fn send(
        &self,
        engagement: &Engagement,
        item: &QueueItem,
        request: &AgentRequest,
        mut signal: watch::Receiver<Signal>,
    ) {
        let login = match self.login_header(item) {
            Ok(login) => login,
            Err(reason) => return self.end(item, QueueState::Failed, Some(reason)),
        };
        let stopped = async {
            while *signal.borrow_and_update() != Signal::Stop {
                if signal.changed().await.is_err() {
                    std::future::pending::<()>().await;
                }
            }
        };
        let sending =
            AssertUnwindSafe(self.runner.send(engagement, item, request, login)).catch_unwind();
        let sent = tokio::select! {
            sent = sending => {
                Some(sent.unwrap_or_else(|_| Err("Something went wrong in Rift.".into())))
            }
            () = stopped => None,
        };
        let sent_as = sent.as_ref().and_then(|sent| sent.as_ref().ok()).map(|row| row.id);
        let (state, note, result) = match sent {
            Some(Ok(row)) => sent_as_told(item, &row),
            Some(Err(reason)) => {
                let result = RunResult {
                    outcome: RunOutcome::CouldntCheck,
                    summary: format!("{}: {reason}", item.title),
                    text: format!("{}: {reason}", item.title),
                };
                (QueueState::Failed, Some(reason), Some(result))
            }
            None => {
                let result = RunResult {
                    outcome: RunOutcome::Incomplete,
                    summary: format!("{}: stopped", item.title),
                    text: "It was stopped. It may have reached the target already.".into(),
                };
                (QueueState::Stopped, Some("It was stopped.".into()), Some(result))
            }
        };
        if state == QueueState::Blocked {
            self.audit(item, AuditOutcome::BlockedByScope, note.as_deref());
        }
        let now = (self.clock)();
        self.change_active(&item.id, |item| {
            item.state = state;
            item.note = note;
            item.result = result;
            item.sent_as = sent_as;
            item.requests = sent_as.map(|_| 1);
            item.finished_at = Some(now);
        });
        // One answer rarely settles a step, so the agent says when it is done.
        self.show_in_plan(item, PlanCheckStatus::Queued);
        self.changed(&item.engagement_id);
    }

    /// The header of the login something signs in with.
    fn login_header(&self, item: &QueueItem) -> Result<Option<LoginHeader>, String> {
        let Some(login_id) = &item.login_id else { return Ok(None) };
        let login = self
            .storage
            .list_vault_meta(&item.engagement_id)
            .map_err(failed)?
            .into_iter()
            .find(|login| &login.id == login_id)
            .ok_or("Its saved login was deleted.")?;
        let secret = self.vault.get_secret(login_id).map_err(|err| {
            tracing::error!("reading a login for a run failed: {err}");
            "Its saved login is locked. Your computer's key store has to allow it.".to_string()
        })?;
        let header = LoginHeader::new(&login, &secret)?;
        self.audit(item, AuditOutcome::SecretAccessed, Some(&login.label));
        Ok(Some(header))
    }

    fn job(&self, item: &QueueItem) -> Result<Job, String> {
        let mut env = Vec::new();
        if let Some(header) = self.login_header(item)? {
            env.push((LOGIN_HEADER_VAR.to_string(), header.line().to_string()));
        }
        let tool = item.tool_id.as_deref().and_then(|id| self.skills.get(id));
        Ok(Job {
            command: item.command.clone(),
            env,
            usage: SlotUse {
                watched: true,
                patience_secs: tool.map(|_| TOOL_PATIENCE_SECS),
                looks_at_certificates: tool.is_some_and(|tool| tool.looks_at_certificates),
            },
        })
    }

    /// Saves what a run showed and found.
    fn save(&self, engagement: &Engagement, item: &QueueItem, ran: Ran, how: How) {
        let shown = self.scrub(&item.engagement_id, &terminal_text(&ran.output));
        let origin = match item.asked_by {
            AskedBy::User => TerminalBlockOrigin::Dispatch,
            AskedBy::Agent => TerminalBlockOrigin::Agent,
        };
        let block = TerminalCommandBlock {
            id: item.id.clone(),
            session_id: format!("runs-{}", engagement.id),
            engagement_id: engagement.id.clone(),
            origin,
            tool_id: item.tool_id.clone(),
            command: item.command.clone(),
            cwd: engagement.workspace_dir(),
            output_scrubbed: clipped(&shown),
            exit_code: ran.exit_code,
            duration_ms: Some(how.took.as_millis() as u64),
            started_at: item.started_at.unwrap_or(item.created_at),
            finished_at: Some((self.clock)()),
        };
        let session = TerminalSessionRecord {
            id: block.session_id.clone(),
            engagement_id: engagement.id.clone(),
            title: RUNS_TITLE.into(),
            created_at: engagement.created_at,
            closed_at: None,
        };
        // Fails when it is there already.
        let _ = self.storage.create_terminal_session(&session);
        if let Err(err) = self.storage.upsert_terminal_block(&block) {
            tracing::error!("could not save the output of a run: {err}");
        }

        let personal = self.privacy.personal(engagement);
        let (state, note, result) = self.result(item, &ran, &how, &shown, personal.as_ref());
        let went_well = state == QueueState::Finished
            && !matches!(result.outcome, RunOutcome::CouldntCheck | RunOutcome::Incomplete);
        let now = (self.clock)();
        let saved = self.storage.change_queue_item(
            &item.id,
            &QueueState::ACTIVE,
            |item| {
                item.state = state;
                item.note = note;
                item.result = Some(result);
                item.finished_at = Some(now);
            },
        );
        if let Err(err) = saved {
            tracing::error!("could not save the end of a run: {err}");
        }
        self.show_in_plan(
            item,
            if went_well {
                PlanCheckStatus::Done
            } else {
                PlanCheckStatus::Queued
            },
        );
        self.changed(&item.engagement_id);
    }

    fn result(
        &self,
        item: &QueueItem,
        ran: &Ran,
        how: &How,
        shown: &str,
        personal: Option<&PersonalData>,
    ) -> (QueueState, Option<String>, RunResult) {
        // Before anything is cut: half an address isn't recognized as one anymore.
        let hide = |text: &str| personal.map_or_else(|| text.to_string(), |p| p.hide(text));
        let mut notes: Vec<String> = Vec::new();
        if let Some(reason) = &ran.broke_off {
            notes.push(format!("It broke off: {reason}"));
        }
        if how.timed_out {
            let limit = item.stop_after_seconds.unwrap_or_default();
            notes.push(format!("It was stopped after {limit} s, as asked."));
        } else if how.gave_up {
            // What the user or the agent needs to know is in the last of them.
        } else if how.stopped {
            notes.push("You stopped it.".into());
        }
        if how.scope_changed {
            notes.push("The scope changed while it ran, so some of it may have been blocked.".into());
        }
        if !ran.results_complete && ran.broke_off.is_none() {
            notes.push("Its results were too large to read completely.".into());
        }
        // What it noticed on the way was saved while it ran.
        let troubles = self.storage.get_queue_item(&item.id).map(|item| item.troubles);
        let troubles = troubles.unwrap_or_default();
        if let Some(trouble) = troubles.last() {
            notes.push(if how.gave_up {
                trouble.in_words()
            } else {
                "Its target didn't answer for a while, so some of it may be missing.".into()
            });
        }
        if ran.unanswered > 0 {
            notes.push(format!("{} got no answer.", plural(ran.unanswered as usize, "request")));
        }
        if ran.unreadable > 0 {
            notes.push(format!(
                "{} not sent, because Rift can only pass on what it can read. HTTP lists {}.",
                if ran.unreadable == 1 {
                    "1 request was".into()
                } else {
                    format!("{} requests were", ran.unreadable)
                },
                if ran.unreadable == 1 { "it" } else { "them" }
            ));
        }
        // Why what it says about ports can't be trusted.
        notes.extend(item.warning.clone());
        let ended_early = how.stopped
            || how.scope_changed
            || !ran.results_complete
            || !troubles.is_empty();
        let took = lasted(how.took);
        let ended = match ran.exit_code {
            Some(code) => format!("exit code {code}"),
            None => "no exit code".into(),
        };
        let more = format!("read_command_output with id {} has everything it printed.", item.id);

        let skill = item.tool_id.as_deref().and_then(|id| self.skills.get(id));
        let (outcome, summary, body) = match skill {
            Some(skill) => {
                let results = String::from_utf8_lossy(&ran.results);
                let reading = read_run(
                    &item.engagement_id,
                    skill.output_format,
                    ran.exit_code,
                    &results,
                    shown,
                    ended_early || ran.broke_off.is_some(),
                );
                let mut reading = reading;
                // Without a single answer, finding nothing says nothing.
                if reading.outcome == RunOutcome::NothingFound
                    && ran.answered == 0
                    && ran.unanswered > 0
                {
                    reading.outcome = RunOutcome::CouldntCheck;
                }
                let (new, known) = self.keep(&item.engagement_id, &reading.assets);
                let found = found_line(&new, known);
                let headline = match reading.outcome {
                    RunOutcome::Found | RunOutcome::Done => found.clone(),
                    RunOutcome::NothingFound => "nothing found".into(),
                    RunOutcome::CouldntCheck => "couldn't check".into(),
                    RunOutcome::Incomplete => format!("incomplete, {found}"),
                };
                let first_note = reading.note.clone().or_else(|| notes.first().cloned());
                let body = format!(
                    "{}\n{found}.{}",
                    match reading.outcome {
                        RunOutcome::Found | RunOutcome::Done => "It found something.",
                        RunOutcome::NothingFound => "It looked and found nothing.",
                        RunOutcome::CouldntCheck =>
                            "It couldn't check. This says nothing about the target.",
                        RunOutcome::Incomplete =>
                            "It didn't finish, so what it didn't find may still be there.",
                    },
                    new_things(&new, &hide)
                );
                notes.extend(reading.note);
                let summary = match (reading.outcome, first_note) {
                    (RunOutcome::Found, _) | (_, None) => {
                        format!("{}: {headline}, {took}", skill.name)
                    }
                    (_, Some(note)) => format!("{}: {headline}. {note}", skill.name),
                };
                (reading.outcome, summary, body)
            }
            None => {
                let outcome = if ended_early || ran.broke_off.is_some() {
                    RunOutcome::Incomplete
                } else {
                    RunOutcome::Done
                };
                let (page, left) = page_of(&hide(shown), 1);
                let body = if page.is_empty() {
                    "It printed nothing.".into()
                } else {
                    format!("{}{left}", wrap("terminal", &page))
                };
                let summary = format!("{} · {ended}, {took}", one_line(&item.command, TITLE_CHARS));
                (outcome, summary, body)
            }
        };
        let state = if ran.broke_off.is_some() {
            QueueState::Interrupted
        } else if how.stopped {
            QueueState::Stopped
        } else if skill.is_some() && outcome == RunOutcome::CouldntCheck {
            QueueState::Failed
        } else {
            QueueState::Finished
        };
        let note = (!notes.is_empty()).then(|| notes.join(" "));
        let text = [
            Some(format!("Ran: {}\n({ended}, {took})", item.command)),
            note.clone(),
            Some(body),
            Some(more),
        ]
        .into_iter()
        .flatten()
        .collect::<Vec<_>>()
        .join("\n");
        let result = RunResult {
            outcome,
            summary: self.scrub(&item.engagement_id, &one_line(&summary, 300)),
            text: hide(&self.scrub(&item.engagement_id, &text)),
        };
        (state, note, result)
    }

    /// Saves what was found. Returns what is new, and how much was known already.
    fn keep(&self, engagement_id: &str, found: &[Asset]) -> (Vec<Asset>, usize) {
        let mut seen: HashSet<(String, String)> = self
            .storage
            .list_assets(engagement_id, None)
            .unwrap_or_default()
            .into_iter()
            .map(|asset| (kind_name(asset.kind).to_string(), asset.name))
            .collect();
        let before = seen.len();
        let mut again = HashSet::new();
        let mut new = Vec::new();
        for asset in found {
            let key = (kind_name(asset.kind).to_string(), asset.name.clone());
            if seen.insert(key.clone()) {
                new.push(asset.clone());
            } else if !new.iter().any(|n: &Asset| n.kind == asset.kind && n.name == asset.name) {
                again.insert(key);
            }
        }
        debug_assert_eq!(before + new.len(), seen.len());
        if let Err(err) = self.storage.upsert_assets_batch(found) {
            tracing::error!("could not save what a run found: {err}");
        }
        (new, again.len())
    }

    // --- Testing hours and the container ---

    /// Holds scans when testing hours end, lets them go on when they start, and looks again at
    /// whatever is waiting for that or for the container.
    fn look_again(self: &Arc<Self>) {
        let now = (self.clock)();
        let running: Vec<String> = locked(&self.slots)
            .iter()
            .filter(|(_, slot)| !slot.running.is_empty())
            .map(|(id, _)| id.clone())
            .collect();
        for engagement_id in running {
            let Ok(engagement) = self.storage.get_engagement(&engagement_id) else {
                continue;
            };
            let open = engagement.scope.testing_hours.is_open(now);
            let mut changes = Vec::new();
            if let Some(slot) = locked(&self.slots).get_mut(&engagement_id) {
                for running in slot.running.iter_mut().filter(|r| !r.stop_requested) {
                    if !open && !running.held {
                        running.held = true;
                        running.resume_when_open = false;
                    } else if open && running.held && running.resume_when_open {
                        running.held = false;
                    } else {
                        continue;
                    }
                    changes.push((running.item_id.clone(), running.follow()));
                }
            }
            for (item_id, state) in &changes {
                self.change_active(item_id, |item| item.state = *state);
            }
            if !changes.is_empty() {
                self.changed(&engagement_id);
            }
        }
        let held: Vec<String> = locked(&self.holds).keys().cloned().collect();
        for engagement_id in held {
            self.kick(&engagement_id);
        }
    }

    fn hold(&self, engagement_id: &str, hold: Option<Hold>) {
        let before = {
            let mut holds = locked(&self.holds);
            match &hold {
                Some(hold) => holds.insert(engagement_id.to_string(), hold.clone()),
                None => holds.remove(engagement_id),
            }
        };
        if before != hold {
            self.changed(engagement_id);
        }
    }

    // --- Small things ---

    fn take_running(&self, engagement_id: &str, item_id: &str) {
        if let Some(slot) = locked(&self.slots).get_mut(engagement_id) {
            slot.running.retain(|running| running.item_id != item_id);
        }
    }

    fn end(&self, item: &QueueItem, state: QueueState, note: Option<String>) {
        let now = (self.clock)();
        let changed = self.storage.change_queue_item(&item.id, &[item.state, QueueState::Running], |item| {
            item.state = state;
            item.note = note;
            item.finished_at = Some(now);
        });
        if let Err(err) = changed {
            tracing::error!("could not save the end of a queue item: {err}");
        }
        self.show_in_plan(item, PlanCheckStatus::Queued);
        self.changed(&item.engagement_id);
    }

    fn changed(&self, engagement_id: &str) {
        self.changes.send_modify(|version| *version += 1);
        if let Some(listener) = self.listener.get() {
            listener(engagement_id);
        }
    }

    fn show_in_plan(&self, item: &QueueItem, status: PlanCheckStatus) {
        let Some(step) = &item.plan_check_id else { return };
        let ran = self
            .storage
            .get_terminal_block(&item.engagement_id, &item.id)
            .is_ok();
        let result = self.storage.link_plan_check_block(
            &item.engagement_id,
            step,
            ran.then_some(item.id.as_str()),
            status,
            item.asked_by,
        );
        if let Err(err) = result {
            tracing::warn!("could not show a run in the plan: {err}");
        }
    }

    fn scrub(&self, engagement_id: &str, text: &str) -> String {
        let known = self
            .vault
            .list_secret_values_for_scrubber(Some(engagement_id))
            .unwrap_or_default();
        BaseSecretScrubber::new(&known).scrub(text)
    }

    fn audit(&self, item: &QueueItem, outcome: AuditOutcome, detail: Option<&str>) {
        let detail = match detail {
            Some(detail) => format!("{}: {detail}", item.title),
            None => item.title.clone(),
        };
        let entry = AuditEntry {
            id: Uuid::new_v4().to_string(),
            engagement_id: item.engagement_id.clone(),
            outcome,
            tool_id: item.tool_id.clone(),
            target: item.target.as_ref().map(|t| self.scrub(&item.engagement_id, t)),
            detail: self.scrub(&item.engagement_id, &detail),
            created_at: Utc::now(),
        };
        if let Err(err) = self.storage.append_audit_entry(&entry) {
            tracing::error!("failed writing audit entry: {err}");
        }
    }
}

/// How sending a request ended, for the user and the agent. What came back isn't in it: that is
/// kept sealed, and read from there.
fn sent_as_told(
    item: &QueueItem,
    row: &HttpRow,
) -> (QueueState, Option<String>, Option<RunResult>) {
    let note = row.note.clone();
    let why = note.as_deref().unwrap_or("no reason is known.");
    let (state, outcome, text) = match row.outcome {
        HttpOutcome::Answered => {
            let status = row.status.map_or("an answer that isn't HTTP".into(), |s| s.to_string());
            let text = format!("{status}, {}, {} ms", plural(row.size as usize, "byte"), row.took_ms);
            (QueueState::Finished, RunOutcome::Done, text)
        }
        HttpOutcome::Blocked => return (QueueState::Blocked, note, None),
        HttpOutcome::NoAnswer => {
            let text = format!("no answer. {why} This says nothing about what is there.");
            (QueueState::Failed, RunOutcome::CouldntCheck, text)
        }
        HttpOutcome::OutsideHours | HttpOutcome::NotSent => {
            (QueueState::Failed, RunOutcome::CouldntCheck, format!("not sent. {why}"))
        }
    };
    let line = format!("{}: {text} (#{})", item.title, row.id);
    (state, note, Some(RunResult { outcome, summary: line.clone(), text: line }))
}

struct How {
    stopped: bool,
    timed_out: bool,
    /// Its target didn't come back.
    gave_up: bool,
    scope_changed: bool,
    took: Duration,
}

/// What the agent is told about something that is over, and whether it went wrong.
pub fn told_to_agent(item: &QueueItem) -> (String, bool) {
    let note = item.note.as_deref();
    let text = match item.state {
        QueueState::Denied => match note {
            Some(note) => format!("The person said no, and wrote: {note}"),
            None => "The person said no. Don't ask for the same thing again; choose another way or ask them what they prefer.".into(),
        },
        QueueState::Blocked => format!(
            "Blocked by scope, so nothing was sent: {}",
            note.unwrap_or("it isn't allowed.")
        ),
        QueueState::Removed => "It was taken out of the queue and didn't run.".into(),
        QueueState::Interrupted if item.result.is_none() => format!(
            "{} It may have partly run, so look at what is saved before running it again.",
            note.unwrap_or("It was interrupted.")
        ),
        _ => match (&item.result, note) {
            (Some(result), _) => return (result.text.clone(), item.state == QueueState::Failed),
            (None, Some(note)) => format!("It didn't run. {note}"),
            (None, None) => "It didn't run.".into(),
        },
    };
    (text, true)
}

/// One line about something that is over, for the chat.
pub fn told_to_user(item: &QueueItem) -> String {
    let ending = match item.state {
        QueueState::Denied => "you said no".to_string(),
        QueueState::Blocked => format!(
            "blocked by scope. {}",
            item.note.as_deref().unwrap_or_default()
        ),
        QueueState::Removed => "taken out of the queue".into(),
        _ => match (&item.result, &item.note) {
            (Some(result), _) => return result.summary.clone(),
            (None, Some(note)) => note.clone(),
            (None, None) => "didn't run".into(),
        },
    };
    format!("{}: {}", item.title, ending.trim_end())
}

/// What the user reads has to be what runs. Some characters are invisible or change the order in
/// which text is shown.
fn plainly_written(command: &str) -> Result<(), String> {
    let hidden = |c: char| {
        (c.is_control() && !matches!(c, '\n' | '\t'))
            || matches!(c, '\u{200b}'..='\u{200f}' | '\u{202a}'..='\u{202e}' | '\u{2060}'..='\u{2069}' | '\u{feff}')
    };
    if command.contains(hidden) {
        return Err("This command contains invisible characters. Write it without them.".into());
    }
    Ok(())
}

const FALSE_PORTS: &str = "This looks like it tries ports. In a command every port looks open, \
     because Rift's Gateway accepts each connection first. The Nmap tool tells them apart.";

/// Whether a command uses a program that is there to find open ports.
fn tries_ports(command: &str) -> bool {
    let finders = ["nmap", "nc", "ncat", "netcat", "masscan", "rustscan", "naabu", "zmap"];
    command
        .split(|c: char| c.is_whitespace() || matches!(c, ';' | '|' | '&' | '(' | ')' | '`'))
        .any(|word| finders.contains(&word.rsplit('/').next().unwrap_or(word)))
}

/// Why a command may not run: something in it is outside the scope.
fn refused_target(engagement: &Engagement, command: &str) -> Option<String> {
    extract_command_targets(command).into_iter().find_map(|target| {
        let decision = ScopeEnforcer::check_target(&engagement.scope, &target);
        // Tools split `host:port`, so the host alone is fine when some port of it is.
        let host_only = !target.contains(['/', ':'])
            && ScopeEnforcer::check_dns_host(&engagement.scope, &target);
        (!decision.allowed && !host_only).then_some(decision.reason)
    })
}

fn failed(err: StorageError) -> String {
    tracing::error!("queue storage error: {err}");
    "Rift couldn't read or save its queue.".to_string()
}

fn clipped(text: &str) -> String {
    if text.len() <= STORED_OUTPUT_BYTES {
        return text.to_string();
    }
    let mut end = STORED_OUTPUT_BYTES;
    while !text.is_char_boundary(end) {
        end -= 1;
    }
    format!("{}\n[The rest was not saved.]", &text[..end])
}

fn found_line(new: &[Asset], known: usize) -> String {
    let count = |name: &str| new.iter().filter(|a| kind_name(a.kind) == name).count();
    let mut parts: Vec<String> = ["host", "service", "endpoint"]
        .into_iter()
        .map(|name| (count(name), name))
        .filter(|(count, _)| *count > 0)
        .map(|(count, name)| plural(count, &format!("new {name}")))
        .collect();
    if parts.is_empty() {
        parts.push("nothing new".into());
    }
    if known > 0 {
        parts.push(format!("{known} known already"));
    }
    parts.join(", ")
}

fn new_things(new: &[Asset], hide: &dyn Fn(&str) -> String) -> String {
    if new.is_empty() {
        return String::new();
    }
    let lines: Vec<String> = new
        .iter()
        .take(NEW_THINGS_TOLD)
        .map(|asset| {
            let facts = one_line(&hide(&asset_facts(asset)), 300);
            let name = one_line(&hide(&asset.name), 500);
            format!("{} | {name} | {facts}", kind_name(asset.kind))
        })
        .collect();
    let left = new.len().saturating_sub(NEW_THINGS_TOLD);
    let more = if left > 0 {
        format!("\n{left} more. list_assets shows them.")
    } else {
        String::new()
    };
    format!("\n{}{more}", wrap("found", &lines.join("\n")))
}

fn lasted(took: Duration) -> String {
    let seconds = took.as_secs();
    match seconds {
        0 => "under 1 s".into(),
        1..=59 => format!("{seconds} s"),
        60..=3599 => format!("{} min", seconds.div_ceil(60)),
        _ => format!("{} h {} min", seconds / 3600, seconds % 3600 / 60),
    }
}
