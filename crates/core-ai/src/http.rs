//! Addresses, keys and errors, shared by every request to a server.

use std::time::Duration;

use core_domain::{ConnectionKind, RequestFormat};
use core_security::BaseSecretScrubber;
use reqwest::header::{HeaderMap, HeaderValue, CONTENT_TYPE, RETRY_AFTER};
use reqwest::{Client, Method, RequestBuilder, Response, StatusCode, Url};
use serde_json::Value;
use zeroize::Zeroizing;

use crate::error::{AiError, ErrorKind};
use crate::model::SendResult;

const CONNECT_TIMEOUT: Duration = Duration::from_secs(15);
/// A model may think this long without sending anything.
const SILENCE_TIMEOUT: Duration = Duration::from_secs(300);
/// The version every provider and gateway of this format accepts. Rift uses nothing newer.
const MESSAGES_VERSION: &str = "2023-06-01";
const MAX_LOG_CHARS: usize = 500;
const MAX_SHOWN_CHARS: usize = 200;

#[derive(Clone)]
pub struct HttpClients {
    proxied: Client,
    /// For servers on this computer: a system proxy must not see those requests, or their key.
    direct: Client,
}

impl HttpClients {
    pub fn new() -> Result<Self, reqwest::Error> {
        // Fails only when it is set already. `ring` needs no assembler or CMake to build on Windows.
        let _ = rustls::crypto::ring::default_provider().install_default();
        let builder = || {
            Client::builder()
                .user_agent("DylenRift")
                .connect_timeout(CONNECT_TIMEOUT)
                .read_timeout(SILENCE_TIMEOUT)
                // Following a redirect would hand the key and the chat to another address.
                .redirect(reqwest::redirect::Policy::none())
        };
        Ok(Self {
            proxied: builder().build()?,
            direct: builder().no_proxy().build()?,
        })
    }
}

/// A server with the key to use it.
#[derive(Clone)]
pub struct Endpoint {
    /// How the user knows this connection. Used in messages.
    pub name: String,
    pub kind: ConnectionKind,
    /// From `normalize_address`.
    pub base_url: String,
    pub key: Option<Zeroizing<String>>,
}

/// Cleans up a typed address, or says in plain words what is wrong with it.
pub fn normalize_address(typed: &str) -> Result<String, String> {
    const INVALID: &str = "That address isn't valid. It should look like https://example.com/v1.";
    let typed = typed.trim();
    if typed.is_empty() {
        return Err("Enter the server's address.".into());
    }
    let with_scheme = if typed.contains("://") {
        typed.to_string()
    } else {
        let guess = Url::parse(&format!("http://{typed}")).map_err(|_| INVALID.to_string())?;
        let scheme = if is_this_computer(&guess) { "http" } else { "https" };
        format!("{scheme}://{typed}")
    };
    let mut url = Url::parse(&with_scheme).map_err(|_| INVALID.to_string())?;
    if !matches!(url.scheme(), "http" | "https") || url.host_str().is_none() {
        return Err(INVALID.into());
    }
    if !url.username().is_empty() || url.password().is_some() {
        return Err("Take the username and password out of the address and use the key field.".into());
    }
    url.set_query(None);
    url.set_fragment(None);
    let mut clean = url.as_str().trim_end_matches('/').to_string();
    // People often paste the full address from an example.
    for ending in ["/chat/completions", "/responses", "/messages", "/models"] {
        if let Some(base) = clean.strip_suffix(ending) {
            clean = base.trim_end_matches('/').to_string();
            break;
        }
    }
    Ok(clean)
}

fn is_this_computer(url: &Url) -> bool {
    let host = url.host_str().unwrap_or("");
    let host = host.trim_start_matches('[').trim_end_matches(']');
    host == "localhost"
        || host.ends_with(".localhost")
        || host
            .parse::<std::net::IpAddr>()
            .is_ok_and(|ip| ip.is_loopback())
}

impl Endpoint {
    /// The address of an API path such as `models`. Adds `/v1` when the base has no version.
    pub(crate) fn api_url(&self, path: &str) -> String {
        let last = self.base_url.rsplit('/').next().unwrap_or("");
        let versioned = last
            .strip_prefix('v')
            .is_some_and(|rest| rest.starts_with(|c: char| c.is_ascii_digit()));
        if versioned {
            format!("{}/{path}", self.base_url)
        } else {
            format!("{}/v1/{path}", self.base_url)
        }
    }

