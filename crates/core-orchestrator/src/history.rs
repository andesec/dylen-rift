//! Puts a thread together for a model.
//!
//! Providers charge far less for what they have read before, as long as it is identical. So
//! everything here only grows at the end: instructions, then the engagement as it was when the
//! thread started, then the turns as they were first sent. Only two things rewrite what was sent:
//! a login saved later, which has to be hidden in older messages too, and a summary.

use core_ai::{ChatRequest, Part, Role, ToolDefinition, Turn};
use core_domain::{ChatThread, ChatTurn, ThreadCheckpoint, TurnRole, TurnStatus};
use core_security::{BaseSecretScrubber, OutboundScrubber};
use core_storage::Storage;
use serde_json::Value;

const SYSTEM_PROMPT: &str = include_str!("../../../prompts/system.md");
const SUMMARY_PROMPT: &str = include_str!("../../../prompts/summary.md");
const NO_LOOKUPS: &str = include_str!("../../../prompts/no_lookups.md");

/// The latest messages of the user that a summary leaves word for word, with all that followed.
const KEPT_MESSAGES: usize = 2;

/// The latest steps of a long run that are left word for word.
const KEPT_STEPS: usize = 6;

/// Hides secrets before text is stored or sent. Without a scrubber only what looks like a token is
/// hidden, because nothing is known about saved logins then.
pub(crate) fn hide(scrubber: Option<&OutboundScrubber>, text: &str) -> Result<String, String> {
    match scrubber {
        Some(scrubber) => scrubber
            .scrub(text)
            .map(|clean| clean.into_owned())
            .map_err(|err| err.to_string()),
        None => Ok(BaseSecretScrubber::new(&[]).scrub(text)),
    }
}

pub(crate) struct History {
    turns: Vec<(ChatTurn, Vec<Part>)>,
    checkpoint: Option<ThreadCheckpoint>,
}

impl History {
    /// Loads what of a thread is sent. Turns that contain a login saved since are rewritten once.
    pub fn load(
        storage: &Storage,
        thread_id: &str,
        scrubber: Option<&OutboundScrubber>,
    ) -> Result<Self, String> {
        let mut turns = Vec::new();
        for turn in storage.list_chat_turns(thread_id).map_err(|e| e.to_string())? {
            if !matches!(
                turn.status,
                TurnStatus::Complete | TurnStatus::CutOff | TurnStatus::Stopped
            ) {
                continue;
            }
            let parts: Vec<Part> =
                serde_json::from_str(&turn.parts_json).map_err(|e| e.to_string())?;
            turns.push((turn, parts));
        }
        let mut history = Self {
            turns,
            checkpoint: storage
                .latest_checkpoint(thread_id)
                .map_err(|e| e.to_string())?,
        };
        if let Some(scrubber) = scrubber {
            let changed = history.hide_new_secrets(scrubber)?;
            storage
                .update_chat_turns(&changed)
                .map_err(|e| e.to_string())?;
        }
        Ok(history)
    }

    fn hide_new_secrets(&mut self, scrubber: &OutboundScrubber) -> Result<Vec<ChatTurn>, String> {
        let mut changed = Vec::new();
        let mut rewritten = false;
        for (turn, parts) in &mut self.turns {
            let mut touched = false;
            for part in parts.iter_mut() {
                match part {
                    Part::Text { text } | Part::ToolResult { content: text, .. } => {
                        let hidden = hide(Some(scrubber), text)?;
                        touched |= hidden != *text;
                        *text = hidden;
                    }
                    Part::ToolCall { arguments, .. } => {
                        let hidden = hide(Some(scrubber), arguments)?;
                        touched |= hidden != *arguments;
                        *arguments = hidden;
                    }
                    Part::Thinking { .. } => {}
                }
            }
            rewritten |= touched;
            // A provider only takes its thinking back after exactly the messages it followed.
            if rewritten {
                touched |= forget_thinking(parts);
            }
            if touched {
                turn.content = hide(Some(scrubber), &turn.content)?;
                turn.parts_json = serde_json::to_string(parts).map_err(|e| e.to_string())?;
                changed.push(turn.clone());
            }
        }
        Ok(changed)
    }

    /// The request for the model's next answer.
    pub fn request(
        &self,
        thread: &ChatThread,
        tools: Vec<ToolDefinition>,
        scrubber: Option<&OutboundScrubber>,
    ) -> Result<ChatRequest, String> {
        let mut context = hide(scrubber, &thread.context_text)?;
        if tools.is_empty() {
            context.push_str(NO_LOOKUPS);
        }
        Ok(ChatRequest {
            system: vec![SYSTEM_PROMPT.trim_end().to_string(), context],
            tools,
            turns: self.sent_turns(self.turns.len()),
            max_output: None,
            cache_key: Some(thread.cache_key.clone()),
        })
    }

