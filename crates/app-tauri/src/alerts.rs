//! Tells the user through the system when Rift needs them while they are doing something else.

use std::collections::HashSet;
use std::sync::Mutex;

use core_domain::QueueState;
use core_orchestrator::QueueView;
use tauri::{AppHandle, Manager};
use tauri_plugin_notification::NotificationExt;

use crate::AppState;

/// What was announced already, so nothing is said twice.
#[derive(Default)]
pub struct Alerts(Mutex<HashSet<String>>);

impl Alerts {
    /// Called with the queue of an engagement whenever it changes.
    pub fn queue_changed(&self, app: &AppHandle, view: &QueueView) {
        for item in &view.open {
            match item.state {
                QueueState::NeedsApproval => self.once(
                    app,
                    &view.engagement_id,
                    &format!("approval {}", item.id),
                    "Something needs your approval.",
                ),
                QueueState::HeldByHours if !view.resumes_by_itself => self.once(
                    app,
                    &view.engagement_id,
                    &format!("held {}", item.id),
                    "Testing hours have ended. A scan is on hold.",
                ),
                QueueState::HeldByTarget => self.once(
                    app,
                    &view.engagement_id,
                    &format!("target {} {}", item.id, item.troubles.len()),
                    "A target stopped answering. A scan is on hold.",
                ),
                _ => {}
            }
        }
    }

    pub fn agent_done(&self, app: &AppHandle, engagement_id: &str, turn_id: &str, paused: bool) {
        self.once(
            app,
            engagement_id,
            &format!("done {turn_id}"),
            if paused {
                "The agent has paused."
            } else {
                "The agent has finished."
            },
        );
    }

    /// Names the engagement and what is needed, never a target, a command or a result: these
    /// stay on screen and in the system's own history.
    fn once(&self, app: &AppHandle, engagement_id: &str, key: &str, text: &str) {
        let new = self.0.lock().is_ok_and(|mut said| said.insert(key.to_string()));
        let in_front = app
            .get_webview_window("main")
            .and_then(|window| window.is_focused().ok())
            .unwrap_or(false);
        if !new || in_front {
            return;
        }
        let state = app.state::<AppState>();
        let wanted = state.storage.get_settings().is_ok_and(|settings| settings.desktop_alerts);
        if !wanted {
            return;
        }
        let name = state
            .storage
            .get_engagement(engagement_id)
            .map(|engagement| engagement.name)
            .unwrap_or_else(|_| "Dylen Rift".into());
        if let Err(err) = app.notification().builder().title(name).body(text).show() {
            tracing::warn!("could not show an alert: {err}");
        }
    }
}
