//! What may start, when, and what happens to it.

mod common;

use std::sync::atomic::Ordering;
use std::sync::Arc;

use chrono::{Timelike, Utc};
use common::*;
use core_domain::{
    AskedBy, Engagement, PermissionDecision, QueueItem, QueueState, RunOutcome, SecretKind,
    TestingHours, Trouble, TroubleCause, VaultSecretMeta,
};
use core_orchestrator::{Ask, Hold, News, Queue, Signal, What};
use core_security::{EncryptedVault, InMemoryMasterKeyProvider};
use core_storage::Storage;

struct Bench {
    queue: Arc<Queue>,
    runner: Arc<PretendRunner>,
    storage: Arc<Storage>,
    vault: Arc<EncryptedVault>,
    clock: Clock,
    engagement: Engagement,
    dir: std::path::PathBuf,
}

impl Drop for Bench {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.dir);
    }
}

fn bench() -> Bench {
    let dir = std::env::temp_dir().join(format!("rift-queue-{}", uuid::Uuid::new_v4()));
    let key = Box::new(InMemoryMasterKeyProvider::random());
    let vault = Arc::new(EncryptedVault::open(dir.join("vault.enc"), key).unwrap());
    let storage = Arc::new(Storage::open_in_memory().unwrap());
    let engagement = engagement("Acme");
    storage.create_engagement(&engagement).unwrap();
    let runner = Arc::new(PretendRunner::default());
    let clock = Clock::default();
    let queue = queue(storage.clone(), vault.clone(), runner.clone(), clock.clone());
    Bench {
        queue,
        runner,
        storage,
        vault,
        clock,
        engagement,
        dir,
    }
}

fn tool(tool_id: &str, target: &str) -> What {
    What::Tool {
        tool_id: tool_id.into(),
        target: target.into(),
        options: Default::default(),
    }
}

impl Bench {
    fn ask(&self, what: What) -> QueueItem {
        self.queue.submit(&self.engagement.id, Ask::by_user(what)).unwrap()
    }

    fn agent(&self, call: &str, what: What, login: Option<&str>) -> Result<QueueItem, String> {
        self.queue.submit(
            &self.engagement.id,
            Ask {
                asked_by: AskedBy::Agent,
                call: Some(("thread".into(), "turn".into(), call.into())),
                login: login.map(str::to_string),
                ..Ask::by_user(what)
            },
        )
    }

    fn item(&self, id: &str) -> QueueItem {
        self.storage.get_queue_item(id).unwrap()
    }

    async fn becomes(&self, item: &QueueItem, state: QueueState) {
        until(&format!("{} becomes {state:?}", item.title), || {
            self.item(&item.id).state == state
        })
        .await;
    }

    fn change_scope(&mut self, change: impl FnOnce(&mut core_domain::ScopePolicy)) {
        change(&mut self.engagement.scope);
        self.storage
            .update_engagement_scope(
                &self.engagement.id,
                &self.engagement.scope,
                self.engagement.container_mode,
            )
            .unwrap();
        self.queue.scope_changed(&self.engagement.id, true);
    }

    fn allow(&self, item: &QueueItem, decision: PermissionDecision) -> Result<(), String> {
        self.queue.decide(&item.id, decision, None, None)
    }
}

#[tokio::test]
async fn nothing_runs_without_scope_and_approval() {
    let bench = bench();
    let outside = bench.ask(tool("httpx", "evil.example"));
    assert_eq!(outside.state, QueueState::Blocked);
    let sneaky = bench.ask(What::Command("curl app.acme.test; curl http://evil.example".into()));
    assert_eq!(sneaky.state, QueueState::Blocked);

    let scan = bench.ask(tool("nuclei", "app.acme.test"));
    assert_eq!(scan.state, QueueState::NeedsApproval);
    let command = bench.ask(What::Command("curl -i http://app.acme.test/".into()));
    assert_eq!(command.state, QueueState::NeedsApproval);
    // One approval for "any command" would cover everything.
    assert!(bench.allow(&command, PermissionDecision::AllowInEngagement).is_err());

    // An edit can't lead outside.
    let edited = bench.queue.decide(
        &command.id,
        PermissionDecision::AllowOnce,
        Some("curl http://evil.example".into()),
        None,
    );
    assert!(edited.is_err());
    let denied = Some("Use the login page".to_string());
    bench.queue.decide(&command.id, PermissionDecision::Deny, None, denied).unwrap();
    assert_eq!(bench.item(&command.id).note.as_deref(), Some("Use the login page"));
    assert!(bench.runner.started().is_empty());

    bench.allow(&scan, PermissionDecision::AllowOnce).unwrap();
    // The second click is too late.
    assert!(bench.allow(&scan, PermissionDecision::AllowOnce).is_err());
    bench.becomes(&scan, QueueState::Finished).await;
    assert_eq!(bench.runner.started().len(), 1);
}

