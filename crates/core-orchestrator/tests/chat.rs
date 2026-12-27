//! Runs whole chats against a scripted server on this computer.

use std::sync::{Arc, Mutex};
use std::time::Duration;

use chrono::Utc;
use core_ai::{HttpClients, RetryPolicy};
use core_domain::{
    AiCallStatus, AiConnection, Asset, AssetKind, AutonomyMode, ChatThread, ChatTurn,
    ConnectionKind, ContainerIsolationMode, Engagement, EngagementPreset, ModelPrices,
    ReportedModel, RequestFormat, RunsOn, ScopePolicy, TerminalBlockOrigin, TerminalCommandBlock,
    TerminalSessionRecord, Thinking, ThinkingLevel, TurnRole, TurnStatus,
};
use core_orchestrator::lookups::Lookups;
use core_orchestrator::{
    ChatEngine, ChatErrorKind, ChatObserver, Mention, NewMessage, WorkspaceFiles,
};
use core_security::{EncryptedVault, InMemoryMasterKeyProvider, MasterKeyProvider, VaultError};
use core_storage::Storage;
use futures_util::future::BoxFuture;
use futures_util::FutureExt;
use serde_json::{json, Value};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};
use tokio_util::sync::CancellationToken;
use zeroize::Zeroizing;

const FORMATS: [RequestFormat; 3] = [
    RequestFormat::ChatCompletions,
    RequestFormat::Messages,
    RequestFormat::Responses,
];

struct Server {
    address: String,
    requests: Arc<Mutex<Vec<Value>>>,
}

impl Server {
    /// Answers each request with the events `reply` makes for it. The number is its place.
    async fn start(reply: impl Fn(usize, &Value) -> Vec<Value> + Send + 'static) -> Self {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = format!("http://{}", listener.local_addr().unwrap());
        let requests: Arc<Mutex<Vec<Value>>> = Arc::default();
        let seen = requests.clone();
        tokio::spawn(async move {
            loop {
                let (mut socket, _) = listener.accept().await.unwrap();
                let body = read_request(&mut socket).await;
                let number = seen.lock().unwrap().len();
                let events = reply(number, &body);
                seen.lock().unwrap().push(body);
                let text: String = events.iter().map(|e| format!("data: {e}\n\n")).collect();
                let answer = format!(
                    "HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\n\
                     content-length: {}\r\nconnection: close\r\n\r\n{text}",
                    text.len()
                );
                socket.write_all(answer.as_bytes()).await.unwrap();
            }
        });
        Self { address, requests }
    }

    fn sent(&self) -> Vec<Value> {
        self.requests.lock().unwrap().clone()
    }
}

async fn read_request(socket: &mut TcpStream) -> Value {
    let mut data = Vec::new();
    let mut buffer = [0u8; 16384];
    loop {
        let read = socket.read(&mut buffer).await.unwrap();
        assert!(read > 0, "the request ended early");
        data.extend_from_slice(&buffer[..read]);
        let Some(split) = data.windows(4).position(|w| w == b"\r\n\r\n") else {
            continue;
        };
        let head = String::from_utf8_lossy(&data[..split]).to_lowercase();
        let length: usize = head
            .lines()
            .find_map(|line| line.strip_prefix("content-length:"))
            .map_or(0, |value| value.trim().parse().unwrap());
        if data.len() >= split + 4 + length {
            return serde_json::from_slice(&data[split + 4..split + 4 + length]).unwrap();
        }
    }
}

/// An answer with some thinking the provider wants back.
fn says(format: RequestFormat, text: &str, input: u64) -> Vec<Value> {
    match format {
        RequestFormat::ChatCompletions => vec![
            json!({ "choices": [{ "delta": { "content": text } }] }),
            json!({ "choices": [{ "delta": {}, "finish_reason": "stop" }],
                "usage": { "prompt_tokens": input, "completion_tokens": 10 } }),
        ],
        RequestFormat::Messages => vec![
            json!({ "type": "message_start", "message": { "usage": { "input_tokens": input } } }),
            json!({ "type": "content_block_start", "index": 0, "content_block": {
                "type": "thinking", "thinking": "", "signature": "signed" } }),
            json!({ "type": "content_block_stop", "index": 0 }),
            json!({ "type": "content_block_start", "index": 1,
                "content_block": { "type": "text", "text": text } }),
            json!({ "type": "content_block_stop", "index": 1 }),
            json!({ "type": "message_delta", "delta": { "stop_reason": "end_turn" },
                "usage": { "output_tokens": 10 } }),
        ],
        RequestFormat::Responses => vec![
            json!({ "type": "response.output_item.done", "output_index": 0, "item": {
                "type": "reasoning", "summary": [], "encrypted_content": "signed" } }),
            json!({ "type": "response.output_text.delta", "output_index": 1, "delta": text }),
            json!({ "type": "response.completed", "response": { "status": "completed",
                "usage": { "input_tokens": input, "output_tokens": 10 } } }),
        ],
    }
}

