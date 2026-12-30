//! Drives every request format against a scripted server on this computer: what arrives, what is
//! kept when it goes wrong, and how often a request is really sent. A request too many costs money.

use std::sync::{Arc, Mutex};
use std::time::Duration;

use core_ai::{
    send, CallEnd, CallLog, ChatRequest, Endpoint, ErrorKind, Failure, Finish, HttpClients,
    ModelTarget, Outgoing, Part, Reply, RetryPolicy, Role, SendRules, StreamEvent, ThinkingSetting,
    Turn,
};
use core_domain::{
    ConnectionKind, RequestFormat, RunsOn, Thinking, ThinkingLevel, ThinkingStyle,
};
use core_security::OutboundScrubber;
use serde_json::{json, Value};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};
use tokio_util::sync::CancellationToken;

const FORMATS: [RequestFormat; 3] = [
    RequestFormat::ChatCompletions,
    RequestFormat::Messages,
    RequestFormat::Responses,
];

#[derive(Clone)]
struct Answer {
    status: u16,
    headers: &'static str,
    body: String,
    end: End,
}

#[derive(Clone, Copy, PartialEq)]
enum End {
    Finished,
    /// The connection closes in the middle of the answer.
    Dropped,
    /// Nothing more comes, and the connection stays open.
    Silent,
}

impl Answer {
    fn stream(events: &[Value], end: End) -> Self {
        let body = events
            .iter()
            .map(|event| format!(": keep-alive\n\ndata: {event}\r\n\r\n"))
            .collect();
        Self {
            status: 200,
            headers: "content-type: text/event-stream\r\n",
            body,
            end,
        }
    }

    fn error(status: u16, headers: &'static str) -> Self {
        Self {
            status,
            headers,
            body: json!({ "error": { "message": "no", "type": "test" } }).to_string(),
            end: End::Finished,
        }
    }
}

struct Server {
    address: String,
    /// The body of every request that arrived.
    requests: Arc<Mutex<Vec<Value>>>,
}

impl Server {
    /// Gives one answer per request, in order.
    async fn start(answers: Vec<Answer>) -> Self {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = format!("http://{}", listener.local_addr().unwrap());
        let requests = Arc::new(Mutex::new(Vec::new()));
        let seen = requests.clone();
        tokio::spawn(async move {
            for answer in answers {
                let (mut socket, _) = listener.accept().await.unwrap();
                let body = read_request(&mut socket).await;
                seen.lock().unwrap().push(body);
                write_answer(&mut socket, &answer).await;
                if answer.end == End::Silent {
                    std::future::pending::<()>().await;
                }
            }
        });
        Self { address, requests }
    }

    fn count(&self) -> usize {
        self.requests.lock().unwrap().len()
    }
}

