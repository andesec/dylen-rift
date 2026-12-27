//! Asks a server which models it has, and what it says about each.

use std::time::Duration;

use core_domain::{ConnectionKind, ModelPrices, ReportedModel, RequestFormat};
use futures_util::{stream, StreamExt};
use reqwest::Method;
use serde_json::{json, Value};

use crate::error::{AiError, ErrorKind};
use crate::http::{Endpoint, HttpClients};
use crate::model::SendResult;

const LIST_TIMEOUT: Duration = Duration::from_secs(30);
const MAX_LIST_BYTES: usize = 32 * 1024 * 1024;

pub struct ModelList {
    pub models: Vec<ReportedModel>,
    /// What the server turned out to be, when it is one Rift knows, such as `Ollama`.
    pub server: Option<&'static str>,
}

/// Loads a server's models. `format` decides how the key is sent.
pub async fn list_models(
    clients: &HttpClients,
    endpoint: &Endpoint,
    format: RequestFormat,
) -> SendResult<ModelList> {
    if endpoint.kind == ConnectionKind::OwnServer {
        if let Some(models) = ollama_models(clients, endpoint, format).await {
            return Ok(ModelList {
                models,
                server: Some("Ollama"),
            });
        }
    }
    if endpoint.kind == ConnectionKind::OpenRouter {
        // Its model list is public, so a wrong key would only show up with the first message.
        get(clients, endpoint, &endpoint.api_url("key"), format).await?;
    }

    let mut url = endpoint.api_url("models");
    if format == RequestFormat::Messages {
        // This list comes in pages; the largest one holds everything.
        url.push_str("?limit=1000");
    }
    let body = get(clients, endpoint, &url, format).await?;
    let entries = body["data"].as_array().ok_or_else(|| {
        AiError::new(
            ErrorKind::Fatal,
            format!(
                "{} answered, but not with a list of models. Check the address.",
                endpoint.name
            ),
            "model list has no `data` array",
        )
    })?;
    let models = entries
        .iter()
        .filter_map(|entry| match endpoint.kind {
            ConnectionKind::Orbit => orbit_model(entry),
            ConnectionKind::OpenRouter => openrouter_model(entry),
            ConnectionKind::CloudProvider | ConnectionKind::OwnServer => plain_model(entry),
        })
        .collect();
    Ok(ModelList {
        models,
        server: None,
    })
}

async fn get(
    clients: &HttpClients,
    endpoint: &Endpoint,
    url: &str,
    format: RequestFormat,
) -> SendResult<Value> {
    let response = endpoint
        .request(clients, Method::GET, url, format)?
        .timeout(LIST_TIMEOUT)
        .send()
        .await
        .map_err(|err| endpoint.network_error(&err))?;
    let response = endpoint.check(response).await?;
    endpoint.read_json(response, MAX_LIST_BYTES).await
}

fn text(value: &Value) -> Option<String> {
    value
        .as_str()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_string)
}

fn texts(value: &Value) -> Option<Vec<String>> {
    let list = value.as_array()?;
    Some(list.iter().filter_map(text).collect())
}

fn orbit_model(entry: &Value) -> Option<ReportedModel> {
    let orbit = &entry["orbit"];
    let format: Option<RequestFormat> = serde_json::from_value(orbit["format"].clone()).ok();
    let has_levels = texts(&orbit["reasoning_levels"])
        .is_some_and(|levels| levels.iter().any(|level| level != "off"));
    // Other makers use the Messages format too, but only Claude has this thinking setting.
    let takes_setting = match format {
        Some(RequestFormat::Messages) => {
            orbit["family"] == "claude" && orbit["budget_thinking"] != true
        }
        _ => true,
    };
    let price = |key: &str| orbit["prices"][key].as_f64();
    Some(ReportedModel {
        id: text(&entry["id"])?,
        request_model: text(&orbit["model"]),
        name: text(&orbit["name"]),
        format,
        context: orbit["context"].as_u64(),
        max_output: orbit["max_output_tokens"].as_u64(),
        tools: None,
        thinks: Some(has_levels && takes_setting),
        reads: texts(&orbit["reads"]),
        prices: ModelPrices {
            input: price("input"),
            output: price("output"),
            cache_read: price("cache_read"),
            cache_write: price("cache_write"),
        },
        remote: true,
    })
}