fn calls(name: &str, arguments: Value) -> Vec<Value> {
    vec![
        json!({ "choices": [{ "delta": { "tool_calls": [{ "index": 0, "id": "c1", "function": {
            "name": name, "arguments": arguments.to_string() } }] } }] }),
        json!({ "choices": [{ "delta": {}, "finish_reason": "tool_calls" }] }),
    ]
}

struct NoFiles;

impl WorkspaceFiles for NoFiles {
    fn read<'a>(
        &'a self,
        _engagement: &'a Engagement,
        _relative_path: &'a str,
    ) -> BoxFuture<'a, Result<Vec<u8>, String>> {
        async { Err("The container isn't running.".to_string()) }.boxed()
    }
}

struct Quiet;

impl ChatObserver for Quiet {
    fn turn(&self, _turn: &ChatTurn) {}
    fn text(&self, _turn_id: &str, _more: &str) {}
    fn thinking(&self, _turn_id: &str) {}
    fn waiting(&self, _turn_id: &str, _wait: Duration, _reason: &str) {}
    fn shortening(&self) {}
}

/// A key store where the user presses Deny.
struct Denies;

impl MasterKeyProvider for Denies {
    fn load_master_key(&self, _: &[u8; 16]) -> Result<Option<Zeroizing<[u8; 32]>>, VaultError> {
        Err(VaultError::KeychainUnavailable("denied".into()))
    }
    fn new_master_key(&self, _: &[u8; 16]) -> Result<Zeroizing<[u8; 32]>, VaultError> {
        Err(VaultError::KeychainUnavailable("denied".into()))
    }
    fn backend_label(&self) -> &'static str {
        "Denies"
    }
}

struct Lab {
    engine: ChatEngine,
    engagement: Engagement,
    server: Server,
    dir: std::path::PathBuf,
}

impl Drop for Lab {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.dir);
    }
}

fn engagement(name: &str) -> Engagement {
    let (id, slug) = Engagement::generate_id_and_slug();
    let now = Utc::now();
    Engagement {
        id,
        slug,
        name: name.into(),
        preset: EngagementPreset::WebAppApi,
        focus_goals: "Find broken access control".into(),
        container_mode: ContainerIsolationMode::Shared,
        autonomy_mode: AutonomyMode::CoPilot,
        scope: ScopePolicy {
            allowed_targets: vec!["app.acme.test".into()],
            ..ScopePolicy::default()
        },
        created_at: now,
        updated_at: now,
    }
}

fn lab(server: Server, format: RequestFormat, model: ReportedModel, runs_on: RunsOn) -> Lab {
    let dir = std::env::temp_dir().join(format!("rift-chat-{}", uuid::Uuid::new_v4()));
    let provider = Box::new(InMemoryMasterKeyProvider::random());
    let storage = Arc::new(Storage::open_in_memory().unwrap());
    let engagement = engagement("Acme");
    storage.create_engagement(&engagement).unwrap();
    storage
        .save_ai_connection(
            &AiConnection {
                id: "conn".into(),
                name: "Test".into(),
                kind: ConnectionKind::OwnServer,
                base_url: server.address.clone(),
                format: Some(format),
                runs_on,
                has_key: false,
                created_at: Utc::now(),
                models_loaded_at: Utc::now(),
            },
            Some(&[model]),
        )
        .unwrap();
    storage.set_ai_model_chosen("conn", "m", true).unwrap();
    Lab {
        engine: ChatEngine {
            storage,
            vault: Arc::new(EncryptedVault::open(dir.join("vault.enc"), provider).unwrap()),
            clients: HttpClients::new().unwrap(),
            files: Arc::new(NoFiles),
            policy: RetryPolicy {
                first_wait: Duration::from_millis(1),
                ..RetryPolicy::default()
            },
            key_guard: Mutex::new(()),
        },
        engagement,
        server,
        dir,
    }
}