#[tokio::test]
async fn what_changed_while_waiting_counts() {
    let mut bench = bench();
    *bench.runner.not_ready.lock().unwrap() = Some(Hold::ContainerOff);
    let id = bench.engagement.id.clone();

    let allowed_for_good = bench.ask(tool("ffuf", "app.acme.test"));
    bench.allow(&allowed_for_good, PermissionDecision::AllowInEngagement).unwrap();
    let by_grant = bench.ask(tool("ffuf", "app.acme.test/img/FUZZ"));
    assert_eq!(by_grant.state, QueueState::Waiting);
    let leaves_scope = bench.ask(tool("httpx", "api.acme.test"));
    assert_eq!(leaves_scope.state, QueueState::Blocked, "not in scope yet");
    until("the queue says why it waits", || {
        bench.queue.view(&id).unwrap().hold == Some(Hold::ContainerOff)
    })
    .await;

    bench.storage.revoke_all_engagement_grants(&id).unwrap();
    *bench.runner.not_ready.lock().unwrap() = None;
    bench.queue.kick(&id);
    // This one was allowed by the user directly, the other only through the approval taken back.
    bench.becomes(&allowed_for_good, QueueState::Finished).await;
    bench.becomes(&by_grant, QueueState::NeedsApproval).await;

    bench.queue.pause_queue(&id, true).unwrap();
    let waits = bench.ask(tool("httpx", "app.acme.test"));
    bench.change_scope(|scope| scope.allowed_targets = vec!["other.acme.test".into()]);
    bench.queue.pause_queue(&id, false).unwrap();
    bench.becomes(&waits, QueueState::Blocked).await;
    assert_eq!(bench.runner.started().len(), 1);
}

#[tokio::test]
async fn one_runs_at_a_time_and_a_call_runs_once() {
    let bench = bench();
    let items: Vec<QueueItem> = (0..5)
        .map(|n| bench.ask(tool("httpx", &format!("app.acme.test/{n}"))))
        .collect();
    let call = bench.agent("c1", tool("httpx", "app.acme.test/agent"), None).unwrap();
    let again = bench.agent("c1", tool("httpx", "app.acme.test/agent"), None).unwrap();
    assert_eq!(call.id, again.id);
    for item in items.iter().chain([&call]) {
        bench.becomes(item, QueueState::Finished).await;
    }
    assert_eq!(bench.runner.started().len(), 6);
    assert_eq!(bench.runner.most_at_once.load(Ordering::SeqCst), 1);
}

#[tokio::test]
async fn a_restart_starts_nothing_by_itself() {
    let bench = bench();
    bench.runner.keeps_running.store(true, Ordering::SeqCst);
    let running = bench.ask(tool("httpx", "app.acme.test/1"));
    let waiting = bench.ask(tool("httpx", "app.acme.test/2"));
    bench.becomes(&running, QueueState::Running).await;

    // The next start of the app finds the same data, with nothing running.
    let runner = Arc::new(PretendRunner::default());
    let after = queue(bench.storage.clone(), bench.vault.clone(), runner.clone(), Clock::default());
    after.recover().unwrap();
    after.kick(&bench.engagement.id);
    assert_eq!(bench.item(&running.id).state, QueueState::Interrupted);
    tokio::time::sleep(std::time::Duration::from_millis(50)).await;
    assert!(runner.started().is_empty());
    assert!(after.view(&bench.engagement.id).unwrap().switches.paused_by_restart);

    after.undo_restart_pause(&bench.engagement.id).unwrap();
    bench.becomes(&waiting, QueueState::Finished).await;
    assert_eq!(runner.started().len(), 1);
}

#[tokio::test]
async fn testing_hours_hold_a_scan_and_keep_the_rest_waiting() {
    let mut bench = bench();
    bench.runner.keeps_running.store(true, Ordering::SeqCst);
    let now = Utc::now();
    let minute = (now.hour() * 60 + now.minute()) as u16;
    bench.change_scope(|scope| {
        scope.testing_hours = TestingHours {
            enabled: true,
            start_minute_utc: (minute + 1440 - 60) % 1440,
            end_minute_utc: (minute + 60) % 1440,
        };
    });
    let scan = bench.ask(tool("httpx", "app.acme.test/1"));
    let next = bench.ask(tool("httpx", "app.acme.test/2"));
    bench.becomes(&scan, QueueState::Running).await;

    // Two hours later the window is closed.
    bench.clock.store(2 * 3600, Ordering::SeqCst);
    bench.queue.resume_held(&bench.engagement.id);
    bench.becomes(&scan, QueueState::HeldByHours).await;
    let told = |signals: &'static [Signal]| {
        let runner = bench.runner.clone();
        until("the scan is told", move || runner.signals.lock().unwrap()[..] == *signals)
    };
    told(&[Signal::Hold]).await;
    bench.queue.resume_held(&bench.engagement.id);
    assert!(bench.queue.view(&bench.engagement.id).unwrap().resumes_by_itself);
    assert_eq!(bench.item(&scan.id).state, QueueState::HeldByHours);

    // The next day it opens again.
    bench.clock.store(24 * 3600, Ordering::SeqCst);
    bench.queue.resume_held(&bench.engagement.id);
    bench.becomes(&scan, QueueState::Running).await;
    told(&[Signal::Hold, Signal::Run]).await;
    bench.runner.may_finish.notify_one();
    bench.becomes(&scan, QueueState::Finished).await;

    bench.becomes(&next, QueueState::Running).await;
    bench.queue.stop(&next.id).unwrap();
    bench.becomes(&next, QueueState::Stopped).await;
}

