//! OpenAI Responses.

use std::collections::BTreeMap;

use core_domain::{ConnectionKind, Thinking, ThinkingStyle, Usage};
use serde_json::{json, Value};

use crate::chat_completions::arguments_text;
use crate::http::error_in;
use crate::model::{
    text_at, ChatRequest, Decoder, Finish, Part, Reply, Role, StreamError, StreamEvent,
};
use crate::send::ModelTarget;

pub(crate) fn body(target: &ModelTarget, request: &ChatRequest) -> Value {
    let author = target.author();
    let author = author.as_str();
    let input: Vec<Value> = request
        .turns
        .iter()
        .flat_map(|turn| {
            turn.parts
                .iter()
                .filter_map(move |part| item(part, turn.role, author))
        })
        .collect();

    let mut body = json!({
        "model": target.request_model,
        "input": input,
        "stream": true,
        // Rift keeps the chat itself; the provider shouldn't keep a second copy.
        "store": false,
    });
    if !request.system.is_empty() {
        body["instructions"] = json!(request.system.join("\n\n"));
    }
    if !request.tools.is_empty() {
        body["tools"] = request
            .tools
            .iter()
            .map(|tool| {
                json!({
                    "type": "function",
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                    "strict": false,
                })
            })
            .collect();
    }
    if let Some(max) = request.max_output {
        body["max_output_tokens"] = json!(max);
    }
    if let Some(key) = &request.cache_key {
        body["prompt_cache_key"] = json!(key);
    }
    if let Some(setting) = &target.thinking {
        if setting.is_on() {
            // Models that don't think refuse this, so it is only sent when they are known to.
            body["include"] = json!(["reasoning.encrypted_content"]);
        }
        if setting.level.is_some() {
            body["reasoning"] = if !setting.is_on() {
                json!({ "effort": "none" })
            } else if setting.kind == Thinking::OnOff && setting.style == ThinkingStyle::OpenRouter {
                json!({ "enabled": true })
            } else {
                json!({ "effort": setting.effort() })
            };
            // OpenAI itself only gives summaries to verified organizations and refuses others.
            let from_openai = target.endpoint.kind != ConnectionKind::Orbit
                || target.model_id.starts_with("openai:");
            if setting.is_on() && !from_openai {
                body["reasoning"]["summary"] = json!("auto");
            }
        }
    }
    body
}

fn item(part: &Part, role: Role, model: &str) -> Option<Value> {
    match part {
        Part::Text { text } if text.is_empty() => None,
        Part::Text { text } => Some(match role {
            Role::User => json!({
                "type": "message",
                "role": "user",
                "content": [{ "type": "input_text", "text": text }],
            }),
            Role::Assistant => json!({
                "type": "message",
                "role": "assistant",
                "content": [{ "type": "output_text", "text": text }],
            }),
        }),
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
            "type": "function_call",
            "call_id": id,
            "name": name,
            "arguments": arguments_text(arguments),
        })),
        Part::ToolResult {
            call_id,
            content,
            is_error,
            ..
        } => Some(json!({
            "type": "function_call_output",
            "call_id": call_id,
            "output": if *is_error { format!("Error: {content}") } else { content.clone() },
        })),
    }
}

#[derive(Default)]
struct Item {
    value: Value,
    /// Its text, thinking or arguments as they arrive. Replaced by `value` once that is complete.
    arrived: String,
    done: bool,
}

pub(crate) struct ResponsesDecoder {
    model: String,
    items: BTreeMap<u64, Item>,
    refusal: String,
    finish: Option<Finish>,
    usage: Usage,
}

impl ResponsesDecoder {
    pub fn new(model: &str) -> Self {
        Self {
            model: model.to_string(),
            items: BTreeMap::new(),
            refusal: String::new(),
            finish: None,
            usage: Usage::default(),
        }
    }

    fn append(&mut self, index: u64, kind: &str, more: &str) {
        let item = self.items.entry(index).or_default();
        if item.value.is_null() {
            item.value = json!({ "type": kind });
        }
        item.arrived.push_str(more);
    }

    fn end(&mut self, response: &Value) {
        for (index, value) in response["output"].as_array().into_iter().flatten().enumerate() {
            let item = self.items.entry(index as u64).or_default();
            if !item.done {
                item.value = value.clone();
                item.done = true;
            }
        }
        let usage = &response["usage"];
        self.usage = Usage {
            input: usage["input_tokens"].as_u64(),
            cache_read: usage["input_tokens_details"]["cached_tokens"].as_u64(),
            cache_write: usage["input_tokens_details"]["cache_write_tokens"].as_u64(),
            output: usage["output_tokens"].as_u64(),
            thinking: usage["output_tokens_details"]["reasoning_tokens"].as_u64(),
            reported_cost: usage["cost"].as_f64(),
        };
        let calls = self
            .items
            .values()
            .any(|item| item.value["type"] == "function_call");
        self.finish = Some(match response["status"].as_str() {
            Some("incomplete") => match response["incomplete_details"]["reason"].as_str() {
                Some("content_filter") => Finish::Refused { reason: None },
                _ => Finish::Length,
            },
            _ if calls => Finish::ToolCalls,
            _ => Finish::Complete,
        });
    }
}

