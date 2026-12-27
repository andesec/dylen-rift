//! Runs a chat: puts a thread together for a model, lets the model look up what the engagement has
//! saved, and stores every step before the next one starts.

pub mod engine;
mod history;
pub mod lookups;
mod records;

pub use engine::{ChatEngine, ChatError, ChatErrorKind, ChatObserver, NewMessage};
pub use lookups::{Mention, WorkspaceFiles};
