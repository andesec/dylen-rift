//! Anthropic Messages.

use std::collections::BTreeMap;

use core_domain::{Thinking, ThinkingLevel, ThinkingStyle, Usage};
use serde_json::{json, Value};

use crate::chat_completions::arguments_value;
use crate::http::error_in;
use crate::model::{
    text_at, ChatRequest, Decoder, Finish, Part, Reply, Role, StreamError, StreamEvent,
};
use crate::send::{ModelTarget, ThinkingSetting};

/// This format has no "as long as needed": every request must name a limit. Used when neither the
/// caller nor the server's list gives one.
const USUAL_MAX_OUTPUT: u64 = 16_000;
/// Some gateways check that the account could pay for the whole limit before they answer, so a
/// model that could write far more isn't asked to reserve all of it.
const LARGEST_ASKED: u64 = 32_000;

pub(crate) fn body(target: &ModelTarget, request: &ChatRequest) -> Value {
    let author = target.author();
    let mut messages: Vec<Value> = request
        .turns
        .iter()
        .filter_map(|turn| {
            let content: Vec<Value> = turn
                .parts
                .iter()
                .filter_map(|part| block(part, &author))
                .collect();
            let role = match turn.role {
                Role::User => "user",
                Role::Assistant => "assistant",
            };
            (!content.is_empty()).then(|| json!({ "role": role, "content": content }))
        })
        .collect();

    // What the provider should remember: the history up to this message, and up to the one before.
    // The second finds the last answer again after a long row of lookups.
    let mut marked = 0;
    for message in messages.iter_mut().rev() {
        if marked < 2 && message["role"] == "user" {
            if let Some(last) = message["content"].as_array_mut().and_then(|c| c.last_mut()) {
                last["cache_control"] = json!({ "type": "ephemeral" });
                marked += 1;
            }
        }
    }

    let mut body = json!({
        "model": target.request_model,
        "max_tokens": request
            .max_output
            .unwrap_or_else(|| target.max_output.map_or(USUAL_MAX_OUTPUT, |max| max.min(LARGEST_ASKED))),
        "messages": messages,
        "stream": true,
    });
    if !request.system.is_empty() {
        body["system"] = request
            .system
            .iter()
            .map(|text| {
                json!({ "type": "text", "text": text, "cache_control": { "type": "ephemeral" } })
            })
            .collect();
    }
    if !request.tools.is_empty() {
        body["tools"] = request
            .tools
            .iter()
            .map(|tool| {
                json!({
                    "name": tool.name,
                    "description": tool.description,
                    "input_schema": tool.parameters,
                })
            })
            .collect();
    }
    if let Some(setting) = &target.thinking {
        ask_for_thinking(setting, &mut body);
    }
    body
}

fn ask_for_thinking(setting: &ThinkingSetting, body: &mut Value) {
    let Some(level) = setting.level else {
        return;
    };
    if level == ThinkingLevel::Off {
        body["thinking"] = json!({ "type": setting.off.as_deref().unwrap_or("disabled") });
        return;
    }
    if setting.style == ThinkingStyle::Budget {
        let wanted = match level {
            ThinkingLevel::Off | ThinkingLevel::Minimal | ThinkingLevel::Low => 1_024,
            ThinkingLevel::Medium => 4_096,
            ThinkingLevel::High => 8_192,
            ThinkingLevel::Xhigh => 12_288,
            ThinkingLevel::Max => 16_384,
        };
        // The budget counts toward the limit of the answer, and at least 1,024 is asked for.
        let room = body["max_tokens"].as_u64().unwrap_or(USUAL_MAX_OUTPUT) / 2;
        if room >= 1_024 {
            body["thinking"] = json!({ "type": "enabled", "budget_tokens": wanted.min(room) });
        }
        return;
    }
    let kind = if setting.style == ThinkingStyle::EnabledAndEffort {
        "enabled"
    } else {
        "adaptive"
    };
    // Without "summarized" the thinking comes back empty.
    body["thinking"] = json!({ "type": kind, "display": "summarized" });
    if setting.kind != Thinking::OnOff {
        body["output_config"] = json!({ "effort": setting.effort() });
    }
}

fn block(part: &Part, model: &str) -> Option<Value> {
    match part {
        // An empty text block is refused.
        Part::Text { text } if text.trim().is_empty() => None,
        Part::Text { text } => Some(json!({ "type": "text", "text": text })),
        Part::Thinking {
            model: author,
            replay,
            ..
        } => (author == model && replay.is_object()).then(|| replay.clone()),
        Part::ToolCall {
            id,
            name,
            arguments,
        } => Some(json!({
            "type": "tool_use",
            "id": id,
            "name": name,
            "input": arguments_value(arguments),
        })),
        Part::ToolResult {
            call_id,
            content,
            is_error,
            ..
        } => Some(json!({
            "type": "tool_result",
            "tool_use_id": call_id,
            "content": content,
            "is_error": is_error,
        })),
    }
}

struct Block {
    /// As the provider sent it, with the text and signature added while they arrive.
    value: Value,
    arguments: String,
    done: bool,
}

pub(crate) struct MessagesDecoder {
    model: String,
    blocks: BTreeMap<u64, Block>,
    finish: Option<Finish>,
    uncached: Option<u64>,
    usage: Usage,
}

impl MessagesDecoder {
    pub fn new(model: &str) -> Self {
        Self {
            model: model.to_string(),
            blocks: BTreeMap::new(),
            finish: None,
            uncached: None,
            usage: Usage::default(),
        }
    }

