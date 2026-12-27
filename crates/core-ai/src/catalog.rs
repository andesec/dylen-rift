//! Asks a server which models it has, and what it says about each.

use std::time::Duration;

use core_domain::{
    ConnectionKind, ModelPrices, ReportedModel, RequestFormat, Thinking, ThinkingLevel, ThinkingStyle,
};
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
    let price = |key: &str| orbit["prices"][key].as_f64();
    Some(ReportedModel {
        id: text(&entry["id"])?,
        request_model: text(&orbit["model"]),
        name: text(&orbit["name"]),
        format,
        context: orbit["context"].as_u64(),
        max_output: orbit["max_output_tokens"].as_u64(),
        tools: None,
        thinking: orbit_thinking(orbit),
        default_level: level(&orbit["default_effort"]),
        thinking_style: orbit_style(orbit, format),
        thinking_off: text(&orbit["thinking_off"]),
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

fn level(value: &Value) -> Option<ThinkingLevel> {
    serde_json::from_value(value.clone()).ok()
}

/// The levels Rift knows in a list, from least to most.
fn levels(value: &Value) -> Vec<ThinkingLevel> {
    let mut known: Vec<ThinkingLevel> =
        value.as_array().into_iter().flatten().filter_map(level).collect();
    known.sort();
    known.dedup();
    known
}

fn orbit_thinking(orbit: &Value) -> Option<Thinking> {
    let named = &orbit["thinking"];
    let list = match named.as_str() {
        Some("none") => return Some(Thinking::None),
        Some("alwaysOn") => return Some(Thinking::AlwaysOn),
        Some("onOff") => return Some(Thinking::OnOff),
        Some(_) => return None,
        None if named["levels"].is_array() => levels(&named["levels"]),
        None => levels(&orbit["reasoning_levels"]),
    };
    match list.as_slice() {
        [] => None,
        [ThinkingLevel::Off] => Some(Thinking::None),
        _ => Some(Thinking::Levels(list)),
    }
}

/// Orbit passes a request on unchanged, so it has to be written the way the provider behind it
/// wants. These are the rules Orbit follows for its own requests.
fn orbit_style(orbit: &Value, format: Option<RequestFormat>) -> ThinkingStyle {
    let provider = orbit["provider"].as_str().unwrap_or("");
    let opencode = provider.starts_with("opencode");
    match format {
        Some(RequestFormat::Messages) => {
            let model = orbit["model"].as_str().unwrap_or("");
            if orbit["family"] == "claude" && orbit["budget_thinking"] != true {
                ThinkingStyle::Adaptive
            } else if model.contains("qwen4") {
                ThinkingStyle::EnabledAndEffort
            } else {
                ThinkingStyle::Budget
            }
        }
        _ if provider == "openrouter" => ThinkingStyle::OpenRouter,
        Some(RequestFormat::Responses) if opencode => ThinkingStyle::EffortUpToXhigh,
        // Models with only these two have a switch behind them, not levels.
        Some(RequestFormat::ChatCompletions)
            if opencode
                && levels(&orbit["reasoning_levels"]) == [ThinkingLevel::Off, ThinkingLevel::High] =>
        {
            ThinkingStyle::Switch
        }
        Some(RequestFormat::ChatCompletions) if opencode => ThinkingStyle::SwitchAndEffort,
        _ => ThinkingStyle::Effort,
    }
}

/// OpenRouter's `reasoning` is an object, or only says yes or no. A list that is there but empty of
/// value (`null`) means every level.
fn openrouter_thinking(entry: &Value, supported: Option<bool>) -> Option<Thinking> {
    let about = &entry["reasoning"];
    if supported != Some(true) && !about.is_object() && about != true {
        return supported.map(|_| Thinking::None);
    }
    let mandatory = about["mandatory"] == true;
    let mut list = match about.get("supported_efforts") {
        Some(Value::Null) => levels(&json!(["minimal", "low", "medium", "high", "xhigh", "max"])),
        Some(efforts) => levels(efforts),
        None => Vec::new(),
    };
    list.retain(|level| *level != ThinkingLevel::Off);
    Some(match (list.is_empty(), mandatory) {
        (true, true) => Thinking::AlwaysOn,
        (true, false) => Thinking::OnOff,
        (false, true) => Thinking::Levels(list),
        (false, false) => {
            list.insert(0, ThinkingLevel::Off);
            Thinking::Levels(list)
        }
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
        thinking: openrouter_thinking(entry, supports("reasoning")),
        thinking_style: ThinkingStyle::OpenRouter,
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

/// What Anthropic's list says about a model's thinking: the choices, how to ask, and how to turn it
/// off.
fn anthropic_thinking(capabilities: &Value) -> (Option<Thinking>, ThinkingStyle, Option<String>) {
    let yes = |value: &Value| value["supported"] == true;
    let thinking = &capabilities["thinking"];
    if !thinking.is_object() {
        return (None, ThinkingStyle::Effort, None);
    }
    let types = &thinking["types"];
    let effort = &capabilities["effort"];
    let adaptive = yes(&types["adaptive"]) && yes(effort);
    if !yes(thinking) || !(adaptive || yes(&types["enabled"])) {
        return (Some(Thinking::None), ThinkingStyle::Adaptive, None);
    }
    let off = ["disabled", "between_tools"].into_iter().find(|name| yes(&types[*name]));
    let mut list: Vec<ThinkingLevel> = if adaptive {
        [
            ThinkingLevel::Low,
            ThinkingLevel::Medium,
            ThinkingLevel::High,
            ThinkingLevel::Xhigh,
            ThinkingLevel::Max,
        ]
        .into_iter()
        .filter(|level| yes(&effort[level.name()]))
        .collect()
    } else {
        vec![ThinkingLevel::Low, ThinkingLevel::Medium, ThinkingLevel::High]
    };
    // A model that needs a budget doesn't think unless it is asked to.
    if off.is_some() || !adaptive {
        list.insert(0, ThinkingLevel::Off);
    }
    let style = if adaptive {
        ThinkingStyle::Adaptive
    } else {
        ThinkingStyle::Budget
    };
    (Some(Thinking::Levels(list)), style, off.map(str::to_string))
}

/// OpenAI's list only has IDs. Anthropic and some servers add more under names of their own.
fn plain_model(entry: &Value) -> Option<ReportedModel> {
    let supported = |value: &Value| value["supported"].as_bool();
    let capabilities = &entry["capabilities"];
    let (thinking, thinking_style, thinking_off) = anthropic_thinking(capabilities);
    Some(ReportedModel {
        id: text(&entry["id"])?,
        name: text(&entry["display_name"]).or_else(|| text(&entry["name"])),
        context: ["max_input_tokens", "context_length", "context_window", "max_model_len"]
            .iter()
            .find_map(|key| entry[*key].as_u64()),
        max_output: entry["max_tokens"].as_u64(),
        thinking,
        thinking_style,
        thinking_off,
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
    // Newer versions name what can be set. Of the rest, only gpt-oss is known to have levels.
    let named = levels(&details["thinking"]["values"]);
    let thinking = if named.iter().any(|level| *level != ThinkingLevel::Off) {
        Some(Thinking::Levels(named))
    } else if can("thinking") == Some(true) && id.to_lowercase().contains("gpt-oss") {
        Some(Thinking::Levels(vec![
            ThinkingLevel::Low,
            ThinkingLevel::Medium,
            ThinkingLevel::High,
        ]))
    } else {
        can("thinking").map(|yes| if yes { Thinking::OnOff } else { Thinking::None })
    };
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
        thinking,
        // Thinking on the user's own computer can take minutes, so it waits to be turned on.
        default_level: Some(ThinkingLevel::Off),
        reads: can("vision")
            .map(|yes| if yes { vec!["image".to_string()] } else { Vec::new() }),
        remote,
        ..Default::default()
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use ThinkingLevel::*;

    fn found(model: Option<ReportedModel>) -> (Option<Thinking>, ThinkingStyle, Option<String>) {
        let model = model.expect("a model");
        (model.thinking, model.thinking_style, model.thinking_off)
    }

    #[test]
    fn orbit_models_keep_their_levels_and_their_providers_way_of_asking() {
        let entry = |provider: &str, format: &str, family: &str, thinking: Value, more: Value| {
            let mut orbit = json!({ "provider": provider, "format": format, "family": family,
                "model": "m", "thinking": thinking, "thinking_off": "disabled" });
            orbit.as_object_mut().unwrap().extend(more.as_object().unwrap().clone());
            found(orbit_model(&json!({ "id": "m", "orbit": orbit })))
        };
        let some = json!({ "levels": ["low", "medium", "high"] });
        let three = Some(Thinking::Levels(vec![Low, Medium, High]));
        let cases = [
            (entry("openrouter", "chat_completions", "grok", some.clone(), json!({})), &three, ThinkingStyle::OpenRouter),
            (entry("grok", "responses", "grok", some.clone(), json!({})), &three, ThinkingStyle::Effort),
            (entry("opencode-go", "responses", "luna", some.clone(), json!({})), &three, ThinkingStyle::EffortUpToXhigh),
            (entry("opencode-go", "chat_completions", "glm", some.clone(), json!({})), &three, ThinkingStyle::SwitchAndEffort),
            (entry("openrouter", "messages", "claude", some.clone(), json!({})), &three, ThinkingStyle::Adaptive),
            (entry("anthropic", "messages", "claude", some, json!({ "budget_thinking": true })), &three, ThinkingStyle::Budget),
            (entry("gemini", "chat_completions", "gemini", json!("alwaysOn"), json!({})), &Some(Thinking::AlwaysOn), ThinkingStyle::Effort),
            (entry("opencode-go", "chat_completions", "mimo", json!({ "levels": ["off", "high"] }), json!({ "reasoning_levels": ["off", "high"] })),
                &Some(Thinking::Levels(vec![Off, High])), ThinkingStyle::Switch),
            (entry("self-hosted", "chat_completions", "other", json!("unknown"), json!({})), &None, ThinkingStyle::Effort),
        ];
        for (index, ((thinking, style, _), wanted, wanted_style)) in cases.iter().enumerate() {
            assert_eq!((thinking, style), (*wanted, wanted_style), "case {index}");
        }
    }

    #[test]
    fn openrouter_and_anthropic_say_what_can_be_chosen() {
        let openrouter = |reasoning: Value| {
            found(openrouter_model(&json!({ "id": "m", "supported_parameters": ["reasoning"],
                "reasoning": reasoning })))
            .0
        };
        assert_eq!(openrouter(Value::Null), Some(Thinking::OnOff));
        assert_eq!(openrouter(json!({ "mandatory": true })), Some(Thinking::AlwaysOn));
        let list = json!({ "supported_efforts": ["high", "low", "new"] });
        assert_eq!(openrouter(list), Some(Thinking::Levels(vec![Off, Low, High])));
        let every = json!({ "supported_efforts": null, "mandatory": true });
        assert_eq!(openrouter(every), Some(Thinking::Levels(vec![Minimal, Low, Medium, High, Xhigh, Max])));
        let plain = json!({ "id": "m", "supported_parameters": ["tools"] });
        assert_eq!(found(openrouter_model(&plain)).0, Some(Thinking::None));

        let yes = json!({ "supported": true });
        let claude = json!({ "id": "m", "capabilities": {
            "thinking": { "supported": true, "types": { "adaptive": yes, "between_tools": yes } },
            "effort": { "supported": true, "low": yes, "max": yes } } });
        assert_eq!(
            found(plain_model(&claude)),
            (Some(Thinking::Levels(vec![Off, Low, Max])), ThinkingStyle::Adaptive, Some("between_tools".into()))
        );
        assert_eq!(found(plain_model(&json!({ "id": "gpt" }))).0, None);
    }
}
