//! A scripted model server and a pretend container, so whole chats and runs can be tested.

#![allow(dead_code)]

use std::sync::atomic::{AtomicBool, AtomicI64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use chrono::Utc;
use core_ai::{HttpClients, RetryPolicy};
use core_domain::{
    AgentRequest, AiConnection, AutonomyMode, BodyKind, ChatThread, ChatTurn, ConnectionKind,
    ContainerIsolationMode, Engagement, EngagementPreset, HttpMessage, HttpOutcome, HttpPage, HttpRow,
    HttpText, Kept, QueueItem, ReportedModel, RequestFormat, RunsOn, ScopePolicy, Thinking,
    ThinkingLevel, TrafficSource,
};
use core_orchestrator::{
    compose, ChatEngine, ChatObserver, Hold, Job, LoginHeader, Mention, NewMessage, News, Queue, Ran,
    Runner, SavedTraffic, Signal, WorkspaceFiles,
};
use core_skills::SkillRegistry;
use core_security::{EncryptedVault, InMemoryMasterKeyProvider, MasterKeyProvider, VaultError};
use core_storage::Storage;
use futures_util::future::BoxFuture;
use futures_util::FutureExt;
use serde_json::{json, Value};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};
use tokio::sync::{mpsc, watch, Notify};
use tokio_util::sync::CancellationToken;
use zeroize::Zeroizing;

pub const FORMATS: [RequestFormat; 3] = [
    RequestFormat::ChatCompletions,
    RequestFormat::Messages,
    RequestFormat::Responses,
];

pub struct Server {
    pub address: String,
    pub requests: Arc<Mutex<Vec<Value>>>,
}

impl Server {
    /// Answers each request with the events `reply` makes for it. The number is its place.
    pub async fn start(reply: impl Fn(usize, &Value) -> Vec<Value> + Send + 'static) -> Self {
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

    pub fn sent(&self) -> Vec<Value> {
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

/// What a provider puts on its thinking. A word that appears nowhere else in a request.
pub const SIGNATURE: &str = "c2lnbmF0dXJl";

/// An answer with some thinking the provider wants back.
pub fn says(format: RequestFormat, text: &str, input: u64) -> Vec<Value> {
    match format {
        RequestFormat::ChatCompletions => vec![
            json!({ "choices": [{ "delta": { "content": text } }] }),
            json!({ "choices": [{ "delta": {}, "finish_reason": "stop" }],
                "usage": { "prompt_tokens": input, "completion_tokens": 10 } }),
        ],
        RequestFormat::Messages => vec![
            json!({ "type": "message_start", "message": { "usage": { "input_tokens": input } } }),
            json!({ "type": "content_block_start", "index": 0, "content_block": {
                "type": "thinking", "thinking": "", "signature": SIGNATURE } }),
            json!({ "type": "content_block_stop", "index": 0 }),
            json!({ "type": "content_block_start", "index": 1,
                "content_block": { "type": "text", "text": text } }),
            json!({ "type": "content_block_stop", "index": 1 }),
            json!({ "type": "message_delta", "delta": { "stop_reason": "end_turn" },
                "usage": { "output_tokens": 10 } }),
        ],
        RequestFormat::Responses => vec![
            json!({ "type": "response.output_item.done", "output_index": 0, "item": {
                "type": "reasoning", "summary": [], "encrypted_content": SIGNATURE } }),
            json!({ "type": "response.output_text.delta", "output_index": 1, "delta": text }),
            json!({ "type": "response.completed", "response": { "status": "completed",
                "usage": { "input_tokens": input, "output_tokens": 10 } } }),
        ],
    }
}

pub fn calls(name: &str, arguments: Value) -> Vec<Value> {
    vec![
        json!({ "choices": [{ "delta": { "tool_calls": [{ "index": 0, "id": "c1", "function": {
            "name": name, "arguments": arguments.to_string() } }] } }] }),
        json!({ "choices": [{ "delta": {}, "finish_reason": "tool_calls" }] }),
    ]
}

pub struct NoFiles;

impl WorkspaceFiles for NoFiles {
    fn read<'a>(
        &'a self,
        _engagement: &'a Engagement,
        _relative_path: &'a str,
    ) -> BoxFuture<'a, Result<Vec<u8>, String>> {
        async { Err("The container isn't running.".to_string()) }.boxed()
    }
}

pub struct Quiet;

impl ChatObserver for Quiet {
    fn turn(&self, _turn: &ChatTurn) {}
    fn text(&self, _turn_id: &str, _more: &str) {}
    fn thinking(&self, _turn_id: &str) {}
    fn waiting(&self, _turn_id: &str, _wait: Duration, _reason: &str) {}
    fn shortening(&self) {}
    fn paused(&self, _paused: bool) {}
}

/// A key store where the user presses Deny.
pub struct Denies;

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

pub struct Lab {
    pub runner: Arc<PretendRunner>,
    pub engine: ChatEngine,
    pub engagement: Engagement,
    pub server: Server,
    pub dir: std::path::PathBuf,
}

impl Drop for Lab {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.dir);
    }
}

