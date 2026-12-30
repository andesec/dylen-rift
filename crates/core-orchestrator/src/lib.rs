//! Runs a chat: puts a thread together for a model, lets the model look up what the engagement has
//! saved, and stores every step before the next one starts.

mod actions;
pub mod engine;
mod history;
pub mod lookups;
pub mod privacy;
pub mod queue;
mod records;
pub mod requests;

pub use engine::{ChatEngine, ChatError, ChatErrorKind, ChatObserver, NewMessage};
pub use lookups::{Mention, WorkspaceFiles};
pub use requests::{compose, Composed, LoginHeader, SavedTraffic};
pub use queue::{Ask, Hold, Job, News, Queue, QueueView, Ran, Runner, Signal, What};