#[tokio::test]
async fn logins_stay_out_of_commands_and_are_the_users_to_give() {
    let bench = bench();
    let id = &bench.engagement.id;
    for (login, kind) in [("User A", SecretKind::ApiToken), ("Admin", SecretKind::TargetLogin)] {
        bench.vault.set_secret(login, Some(id.clone()), format!("secret-of-{login}")).unwrap();
        bench
            .storage
            .upsert_vault_meta(&VaultSecretMeta {
                id: login.into(),
                engagement_id: Some(id.clone()),
                handle: format!("vault://{login}"),
                label: login.into(),
                username: String::new(),
                kind,
                notes: String::new(),
                created_at: Utc::now(),
            })
            .unwrap();
    }
    let target = || tool("httpx", "app.acme.test");
    // The same tool runs by itself without a login.
    assert_eq!(bench.agent("c1", target(), None).unwrap().state, QueueState::Waiting);
    let signed_in = bench.agent("c2", target(), Some("user a")).unwrap();
    assert_eq!(signed_in.state, QueueState::NeedsApproval);
    assert!(bench.agent("c3", target(), Some("Admin")).is_err(), "a password isn't a header");
    let typed = What::Command("curl -H 'X: secret-of-User A' http://app.acme.test".into());
    assert!(bench.agent("c4", typed, None).is_err());

    *bench.runner.prints.lock().unwrap() = "sent secret-of-User A".into();
    *bench.runner.writes.lock().unwrap() =
        r#"{"url":"http://app.acme.test","host":"app.acme.test","title":"secret-of-User A"}"#.into();
    bench.allow(&signed_in, PermissionDecision::AllowOnce).unwrap();
    bench.becomes(&signed_in, QueueState::Finished).await;
    let sent = bench.runner.logins.lock().unwrap().clone();
    assert_eq!(sent, ["Authorization: Bearer secret-of-User A"]);
    let item = bench.item(&signed_in.id);
    assert_eq!(item.result.as_ref().unwrap().outcome, RunOutcome::Found);
    assert!(!serde_json::to_string(&item).unwrap().contains("secret-of-User A"));
    let block = bench.storage.get_terminal_block(id, &signed_in.id).unwrap();
    assert!(!block.output_scrubbed.contains("secret-of-User A"));
}

#[tokio::test]
async fn a_run_waits_for_its_target_and_the_agent_hears_why() {
    let bench = bench();
    bench.runner.keeps_running.store(true, Ordering::SeqCst);
    let tell = |news: News| {
        bench.runner.news.lock().unwrap().as_ref().unwrap().send(news).unwrap();
    };
    let trouble = Trouble {
        at: Utc::now(),
        host: "app.acme.test".into(),
        port: 80,
        cause: TroubleCause::RefusesConnections,
        failed: "app.acme.test:80 refuses connections.".into(),
        checked: Vec::new(),
        came_back: false,
    };

    let mine = bench.ask(tool("httpx", "app.acme.test"));
    bench.becomes(&mine, QueueState::Running).await;
    tell(News::Trouble(trouble.clone()));
    bench.becomes(&mine, QueueState::HeldByTarget).await;
    assert!(bench.item(&mine.id).note.unwrap().contains("refuses connections"));
    // Nobody looks anymore, but it is the user's to decide.
    tell(News::GaveUp);
    tell(News::Requests(7));
    until("the count is shown", || bench.item(&mine.id).requests == Some(7)).await;
    assert_eq!(bench.item(&mine.id).state, QueueState::HeldByTarget);
    bench.queue.resume_held_by_target(&mine.id, true).unwrap();
    bench.becomes(&mine, QueueState::Running).await;
    until("it goes on", || {
        bench.runner.signals.lock().unwrap()[..] == [Signal::Hold, Signal::RunAnyway]
    })
    .await;
    bench.runner.may_finish.notify_one();
    bench.becomes(&mine, QueueState::Finished).await;
    let result = bench.item(&mine.id).result.unwrap();
    assert_eq!(result.outcome, RunOutcome::Incomplete, "it was out of touch for a while");

    let agents = bench.agent("c1", tool("httpx", "app.acme.test"), None).unwrap();
    bench.becomes(&agents, QueueState::Running).await;
    tell(News::Trouble(trouble));
    bench.becomes(&agents, QueueState::HeldByTarget).await;
    tell(News::GaveUp);
    bench.becomes(&agents, QueueState::Stopped).await;
    let result = bench.item(&agents.id).result.unwrap();
    assert_eq!(result.outcome, RunOutcome::Incomplete);
    assert!(result.text.contains("refuses connections"), "{}", result.text);
}