    /// The server's address without a version at its end.
    pub(crate) fn root_url(&self) -> &str {
        self.base_url.strip_suffix("/v1").unwrap_or(&self.base_url)
    }

    pub(crate) fn request(
        &self,
        clients: &HttpClients,
        method: Method,
        url: &str,
        format: RequestFormat,
    ) -> SendResult<RequestBuilder> {
        let url = Url::parse(url).map_err(|err| {
            AiError::new(
                ErrorKind::Fatal,
                format!("The address of {} isn't valid.", self.name),
                err.to_string(),
            )
        })?;
        let client = if is_this_computer(&url) {
            &clients.direct
        } else {
            &clients.proxied
        };
        let mut request = client.request(method, url);
        if format == RequestFormat::Messages {
            request = request.header("anthropic-version", MESSAGES_VERSION);
        }
        let Some(key) = &self.key else {
            return Ok(request);
        };
        // Orbit and OpenRouter take a bearer key for every format; Anthropic has its own header.
        let own_header = format == RequestFormat::Messages
            && !matches!(self.kind, ConnectionKind::Orbit | ConnectionKind::OpenRouter);
        let (name, text) = if own_header {
            ("x-api-key", Zeroizing::new(key.to_string()))
        } else {
            ("authorization", Zeroizing::new(format!("Bearer {}", key.as_str())))
        };
        let mut value = HeaderValue::from_str(&text).map_err(|_| {
            AiError::new(
                ErrorKind::KeyRefused,
                "The key has characters that can't be part of a key. Copy it again.",
                "key is not a valid header value",
            )
        })?;
        value.set_sensitive(true);
        Ok(request.header(name, value))
    }

    /// Nothing answered, or the connection broke off.
    pub(crate) fn network_error(&self, err: &reqwest::Error) -> AiError {
        if err.is_connect() {
            let message = format!(
                "{} isn't answering. Check that it is running and that the address is right.",
                self.name
            );
            return AiError::new(ErrorKind::Unreachable, message, error_chain(err));
        }
        let message = if err.is_timeout() {
            format!("{} took too long to answer.", self.name)
        } else {
            format!("The connection to {} broke off.", self.name)
        };
        AiError::new(ErrorKind::Network, message, error_chain(err))
    }

    /// Checks a response's status, and turns a failure into something the user can act on.
    pub(crate) async fn check(&self, response: Response) -> SendResult<Response> {
        let status = response.status();
        if status.is_success() {
            return Ok(response);
        }
        let headers = response.headers().clone();
        let body = read_limited(response, 64 * 1024).await.unwrap_or_default();
        let body: Value = serde_json::from_slice(&body).unwrap_or(Value::Null);
        Err(self.status_error(status, &headers, &body))
    }

    fn status_error(&self, status: StatusCode, headers: &HeaderMap, body: &Value) -> AiError {
        let none = Value::Null;
        let error = error_in(body).unwrap_or(&none);
        // Some providers put the code beside a plain sentence instead of inside an object.
        let code = match error_name(error) {
            "" => error_name(body),
            code => code,
        };
        let retry_after = headers
            .get(RETRY_AFTER)
            .and_then(|v| v.to_str().ok()?.trim().parse::<u64>().ok())
            .map(Duration::from_secs);
        let from_orbit = headers.get("x-orbit-error").is_some_and(|v| v == "1");
        self.describe(status.as_u16(), code, error, retry_after, from_orbit)
    }

    /// An error sent inside an answer that had started normally.
    pub(crate) fn stream_error(&self, error: &Value) -> AiError {
        let code = error["code"].as_u64().or_else(|| error["status"].as_u64());
        let name = error_name(error);
        let status = match (code, name) {
            (Some(code @ 400..=599), _) => code as u16,
            (_, n) if n.contains("rate_limit") => 429,
            (_, n) if n.contains("invalid_request") || n.contains("context_length") => 400,
            (_, n) if n.contains("authentication") => 401,
            _ => 500,
        };
        self.describe(status, name, error, None, self.kind == ConnectionKind::Orbit)
    }

