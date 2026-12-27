//! The last check before anything leaves for a model.

use std::sync::Arc;

use core_domain::RunsOn;
use core_security::OutboundScrubber;
use serde_json::Value;

use crate::error::{AiError, ErrorKind};
use crate::model::SendResult;

/// What an engagement allows, as it is right now.
#[derive(Clone)]
pub struct SendRules {
    pub local_ai_only: bool,
    /// `None` when the saved logins can't be unlocked, so Rift doesn't know what to hide.
    pub scrubber: Option<Arc<OutboundScrubber>>,
}

impl SendRules {
    /// Whether anything may be sent to a model that runs there.
    pub fn allow(&self, runs_on: RunsOn) -> SendResult<()> {
        if runs_on == RunsOn::OwnDevice {
            return Ok(());
        }
        let message = if self.local_ai_only {
            "Local AI only is on for this engagement. Choose a model on your own device."
        } else if self.scrubber.is_none() {
            "Your saved logins are locked, so Rift can't hide them from a cloud model. Unlock them, or choose a model on your own device."
        } else {
            return Ok(());
        };
        Err(AiError::new(ErrorKind::Blocked, message, "blocked before sending"))
    }

    /// Checks a finished request body, and hides every secret in it when it goes to a cloud.
    pub(crate) fn clear(&self, runs_on: RunsOn, body: &mut Value) -> SendResult<()> {
        self.allow(runs_on)?;
        if runs_on == RunsOn::OwnDevice {
            return Ok(());
        }
        let hidden = self.scrubber.as_ref().map(|scrubber| scrubber.scrub_json(body));
        match hidden {
            Some(Ok(_)) => Ok(()),
            Some(Err(err)) => Err(AiError::new(
                ErrorKind::Blocked,
                "Rift couldn't check this message for your saved logins, so it wasn't sent.",
                err.to_string(),
            )),
            // `allow` refuses this already.
            None => Err(AiError::new(ErrorKind::Blocked, "Not sent.", "no scrubber")),
        }
    }
}
