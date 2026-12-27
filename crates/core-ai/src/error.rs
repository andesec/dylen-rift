use std::time::Duration;

use thiserror::Error;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ErrorKind {
    RateLimited { retry_after: Option<Duration> },
    /// No connection could be made, so nothing was sent.
    Unreachable,
    /// The connection broke off after the request was sent.
    Network,
    /// The provider had a problem of its own.
    Server,
    /// The user pressed Stop.
    Cancelled,
    /// The key was refused.
    KeyRefused,
    /// The user has to change something outside Rift first, such as adding credit.
    NeedsAction,
    /// The provider turned the request down, for what it says or for whose account it is.
    Refused,
    /// Rift didn't send it: a rule of the engagement or a locked vault stands in the way.
    Blocked,
    /// Sending the same request again would fail the same way.
    Fatal,
}

/// `message` is written for the user. `detail` is for the log: a status and the provider's own
/// words with secrets removed, never shown in the app.
#[derive(Debug, Clone, Error)]
#[error("{message}")]
pub struct AiError {
    pub kind: ErrorKind,
    pub message: String,
    pub detail: String,
}

impl AiError {
    pub fn new(kind: ErrorKind, message: impl Into<String>, detail: impl Into<String>) -> Self {
        Self {
            kind,
            message: message.into(),
            detail: detail.into(),
        }
    }

    /// Whether trying again by itself can help.
    pub fn is_temporary(&self) -> bool {
        matches!(
            self.kind,
            ErrorKind::RateLimited { .. }
                | ErrorKind::Unreachable
                | ErrorKind::Network
                | ErrorKind::Server
        )
    }
}