    /// The request for a summary of everything before the latest messages, and the last turn it
    /// covers. `None` when there is nothing older to summarize.
    pub fn summary_request(&self, request: &ChatRequest) -> Option<(ChatRequest, i64)> {
        let covered = self.checkpoint.as_ref().map_or(0, |c| c.upto_seq);
        let messages: Vec<usize> = self
            .turns
            .iter()
            .enumerate()
            .filter(|(_, (turn, _))| turn.role == TurnRole::User && turn.seq > covered)
            .map(|(index, _)| index)
            .collect();
        // Keeping fewer is better than not being able to go on at all.
        let kept = messages.len().min(KEPT_MESSAGES);
        let has_older = |cut: &usize| *cut > 0 && self.turns[cut - 1].0.seq > covered;
        let cut = (messages.len() - kept..messages.len())
            .map(|at| messages[at])
            .find(has_older)
            .or_else(|| self.cut_between_steps(covered).filter(has_older))?;

        let mut turns = self.sent_turns(cut);
        turns.push(Turn {
            role: Role::User,
            parts: vec![Part::Text {
                text: SUMMARY_PROMPT.trim_end().to_string(),
            }],
        });
        let summary = ChatRequest {
            turns,
            ..request.clone()
        };
        Some((summary, self.turns[cut - 1].0.seq))
    }

    /// Where to cut when one message led to so many steps that they fill everything: before the
    /// latest steps. Always between a result and the answer to it.
    fn cut_between_steps(&self, covered: i64) -> Option<usize> {
        let steps: Vec<usize> = (1..self.turns.len())
            .filter(|&at| {
                self.turns[at].0.role == TurnRole::Assistant
                    && self.turns[at - 1].0.role == TurnRole::Tool
                    && self.turns[at].0.seq > covered
            })
            .collect();
        steps.len().checked_sub(KEPT_STEPS).map(|at| steps[at])
    }

    pub fn last_seq(&self) -> i64 {
        self.turns.last().map_or(0, |(turn, _)| turn.seq)
    }

    pub fn checkpoint(&self) -> Option<&ThreadCheckpoint> {
        self.checkpoint.as_ref()
    }

    /// A rough count of the tokens in what is sent, from `from_seq` on. Only used until a provider
    /// has counted: four characters are about one token in most text.
    pub fn estimated_tokens(&self, from_seq: i64) -> u64 {
        let chars: usize = self
            .turns
            .iter()
            .filter(|(turn, _)| turn.seq >= from_seq)
            .flat_map(|(_, parts)| parts)
            .map(|part| match part {
                Part::Text { text } => text.len(),
                Part::Thinking { replay, .. } => replay.to_string().len(),
                Part::ToolCall { arguments, .. } => arguments.len(),
                Part::ToolResult { content, .. } => content.len(),
            })
            .sum();
        (chars / 4) as u64
    }

    /// The first `count` stored turns as they are sent.
    fn sent_turns(&self, count: usize) -> Vec<Turn> {
        let mut sent = Vec::new();
        let (covered, made_at) = match &self.checkpoint {
            Some(checkpoint) => {
                sent.push(Turn {
                    role: Role::User,
                    parts: vec![Part::Text {
                        text: format!(
                            "Summary of the conversation so far:\n\n{}",
                            checkpoint.summary
                        ),
                    }],
                });
                (checkpoint.upto_seq, checkpoint.made_at_seq)
            }
            None => (0, 0),
        };
        let turns = &self.turns[..count];
        for (index, (turn, parts)) in turns.iter().enumerate() {
            if turn.seq <= covered {
                continue;
            }
            let mut parts = parts.clone();
            if turn.seq <= made_at {
                // Written after messages that a summary has replaced since.
                forget_thinking(&mut parts);
            }
            let answered = turns
                .get(index + 1)
                .is_some_and(|(next, _)| next.role == TurnRole::Tool);
            if turn.role == TurnRole::Assistant && !answered {
                // Rift was closed before the lookup finished. A call without a result is refused.
                parts.retain(|part| !matches!(part, Part::ToolCall { .. }));
            }
            sent.push(Turn {
                role: match turn.role {
                    TurnRole::Assistant => Role::Assistant,
                    TurnRole::User | TurnRole::Tool => Role::User,
                },
                parts,
            });
        }
        sent
    }
}

/// Keeps the thinking the user can read, but no longer sends it back.
pub(crate) fn forget_thinking(parts: &mut [Part]) -> bool {
    let mut changed = false;
    for part in parts {
        if let Part::Thinking { replay, .. } = part {
            changed |= !replay.is_null();
            *replay = Value::Null;
        }
    }
    changed
}