fn model() -> ReportedModel {
    ReportedModel {
        id: "m".into(),
        thinking: Some(Thinking::Levels(vec![ThinkingLevel::Low, ThinkingLevel::High])),
        ..ReportedModel::default()
    }
}

impl Lab {
    fn thread(&self) -> ChatThread {
        self.engine.new_thread(&self.engagement, "conn", "m")
    }

    async fn say(&self, thread: ChatThread, text: &str) -> ChatThread {
        self.say_with(thread, text, Vec::new()).await
    }

    async fn say_with(
        &self,
        thread: ChatThread,
        text: &str,
        mentions: Vec<Mention>,
    ) -> ChatThread {
        let message = NewMessage {
            id: uuid::Uuid::new_v4().to_string(),
            text: text.into(),
            mentions,
        };
        let (thread, _) = self
            .engine
            .add_message(thread, message)
            .await
            .unwrap_or_else(|err| panic!("{}", err.message));
        self.engine
            .answer(&thread.id, &CancellationToken::new(), &Quiet)
            .await;
        thread
    }

    fn turns(&self, thread: &ChatThread) -> Vec<ChatTurn> {
        self.engine.storage.list_chat_turns(&thread.id).unwrap()
    }
}

/// The turns of a request, without the marks that say what to remember. Those move with the end.
fn history(request: &Value) -> Vec<Value> {
    let mut turns = request["messages"]
        .as_array()
        .or(request["input"].as_array())
        .unwrap()
        .clone();
    for turn in &mut turns {
        for block in turn["content"].as_array_mut().into_iter().flatten() {
            block.as_object_mut().unwrap().remove("cache_control");
        }
    }
    turns
}

#[tokio::test]
async fn every_request_starts_with_the_one_before() {
    for format in FORMATS {
        let server = Server::start(move |n, _| says(format, &format!("Answer {n}"), 100)).await;
        let lab = lab(server, format, model(), RunsOn::Cloud);
        let mut thread = lab.thread();
        for number in 0..10 {
            if number == 4 {
                let mut scope = lab.engagement.scope.clone();
                scope.allowed_targets.push("api.acme.test".into());
                lab.engine
                    .storage
                    .update_engagement_scope(
                        &lab.engagement.id,
                        &scope,
                        ContainerIsolationMode::Shared,
                    )
                    .unwrap();
            }
            if number == 7 {
                // Message 2 already contains this one.
                lab.engine
                    .vault
                    .set_secret("late", Some(lab.engagement.id.clone()), "opensesame2".into())
                    .unwrap();
            }
            thread = lab.say(thread, &format!("Message {number} opensesame{number}")).await;
        }

        let sent = lab.server.sent();
        assert_eq!(sent.len(), 10, "{format:?}");
        for (number, pair) in sent.windows(2).enumerate() {
            let (before, after) = (&pair[0], &pair[1]);
            for part in ["system", "instructions", "tools", "prompt_cache_key"] {
                assert_eq!(before[part], after[part], "{format:?} {part}");
            }
            let (before, after) = (history(before), history(after));
            let same = after.starts_with(&before);
            assert_eq!(same, number + 1 != 7, "{format:?}, request {}", number + 1);
        }
        let scope_note = "Note from Rift: the scope has changed";
        assert!(!sent[3].to_string().contains(scope_note), "{format:?}");
        assert_eq!(sent[9].to_string().matches(scope_note).count(), 1, "{format:?}");

        // From the new login on it is hidden everywhere, and thinking that followed it is dropped.
        assert!(sent[6].to_string().contains("opensesame2"), "{format:?}");
        for request in &sent[7..] {
            assert!(!request.to_string().contains("opensesame2"), "{format:?}");
        }
        if format != RequestFormat::ChatCompletions {
            let signed = |request: &Value| request.to_string().matches("signed").count();
            assert_eq!(signed(&sent[6]), 6, "{format:?}");
            assert_eq!(signed(&sent[7]), 2, "{format:?}");
            assert_eq!(signed(&sent[8]), 3, "{format:?}");
        }
        let stored: String = lab.turns(&thread).iter().map(|t| t.parts_json.clone()).collect();
        assert!(!stored.contains("opensesame2"), "{format:?}");
    }
}