    fn describe(
        &self,
        status: u16,
        code: &str,
        error: &Value,
        retry_after: Option<Duration>,
        from_orbit: bool,
    ) -> AiError {
        let known = from_orbit.then(|| orbit_error(code)).flatten();
        // Orbit marks its own errors. Any other comes from the provider behind it, and blaming
        // Orbit would send the user to the wrong place.
        let name = if self.kind == ConnectionKind::Orbit && known.is_none() {
            "This model's provider"
        } else {
            &self.name
        };
        let (kind, message) = match known {
            Some(known) => known,
            None => match (status, code) {
                (_, "context_length_exceeded") => (
                    ErrorKind::Fatal,
                    "This chat is longer than the model can read.".to_string(),
                ),
                (402, _) | (_, "insufficient_quota" | "billing_error") => (
                    ErrorKind::NeedsAction,
                    format!("{name} says there is no credit left for this. Add credit there, then try again."),
                ),
                (300..=399, _) => (
                    ErrorKind::Fatal,
                    format!("{name} has moved to another address. Update it in AI connections."),
                ),
                (401, _) => (
                    ErrorKind::KeyRefused,
                    if self.key.is_some() {
                        format!("{name} refused the key. Check it in AI connections.")
                    } else {
                        format!("{name} needs a key. Add it in AI connections.")
                    },
                ),
                (403, _) => {
                    // The words are the provider's answer to the user, like a model's own refusal.
                    let words = self.clean_words(error, MAX_SHOWN_CHARS);
                    let said = if words.is_empty() {
                        ".".to_string()
                    } else {
                        format!(": “{words}”")
                    };
                    (
                        ErrorKind::Refused,
                        format!("{name} turned this request down{said} It may not take security work, or your account may not have access to this model. Another model may answer."),
                    )
                }
                (404 | 405, _) => (
                    ErrorKind::Fatal,
                    format!("{name} doesn't have this model or address."),
                ),
                (413, _) => (
                    ErrorKind::Fatal,
                    format!("This message is too large for {name}."),
                ),
                (424, _) => (
                    ErrorKind::NeedsAction,
                    format!("Something needs your attention in {name} first."),
                ),
                (429, _) => (
                    ErrorKind::RateLimited { retry_after },
                    match retry_after {
                        Some(wait) => format!(
                            "{name} is limiting requests. Try again in {}.",
                            spoken(wait)
                        ),
                        None => format!("{name} is limiting requests. Try again in a moment."),
                    },
                ),
                (408 | 500..=599, _) => (
                    ErrorKind::Server,
                    format!("{name} has a problem on its side. Try again in a moment."),
                ),
                _ => (
                    ErrorKind::Fatal,
                    format!("{name} couldn't use this request. Another model may work."),
                ),
            },
        };
        AiError::new(kind, message, self.log_text(status, code, error))
    }

    /// The provider's own words for the log. They can repeat the key or part of the chat, so they
    /// are cleaned and kept short.
    fn log_text(&self, status: u16, code: &str, error: &Value) -> String {
        let words = self.clean_words(error, MAX_LOG_CHARS);
        format!("status {status}, code {code:?}: {words}")
    }

    fn clean_words(&self, error: &Value, max_chars: usize) -> String {
        let words = error["message"].as_str().or(error.as_str()).unwrap_or("");
        let known: Vec<Zeroizing<String>> = self.key.iter().cloned().collect();
        BaseSecretScrubber::new(&known)
            .scrub(words.trim())
            .chars()
            .take(max_chars)
            .collect()
    }
}

