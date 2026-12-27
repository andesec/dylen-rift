//! OpenAI Chat Completions: the format most providers and own servers speak.

use core_domain::{ConnectionKind, Thinking, ThinkingStyle, Usage};
use serde_json::{json, Map, Value};

use crate::http::error_in;
use crate::model::{
    push_text, text_at, ChatRequest, Decoder, Finish, Part, Reply, Role, StreamError, StreamEvent,
};
use crate::send::{ModelTarget, ThinkingSetting};

pub(crate) fn body(target: &ModelTarget, request: &ChatRequest) -> Value {
    let author = target.author();
    let mut messages = Vec::new();
    if !request.system.is_empty() {
        messages.push(json!({ "role": "system", "content": request.system.join("\n\n") }));
    }
    for turn in &request.turns {
        match turn.role {
            Role::User => user_messages(&turn.parts, &mut messages),
            Role::Assistant => messages.extend(assistant_message(&turn.parts, &author)),
        }
    }

    let mut body = json!({
        "model": target.request_model,
        "messages": messages,
        "stream": true,
        "stream_options": { "include_usage": true },
    });
    if !request.tools.is_empty() {
        body["tools"] = request
            .tools
            .iter()
            .map(|tool| {
                json!({ "type": "function", "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                }})
            })
            .collect();
    }
    if let Some(max) = request.max_output {
        body["max_tokens"] = json!(max);
    }
    if let Some(setting) = &target.thinking {
        ask_for_thinking(setting, &mut body);
    }
    if target.endpoint.kind == ConnectionKind::OpenRouter {
        // Keeps a thread at the company that has already read it, from the first answer on.
        if let Some(key) = &request.cache_key {
            body["session_id"] = json!(key);
        }
        // Claude only remembers what it is asked to. The others do so by themselves.
        if target.request_model.starts_with("anthropic/") {
            body["cache_control"] = json!({ "type": "ephemeral" });
        }
    }
    body
}

fn ask_for_thinking(setting: &ThinkingSetting, body: &mut Value) {
    if setting.level.is_none() {
        return;
    }
    let on = setting.is_on();
    let switch = json!({ "type": if on { "enabled" } else { "disabled" } });
    match setting.style {
        ThinkingStyle::OpenRouter if !on || setting.kind == Thinking::OnOff => {
            body["reasoning"] = json!({ "enabled": on });
        }
        ThinkingStyle::OpenRouter => body["reasoning"] = json!({ "effort": setting.effort() }),
        ThinkingStyle::Switch => body["thinking"] = switch,
        // An effort would turn thinking back on, so it only goes along while it is on. A model that
        // can't be turned off doesn't know the switch.
        ThinkingStyle::SwitchAndEffort => {
            if setting.kind.choices().contains(&core_domain::ThinkingLevel::Off) {
                body["thinking"] = switch;
            }
            if on {
                body["reasoning_effort"] = json!(setting.effort());
            }
        }
        _ => body["reasoning_effort"] = json!(setting.effort()),
    }
}

/// Tool results come first: they answer the calls in the message right before.
fn user_messages(parts: &[Part], messages: &mut Vec<Value>) {
    for part in parts {
        if let Part::ToolResult {
            call_id,
            content,
            is_error,
            ..
        } = part
        {
            let content = if *is_error {
                format!("Error: {content}")
            } else {
                content.clone()
            };
            messages.push(json!({ "role": "tool", "tool_call_id": call_id, "content": content }));
        }
    }
    let text = joined_text(parts);
    if !text.is_empty() {
        messages.push(json!({ "role": "user", "content": text }));
    }
}

fn assistant_message(parts: &[Part], model: &str) -> Option<Value> {
    let text = joined_text(parts);
    let calls: Vec<Value> = parts
        .iter()
        .filter_map(|part| match part {
            Part::ToolCall {
                id,
                name,
                arguments,
            } => Some(json!({
                "id": id,
                "type": "function",
                "function": { "name": name, "arguments": arguments_text(arguments) },
            })),
            _ => None,
        })
        .collect();
    if text.is_empty() && calls.is_empty() {
        return None;
    }
    let mut message = Map::new();
    message.insert("role".into(), json!("assistant"));
    message.insert(
        "content".into(),
        if text.is_empty() { Value::Null } else { json!(text) },
    );
    if !calls.is_empty() {
        message.insert("tool_calls".into(), calls.into());
        // Providers that hand out their thinking want it back while a tool loop is running.
        for part in parts {
            if let Part::Thinking {
                model: author,
                replay: Value::Object(fields),
                ..
            } = part
            {
                if author == model {
                    message.extend(fields.clone());
                }
            }
        }
    }
    Some(Value::Object(message))
}

fn joined_text(parts: &[Part]) -> String {
    let texts: Vec<&str> = parts
        .iter()
        .filter_map(|part| match part {
            Part::Text { text } => Some(text.as_str()),
            _ => None,
        })
        .collect();
    texts.join("\n\n")
}

/// A call's arguments as valid JSON. Providers refuse a chat that contains broken JSON, so what the
/// model wrote is wrapped instead of lost.
pub(crate) fn arguments_value(arguments: &str) -> Value {
    if arguments.trim().is_empty() {
        return json!({});
    }
    match serde_json::from_str(arguments) {
        Ok(value @ Value::Object(_)) => value,
        _ => json!({ "unreadable_arguments": arguments }),
    }
}

pub(crate) fn arguments_text(arguments: &str) -> String {
    match serde_json::from_str::<Value>(arguments) {
        Ok(Value::Object(_)) => arguments.to_string(),
        _ => arguments_value(arguments).to_string(),
    }
}

#[derive(Default)]
struct Call {
    id: String,
    name: String,
    arguments: String,
}

pub(crate) struct ChatCompletionsDecoder {
    model: String,
    text: String,
    refusal: String,
    thinking: String,
    /// OpenRouter's thinking blocks, joined from their pieces by index.
    reasoning_details: Vec<Value>,
    /// The text came in the field DeepSeek uses, which wants it back under the same name.
    reasoning_content: bool,
    calls: Vec<Call>,
    finish: Option<Finish>,
    usage: Usage,
    host: Option<String>,
}

impl ChatCompletionsDecoder {
    pub fn new(model: &str) -> Self {
        Self {
            model: model.to_string(),
            text: String::new(),
            refusal: String::new(),
            thinking: String::new(),
            reasoning_details: Vec::new(),
            reasoning_content: false,
            calls: Vec::new(),
            finish: None,
            usage: Usage::default(),
            host: None,
        }
    }

    fn delta(&mut self, delta: &Value, out: &mut Vec<StreamEvent>) {
        let shown = if let Some(text) = text_at(delta, "reasoning_content") {
            self.reasoning_content = true;
            Some(text)
        } else {
            text_at(delta, "reasoning")
        };
        if let Some(text) = shown {
            self.thinking.push_str(text);
            out.push(StreamEvent::Thinking(text.to_string()));
        }
        for detail in delta["reasoning_details"].as_array().into_iter().flatten() {
            self.reasoning_detail(detail);
        }
        if let Some(text) = text_at(delta, "content") {
            self.text.push_str(text);
            out.push(StreamEvent::Text(text.to_string()));
        }
        if let Some(text) = text_at(delta, "refusal") {
            self.refusal.push_str(text);
        }
        for call in delta["tool_calls"].as_array().into_iter().flatten() {
            self.call(call, out);
        }
    }

    fn call(&mut self, piece: &Value, out: &mut Vec<StreamEvent>) {
        let id = text_at(piece, "id");
        // Some servers leave out the index, or repeat 0 for a second call with a new ID.
        let index = match piece["index"].as_u64().map(|i| i as usize) {
            Some(index) if index < self.calls.len() => {
                let known = &self.calls[index].id;
                match id {
                    Some(id) if !known.is_empty() && known != id => self.calls.len(),
                    _ => index,
                }
            }
            Some(_) => self.calls.len(),
            None if id.is_some() => self.calls.len(),
            None => self.calls.len().saturating_sub(1),
        };
        if index == self.calls.len() {
            self.calls.push(Call::default());
        }
        let call = &mut self.calls[index];
        if let Some(id) = id {
            call.id = id.to_string();
        }
        let function = &piece["function"];
        if let Some(name) = text_at(function, "name") {
            if call.name.is_empty() {
                call.name = name.to_string();
                out.push(StreamEvent::ToolCall {
                    name: name.to_string(),
                });
            }
        }
        match &function["arguments"] {
            Value::String(more) => call.arguments.push_str(more),
            object @ Value::Object(_) => call.arguments = object.to_string(),
            _ => {}
        }
    }

    fn reasoning_detail(&mut self, piece: &Value) {
        if !piece.is_object() {
            return;
        }
        let same = |known: &&mut Value| {
            known["type"] == piece["type"] && known["index"] == piece["index"]
        };
        let Some(known) = self.reasoning_details.iter_mut().rev().find(same) else {
            self.reasoning_details.push(piece.clone());
            return;
        };
        for (key, value) in piece.as_object().into_iter().flatten() {
            match (key.as_str(), value) {
                (_, Value::Null) => {}
                ("text" | "summary" | "data", Value::String(more)) => {
                    let joined = known[key].as_str().unwrap_or("").to_string() + more;
                    known[key] = json!(joined);
                }
                _ => known[key] = value.clone(),
            }
        }
    }

    fn usage(&mut self, usage: &Value) {
        let input = &usage["prompt_tokens_details"];
        self.usage = Usage {
            input: usage["prompt_tokens"].as_u64(),
            cache_read: input["cached_tokens"]
                .as_u64()
                .or_else(|| usage["prompt_cache_hit_tokens"].as_u64()),
            cache_write: input["cache_write_tokens"].as_u64(),
            output: usage["completion_tokens"].as_u64(),
            thinking: usage["completion_tokens_details"]["reasoning_tokens"].as_u64(),
            reported_cost: usage["cost"].as_f64(),
        };
    }
}

impl Decoder for ChatCompletionsDecoder {
    fn event(&mut self, event: &Value, out: &mut Vec<StreamEvent>) -> Result<(), StreamError> {
        if let Some(error) = error_in(event) {
            return Err(error.into());
        }
        if let Some(host) = text_at(event, "provider") {
            self.host = Some(host.to_string());
        }
        if event["usage"].is_object() {
            self.usage(&event["usage"]);
        }
        let choice = &event["choices"][0];
        if let Some(error) = error_in(choice) {
            return Err(error.into());
        }
        self.delta(&choice["delta"], out);
        self.finish = match text_at(choice, "finish_reason") {
            None => self.finish.take(),
            Some("error") => return Err(choice.into()),
            Some("length") => Some(Finish::Length),
            Some("content_filter") => Some(Finish::Refused { reason: None }),
            // Some servers say "stop" even when they called a tool.
            Some(_) if !self.calls.is_empty() => Some(Finish::ToolCalls),
            Some(_) => Some(Finish::Complete),
        };
        Ok(())
    }

    fn whole(&mut self, body: &Value, out: &mut Vec<StreamEvent>) -> Result<(), StreamError> {
        let mut event = body.clone();
        let choice = event.get_mut("choices").and_then(|c| c.get_mut(0));
        if let Some(Value::Object(choice)) = choice {
            let message = choice.remove("message").unwrap_or(Value::Null);
            choice.insert("delta".into(), message);
        }
        self.event(&event, out)
    }

    fn reply(&mut self) -> Reply {
        let mut parts = Vec::new();
        let mut replay = Map::new();
        if !self.reasoning_details.is_empty() {
            replay.insert(
                "reasoning_details".into(),
                std::mem::take(&mut self.reasoning_details).into(),
            );
        } else if self.reasoning_content {
            replay.insert("reasoning_content".into(), json!(self.thinking));
        }
        if !self.thinking.is_empty() || !replay.is_empty() {
            parts.push(Part::Thinking {
                text: std::mem::take(&mut self.thinking),
                model: self.model.clone(),
                replay: Value::Object(replay),
            });
        }
        if !self.text.is_empty() {
            push_text(&mut parts, &self.text);
        }
        for (index, call) in std::mem::take(&mut self.calls).into_iter().enumerate() {
            parts.push(Part::ToolCall {
                // Results are matched to calls by ID, so one has to exist.
                id: if call.id.is_empty() {
                    format!("call_{index}")
                } else {
                    call.id
                },
                name: call.name,
                arguments: call.arguments,
            });
        }
        let finish = if self.refusal.is_empty() {
            self.finish.take()
        } else {
            Some(Finish::Refused {
                reason: Some(std::mem::take(&mut self.refusal)),
            })
        };
        Reply {
            parts,
            finish,
            usage: std::mem::take(&mut self.usage),
            host: self.host.take(),
        }
    }
}
