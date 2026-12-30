//! What the Gateway, the one way out of an engagement's container, and the core tell each other.
//! Both directions are length-prefixed. Events carry `PTY_TAG_EVENT`, like those of a run.

use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};

use crate::ScopePolicy;

/// How many runs and shell tabs of one engagement can be told apart at the same time. Each has a
/// port of its own at the Gateway. The first is for whatever has no slot.
pub const GATEWAY_SLOTS: u8 = 16;
/// The slot of what Rift itself sends: checks of a target, and requests from the editor.
pub const GATEWAY_OWN: u8 = 255;
/// The Linux group of the first slot. The others follow.
pub const GATEWAY_GROUPS: u32 = 100_000;

/// Where the firewall sends an engagement's traffic.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct GatewayAddress {
    /// The only user whose traffic may leave the container.
    pub uid: u32,
    /// One port for each slot.
    pub ports: Vec<u16>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "op", rename_all = "snake_case")]
pub enum GatewayCommand {
    /// Comes first, and again whenever the scope changes.
    Scope { scope: ScopePolicy },
    /// Something is about to use a slot. Answered with `SlotReady`.
    Slot { slot: u8, usage: SlotUse },
    /// The user or the Queue lets a run go on that was held because of its target.
    Release { slot: u8, dont_hold_again: bool },
    /// Sends one request exactly as it is written. Answered with `Sent`.
    Send { id: u64, request: ExactRequest },
    Cancel { id: u64 },
}

/// What the Gateway has to know about whatever uses a slot.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", default)]
pub struct SlotUse {
    /// Looks into it when a target doesn't answer three times in a row.
    pub watched: bool,
    /// How long a target may take to answer. `None` leaves that to the program.
    pub patience_secs: Option<u32>,
    /// Connections that don't name the Gateway as their proxy are there to look at the target's own
    /// certificate. They get the start of an encrypted connection, and nothing after it.
    pub looks_at_certificates: bool,
}

/// Not `Debug`: it can hold a login.
#[derive(Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ExactRequest {
    pub encrypted: bool,
    pub host: String,
    pub port: u16,
    /// The agent's take turns with the runs. The user's go first.
    pub by_agent: bool,
    #[serde(with = "as_base64")]
    pub bytes: Vec<u8>,
}

impl std::fmt::Debug for ExactRequest {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("ExactRequest").finish_non_exhaustive()
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "event", rename_all = "snake_case")]
pub enum GatewayEvent {
    Ready { address: GatewayAddress },
    Seen { exchange: Exchange },
    SlotReady { slot: u8 },
    Sent { id: u64, exchange: Exchange },
    /// A target stopped answering. Requests to it wait until it is back or `Release` comes.
    Trouble { slot: u8, trouble: Trouble },
    /// It answers again, and what waited goes on.
    Back { slot: u8 },
    /// The Gateway stopped looking whether it is back.
    GaveUp { slot: u8 },
    /// How much left during the last second. Told when it changes.
    Speed { per_second: u32 },
}

/// A target that stopped answering, and what Rift found out about it.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Trouble {
    pub at: DateTime<Utc>,
    pub host: String,
    pub port: u16,
    pub cause: TroubleCause,
    /// What went wrong with the last request.
    pub failed: String,
    /// What was tried to find out why, and what came of it.
    pub checked: Vec<String>,
    /// The target answered again by itself. Set by the core.
    #[serde(default)]
    pub came_back: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TroubleCause {
    NoAddress,
    RefusesConnections,
    DoesntAnswer,
    NoEncryption,
    AsksToSlowDown,
    /// It answers an ordinary request, but not these.
    DropsThese,
    /// The checks explain nothing.
    Unclear,
}

impl Trouble {
    /// What happened, why as far as that is known, and what the user can do.
    pub fn in_words(&self) -> String {
        let since = self.at.with_timezone(&chrono::Local).format("%H:%M");
        let place = format!("{}:{}", self.host, self.port);
        let checked = self.checked.join(" ");
        match self.cause {
            TroubleCause::NoAddress => {
                format!("Since {since} the name {} has no address.", self.host)
            }
            TroubleCause::RefusesConnections => {
                format!("{place} refuses connections since {since}. The service may have stopped.")
            }
            TroubleCause::DoesntAnswer => {
                format!("{place} doesn't answer since {since}. It may be down or overloaded.")
            }
            TroubleCause::NoEncryption => {
                format!("Since {since} no encrypted connection to {place} is possible.")
            }
            TroubleCause::AsksToSlowDown => format!(
                "{place} asks to slow down since {since}. A lower speed limit in Scope & rules may help."
            ),
            TroubleCause::DropsThese => format!(
                "{place} answers ordinary requests, but not these. A firewall in front of it may be \
                 blocking them. A lower speed limit or different options may help."
            ),
            TroubleCause::Unclear => format!(
                "{place} stopped answering at {since}, and Rift couldn't find out why. What failed: \
                 {} What Rift checked: {checked} You could open the target yourself, check whether \
                 anything changed on it, or go on and see.",
                self.failed
            ),
        }
    }
}

/// One request and what became of it, or one connection that isn't web traffic. Not logged: the
/// target can hold a token.
#[derive(Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Exchange {
    pub slot: u8,
    pub encrypted: bool,
    pub host: String,
    pub port: u16,
    /// `None` for a connection that isn't web traffic.
    pub method: Option<String>,
    /// Path and query as they were sent.
    pub target: Option<String>,
    pub outcome: ExchangeOutcome,
    pub sent_bytes: u64,
    pub received_bytes: u64,
    pub started_at: DateTime<Utc>,
    pub took_ms: u64,
    /// The first line and headers exactly as they went out, or would have.
    pub request_head: Captured,
    pub request_body: Captured,
    pub answer_head: Captured,
    pub answer_body: Captured,
    /// What is wrong with the connection, such as an outdated encryption or a bad certificate.
    pub remark: Option<String>,
}

/// Bytes that were kept, and how many there were. Fewer kept than there were means that the rest was
/// too long, or that the core couldn't keep up.
#[derive(Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct Captured {
    #[serde(with = "as_base64")]
    pub bytes: Vec<u8>,
    pub size: u64,
}

impl Captured {
    pub fn whole(bytes: Vec<u8>) -> Self {
        let size = bytes.len() as u64;
        Self { bytes, size }
    }
}

mod as_base64 {
    use base64::engine::general_purpose::STANDARD;
    use base64::Engine;
    use serde::{Deserialize, Deserializer, Serializer};

    pub fn serialize<S: Serializer>(bytes: &[u8], to: S) -> Result<S::Ok, S::Error> {
        to.serialize_str(&STANDARD.encode(bytes))
    }

    pub fn deserialize<'de, D: Deserializer<'de>>(from: D) -> Result<Vec<u8>, D::Error> {
        let text = String::deserialize(from)?;
        STANDARD.decode(text).map_err(serde::de::Error::custom)
    }
}

impl std::fmt::Debug for Exchange {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Exchange")
            .field("slot", &self.slot)
            .field("method", &self.method)
            .field("outcome", &self.outcome)
            .finish_non_exhaustive()
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum ExchangeOutcome {
    /// `status` is `None` when what came back wasn't HTTP.
    Answered { status: Option<u16> },
    /// Rift stopped it.
    Blocked { by: BlockedBy, reason: String },
    NoAnswer { reason: String },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum BlockedBy {
    Scope,
    TestingHours,
    /// Rift can't tell for certain what it asks for, so it can't check it either.
    Unreadable,
}