pub fn engagement(name: &str) -> Engagement {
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

pub fn lab(server: Server, format: RequestFormat, model: ReportedModel, runs_on: RunsOn) -> Lab {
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
    let vault = Arc::new(EncryptedVault::open(dir.join("vault.enc"), provider).unwrap());
    let runner = Arc::new(PretendRunner::default());
    let queue = queue(storage.clone(), vault.clone(), runner.clone(), Arc::default());
    Lab {
        runner: runner.clone(),
        engine: ChatEngine {
            storage,
            vault,
            queue,
            offered: Mutex::default(),
            clients: HttpClients::new().unwrap(),
            files: Arc::new(NoFiles),
            traffic: runner.traffic.clone(),
            policy: RetryPolicy {
                first_wait: Duration::from_millis(1),
                ..RetryPolicy::default()
            },
        },
        engagement,
        server,
        dir,
    }
}

pub fn model() -> ReportedModel {
    ReportedModel {
        id: "m".into(),
        thinking: Some(Thinking::Levels(vec![ThinkingLevel::Low, ThinkingLevel::High])),
        ..ReportedModel::default()
    }
}

impl Lab {
    pub fn thread(&self) -> ChatThread {
        self.engine.new_thread(&self.engagement, "conn", "m")
    }

    pub async fn say(&self, thread: ChatThread, text: &str) -> ChatThread {
        self.say_with(thread, text, Vec::new()).await
    }

    pub async fn say_with(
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

    pub fn turns(&self, thread: &ChatThread) -> Vec<ChatTurn> {
        self.engine.storage.list_chat_turns(&thread.id).unwrap()
    }
}


/// Traffic that was kept, by number from 1 on.
#[derive(Default)]
pub struct PretendTraffic(pub Mutex<Vec<HttpMessage>>);

impl PretendTraffic {
    /// Keeps a request with its answer, and returns its number.
    pub fn keep(&self, host: &str, head: &str, body: &str, answer: &str) -> i64 {
        let mut all = self.0.lock().unwrap();
        let id = all.len() as i64 + 1;
        let side = |head: &str, body: &str| HttpText {
            head: head.into(),
            body: body.into(),
            readable: body.into(),
            kind: if body.is_empty() { BodyKind::Empty } else { BodyKind::Text },
            size: body.len() as u64,
            shortened: false,
        };
        let mut words = head.split(' ');
        let method = words.next().unwrap().to_string();
        let target = words.next().unwrap();
        all.push(HttpMessage {
            row: HttpRow {
                id,
                at: Utc::now(),
                source: TrafficSource::Agent,
                run_id: None,
                parent_id: None,
                login_label: None,
                encrypted: false,
                host: host.into(),
                port: 80,
                method: Some(method),
                path: target.split('?').next().unwrap().into(),
                has_query: target.contains('?'),
                outcome: HttpOutcome::Answered,
                status: Some(200),
                note: None,
                content_type: Some("application/json".into()),
                size: answer.len() as u64,
                took_ms: 1,
                answer_kept: Kept::Whole,
            },
            url: format!("http://{host}{target}"),
            remark: None,
            request: side(head, body),
            answer: Some(side("HTTP/1.1 200 OK\nSet-Cookie: sid=fresh-session", answer)),
        });
        id
    }
}

impl SavedTraffic for PretendTraffic {
    fn list<'a>(
        &'a self,
        _: &'a str,
        _: &'a str,
        _: Option<i64>,
        _: usize,
    ) -> BoxFuture<'a, Result<HttpPage, String>> {
        let rows: Vec<HttpRow> =
            self.0.lock().unwrap().iter().rev().map(|message| message.row.clone()).collect();
        let total = rows.len() as u64;
        async move { Ok(HttpPage { rows, matching: total, total }) }.boxed()
    }

    fn read<'a>(&'a self, _: &'a str, id: i64) -> BoxFuture<'a, Result<HttpMessage, String>> {
        let found = self.0.lock().unwrap().iter().find(|message| message.row.id == id).cloned();
        async move { found.ok_or("This request isn't there anymore.".to_string()) }.boxed()
    }
}

