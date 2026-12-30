//! A single web request the agent asks for.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};
use serde_json::Value;

/// What the agent asked for, not the request itself: that is put together from the saved traffic
/// when it is needed, so nothing of the original is kept outside of the sealed traffic.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct AgentRequest {
    /// The saved request it starts from.
    pub from: Option<i64>,
    /// A whole address, or only a path when there is one to start from.
    pub address: Option<String>,
    #[serde(default)]
    pub changes: RequestChanges,
}

/// What differs from the original. A value of `null` takes something out.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct RequestChanges {
    pub method: Option<String>,
    pub headers: BTreeMap<String, Value>,
    /// Single parameters of the address.
    pub query: BTreeMap<String, Value>,
    /// The whole body.
    pub body: Option<String>,
    /// Single fields of a JSON or form body. A dot leads into a JSON object.
    pub body_fields: BTreeMap<String, Value>,
    /// Sends the cookie or token of the original along.
    pub keep_login: bool,
}

/// What a request does, which decides who has to agree to it.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RequestEffect {
    /// Asks for something an ordinary visitor could ask for.
    LooksAround,
    /// Changes nothing by itself, but tries something out.
    Tests,
    Changes,
    Deletes,
}
