//! Keeps to the engagement's speed limit by making what is too early wait.

use std::sync::Mutex;
use std::time::Duration;

use tokio::time::Instant;

#[derive(Default)]
pub struct Pace {
    /// When the next one may go.
    next: Mutex<Option<Instant>>,
}

impl Pace {
    /// Waits for a turn. Turns are spread evenly, so there are no bursts.
    pub async fn turn(&self, per_second: u32) {
        let mine = {
            let mut next = self.next.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
            let mine = next.unwrap_or_else(Instant::now).max(Instant::now());
            *next = Some(mine + Duration::from_secs(1) / per_second.max(1));
            mine
        };
        tokio::time::sleep_until(mine).await;
    }
}
