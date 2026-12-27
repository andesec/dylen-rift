//! Sends a chat to a model and streams the answer.

use std::time::{Duration, Instant};

use core_domain::{
    ConnectionKind, RequestFormat, RunsOn, Thinking, ThinkingLevel, ThinkingStyle, Usage,
};
use reqwest::header::CONTENT_TYPE;
use reqwest::Method;
use serde_json::Value;
use tokio_util::sync::CancellationToken;

use crate::error::{AiError, ErrorKind};
use crate::guard::SendRules;
use crate::http::{content_type, Endpoint, HttpClients};
use crate::model::{ChatRequest, Decoder, Finish, Part, Reply, SendResult, StreamEvent};
use crate::sse::SseParser;
use crate::{chat_completions, messages, responses};

const MAX_ANSWER_BYTES: usize = 64 * 1024 * 1024;

#[derive(Clone)]
pub struct ModelTarget {
    pub endpoint: Endpoint,
    pub format: RequestFormat,
    pub runs_on: RunsOn,
    /// The ID in the server's list.
    pub model_id: String,
    /// The name that goes in the request body.
    pub request_model: String,
    /// `None` when nothing is known about its thinking, so nothing is said about it.
    pub thinking: Option<ThinkingSetting>,
    pub max_output: Option<u64>,
    /// What the call is for, such as `chat`. Orbit shows it in its own usage list.
    pub purpose: String,
}

/// What a request says about thinking.
#[derive(Debug, Clone, PartialEq)]
pub struct ThinkingSetting {
    pub kind: Thinking,
    /// One of `kind`'s choices. `None` when it has none.
    pub level: Option<ThinkingLevel>,
    pub style: ThinkingStyle,
    /// See `ReportedModel::thinking_off`.
    pub off: Option<String>,
}

impl ThinkingSetting {
    /// Whether the model will think.
    pub(crate) fn is_on(&self) -> bool {
        self.kind != Thinking::None && self.level != Some(ThinkingLevel::Off)
    }

    /// The effort to ask for. A plain switch has no levels, but some providers want one anyway.
    pub(crate) fn effort(&self) -> &'static str {
        match (self.level, self.style) {
            (Some(ThinkingLevel::Off), _) => "none",
            (Some(ThinkingLevel::Max), ThinkingStyle::EffortUpToXhigh) => "xhigh",
            (Some(level), _) => level.name(),
            (None, _) => "medium",
        }
    }
}

impl ModelTarget {
    /// Who wrote a piece of thinking. The same model reached through another account can't read
    /// it back, so the address counts too.
    pub(crate) fn author(&self) -> String {
        format!("{} {}", self.endpoint.base_url, self.request_model)
    }
}

#[derive(Debug, Clone, Copy)]
pub struct RetryPolicy {
    /// Tries in all, the first one included.
    pub tries: u32,
    /// The wait before the second try. Each later one is four times as long.
    pub first_wait: Duration,
    /// When a provider asks for more patience than this, the user decides instead.
    pub longest_wait: Duration,
}

impl Default for RetryPolicy {
    fn default() -> Self {
        Self {
            tries: 3,
            first_wait: Duration::from_secs(1),
            longest_wait: Duration::from_secs(60),
        }
    }
}

#[derive(Debug, Clone)]
pub struct Failure {
    pub error: AiError,
    /// What had arrived. It has already cost money, so it is kept and never asked for again
    /// without the user.
    pub partial: Option<Reply>,
}

/// How one request ended, for the call records.
pub struct CallEnd<'a> {
    pub error: Option<&'a AiError>,
    pub finish: Option<&'a Finish>,
    pub usage: &'a Usage,
    pub host: Option<&'a str>,
    pub first_output: Option<Duration>,
    pub duration: Duration,
}

