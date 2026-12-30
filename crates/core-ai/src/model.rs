//! One shape for chats and answers, above the three request formats.

use core_domain::Usage;
use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::error::AiError;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Role {
    User,
    Assistant,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum Part {
    Text {
        text: String,
    },
    Thinking {
        /// What the provider lets the user read. Often empty.
        text: String,
        /// The model and address that wrote it. No other can use it, so it isn't sent to one.
        model: String,
        /// The provider's own block, sent back unchanged.
        replay: Value,
    },
    ToolCall {
        id: String,
        name: String,
        /// JSON as the model wrote it. It can be invalid, so whoever runs the call checks it.
        arguments: String,
    },
    ToolResult {
        call_id: String,
        content: String,
        is_error: bool,
        /// What the user reads about it. Never sent.
        summary: String,
        /// The queue item it came from, so the user can look at the run. Never sent.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        run: Option<String>,
        /// The number of the request it came from, for the same reason. Never sent.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        request: Option<i64>,
    },
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Turn {
    pub role: Role,
    pub parts: Vec<Part>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ToolDefinition {
    pub name: String,
    pub description: String,
    /// JSON Schema.
    pub parameters: Value,
}

#[derive(Debug, Clone, PartialEq)]
pub struct ChatRequest {
    /// Instructions, in blocks that are sent in order.
    pub system: Vec<String>,
    pub tools: Vec<ToolDefinition>,
    pub turns: Vec<Turn>,
    /// Tokens. `None` leaves it to the provider where the format allows that.
    pub max_output: Option<u64>,
    /// The same for every request of a thread, so a provider finds what it already read.
    pub cache_key: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Finish {
    Complete,
    /// The model waits for results. Its calls may only be run with this finish.
    ToolCalls,
    /// The answer hit a length limit.
    Length,
    /// The provider or model declined.
    Refused { reason: Option<String> },
}

#[derive(Debug, Clone, PartialEq)]
pub struct Reply {
    pub parts: Vec<Part>,
    /// `None` when the answer broke off or was stopped.
    pub finish: Option<Finish>,
    pub usage: Usage,
    /// The company that answered, when an aggregator says so.
    pub host: Option<String>,
}

#[derive(Debug, Clone, PartialEq)]
pub enum StreamEvent {
    Text(String),
    Thinking(String),
    /// The model started writing a tool call.
    ToolCall { name: String },
    /// Trying again by itself after this long. Nothing had arrived yet.
    Waiting { wait: std::time::Duration, reason: String },
}

/// Turns one format's events into the shared shape.
pub(crate) trait Decoder: Send {
    /// Handles one event. `out` gets what the user can see of it.
    fn event(&mut self, event: &Value, out: &mut Vec<StreamEvent>) -> Result<(), StreamError>;

    /// Handles a whole answer from a server that doesn't stream.
    fn whole(&mut self, body: &Value, out: &mut Vec<StreamEvent>) -> Result<(), StreamError>;

    /// The answer so far. `finish` stays `None` until the provider said it was done.
    fn reply(&mut self) -> Reply;
}

/// A problem reported inside a stream that had started normally.
#[derive(Debug)]
pub(crate) struct StreamError {
    /// The provider's error object.
    pub error: Value,
}

impl From<&Value> for StreamError {
    fn from(error: &Value) -> Self {
        Self {
            error: error.clone(),
        }
    }
}

pub(crate) type SendResult<T> = Result<T, AiError>;

/// Adds text to the last part if it is text, or starts a new one.
pub(crate) fn push_text(parts: &mut Vec<Part>, more: &str) {
    if let Some(Part::Text { text }) = parts.last_mut() {
        text.push_str(more);
    } else {
        parts.push(Part::Text {
            text: more.to_string(),
        });
    }
}

/// Reads a non-empty string field.
pub(crate) fn text_at<'a>(value: &'a Value, key: &str) -> Option<&'a str> {
    value.get(key)?.as_str().filter(|s| !s.is_empty())
}