/// What to do about an error Orbit made itself. Its codes are listed in Orbit's server contract.
fn orbit_error(code: &str) -> Option<(ErrorKind, String)> {
    let (kind, message) = match code {
        "server_key" => (
            ErrorKind::KeyRefused,
            "Orbit doesn't know this key. Make a new one in Orbit and paste it in AI connections.",
        ),
        "provider_key_missing" => (
            ErrorKind::NeedsAction,
            "Orbit has no key for this model's provider. Add it in Orbit, then try again.",
        ),
        "provider_key_refused" => (
            ErrorKind::NeedsAction,
            "The provider refused Orbit's key for this model. Check it in Orbit, then try again.",
        ),
        "sign_in_needed" => (
            ErrorKind::NeedsAction,
            "Orbit needs you to sign in to this model's provider again.",
        ),
        "plan_use_off" => (
            ErrorKind::NeedsAction,
            "Using your plan from other apps is turned off in Orbit. Turn it on there to use this model.",
        ),
        "consent_needed" => (
            ErrorKind::NeedsAction,
            "Orbit needs your consent before it uses this model. Give it in Orbit, then try again.",
        ),
        "subscription_needed" => (
            ErrorKind::NeedsAction,
            "This model needs a subscription in Orbit.",
        ),
        "wrong_format" => (
            ErrorKind::Fatal,
            "Orbit changed how this model is reached. Load its models again in AI connections.",
        ),
        "model_not_served" => (
            ErrorKind::Fatal,
            "Orbit no longer offers this model. Choose another one, or turn it on in Orbit.",
        ),
        "too_large" => (ErrorKind::Fatal, "This message is too large for Orbit."),
        "server_busy" => (
            ErrorKind::RateLimited { retry_after: None },
            "Orbit is busy with other requests. Try again in a moment.",
        ),
        "provider_unreachable" => (
            ErrorKind::Server,
            "Orbit can't reach this model's provider. Check the Mac's internet connection.",
        ),
        _ => return None,
    };
    Some((kind, message.to_string()))
}

/// The error object in a body or event, if it has one.
pub(crate) fn error_in(value: &Value) -> Option<&Value> {
    match &value["error"] {
        Value::Null if value["type"] == "error" => Some(value),
        Value::Null => None,
        error => Some(error),
    }
}

/// An error's code or type, whichever is a word.
fn error_name(error: &Value) -> &str {
    error["code"]
        .as_str()
        .or_else(|| error["type"].as_str())
        .unwrap_or("")
}

fn spoken(wait: Duration) -> String {
    let seconds = wait.as_secs();
    match seconds {
        0..=1 => "a second".into(),
        2..=90 => format!("{seconds} seconds"),
        91..=5400 => format!("{} minutes", seconds.div_ceil(60)),
        _ => format!("{} hours", seconds.div_ceil(3600)),
    }
}

/// Every cause, because reqwest's own text leaves out the useful part. The address is left out: it
/// says nothing the connection doesn't.
fn error_chain(err: &reqwest::Error) -> String {
    let mut text = String::new();
    let mut cause: Option<&dyn std::error::Error> = std::error::Error::source(err);
    while let Some(current) = cause {
        if !text.is_empty() {
            text.push_str(": ");
        }
        text.push_str(&current.to_string());
        cause = current.source();
    }
    text
}

pub(crate) fn content_type(response: &Response) -> &str {
    response
        .headers()
        .get(CONTENT_TYPE)
        .and_then(|v| v.to_str().ok())
        .unwrap_or("")
}

pub(crate) enum ReadError {
    Network(reqwest::Error),
    TooLarge,
}

pub(crate) async fn read_limited(mut response: Response, max: usize) -> Result<Vec<u8>, ReadError> {
    let mut body = Vec::new();
    while let Some(chunk) = response.chunk().await.map_err(ReadError::Network)? {
        if body.len() + chunk.len() > max {
            return Err(ReadError::TooLarge);
        }
        body.extend_from_slice(&chunk);
    }
    Ok(body)
}

impl Endpoint {
    /// Reads a JSON answer of at most `max` bytes.
    pub(crate) async fn read_json(&self, response: Response, max: usize) -> SendResult<Value> {
        let unreadable = |detail: String| {
            AiError::new(
                ErrorKind::Fatal,
                format!(
                    "{} answered with something Rift can't read. Check the address.",
                    self.name
                ),
                detail,
            )
        };
        let body = read_limited(response, max).await.map_err(|err| match err {
            ReadError::Network(err) => self.network_error(&err),
            ReadError::TooLarge => unreadable(format!("answer larger than {max} bytes")),
        })?;
        serde_json::from_slice(&body).map_err(|err| unreadable(err.to_string()))
    }
}