#[tokio::test]
async fn a_lookup_only_reaches_its_own_engagement() {
    let format = RequestFormat::ChatCompletions;
    let server = Server::start(move |n, _| match n {
        0 => calls("read_command_output", json!({ "id": "other-command" })),
        1 => calls("list_assets", json!({ "search": "acme" })),
        _ => says(format, "Done", 100),
    })
    .await;
    let lab = lab(server, format, model(), RunsOn::Cloud);
    let other = engagement("Other client");
    let storage = &lab.engine.storage;
    storage.create_engagement(&other).unwrap();
    for (owner, prefix) in [(&other, "other"), (&lab.engagement, "own")] {
        storage
            .create_terminal_session(&TerminalSessionRecord {
                id: format!("{prefix}-session"),
                engagement_id: owner.id.clone(),
                title: "Shell".into(),
                created_at: Utc::now(),
                closed_at: None,
            })
            .unwrap();
        storage
            .upsert_terminal_block(&TerminalCommandBlock {
                id: format!("{prefix}-command"),
                session_id: format!("{prefix}-session"),
                engagement_id: owner.id.clone(),
                origin: TerminalBlockOrigin::Human,
                tool_id: None,
                command: format!("curl {prefix}.acme.test"),
                cwd: "/".into(),
                output_scrubbed: format!("{prefix} output"),
                exit_code: Some(0),
                duration_ms: Some(1),
                started_at: Utc::now(),
                finished_at: Some(Utc::now()),
            })
            .unwrap();
        storage
            .upsert_asset(&Asset {
                id: format!("{prefix}-asset"),
                engagement_id: owner.id.clone(),
                kind: AssetKind::Host,
                name: format!("{prefix}.acme.test"),
                metadata_json: "{}".into(),
                created_at: Utc::now(),
            })
            .unwrap();
    }

    let thread = lab.say(lab.thread(), "What did we find?").await;
    let sent = lab.server.sent();
    assert_eq!(sent.len(), 3);
    let last = sent[2].to_string();
    assert!(last.contains("no command with that ID"), "{last}");
    assert!(last.contains("own.acme.test"), "{last}");
    assert!(!last.contains("other output") && !last.contains("other.acme.test"), "{last}");
    let read: Vec<_> = lab
        .turns(&thread)
        .into_iter()
        .filter(|t| t.role == TurnRole::Tool)
        .map(|t| t.content)
        .collect();
    assert_eq!(read, ["Couldn't look that up", "Read 1 host"]);

    let lookups = Lookups {
        storage,
        files: &NoFiles,
        engagement: &lab.engagement,
        hide: &|text| Ok(text.to_string()),
    };
    let everything = [
        ("list_assets", "{}"),
        ("list_commands", ""),
        ("read_plan", "{}"),
        ("read_scope", "{}"),
        ("read_file", r#"{"name":"other"}"#),
        ("read_command_output", r#"{"id":"own-command"}"#),
        ("read_command_output", "not json"),
        ("delete_everything", "{}"),
    ];
    for (name, arguments) in everything {
        let found = lookups.run(name, arguments).await.content;
        assert!(!found.contains("other-") && !found.contains("other."), "{name}: {found}");
    }
    for mention in [
        Mention::Command { id: "other-command".into() },
        Mention::Asset { name: "other.acme.test".into() },
    ] {
        assert!(lookups.mention(&mention).await.is_err());
    }
}

#[tokio::test]
async fn a_login_at_the_edge_of_a_page_is_hidden_whole() {
    let format = RequestFormat::ChatCompletions;
    let server = Server::start(move |n, _| match n {
        0 => calls("list_assets", json!({})),
        _ => says(format, "Done", 100),
    })
    .await;
    let lab = lab(server, format, model(), RunsOn::Cloud);
    let storage = &lab.engine.storage;
    let password = "correct-horse-battery";
    let owner = Some(lab.engagement.id.clone());
    lab.engine.vault.set_secret("login", owner, password.into()).unwrap();
    // The facts of an asset are cut at 300 characters, in the middle of the password.
    let title = format!("{}{password}", "x".repeat(285));
    storage
        .upsert_asset(&Asset {
            id: "asset".into(),
            engagement_id: lab.engagement.id.clone(),
            kind: AssetKind::Host,
            name: "app.acme.test".into(),
            metadata_json: json!({ "title": title }).to_string(),
            created_at: Utc::now(),
        })
        .unwrap();
    lab.say(lab.thread(), "What did we find?").await;
    let sent = lab.server.sent()[1].to_string();
    assert!(sent.contains("app.acme.test") && !sent.contains("correct"), "{sent}");
}

#[tokio::test]
async fn an_empty_answer_is_said_and_a_server_that_is_off_costs_nothing() {
    let format = RequestFormat::ChatCompletions;
    let empty = vec![json!({ "choices": [{ "delta": {}, "finish_reason": "stop" }] })];
    let server = Server::start(move |_, _| empty.clone()).await;
    let lab = lab(server, format, model(), RunsOn::Cloud);
    let thread = lab.say(lab.thread(), "Hi").await;
    let last = lab.turns(&thread).pop().unwrap();
    assert_eq!(last.status, TurnStatus::Failed);
    assert!(last.notice.is_some());

    let storage = &lab.engine.storage;
    let mut connection = storage.get_ai_connection("conn").unwrap();
    connection.base_url = "http://127.0.0.1:9".into();
    storage.save_ai_connection(&connection, None).unwrap();
    let before = storage.ai_totals(&lab.engagement.id).unwrap();
    lab.say(thread, "Still there?").await;
    let after = storage.ai_totals(&lab.engagement.id).unwrap();
    assert_eq!(after.calls, before.calls + 3);
    assert_eq!(after.unknown_costs, before.unknown_costs);
}

#[tokio::test]
async fn costs_are_counted_and_unknown_ones_are_never_zero() {
    let format = RequestFormat::ChatCompletions;
    let priced = ReportedModel {
        prices: ModelPrices {
            input: Some(2.0),
            output: Some(10.0),
            ..ModelPrices::default()
        },
        ..model()
    };
    let server = Server::start(move |n, _| match n {
        0 => says(format, "Known by its price", 1_000_000),
        1 => vec![
            json!({ "choices": [{ "delta": { "content": "Named by the provider" },
                "finish_reason": "stop" }] }),
            json!({ "choices": [], "usage": { "prompt_tokens": 5, "completion_tokens": 5,
                "cost": 0.25 } }),
        ],
        2 => vec![json!({ "choices": [{ "delta": { "content": "No counts" },
            "finish_reason": "stop" }] })],
        // Cached tokens are counted, but nobody said what they cost.
        3 => vec![
            json!({ "choices": [{ "delta": { "content": "Partly" }, "finish_reason": "stop" }] }),
            json!({ "choices": [], "usage": { "prompt_tokens": 100, "completion_tokens": 5,
                "prompt_tokens_details": { "cached_tokens": 80 } } }),
        ],
        _ => vec![json!({ "choices": [{ "delta": { "content": "Broke off" } }] })],
    })
    .await;
    let lab = lab(server, format, priced, RunsOn::Cloud);
    let mut thread = lab.thread();
    for number in 0..5 {
        thread = lab.say(thread, &format!("Message {number}")).await;
    }

    let storage = &lab.engine.storage;
    let calls = storage.list_ai_calls(&lab.engagement.id, 10).unwrap();
    assert_eq!(calls.len(), 5);
    let costs: Vec<_> = calls
        .iter()
        .rev()
        .map(|c| (c.status, c.usage.reported_cost, c.calculated_cost))
        .collect();
    assert_eq!(costs[0], (AiCallStatus::Done, None, Some(2.0001)));
    assert_eq!(costs[1].1, Some(0.25));
    assert_eq!(costs[2], (AiCallStatus::Done, None, None));
    assert_eq!(costs[3], (AiCallStatus::Done, None, None));
    assert_eq!(costs[4], (AiCallStatus::CutOff, None, None));

    let totals = storage.ai_totals(&lab.engagement.id).unwrap();
    assert!((totals.cost - 2.2501).abs() < 1e-9, "{totals:?}");
    assert_eq!(totals.unknown_costs, 3);
    assert_eq!((totals.calls, totals.failed), (5, 1));
    assert_eq!((totals.input, totals.cache_read), (100, 80));

    let last = lab.turns(&thread).pop().unwrap();
    assert_eq!((last.status, last.content.as_str()), (TurnStatus::CutOff, "Broke off"));

    // Rift closes in the middle of a call: it stays visible, and its cost stays unknown.
    let mut open = calls[0].clone();
    open.id = "open".into();
    open.status = AiCallStatus::Pending;
    storage.start_ai_call(&open).unwrap();
    assert_eq!(storage.close_open_ai_calls().unwrap(), 1);
    let totals = storage.ai_totals(&lab.engagement.id).unwrap();
    assert_eq!((totals.unknown_costs, totals.failed), (4, 2));
}

#[tokio::test]
async fn a_long_chat_is_summarized_once_and_goes_on() {
    for format in FORMATS {
        let server = Server::start(move |n, body| {
            if body.to_string().contains("too long to keep reading") {
                says(format, "SUMMARY of the start", 800)
            } else {
                says(format, &format!("Answer {n}"), if n == 2 { 800 } else { 100 })
            }
        })
        .await;
        let small = ReportedModel {
            context: Some(1_000),
            ..model()
        };
        let lab = lab(server, format, small, RunsOn::Cloud);
        let mut thread = lab.thread();
        for number in 0..5 {
            thread = lab.say(thread, &format!("Message {number}")).await;
        }

        // Messages 0 to 2, then the summary, then 3 and 4.
        let sent = lab.server.sent();
        assert_eq!(sent.len(), 6, "{format:?}");
        let first = &history(&sent[2])[..history(&sent[1]).len()];
        assert!(history(&sent[3]).starts_with(&first[..first.len() - 1]), "{format:?}");
        let after = sent[4].to_string();
        assert!(after.contains("SUMMARY of the start"), "{format:?}: {after}");
        assert!(!after.contains("Message 1"), "{format:?}: {after}");
        assert!(after.contains("Message 2") && after.contains("Message 3"), "{format:?}");
        assert!(!after.contains("signed"), "{format:?}: {after}");
        assert!(history(&sent[5]).starts_with(&history(&sent[4])), "{format:?}");

        let turns = lab.turns(&thread);
        assert!(turns.iter().any(|t| t.content == "Message 0"), "the user still has it all");
        let told: Vec<_> = turns.iter().filter(|t| t.notice.is_some()).collect();
        assert_eq!(told.len(), 1, "{format:?}");
    }
}

#[tokio::test]
async fn locked_logins_keep_a_message_from_a_cloud_but_not_from_an_own_model() {
    let format = RequestFormat::ChatCompletions;
    for runs_on in [RunsOn::Cloud, RunsOn::OwnDevice] {
        let server = Server::start(move |_, _| says(format, "Hello", 100)).await;
        let mut lab = lab(server, format, model(), runs_on);
        let path = lab.dir.join("locked.enc");
        let readable = Box::new(InMemoryMasterKeyProvider::random());
        EncryptedVault::open(path.clone(), readable)
            .unwrap()
            .set_secret("login", None, "a saved login".into())
            .unwrap();
        lab.engine.vault = Arc::new(EncryptedVault::open(path, Box::new(Denies)).unwrap());

        let message = NewMessage {
            id: "one".into(),
            text: "Hi".into(),
            mentions: Vec::new(),
        };
        let result = lab.engine.add_message(lab.thread(), message).await;
        match (runs_on, result) {
            (RunsOn::Cloud, Err(err)) => {
                assert_eq!(err.kind, ChatErrorKind::LoginsLocked);
                assert!(lab.engine.storage.list_chat_threads(&lab.engagement.id).unwrap().is_empty());
            }
            (RunsOn::OwnDevice, Ok((thread, _))) => {
                lab.engine.answer(&thread.id, &CancellationToken::new(), &Quiet).await;
                assert_eq!(lab.turns(&thread)[1].content, "Hello");
            }
            (_, other) => panic!("{runs_on:?}: {:?}", other.map(|_| ()).map_err(|e| e.message)),
        }
        assert_eq!(lab.server.sent().len(), usize::from(runs_on == RunsOn::OwnDevice));
    }
}
