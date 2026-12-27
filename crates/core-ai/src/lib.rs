//! Rift's connection to models: listing them, and sending a chat in the format each one expects.
//! All model traffic leaves the user's computer from here.

pub mod catalog;
mod chat_completions;
pub mod error;
pub mod guard;
mod http;
mod messages;
pub mod model;
mod responses;
pub mod send;
mod sse;

pub use catalog::{list_models, ModelList};
pub use error::{AiError, ErrorKind};
pub use guard::SendRules;
pub use http::{normalize_address, Endpoint, HttpClients};
pub use model::{ChatRequest, Finish, Part, Reply, Role, StreamEvent, ToolDefinition, Turn};
pub use send::{
    send, CallEnd, CallLog, Failure, ModelTarget, Outgoing, RetryPolicy, ThinkingSetting,
};
