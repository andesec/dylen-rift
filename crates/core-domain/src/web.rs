//! Web traffic as it is kept and shown in **HTTP**.

use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};

use crate::Exchange;

/// Who a request comes from.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TrafficSource {
    /// A run the user started.
    You,
    /// A run the agent asked for.
    Agent,
    /// One of the user's shell tabs.
    Shell,
    /// Sent from the editor in HTTP.
    Editor,
    /// Rift itself, when it looks into why a target doesn't answer.
    Rift,
}

/// What Rift knows about an exchange beyond what the Gateway saw.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TrafficOrigin {
    pub source: TrafficSource,
    /// The queue item it belongs to.
    pub run_id: Option<String>,
    /// The message this one was made from in the editor.
    pub parent_id: Option<i64>,
    /// The saved login it was sent with. The kept request has its name instead of its value.
    pub login_label: Option<String>,
}

/// An exchange on its way to being kept.
#[derive(Debug, Clone)]
pub struct Traffic {
    pub engagement_id: String,
    pub origin: TrafficOrigin,
    pub exchange: Exchange,
}

/// One line of the list. Holds nothing secret: `path` has known secrets hidden, no query.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct HttpRow {
    /// Counts up within an engagement and is shown as `#1204`.
    pub id: i64,
    pub at: DateTime<Utc>,
    pub source: TrafficSource,
    pub run_id: Option<String>,
    pub parent_id: Option<i64>,
    pub login_label: Option<String>,
    pub encrypted: bool,
    pub host: String,
    pub port: u16,
    /// `None` for a connection that isn't web traffic.
    pub method: Option<String>,
    pub path: String,
    pub has_query: bool,
    pub outcome: HttpOutcome,
    pub status: Option<u16>,
    /// Why it was blocked or got no answer, in the user's words.
    pub note: Option<String>,
    pub content_type: Option<String>,
    /// Size of the answer's body.
    pub size: u64,
    pub took_ms: u64,
    pub answer_kept: Kept,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum HttpOutcome {
    Answered,
    /// By the scope.
    Blocked,
    /// By the testing hours.
    OutsideHours,
    /// Rift couldn't read it for certain.
    NotSent,
    NoAnswer,
}

/// What became of the body of an answer.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum Kept {
    /// There is one, whole, or there was none.
    Whole,
    Shortened,
    /// Byte for byte the same as an earlier one.
    SameAs { id: i64 },
    /// One of many error pages of a scan that look alike. This one's body wasn't kept.
    Like { id: i64 },
    /// Rift couldn't keep up, or saving failed.
    LeftOut,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct HttpPage {
    /// Newest first.
    pub rows: Vec<HttpRow>,
    /// How many match the filter.
    pub matching: u64,
    /// How many there are without a filter.
    pub total: u64,
}

/// One message with everything that was kept of it.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct HttpMessage {
    pub row: HttpRow,
    /// With path and query.
    pub url: String,
    pub remark: Option<String>,
    pub request: HttpText,
    /// `None` when there was no answer.
    pub answer: Option<HttpText>,
}

/// One side of a message. Text that isn't UTF-8 has the usual replacement character in it.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct HttpText {
    /// First line and headers as they were, with line ends as `\n`.
    pub head: String,
    /// The body as it was received, for "exactly as it was". Unpacked only from chunks.
    pub body: String,
    /// The body unpacked and, for JSON, indented. The same as `body` when there is nothing to do.
    pub readable: String,
    pub kind: BodyKind,
    /// Of the body as it was received.
    pub size: u64,
    /// Not all of the body is here.
    pub shortened: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum BodyKind {
    Empty,
    Json,
    Html,
    Text,
    /// `body` and `readable` are empty, because it can't be shown as text.
    Binary,
}

/// The answers of two messages, line by line.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct HttpComparison {
    pub left: HttpRow,
    pub right: HttpRow,
    /// Empty when the bodies can't be compared as text. `same` is still right then.
    pub lines: Vec<ComparedLine>,
    pub same: bool,
    /// Too long or not text, so only size and content were compared.
    pub only_sizes: bool,
}

/// One line on each side. A line that is only on one side has `None` on the other.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ComparedLine {
    pub left: Option<Vec<ComparedPart>>,
    pub right: Option<Vec<ComparedPart>>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ComparedPart {
    pub text: String,
    pub differs: bool,
}

/// How keeping traffic goes in an engagement.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct HttpKeeping {
    pub state: KeepingState,
    /// Space the traffic takes on this computer.
    pub bytes: u64,
    pub messages: u64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum KeepingState {
    On,
    /// The key store didn't give out the key, so traffic is only there until Rift closes.
    Locked,
    /// Writing failed, for example because the disk is full.
    Failing,
}

/// A request as someone wrote it in the editor.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct HttpDraft {
    pub encrypted: bool,
    pub host: String,
    pub port: u16,
    /// First line, headers, an empty line and the body. Line ends may be `\n`.
    pub text: String,
    pub parent_id: Option<i64>,
    pub login_id: Option<String>,
}

/// Sent to the window as `http-event`, at most four times a second for each engagement.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct HttpEvent {
    pub engagement_id: String,
    pub newest_id: i64,
    pub total: u64,
}
