use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ConnectionKind {
    Orbit,
    OpenRouter,
    CloudProvider,
    OwnServer,
}

/// The shape a model expects its requests in.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RequestFormat {
    ChatCompletions,
    Messages,
    Responses,
}

/// Where a model does its work. An address can't prove this: a server on `localhost` may forward to
/// a cloud provider, so anything not known to run on the user's own device counts as cloud.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RunsOn {
    Cloud,
    OwnDevice,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct AiConnection {
    pub id: String,
    pub name: String,
    pub kind: ConnectionKind,
    pub base_url: String,
    /// `None` picks the format for each model.
    pub format: Option<RequestFormat>,
    pub runs_on: RunsOn,
    /// The key itself is only ever in the vault.
    pub has_key: bool,
    pub created_at: DateTime<Utc>,
    pub models_loaded_at: DateTime<Utc>,
}

/// USD per million tokens. A missing price is unknown, not free.
#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", default)]
pub struct ModelPrices {
    pub input: Option<f64>,
    pub output: Option<f64>,
    pub cache_read: Option<f64>,
    pub cache_write: Option<f64>,
}

/// What a server says about one of its models. `None` means it didn't say.
#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", default)]
pub struct ReportedModel {
    /// The ID in the server's list.
    pub id: String,
    /// The name that goes in the request body, when it differs from `id`.
    pub request_model: Option<String>,
    pub name: Option<String>,
    pub format: Option<RequestFormat>,
    /// Tokens.
    pub context: Option<u64>,
    /// Tokens.
    pub max_output: Option<u64>,
    /// Whether it can use tools.
    pub tools: Option<bool>,
    /// Whether it thinks before answering and lets the request ask for that.
    pub thinks: Option<bool>,
    /// What it takes besides text, such as `image`.
    pub reads: Option<Vec<String>>,
    pub prices: ModelPrices,
    /// The server says this model is passed on to a cloud, even if the rest run on the device.
    pub remote: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct AiModel {
    pub connection_id: String,
    pub reported: ReportedModel,
    /// The user ticked it, so it is offered in the model menu.
    pub chosen: bool,
    /// False once the server stops listing it.
    pub available: bool,
    /// The model a new chat starts with. At most one across all connections.
    pub is_default: bool,
    /// What the user filled in where the server said nothing.
    pub own: OwnModelFacts,
}

/// Facts the user gave for a model. Kept apart from what the server reports.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", default)]
pub struct OwnModelFacts {
    /// Tokens.
    pub context: Option<u64>,
    pub tools: Option<bool>,
}

impl AiModel {
    pub fn name(&self) -> &str {
        self.reported.name.as_deref().unwrap_or(&self.reported.id)
    }

    pub fn context(&self) -> Option<u64> {
        self.reported.context.or(self.own.context)
    }

    /// Whether to offer it lookups. A model that says nothing about tools is given the chance.
    pub fn uses_tools(&self) -> bool {
        self.reported.tools.or(self.own.tools).unwrap_or(true)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AiCallPurpose {
    Chat,
    /// Shortening a long thread.
    Summary,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AiCallStatus {
    /// Sent, and not finished yet.
    Pending,
    Done,
    /// It broke off partway, or Rift was closed.
    CutOff,
    Stopped,
    Refused,
    Failed,
}

/// Token counts as a provider gave them. `None` is unknown, never zero.
#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Usage {
    /// Everything the model read, cached parts included.
    pub input: Option<u64>,
    pub cache_read: Option<u64>,
    pub cache_write: Option<u64>,
    /// Everything the model wrote, thinking included.
    pub output: Option<u64>,
    pub thinking: Option<u64>,
    /// USD, when the provider names a cost.
    pub reported_cost: Option<f64>,
}

impl ModelPrices {
    /// What a call costs by the list price, or `None` when a price or count it needs is unknown.
    pub fn cost(&self, usage: &Usage) -> Option<f64> {
        // A provider that says nothing about its cache charged everything as normal input.
        let read = usage.cache_read.unwrap_or(0);
        let written = usage.cache_write.unwrap_or(0);
        let plain = usage.input?.saturating_sub(read + written);
        let part = |tokens: u64, price: Option<f64>| match tokens {
            0 => Some(0.0),
            _ => price.map(|price| tokens as f64 * price / 1_000_000.0),
        };
        Some(
            part(plain, self.input)?
                + part(read, self.cache_read)?
                + part(written, self.cache_write)?
                + part(usage.output?, self.output)?,
        )
    }
}

/// One request to a model. Holds no content and no key.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct AiCall {
    pub id: String,
    pub engagement_id: String,
    pub thread_id: Option<String>,
    /// All calls behind one answer share this.
    pub run_id: String,
    pub purpose: AiCallPurpose,
    pub connection_name: String,
    pub model_name: String,
    /// The company that answered, when an aggregator says so.
    pub host: Option<String>,
    pub runs_on: RunsOn,
    pub status: AiCallStatus,
    /// What went wrong, in words for the user.
    pub error: Option<String>,
    pub usage: Usage,
    /// USD by the prices at the time of the call. Kept apart from what the provider reported.
    pub calculated_cost: Option<f64>,
    pub started_at: DateTime<Utc>,
    pub first_output_ms: Option<u64>,
    pub duration_ms: Option<u64>,
}

/// Adds up an engagement's calls. Whatever is unknown is counted, never treated as zero.
#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct AiTotals {
    pub calls: u64,
    pub failed: u64,
    /// USD, of the calls whose cost is known.
    pub cost: f64,
    pub unknown_costs: u64,
    /// Of the calls that say how much came from cache.
    pub input: u64,
    pub cache_read: u64,
}

impl AiConnection {
    /// The format to use for a model, or `None` when the server names one Rift doesn't know.
    pub fn format_for(&self, model: &ReportedModel) -> Option<RequestFormat> {
        if self.kind == ConnectionKind::Orbit {
            return model.format;
        }
        Some(self.format.or(model.format).unwrap_or_else(|| self.usual_format()))
    }

    /// The format of a server whose list doesn't name one.
    pub fn usual_format(&self) -> RequestFormat {
        if let Some(format) = self.format {
            return format;
        }
        match (self.kind, host_of(&self.base_url)) {
            (ConnectionKind::CloudProvider, "api.anthropic.com") => RequestFormat::Messages,
            (ConnectionKind::CloudProvider, "api.openai.com") => RequestFormat::Responses,
            _ => RequestFormat::ChatCompletions,
        }
    }

    pub fn runs_on_for(&self, model: &ReportedModel) -> RunsOn {
        if self.kind == ConnectionKind::OwnServer && !model.remote {
            self.runs_on
        } else {
            RunsOn::Cloud
        }
    }
}

/// The host of an `http(s)` address, without port or path.
fn host_of(url: &str) -> &str {
    let rest = url.split_once("://").map_or(url, |(_, rest)| rest);
    let authority = rest.split(['/', '?', '#']).next().unwrap_or("");
    authority.split(':').next().unwrap_or("")
}
