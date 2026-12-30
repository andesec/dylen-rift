//! What runs in an engagement, what waits, and why.

use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};

use crate::{AgentRequest, CapabilityTier, Trouble};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AskedBy {
    User,
    Agent,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum QueueState {
    NeedsApproval,
    Waiting,
    Running,
    /// Testing hours ended while it ran. It is stopped in its tracks, not ended.
    HeldByHours,
    /// Its target stopped answering. It is stopped in its tracks, not ended.
    HeldByTarget,
    Finished,
    Failed,
    Stopped,
    Denied,
    Blocked,
    Removed,
    /// Rift or the container went away while it ran.
    Interrupted,
}

impl QueueState {
    pub fn is_over(self) -> bool {
        !matches!(
            self,
            Self::NeedsApproval
                | Self::Waiting
                | Self::Running
                | Self::HeldByHours
                | Self::HeldByTarget
        )
    }

    /// Started and not over.
    pub const ACTIVE: [Self; 3] = [Self::Running, Self::HeldByHours, Self::HeldByTarget];
}

/// What a finished run says about the target. "Nothing found" and "couldn't check" are different
/// answers, and a report must never mix them up.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RunOutcome {
    Found,
    NothingFound,
    CouldntCheck,
    /// It ended early, so there may be more.
    Incomplete,
    /// A command without results Rift can read.
    Done,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct RunResult {
    pub outcome: RunOutcome,
    /// One line for the user.
    pub summary: String,
    /// For the model. Known logins are hidden in it.
    pub text: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct QueueItem {
    pub id: String,
    pub engagement_id: String,
    /// Smaller goes first.
    pub position: i64,
    pub asked_by: AskedBy,
    /// The chat, turn and tool call it belongs to, when the agent asked.
    pub thread_id: Option<String>,
    pub turn_id: Option<String>,
    pub call_id: Option<String>,
    pub plan_check_id: Option<String>,
    /// `None` for a command that isn't one of the tools. For a request it says what an approval is
    /// for: `request` or `request_change`, with `@` and the login when it signs in.
    pub tool_id: Option<String>,
    pub tier: CapabilityTier,
    /// Can only be allowed for this one time.
    pub once_only: bool,
    pub title: String,
    /// Empty for a request.
    pub command: String,
    /// Set when this is a single web request of the agent.
    #[serde(default)]
    pub request: Option<AgentRequest>,
    /// The number under which HTTP lists what was sent.
    #[serde(default)]
    pub sent_as: Option<i64>,
    /// The user changed the command, so it is checked like one they typed.
    pub edited: bool,
    pub target: Option<String>,
    /// The saved login it signs in with, and its name.
    pub login_id: Option<String>,
    pub login_label: Option<String>,
    /// Why the agent wants it.
    pub reason: Option<String>,
    /// What the user should know before allowing it.
    pub warning: Option<String>,
    pub stop_after_seconds: Option<u64>,
    /// The user allowed exactly this command.
    pub approved: bool,
    pub state: QueueState,
    /// Why it is in this state, in the user's words.
    pub note: Option<String>,
    pub result: Option<RunResult>,
    /// Requests it has sent so far. `None` before the first.
    #[serde(default)]
    pub requests: Option<u64>,
    /// When its target stopped answering, and why.
    #[serde(default)]
    pub troubles: Vec<Trouble>,
    /// The user lets it start beside whatever runs already.
    #[serde(default)]
    pub alongside: bool,
    /// Which of the Runs tabs shows it, counted from 0. Means nothing before it starts.
    #[serde(default)]
    pub lane: u8,
    pub created_at: DateTime<Utc>,
    pub started_at: Option<DateTime<Utc>>,
    pub finished_at: Option<DateTime<Utc>>,
}

/// Switches that outlive a restart.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct QueueSwitches {
    /// Nothing new starts.
    pub queue_paused: bool,
    /// The queue was paused by a restart, not by the user.
    pub paused_by_restart: bool,
    /// The agent takes no new step.
    pub agent_paused: bool,
}