impl Decoder for ResponsesDecoder {
    fn event(&mut self, event: &Value, out: &mut Vec<StreamEvent>) -> Result<(), StreamError> {
        if let Some(error) = error_in(event) {
            return Err(error.into());
        }
        let index = event["output_index"].as_u64().unwrap_or(0);
        let delta = event["delta"].as_str().unwrap_or("");
        match event["type"].as_str().unwrap_or("") {
            "response.output_text.delta" => {
                self.append(index, "message", delta);
                out.push(StreamEvent::Text(delta.to_string()));
            }
            "response.reasoning_summary_text.delta" | "response.reasoning_text.delta" => {
                self.append(index, "reasoning", delta);
                out.push(StreamEvent::Thinking(delta.to_string()));
            }
            "response.reasoning_summary_part.added"
                if self.items.get(&index).is_some_and(|i| !i.arrived.is_empty()) =>
            {
                self.append(index, "reasoning", "\n\n");
                out.push(StreamEvent::Thinking("\n\n".to_string()));
            }
            "response.function_call_arguments.delta" => {
                self.append(index, "function_call", delta);
            }
            "response.refusal.delta" => self.refusal.push_str(delta),
            "response.output_item.added" => {
                let value = &event["item"];
                if value["type"] == "function_call" {
                    out.push(StreamEvent::ToolCall {
                        name: value["name"].as_str().unwrap_or("").to_string(),
                    });
                }
                self.items.entry(index).or_default().value = value.clone();
            }
            "response.output_item.done" => {
                let item = self.items.entry(index).or_default();
                item.value = event["item"].clone();
                item.done = true;
            }
            "response.completed" | "response.incomplete" => self.end(&event["response"]),
            "response.failed" => return Err((&event["response"]["error"]).into()),
            _ => {}
        }
        Ok(())
    }

    fn whole(&mut self, body: &Value, out: &mut Vec<StreamEvent>) -> Result<(), StreamError> {
        if let Some(error) = error_in(body) {
            return Err(error.into());
        }
        self.end(body);
        for item in self.items.values() {
            let text = content_text(&item.value["content"], "output_text", "text");
            if !text.is_empty() {
                out.push(StreamEvent::Text(text));
            }
        }
        Ok(())
    }

    fn reply(&mut self) -> Reply {
        let mut parts = Vec::new();
        let mut refusal = std::mem::take(&mut self.refusal);
        for item in std::mem::take(&mut self.items).into_values() {
            let value = item.value;
            match value["type"].as_str() {
                Some("message") => {
                    let text = if item.done {
                        content_text(&value["content"], "output_text", "text")
                    } else {
                        item.arrived
                    };
                    if refusal.is_empty() {
                        refusal = content_text(&value["content"], "refusal", "refusal");
                    }
                    if !text.is_empty() {
                        parts.push(Part::Text { text });
                    }
                }
                Some("reasoning") => {
                    let usable = item.done && text_at(&value, "encrypted_content").is_some();
                    let text = if item.arrived.is_empty() {
                        content_text(&value["summary"], "summary_text", "text")
                    } else {
                        item.arrived
                    };
                    if usable || !text.is_empty() {
                        parts.push(Part::Thinking {
                            text,
                            model: self.model.clone(),
                            replay: if usable { value } else { Value::Null },
                        });
                    }
                }
                Some("function_call") => parts.push(Part::ToolCall {
                    id: value["call_id"].as_str().unwrap_or("").to_string(),
                    name: value["name"].as_str().unwrap_or("").to_string(),
                    arguments: match text_at(&value, "arguments") {
                        Some(arguments) if item.done => arguments.to_string(),
                        _ => item.arrived,
                    },
                }),
                _ => {}
            }
        }
        let finish = if refusal.is_empty() {
            self.finish.take()
        } else {
            Some(Finish::Refused {
                reason: Some(refusal),
            })
        };
        Reply {
            parts,
            finish,
            usage: std::mem::take(&mut self.usage),
            host: None,
        }
    }
}

/// Joins the texts of one type in a list such as a message's `content`.
fn content_text(content: &Value, kind: &str, key: &str) -> String {
    content
        .as_array()
        .into_iter()
        .flatten()
        .filter(|piece| piece["type"] == kind)
        .filter_map(|piece| piece[key].as_str())
        .collect()
}