async fn read_request(socket: &mut TcpStream) -> Value {
    let mut data = Vec::new();
    let mut buffer = [0u8; 4096];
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

async fn write_answer(socket: &mut TcpStream, answer: &Answer) {
    let head = format!(
        "HTTP/1.1 {} Test\r\n{}transfer-encoding: chunked\r\nconnection: close\r\n\r\n",
        answer.status, answer.headers
    );
    socket.write_all(head.as_bytes()).await.unwrap();
    // Small pieces cut through lines, JSON and characters.
    for piece in answer.body.as_bytes().chunks(7) {
        let mut chunk = format!("{:x}\r\n", piece.len()).into_bytes();
        chunk.extend_from_slice(piece);
        chunk.extend_from_slice(b"\r\n");
        socket.write_all(&chunk).await.unwrap();
    }
    if answer.end == End::Finished {
        socket.write_all(b"0\r\n\r\n").await.unwrap();
    }
    socket.flush().await.unwrap();
}

fn target(server: &Server, format: RequestFormat) -> ModelTarget {
    ModelTarget {
        endpoint: Endpoint {
            name: "Test".into(),
            kind: ConnectionKind::OwnServer,
            base_url: server.address.clone(),
            key: Some("test-key-123".to_string().into()),
        },
        format,
        runs_on: RunsOn::Cloud,
        model_id: "model-a".into(),
        request_model: "model-a".into(),
        thinking: Some(ThinkingSetting {
            kind: Thinking::Levels(vec![ThinkingLevel::Off, ThinkingLevel::Medium]),
            level: Some(ThinkingLevel::Medium),
            style: ThinkingStyle::Effort,
            off: None,
        }),
        max_output: None,
        purpose: "chat".into(),
    }
}

fn question() -> ChatRequest {
    ChatRequest {
        system: vec!["Be brief.".into()],
        tools: Vec::new(),
        turns: vec![Turn {
            role: Role::User,
            parts: vec![Part::Text { text: "Hi".into() }],
        }],
        max_output: None,
        cache_key: Some("thread-1".into()),
    }
}

const PASSWORD: &str = "hunter2-\"Acme\"";

fn rules() -> SendRules {
    let secrets = [PASSWORD.to_string().into()];
    let key = b"engagement".to_vec().into();
    SendRules {
        local_ai_only: false,
        scrubber: Some(Arc::new(
            OutboundScrubber::new(&secrets, key, Arc::new(|_: &str, _: &str| Some(1))).unwrap(),
        )),
    }
}

/// Counts the records that were opened and closed.
#[derive(Default)]
struct Log(Mutex<(usize, usize)>);

impl CallLog for Log {
    fn start(&self) -> Result<String, String> {
        self.0.lock().unwrap().0 += 1;
        Ok("call".into())
    }

    fn finish(&self, _id: &str, _end: CallEnd<'_>) {
        self.0.lock().unwrap().1 += 1;
    }
}

async fn run_with(
    server: &Server,
    target: &ModelTarget,
    request: &ChatRequest,
    rules: &SendRules,
) -> (Result<Reply, Failure>, Vec<StreamEvent>) {
    let log = Log::default();
    let mut events = Vec::new();
    let result = send(
        Outgoing {
            clients: &HttpClients::new().unwrap(),
            rules: &|| rules.clone(),
            log: &log,
            policy: RetryPolicy {
                first_wait: Duration::from_millis(1),
                ..RetryPolicy::default()
            },
        },
        target,
        request,
        &CancellationToken::new(),
        &mut |event| events.push(event),
    )
    .await;
    let (opened, closed) = *log.0.lock().unwrap();
    assert_eq!(opened, closed, "every record is closed");
    assert!(opened >= server.count().min(1), "every request has a record");
    (result, events)
}

async fn run(
    server: &Server,
    format: RequestFormat,
    request: &ChatRequest,
) -> (Result<Reply, Failure>, Vec<StreamEvent>) {
    run_with(server, &target(server, format), request, &rules()).await
}

/// The first events of an answer, up to and including the text "Grüße".
fn opening(format: RequestFormat) -> Vec<Value> {
    match format {
        RequestFormat::ChatCompletions => vec![
            json!({ "choices": [{ "delta": { "role": "assistant", "reasoning_content": "Hm" } }] }),
            json!({ "choices": [{ "delta": { "content": "Grüße" } }] }),
        ],
        RequestFormat::Messages => vec![
            json!({ "type": "message_start", "message": { "usage": {
                "input_tokens": 10, "cache_read_input_tokens": 90, "output_tokens": 1 } } }),
            json!({ "type": "content_block_start", "index": 0,
                "content_block": { "type": "thinking", "thinking": "", "signature": "" } }),
            json!({ "type": "content_block_delta", "index": 0,
                "delta": { "type": "thinking_delta", "thinking": "Hm" } }),
            json!({ "type": "content_block_delta", "index": 0,
                "delta": { "type": "signature_delta", "signature": "signed" } }),
            json!({ "type": "content_block_stop", "index": 0 }),
            json!({ "type": "content_block_start", "index": 1,
                "content_block": { "type": "text", "text": "" } }),
            json!({ "type": "content_block_delta", "index": 1,
                "delta": { "type": "text_delta", "text": "Grüße" } }),
        ],
        RequestFormat::Responses => vec![
            json!({ "type": "response.created", "response": { "error": null } }),
            json!({ "type": "response.output_item.added", "output_index": 0,
                "item": { "type": "reasoning", "id": "r1", "summary": [] } }),
            json!({ "type": "response.reasoning_summary_text.delta", "output_index": 0,
                "delta": "Hm" }),
            json!({ "type": "response.output_item.done", "output_index": 0,
                "item": { "type": "reasoning", "id": "r1", "summary": [],
                    "encrypted_content": "signed" } }),
            json!({ "type": "response.output_text.delta", "output_index": 1, "delta": "Grüße" }),
        ],
    }
}

/// The rest of the answer: a tool call in two pieces, and the token counts.
fn closing(format: RequestFormat) -> Vec<Value> {
    match format {
        RequestFormat::ChatCompletions => vec![
            json!({ "choices": [{ "delta": { "tool_calls": [{ "index": 0, "id": "c1",
                "function": { "name": "look", "arguments": "{\"a\"" } }] } }] }),
            json!({ "choices": [{ "delta": { "tool_calls": [{ "index": 0,
                "function": { "arguments": ":1}" } }] } }] }),
            json!({ "choices": [{ "delta": {}, "finish_reason": "tool_calls" }] }),
            json!({ "choices": [], "usage": { "prompt_tokens": 100, "completion_tokens": 7,
                "prompt_tokens_details": { "cached_tokens": 90 } } }),
        ],
        RequestFormat::Messages => vec![
            json!({ "type": "content_block_stop", "index": 1 }),
            json!({ "type": "content_block_start", "index": 2, "content_block": {
                "type": "tool_use", "id": "c1", "name": "look", "input": {} } }),
            json!({ "type": "content_block_delta", "index": 2,
                "delta": { "type": "input_json_delta", "partial_json": "{\"a\"" } }),
            json!({ "type": "content_block_delta", "index": 2,
                "delta": { "type": "input_json_delta", "partial_json": ":1}" } }),
            json!({ "type": "content_block_stop", "index": 2 }),
            json!({ "type": "message_delta", "delta": { "stop_reason": "tool_use" },
                "usage": { "output_tokens": 7 } }),
            json!({ "type": "message_stop" }),
        ],
        RequestFormat::Responses => vec![
            json!({ "type": "response.output_item.done", "output_index": 1, "item": {
                "type": "message", "content": [{ "type": "output_text", "text": "Grüße" }] } }),
            json!({ "type": "response.output_item.added", "output_index": 2, "item": {
                "type": "function_call", "call_id": "c1", "name": "look", "arguments": "" } }),
            json!({ "type": "response.function_call_arguments.delta", "output_index": 2,
                "delta": "{\"a\":1}" }),
            json!({ "type": "response.output_item.done", "output_index": 2, "item": {
                "type": "function_call", "call_id": "c1", "name": "look",
                "arguments": "{\"a\":1}" } }),
            json!({ "type": "response.completed", "response": { "status": "completed",
                "error": null, "output": [], "usage": { "input_tokens": 100, "output_tokens": 7,
                    "input_tokens_details": { "cached_tokens": 90 } } } }),
        ],
    }
}

fn full(format: RequestFormat) -> Answer {
    let events: Vec<Value> = opening(format).into_iter().chain(closing(format)).collect();
    Answer::stream(&events, End::Finished)
}

fn text_of(reply: &Reply) -> String {
    reply
        .parts
        .iter()
        .filter_map(|part| match part {
            Part::Text { text } => Some(text.as_str()),
            _ => None,
        })
        .collect()
}

#[tokio::test]
async fn a_whole_answer_arrives_and_goes_back_unchanged() {
    for format in FORMATS {
        let server = Server::start(vec![full(format), full(format)]).await;
        let mut chat = question();
        let (result, events) = run(&server, format, &chat).await;
        let reply = result.unwrap_or_else(|f| panic!("{format:?}: {:?}", f.error));

        assert_eq!(text_of(&reply), "Grüße", "{format:?}");
        assert_eq!(reply.finish, Some(Finish::ToolCalls), "{format:?}");
        assert_eq!(reply.usage.input, Some(100), "{format:?}");
        assert_eq!(reply.usage.cache_read, Some(90), "{format:?}");
        assert_eq!(reply.usage.output, Some(7), "{format:?}");
        assert_eq!(reply.usage.reported_cost, None, "{format:?}");
        assert!(events.contains(&StreamEvent::Thinking("Hm".into())), "{format:?}");
        assert!(events.contains(&StreamEvent::Text("Grüße".into())), "{format:?}");
        assert!(
            reply.parts.contains(&Part::ToolCall {
                id: "c1".into(),
                name: "look".into(),
                arguments: "{\"a\":1}".into(),
            }),
            "{format:?}: {:?}",
            reply.parts
        );

        // The next request carries the answer, the call's result, and the model's own thinking.
        chat.turns.push(Turn {
            role: Role::Assistant,
            parts: reply.parts,
        });
        chat.turns.push(Turn {
            role: Role::User,
            parts: vec![Part::ToolResult {
                call_id: "c1".into(),
                content: "found it".into(),
                is_error: false,
                summary: "Found it".into(),
                run: None,
                request: None,
            }],
        });
        run(&server, format, &chat).await.0.unwrap();
        let sent = server.requests.lock().unwrap()[1].to_string();
        let thinking = match format {
            RequestFormat::ChatCompletions => "\"reasoning_content\":\"Hm\"",
            RequestFormat::Messages => "\"signature\":\"signed\"",
            RequestFormat::Responses => "\"encrypted_content\":\"signed\"",
        };
        assert!(sent.contains(thinking), "{format:?}: {sent}");
        assert!(sent.contains("found it"), "{format:?}: {sent}");
        assert_eq!(server.count(), 2, "{format:?}");
    }
}

#[tokio::test]
async fn another_model_never_gets_the_first_ones_thinking() {
    for format in FORMATS {
        let server = Server::start(vec![full(format)]).await;
        let mut chat = question();
        let replay = json!({ "type": "thinking", "secret_thought": "signed" });
        chat.turns.push(Turn {
            role: Role::Assistant,
            parts: vec![
                Part::Thinking {
                    text: "Hm".into(),
                    model: "model-b".into(),
                    replay,
                },
                Part::ToolCall {
                    id: "c0".into(),
                    name: "look".into(),
                    arguments: "not json".into(),
                },
            ],
        });
        run(&server, format, &chat).await.0.unwrap();
        let sent = server.requests.lock().unwrap()[0].to_string();
        assert!(!sent.contains("secret_thought"), "{format:?}: {sent}");
        assert!(sent.contains("unreadable_arguments"), "{format:?}: {sent}");
    }
}

#[tokio::test]
async fn a_refused_key_is_sent_once() {
    for format in FORMATS {
        let server = Server::start(vec![Answer::error(401, ""), full(format)]).await;
        let failure = run(&server, format, &question()).await.0.unwrap_err();
        assert_eq!(failure.error.kind, ErrorKind::KeyRefused, "{format:?}");
        assert!(failure.partial.is_none(), "{format:?}");
        assert_eq!(server.count(), 1, "{format:?}");
    }
}

#[tokio::test]
async fn a_refusal_is_passed_on_in_the_providers_words_and_never_repeated() {
    for format in FORMATS {
        let said = "I'm sorry, I can't help with that request.";
        let refusal = Answer {
            body: json!({ "code": "no", "error": said }).to_string(),
            ..Answer::error(403, "")
        };
        let server = Server::start(vec![refusal, full(format)]).await;
        let mut target = target(&server, format);
        target.endpoint.kind = ConnectionKind::Orbit;
        let failure = run_with(&server, &target, &question(), &rules()).await.0.unwrap_err();
        assert_eq!(failure.error.kind, ErrorKind::Refused, "{format:?}");
        assert!(failure.error.message.contains(said), "{}", failure.error.message);
        assert!(!failure.error.message.contains("Test"), "it isn't the connection's doing");
        assert_eq!(server.count(), 1, "{format:?}");
    }
}

#[tokio::test]
async fn a_limit_is_waited_out_but_not_forever() {
    for format in FORMATS {
        let limit = Answer::error(429, "retry-after: 0\r\n");
        let server = Server::start(vec![limit.clone(), full(format)]).await;
        let (result, events) = run(&server, format, &question()).await;
        assert!(result.is_ok(), "{format:?}");
        assert!(matches!(events[0], StreamEvent::Waiting { .. }), "{format:?}");
        assert_eq!(server.count(), 2, "{format:?}");

        let server = Server::start(vec![limit; 4]).await;
        let failure = run(&server, format, &question()).await.0.unwrap_err();
        assert!(
            matches!(failure.error.kind, ErrorKind::RateLimited { .. }),
            "{format:?}"
        );
        assert_eq!(server.count(), 3, "{format:?}");

        // An hour is the user's decision, not ours.
        let server = Server::start(vec![Answer::error(429, "retry-after: 3600\r\n"); 2]).await;
        assert!(run(&server, format, &question()).await.0.is_err(), "{format:?}");
        assert_eq!(server.count(), 1, "{format:?}");
    }
}

#[tokio::test]
async fn a_drop_before_any_output_is_tried_again() {
    for format in FORMATS {
        let nothing = Answer::stream(&[], End::Dropped);
        let error = Answer::stream(
            &[json!({ "type": "error", "error": { "type": "overloaded_error", "message": "x" } })],
            End::Finished,
        );
        let server = Server::start(vec![nothing, error, full(format)]).await;
        let reply = run(&server, format, &question()).await.0;
        assert_eq!(text_of(&reply.unwrap()), "Grüße", "{format:?}");
        assert_eq!(server.count(), 3, "{format:?}");
    }
}

#[tokio::test]
async fn a_drop_partway_keeps_what_arrived_and_never_asks_again() {
    for format in FORMATS {
        for end in [End::Dropped, End::Finished] {
            let cut = Answer::stream(&opening(format), end);
            let server = Server::start(vec![cut, full(format)]).await;
            let failure = run(&server, format, &question()).await.0.unwrap_err();
            let partial = failure.partial.expect("the partial answer");
            assert_eq!(failure.error.kind, ErrorKind::Network, "{format:?}");
            assert_eq!(text_of(&partial), "Grüße", "{format:?}");
            assert_eq!(partial.finish, None, "{format:?}");
            assert_eq!(server.count(), 1, "{format:?}");
        }
    }
}

#[tokio::test]
async fn stop_keeps_what_arrived() {
    for format in FORMATS {
        let open = Answer::stream(&opening(format), End::Silent);
        let server = Server::start(vec![open, full(format)]).await;
        let cancel = CancellationToken::new();
        let stop = cancel.clone();
        let failure = send(
            Outgoing {
                clients: &HttpClients::new().unwrap(),
                rules: &rules,
                log: &Log::default(),
                policy: RetryPolicy::default(),
            },
            &target(&server, format),
            &question(),
            &cancel,
            &mut |event| {
                if matches!(event, StreamEvent::Text(_)) {
                    stop.cancel();
                }
            },
        )
        .await
        .unwrap_err();
        assert_eq!(failure.error.kind, ErrorKind::Cancelled, "{format:?}");
        let partial = failure.partial.expect("the partial answer");
        assert_eq!(text_of(&partial), "Grüße", "{format:?}");
        assert_eq!(server.count(), 1, "{format:?}");
    }
}

#[tokio::test]
async fn a_login_saved_while_waiting_is_hidden_from_the_next_try() {
    for format in FORMATS {
        let limit = Answer::error(429, "retry-after: 0\r\n");
        let server = Server::start(vec![limit, full(format)]).await;
        let asked = std::sync::atomic::AtomicUsize::new(0);
        let nothing_known = SendRules {
            local_ai_only: false,
            scrubber: Some(Arc::new(
                OutboundScrubber::new(&[], b"key".to_vec().into(), Arc::new(|_: &str, _: &str| Some(1)))
                    .unwrap(),
            )),
        };
        send(
            Outgoing {
                clients: &HttpClients::new().unwrap(),
                rules: &|| match asked.fetch_add(1, std::sync::atomic::Ordering::SeqCst) {
                    0 => nothing_known.clone(),
                    _ => rules(),
                },
                log: &Log::default(),
                policy: RetryPolicy::default(),
            },
            &target(&server, format),
            &leaky(),
            &CancellationToken::new(),
            &mut |_| {},
        )
        .await
        .unwrap();
        let sent = server.requests.lock().unwrap();
        assert!(sent[0].to_string().contains("hunter2"), "{format:?}");
        assert!(!sent[1].to_string().contains("hunter2"), "{format:?}");
    }
}

#[tokio::test]
async fn thinking_is_asked_for_the_way_each_provider_wants() {
    use RequestFormat::{ChatCompletions, Messages, Responses};
    use ThinkingLevel::{High, Low, Max, Medium, Off};
    use ThinkingStyle as Style;
    let all = Thinking::Levels(vec![Off, Low, Medium, High, Max]);
    let always = Thinking::Levels(vec![Low, High]);
    let cases = [
        (ChatCompletions, Style::Effort, &all, Off, json!({ "reasoning_effort": "none" })),
        (ChatCompletions, Style::Effort, &Thinking::OnOff, Medium, json!({ "reasoning_effort": "medium" })),
        (ChatCompletions, Style::OpenRouter, &all, High, json!({ "reasoning": { "effort": "high" } })),
        (ChatCompletions, Style::OpenRouter, &all, Off, json!({ "reasoning": { "enabled": false } })),
        (ChatCompletions, Style::OpenRouter, &Thinking::OnOff, Medium, json!({ "reasoning": { "enabled": true } })),
        (ChatCompletions, Style::Switch, &all, High, json!({ "thinking": { "type": "enabled" } })),
        (ChatCompletions, Style::SwitchAndEffort, &all, Off, json!({ "thinking": { "type": "disabled" } })),
        (ChatCompletions, Style::SwitchAndEffort, &always, High, json!({ "reasoning_effort": "high" })),
        (Responses, Style::Effort, &all, Max, json!({ "reasoning": { "effort": "max" } })),
        (Responses, Style::EffortUpToXhigh, &all, Max, json!({ "reasoning": { "effort": "xhigh" } })),
        (Responses, Style::Effort, &all, Off, json!({ "reasoning": { "effort": "none" } })),
        (Messages, Style::Adaptive, &all, High, json!({ "output_config": { "effort": "high" },
            "thinking": { "type": "adaptive", "display": "summarized" } })),
        (Messages, Style::Adaptive, &all, Off, json!({ "thinking": { "type": "between_tools" } })),
        (Messages, Style::Budget, &all, High, json!({ "thinking": { "type": "enabled", "budget_tokens": 8000 } })),
    ];
    for (format, style, kind, level, wanted) in cases {
        let server = Server::start(vec![full(format)]).await;
        let mut target = target(&server, format);
        target.thinking = Some(ThinkingSetting {
            kind: kind.clone(),
            level: Some(level),
            style,
            off: Some("between_tools".into()),
        });
        run_with(&server, &target, &question(), &rules()).await.0.unwrap();
        let sent = server.requests.lock().unwrap()[0].clone();
        let mut said = serde_json::Map::new();
        for key in ["reasoning_effort", "reasoning", "thinking", "output_config"] {
            if let Some(value) = sent.get(key) {
                said.insert(key.into(), value.clone());
            }
        }
        assert_eq!(Value::Object(said), wanted, "{format:?} {style:?} {level:?}");
    }

    // Nothing is known, so nothing is said: a guess can be refused.
    for format in FORMATS {
        let server = Server::start(vec![full(format)]).await;
        let mut target = target(&server, format);
        target.thinking = None;
        run_with(&server, &target, &question(), &rules()).await.0.unwrap();
        let sent = server.requests.lock().unwrap()[0].to_string();
        assert!(!sent.contains("reasoning") && !sent.contains("thinking"), "{format:?}: {sent}");
    }
}

/// A chat with the password everywhere one can end up.
fn leaky() -> ChatRequest {
    let encoded = json!({ "login": PASSWORD }).to_string();
    let mut chat = question();
    chat.system.push(format!("Focus: {PASSWORD}"));
    chat.turns.push(Turn {
        role: Role::Assistant,
        parts: vec![Part::ToolCall {
            id: "c1".into(),
            name: "look".into(),
            arguments: encoded.clone(),
        }],
    });
    chat.turns.push(Turn {
        role: Role::User,
        parts: vec![Part::ToolResult {
            call_id: "c1".into(),
            content: format!("{encoded} password={PASSWORD}"),
            is_error: true,
            summary: "Read it".into(),
            run: None,
            request: None,
        }],
    });
    chat
}

#[tokio::test]
async fn a_cloud_model_never_gets_a_saved_login() {
    for format in FORMATS {
        let server = Server::start(vec![full(format)]).await;
        run(&server, format, &leaky()).await.0.unwrap();
        let sent = server.requests.lock().unwrap()[0].to_string();
        assert!(!sent.contains("hunter2"), "{format:?}: {sent}");
        assert_eq!(sent.matches("[TOKEN_1]").count(), 4, "{format:?}: {sent}");
        assert!(!sent.contains("Read it"), "{format:?}: {sent}");
    }
}

#[tokio::test]
async fn nothing_reaches_a_cloud_model_that_may_not() {
    let local_only = SendRules {
        local_ai_only: true,
        ..rules()
    };
    let locked = SendRules {
        local_ai_only: false,
        scrubber: None,
    };
    for format in FORMATS {
        for rules in [&local_only, &locked] {
            // The server is on `localhost`, but what it does with a request happens in a cloud.
            let server = Server::start(vec![full(format)]).await;
            let cloud = target(&server, format);
            let failure = run_with(&server, &cloud, &question(), rules).await.0.unwrap_err();
            assert_eq!(failure.error.kind, ErrorKind::Blocked, "{format:?}");
            assert_eq!(server.count(), 0, "{format:?}");

            let own = ModelTarget {
                runs_on: RunsOn::OwnDevice,
                ..cloud
            };
            assert!(run_with(&server, &own, &question(), rules).await.0.is_ok(), "{format:?}");
        }
    }
}