/// Keeps a record of every request, the ones that fail and are tried again included.
pub trait CallLog: Send + Sync {
    /// Called before a request is sent. Returns the record's ID. If it can't be recorded, it isn't
    /// sent either: a cost nobody can see is worse than an error.
    fn start(&self) -> Result<String, String>;
    fn finish(&self, id: &str, end: CallEnd<'_>);
}

/// Everything around a request that isn't part of it.
pub struct Outgoing<'a> {
    pub clients: &'a HttpClients,
    /// Asked before every try: waiting for a limit can take a minute, and a login can be saved or
    /// **Local AI only** turned on meanwhile.
    pub rules: &'a (dyn Fn() -> SendRules + Send + Sync),
    pub log: &'a dyn CallLog,
    pub policy: RetryPolicy,
}

/// Sends `request` and calls `on_event` for everything that arrives. Tries again by itself only
/// while nothing has arrived, and only for problems that pass.
///
/// This is the only way to a model, and every request passes the engagement's rules here.
pub async fn send(
    out: Outgoing<'_>,
    target: &ModelTarget,
    request: &ChatRequest,
    cancel: &CancellationToken,
    on_event: &mut (dyn FnMut(StreamEvent) + Send),
) -> Result<Reply, Failure> {
    let mut body = match target.format {
        RequestFormat::ChatCompletions => chat_completions::body(target, request),
        RequestFormat::Messages => messages::body(target, request),
        RequestFormat::Responses => responses::body(target, request),
    };
    let unsent = |error| Failure {
        error,
        partial: None,
    };

    let policy = out.policy;
    let mut tried = 1;
    loop {
        if cancel.is_cancelled() {
            return Err(unsent(stopped()));
        }
        (out.rules)()
            .clear(target.runs_on, &mut body)
            .map_err(unsent)?;
        let body = body.to_string();
        let record = out.log.start().map_err(|detail| {
            unsent(AiError::new(
                ErrorKind::Fatal,
                "Rift couldn't record this AI call, so it wasn't sent.",
                detail,
            ))
        })?;
        let failure = match attempt(&out, target, &body, &record, cancel, on_event).await {
            Ok(reply) => return Ok(reply),
            Err(failure) => failure,
        };
        tracing::warn!(
            connection = %target.endpoint.name,
            model = %target.model_id,
            tried,
            kind = ?failure.error.kind,
            "model call failed: {}",
            failure.error.detail
        );
        let wait = match failure.error.kind {
            ErrorKind::RateLimited {
                retry_after: Some(wait),
            } => wait,
            _ => policy.first_wait * 4u32.saturating_pow(tried - 1),
        };
        if failure.partial.is_some()
            || !failure.error.is_temporary()
            || tried >= policy.tries
            || wait > policy.longest_wait
        {
            return Err(failure);
        }
        on_event(StreamEvent::Waiting {
            wait,
            reason: failure.error.message,
        });
        tokio::select! {
            biased;
            () = cancel.cancelled() => return Err(Failure { error: stopped(), partial: None }),
            () = tokio::time::sleep(wait) => {}
        }
        tried += 1;
    }
}