    fn start_block(&mut self, index: u64, value: &Value, out: &mut Vec<StreamEvent>) {
        if !value.is_object() {
            return;
        }
        match value["type"].as_str() {
            Some("text") => {
                if let Some(text) = text_at(value, "text") {
                    out.push(StreamEvent::Text(text.to_string()));
                }
            }
            Some("thinking") => {
                if let Some(text) = text_at(value, "thinking") {
                    out.push(StreamEvent::Thinking(text.to_string()));
                }
            }
            Some("tool_use") => out.push(StreamEvent::ToolCall {
                name: value["name"].as_str().unwrap_or("").to_string(),
            }),
            _ => {}
        }
        self.blocks.insert(
            index,
            Block {
                value: value.clone(),
                arguments: String::new(),
                done: false,
            },
        );
    }

    fn delta(&mut self, index: u64, delta: &Value, out: &mut Vec<StreamEvent>) {
        let Some(block) = self.blocks.get_mut(&index) else {
            return;
        };
        let mut append = |key: &str| -> Option<String> {
            let more = text_at(delta, key)?;
            block.value[key] = json!(block.value[key].as_str().unwrap_or("").to_string() + more);
            Some(more.to_string())
        };
        match delta["type"].as_str() {
            Some("text_delta") => out.extend(append("text").map(StreamEvent::Text)),
            Some("thinking_delta") => out.extend(append("thinking").map(StreamEvent::Thinking)),
            Some("signature_delta") => {
                append("signature");
            }
            Some("input_json_delta") => {
                block
                    .arguments
                    .push_str(delta["partial_json"].as_str().unwrap_or(""));
            }
            _ => {}
        }
    }

    /// Later counts replace earlier ones: they are totals, not additions.
    fn usage(&mut self, usage: &Value) {
        let newer = |key: &str, old: Option<u64>| usage[key].as_u64().or(old);
        self.uncached = newer("input_tokens", self.uncached);
        self.usage.cache_read = newer("cache_read_input_tokens", self.usage.cache_read);
        self.usage.cache_write = newer("cache_creation_input_tokens", self.usage.cache_write);
        self.usage.output = newer("output_tokens", self.usage.output);
        self.usage.thinking = usage["output_tokens_details"]["thinking_tokens"]
            .as_u64()
            .or(self.usage.thinking);
        self.usage.reported_cost = usage["cost"].as_f64().or(self.usage.reported_cost);
        // This format counts cached tokens apart from the rest.
        self.usage.input = self.uncached.map(|uncached| {
            uncached
                + self.usage.cache_read.unwrap_or(0)
                + self.usage.cache_write.unwrap_or(0)
        });
    }

    fn stop(&mut self, message: &Value) {
        self.finish = match text_at(message, "stop_reason") {
            None => return,
            Some("tool_use") => Some(Finish::ToolCalls),
            Some("max_tokens" | "model_context_window_exceeded") => Some(Finish::Length),
            Some("refusal") => Some(Finish::Refused {
                reason: text_at(&message["stop_details"], "explanation").map(str::to_string),
            }),
            Some(_) => Some(Finish::Complete),
        };
    }
}

impl Decoder for MessagesDecoder {
    fn event(&mut self, event: &Value, out: &mut Vec<StreamEvent>) -> Result<(), StreamError> {
        if let Some(error) = error_in(event) {
            return Err(error.into());
        }
        let index = event["index"].as_u64().unwrap_or(0);
        match event["type"].as_str() {
            Some("message_start") => self.usage(&event["message"]["usage"]),
            Some("content_block_start") => self.start_block(index, &event["content_block"], out),
            Some("content_block_delta") => self.delta(index, &event["delta"], out),
            Some("content_block_stop") => {
                if let Some(block) = self.blocks.get_mut(&index) {
                    block.done = true;
                }
            }
            Some("message_delta") => {
                self.usage(&event["usage"]);
                self.stop(&event["delta"]);
            }
            _ => {}
        }
        Ok(())
    }

    fn whole(&mut self, body: &Value, out: &mut Vec<StreamEvent>) -> Result<(), StreamError> {
        if let Some(error) = error_in(body) {
            return Err(error.into());
        }
        for (index, block) in body["content"].as_array().into_iter().flatten().enumerate() {
            self.start_block(index as u64, block, out);
        }
        for block in self.blocks.values_mut() {
            block.done = true;
        }
        self.usage(&body["usage"]);
        self.stop(body);
        Ok(())
    }

    fn reply(&mut self) -> Reply {
        let mut parts = Vec::new();
        for block in std::mem::take(&mut self.blocks).into_values() {
            let value = block.value;
            match value["type"].as_str() {
                Some("text") => {
                    if let Some(text) = text_at(&value, "text") {
                        parts.push(Part::Text {
                            text: text.to_string(),
                        });
                    }
                }
                Some("thinking" | "redacted_thinking") => parts.push(Part::Thinking {
                    text: value["thinking"].as_str().unwrap_or("").to_string(),
                    model: self.model.clone(),
                    // Without its signature an unfinished block would be refused.
                    replay: if block.done { value } else { Value::Null },
                }),
                Some("tool_use") => parts.push(Part::ToolCall {
                    id: value["id"].as_str().unwrap_or("").to_string(),
                    name: value["name"].as_str().unwrap_or("").to_string(),
                    arguments: if block.arguments.is_empty() {
                        value["input"].to_string()
                    } else {
                        block.arguments
                    },
                }),
                _ => {}
            }
        }
        Reply {
            parts,
            finish: self.finish.take(),
            usage: std::mem::take(&mut self.usage),
            host: None,
        }
    }
}