fn openrouter_model(entry: &Value) -> Option<ReportedModel> {
    let architecture = &entry["architecture"];
    if texts(&architecture["output_modalities"])
        .is_some_and(|kinds| !kinds.iter().any(|kind| kind == "text"))
    {
        return None;
    }
    let supported = texts(&entry["supported_parameters"]);
    let supports = |name: &str| {
        supported
            .as_ref()
            .map(|list| list.iter().any(|item| item == name))
    };
    // Prices are USD per token, as text. A negative one means the price varies.
    let price = |key: &str| {
        let per_token: f64 = entry["pricing"][key].as_str()?.parse().ok()?;
        (per_token >= 0.0).then_some(per_token * 1_000_000.0)
    };
    Some(ReportedModel {
        id: text(&entry["id"])?,
        name: text(&entry["name"]),
        context: entry["context_length"].as_u64(),
        max_output: entry["top_provider"]["max_completion_tokens"].as_u64(),
        tools: supports("tools"),
        thinks: supports("reasoning"),
        reads: texts(&architecture["input_modalities"])
            .map(|kinds| kinds.into_iter().filter(|kind| kind != "text").collect()),
        prices: ModelPrices {
            input: price("prompt"),
            output: price("completion"),
            cache_read: price("input_cache_read"),
            cache_write: price("input_cache_write"),
        },
        remote: true,
        ..Default::default()
    })
}

/// OpenAI's list only has IDs. Anthropic and some servers add more under names of their own.
fn plain_model(entry: &Value) -> Option<ReportedModel> {
    let supported = |value: &Value| value["supported"].as_bool();
    let capabilities = &entry["capabilities"];
    Some(ReportedModel {
        id: text(&entry["id"])?,
        name: text(&entry["display_name"]).or_else(|| text(&entry["name"])),
        context: ["max_input_tokens", "context_length", "context_window", "max_model_len"]
            .iter()
            .find_map(|key| entry[*key].as_u64()),
        max_output: entry["max_tokens"].as_u64(),
        thinks: supported(&capabilities["thinking"]["types"]["adaptive"]),
        reads: supported(&capabilities["image_input"])
            .map(|yes| if yes { vec!["image".to_string()] } else { Vec::new() }),
        ..Default::default()
    })
}

/// `None` when the server isn't Ollama or something that answers like it.
async fn ollama_models(
    clients: &HttpClients,
    endpoint: &Endpoint,
    format: RequestFormat,
) -> Option<Vec<ReportedModel>> {
    let root = endpoint.root_url();
    let tags = get(clients, endpoint, &format!("{root}/api/tags"), format)
        .await
        .ok()?;
    let entries = tags["models"].as_array()?;
    // Other servers copy this list so apps can find them, without the details behind it.
    let version = get(clients, endpoint, &format!("{root}/api/version"), format)
        .await
        .ok()?;
    text(&version["version"])?;

    let show_url = &format!("{root}/api/show");
    let listed: Vec<(String, Value)> = entries
        .iter()
        .filter_map(|entry| {
            let id = text(&entry["model"]).or_else(|| text(&entry["name"]))?;
            Some((id, entry.clone()))
        })
        .collect();
    let models: Vec<Option<ReportedModel>> = stream::iter(listed)
        .map(|(id, entry)| async move {
            let details = show(clients, endpoint, show_url, format, &id).await;
            ollama_model(id, &entry, &details.unwrap_or(Value::Null))
        })
        .buffered(8)
        .collect()
        .await;
    Some(models.into_iter().flatten().collect())
}

async fn show(
    clients: &HttpClients,
    endpoint: &Endpoint,
    url: &str,
    format: RequestFormat,
    model: &str,
) -> SendResult<Value> {
    let response = endpoint
        .request(clients, Method::POST, url, format)?
        .timeout(LIST_TIMEOUT)
        .body(json!({ "model": model }).to_string())
        .send()
        .await
        .map_err(|err| endpoint.network_error(&err))?;
    let response = endpoint.check(response).await?;
    endpoint.read_json(response, MAX_LIST_BYTES).await
}

fn ollama_model(id: String, entry: &Value, details: &Value) -> Option<ReportedModel> {
    let capabilities = texts(&details["capabilities"]).or_else(|| texts(&entry["capabilities"]));
    let can = |name: &str| {
        capabilities
            .as_ref()
            .map(|list| list.iter().any(|item| item == name))
    };
    if can("completion") == Some(false) {
        return None;
    }
    let remote = [entry, details]
        .iter()
        .any(|source| text(&source["remote_host"]).is_some() || text(&source["remote_model"]).is_some());
    Some(ReportedModel {
        id,
        // Ollama runs a model with less room than it was made for unless it is told otherwise, so
        // only a size set for this model counts. The rest stays unknown.
        context: details["parameters"].as_str().and_then(|lines| {
            lines.lines().find_map(|line| {
                line.trim()
                    .strip_prefix("num_ctx")?
                    .trim()
                    .parse::<u64>()
                    .ok()
            })
        }),
        tools: can("tools"),
        thinks: can("thinking"),
        reads: can("vision")
            .map(|yes| if yes { vec!["image".to_string()] } else { Vec::new() }),
        remote,
        ..Default::default()
    })
}