async fn attempt(
    out: &Outgoing<'_>,
    target: &ModelTarget,
    body: &str,
    record: &str,
    cancel: &CancellationToken,
    on_event: &mut (dyn FnMut(StreamEvent) + Send),
) -> Result<Reply, Failure> {
    let author = &target.author();
    let mut decoder: Box<dyn Decoder> = match target.format {
        RequestFormat::ChatCompletions => {
            Box::new(chat_completions::ChatCompletionsDecoder::new(author))
        }
        RequestFormat::Messages => Box::new(messages::MessagesDecoder::new(author)),
        RequestFormat::Responses => Box::new(responses::ResponsesDecoder::new(author)),
    };
    let started = Instant::now();
    let mut first_output = None;
    let ended = {
        let mut show = |event| {
            first_output.get_or_insert_with(|| started.elapsed());
            on_event(event);
        };
        // Dropping the request is what stops the model, so Stop wins over anything else.
        let result = tokio::select! {
            biased;
            () = cancel.cancelled() => Err(stopped()),
            result = receive(out.clients, target, body, decoder.as_mut(), &mut show) => result,
        };
        result
    };

    let mut reply = decoder.reply();
    let was_stopped = matches!(&ended, Err(error) if error.kind == ErrorKind::Cancelled);
    if was_stopped {
        reply.finish = None;
    }
    if reply.finish != Some(Finish::ToolCalls) {
        // An unfinished call can't be run, and a call without a result can't be sent back.
        reply.parts.retain(|part| !matches!(part, Part::ToolCall { .. }));
    }
    let error = match ended {
        // Once the provider said it was done, a connection that ends badly changes nothing.
        _ if reply.finish.is_some() => None,
        Ok(()) => Some(AiError::new(
            ErrorKind::Network,
            format!("The connection to {} broke off.", target.endpoint.name),
            "the stream ended without saying the answer was finished",
        )),
        Err(error) => Some(error),
    };
    out.log.finish(
        record,
        CallEnd {
            error: error.as_ref(),
            finish: reply.finish.as_ref(),
            usage: &reply.usage,
            host: reply.host.as_deref(),
            first_output,
            duration: started.elapsed(),
        },
    );
    match error {
        None => Ok(reply),
        Some(error) => Err(Failure {
            error,
            partial: first_output.is_some().then_some(reply),
        }),
    }
}

async fn receive(
    clients: &HttpClients,
    target: &ModelTarget,
    body: &str,
    decoder: &mut dyn Decoder,
    show: &mut (dyn FnMut(StreamEvent) + Send),
) -> SendResult<()> {
    let endpoint = &target.endpoint;
    let path = match target.format {
        RequestFormat::ChatCompletions => "chat/completions",
        RequestFormat::Messages => "messages",
        RequestFormat::Responses => "responses",
    };
    let mut request = endpoint
        .request(clients, Method::POST, &endpoint.api_url(path), target.format)?
        .header(CONTENT_TYPE, "application/json")
        .header("accept", "text/event-stream");
    if endpoint.kind == ConnectionKind::Orbit {
        request = request
            .header("X-Orbit-Model", &target.model_id)
            .header("X-Orbit-Kind", &target.purpose);
    }
    let response = request
        .body(body.to_string())
        .send()
        .await
        .map_err(|err| endpoint.network_error(&err))?;
    let mut response = endpoint.check(response).await?;

    let mut shown = Vec::new();
    let kind = content_type(&response);
    if kind.starts_with("application/json") || kind.starts_with("text/html") {
        // Not a stream: a server that only sends whole answers, or a web page at a wrong address.
        let answer = endpoint.read_json(response, MAX_ANSWER_BYTES).await?;
        let result = decoder.whole(&answer, &mut shown);
        shown.drain(..).for_each(show);
        return result.map_err(|err| endpoint.stream_error(&err.error));
    }

    let unreadable = |detail: String| {
        AiError::new(
            ErrorKind::Server,
            format!("{} sent an answer Rift can't read.", endpoint.name),
            detail,
        )
    };
    let mut parser = SseParser::default();
    let mut events = Vec::new();
    loop {
        let chunk = response
            .chunk()
            .await
            .map_err(|err| endpoint.network_error(&err))?;
        match &chunk {
            Some(bytes) => parser
                .push(bytes, &mut events)
                .map_err(|_| unreadable("one event was too large".into()))?,
            None => parser.finish(&mut events),
        }
        for data in events.drain(..) {
            if data == "[DONE]" {
                return Ok(());
            }
            if data.trim().is_empty() {
                continue;
            }
            let event: Value =
                serde_json::from_str(&data).map_err(|err| unreadable(err.to_string()))?;
            let result = decoder.event(&event, &mut shown);
            shown.drain(..).for_each(&mut *show);
            result.map_err(|err| endpoint.stream_error(&err.error))?;
        }
        if chunk.is_none() {
            return Ok(());
        }
    }
}

fn stopped() -> AiError {
    AiError::new(ErrorKind::Cancelled, "Stopped.", "cancelled by the user")
}
