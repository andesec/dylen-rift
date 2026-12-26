//! Detects when the terminal enters interactive stream mode (`vim`, `less`, `python3 -i`,
//! `ssh`, or prompts missing OSC 133 returns) so command block tracking never corrupts input.

use std::time::{Duration, Instant};

const PROMPT_TIMEOUT: Duration = Duration::from_secs(3);

pub struct InteractiveDetector {
    alt_screen: bool,
    fg_pgrp_differs: bool,
    awaiting_command_prompt_since: Option<Instant>,
    last_state: bool,
}

impl Default for InteractiveDetector {
    fn default() -> Self {
        Self::new()
    }
}

impl InteractiveDetector {
    pub fn new() -> Self {
        Self {
            alt_screen: false,
            fg_pgrp_differs: false,
            awaiting_command_prompt_since: None,
            last_state: false,
        }
    }

    pub fn on_command_started(&mut self) {
        self.awaiting_command_prompt_since = Some(Instant::now());
    }

    pub fn on_prompt_returned(&mut self) {
        self.awaiting_command_prompt_since = None;
    }

    pub fn set_alt_screen(&mut self, active: bool) {
        self.alt_screen = active;
    }

    pub fn set_fg_pgrp_differs(&mut self, differs: bool) {
        self.fg_pgrp_differs = differs;
    }

    /// Returns `Some((is_interactive, reason))` whenever interactive state transitions.
    pub fn evaluate(&mut self) -> Option<(bool, String)> {
        let timed_out = self
            .awaiting_command_prompt_since
            .map(|t| t.elapsed() >= PROMPT_TIMEOUT)
            .unwrap_or(false);

        let (next, reason) = if self.alt_screen {
            (true, "Full-screen interactive program active".into())
        } else if self.fg_pgrp_differs {
            (true, "Foreground interactive process active".into())
        } else if timed_out {
            (true, "Waiting on interactive command stream".into())
        } else {
            (false, "Shell prompt ready".into())
        };

        if next != self.last_state {
            self.last_state = next;
            Some((next, reason))
        } else {
            None
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn transitions_cleanly_for_alt_screen_and_prompt_return() {
        let mut d = InteractiveDetector::new();
        assert!(d.evaluate().is_none());
        d.set_alt_screen(true);
        assert_eq!(d.evaluate().unwrap().0, true);
        assert!(d.evaluate().is_none());
        d.set_alt_screen(false);
        assert_eq!(d.evaluate().unwrap().0, false);
    }
}