/// A container that notes what was started in it, and does what the test wants.
#[derive(Default)]
pub struct PretendRunner {
    pub started: Mutex<Vec<String>>,
    pub logins: Mutex<Vec<String>>,
    pub signals: Mutex<Vec<Signal>>,
    pub most_at_once: AtomicUsize,
    now: AtomicUsize,
    /// Why nothing can run.
    pub not_ready: Mutex<Option<Hold>>,
    /// Runs go on until the test calls `finish`.
    pub keeps_running: AtomicBool,
    pub may_finish: Notify,
    pub prints: Mutex<String>,
    pub writes: Mutex<String>,
    /// Where the run that is on now tells its news.
    pub news: Mutex<Option<mpsc::UnboundedSender<News>>>,
    pub traffic: Arc<PretendTraffic>,
    /// The requests that went out, and the body every one of them is answered with.
    pub sent: Mutex<Vec<String>>,
    pub answers: Mutex<String>,
}

impl PretendRunner {
    pub fn started(&self) -> Vec<String> {
        self.started.lock().unwrap().clone()
    }
}

impl Runner for PretendRunner {
    fn ready<'a>(&'a self, _: &'a Engagement) -> BoxFuture<'a, Result<(), Hold>> {
        async { self.not_ready.lock().unwrap().clone().map_or(Ok(()), Err) }.boxed()
    }

    fn run<'a>(
        &'a self,
        _: &'a Engagement,
        item: &'a QueueItem,
        job: Job,
        mut signal: watch::Receiver<Signal>,
        news: mpsc::UnboundedSender<News>,
    ) -> BoxFuture<'a, Ran> {
        async move {
            *self.news.lock().unwrap() = Some(news);
            self.started.lock().unwrap().push(job.command);
            self.logins.lock().unwrap().extend(job.env.into_iter().map(|(_, value)| value));
            let now = self.now.fetch_add(1, Ordering::SeqCst) + 1;
            self.most_at_once.fetch_max(now, Ordering::SeqCst);
            tokio::task::yield_now().await;
            let mut exit_code = Some(0);
            while self.keeps_running.load(Ordering::SeqCst) {
                tokio::select! {
                    () = self.may_finish.notified() => break,
                    _ = signal.changed() => {
                        let signal = *signal.borrow_and_update();
                        self.signals.lock().unwrap().push(signal);
                        if signal == Signal::Stop {
                            exit_code = None;
                            break;
                        }
                    }
                }
            }
            self.now.fetch_sub(1, Ordering::SeqCst);
            let written = self.writes.lock().unwrap().clone();
            let results = match item.tool_id.as_deref() {
                _ if !written.is_empty() => written,
                Some("httpx") => r#"{"url":"http://app.acme.test","host":"app.acme.test"}"#.into(),
                Some("ffuf") => r#"{"results":[]}"#.into(),
                _ => written,
            };
            Ran {
                exit_code,
                output: self.prints.lock().unwrap().clone().into_bytes(),
                results: results.into_bytes(),
                results_complete: true,
                ..Ran::default()
            }
        }
        .boxed()
    }

    fn send<'a>(
        &'a self,
        engagement: &'a Engagement,
        _: &'a QueueItem,
        request: &'a AgentRequest,
        login: Option<LoginHeader>,
    ) -> BoxFuture<'a, Result<HttpRow, String>> {
        async move {
            let original = match request.from {
                Some(id) => Some(self.traffic.read(&engagement.id, id).await?),
                None => None,
            };
            let composed = compose(request, original.as_ref())?;
            self.sent.lock().unwrap().push(composed.text.clone());
            self.logins.lock().unwrap().extend(login.map(|login| login.line().to_string()));
            let (head, body) = composed.text.split_once("\n\n").unwrap();
            let answer = self.answers.lock().unwrap().clone();
            let id = self.traffic.keep(&composed.host, head, body, &answer);
            Ok(self.traffic.read(&engagement.id, id).await?.row)
        }
        .boxed()
    }
}

/// Seconds added to the real time.
pub type Clock = Arc<AtomicI64>;

pub fn queue(
    storage: Arc<Storage>,
    vault: Arc<EncryptedVault>,
    runner: Arc<PretendRunner>,
    clock: Clock,
) -> Arc<Queue> {
    let skills = SkillRegistry::load_from_dir(
        &std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../skills"),
    )
    .unwrap();
    Queue::new(
        storage,
        vault,
        Arc::new(skills),
        runner,
        Box::new(move || Utc::now() + chrono::Duration::seconds(clock.load(Ordering::SeqCst))),
        tokio::runtime::Handle::current(),
    )
}

/// Waits for something that happens in the background, and fails when it doesn't.
pub async fn until(what: &str, mut done: impl FnMut() -> bool) {
    let waited = tokio::time::timeout(Duration::from_secs(5), async {
        while !done() {
            tokio::time::sleep(Duration::from_millis(2)).await;
        }
    });
    waited.await.unwrap_or_else(|_| panic!("it never happened: {what}"));
}
