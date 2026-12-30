//! What the agent can do besides reading: run tools and commands and send requests through the
//! queue, read skills, and keep the plan up to date.
//!
//! The engagement comes from the thread, never from the model. Whether something may run is decided
//! in the queue, not here.

use std::collections::BTreeMap;
use std::sync::Arc;

use chrono::Utc;
use core_ai::ToolDefinition;
use core_domain::{AgentRequest, AskedBy, PlanCheck, PlanCheckStatus, RequestChanges};
use serde::Deserialize;
use serde_json::Value;

use crate::lookups::{self, one_line, parse, Lookup};
use crate::queue::{Ask, Queue, What};
use crate::requests::{compose, SavedTraffic};

const DEFINITIONS: &str = include_str!("../../../prompts/actions.json");
const NOTE_CHARS: usize = 1_000;

/// Everything a model can use, always in the same order: it is part of what providers remember.
pub(crate) fn definitions() -> Vec<ToolDefinition> {
    let mut all: Vec<ToolDefinition> =
        serde_json::from_str(DEFINITIONS).expect("the action definitions are valid");
    all.extend(lookups::definitions());
    all
}

/// Where a call comes from.
pub(crate) struct Caller<'a> {
    pub engagement_id: &'a str,
    pub thread_id: &'a str,
    pub turn_id: &'a str,
    pub call_id: &'a str,
}

pub(crate) enum Acted {
    /// It is in the queue as this item. Its result comes later.
    Queued(String),
    Answered(Lookup),
}

#[derive(Deserialize)]
struct ToolArgs {
    tool: String,
    target: String,
    #[serde(default)]
    options: Option<BTreeMap<String, Value>>,
    login: Option<String>,
    why: Option<String>,
    plan_step: Option<String>,
}

#[derive(Deserialize)]
struct CommandArgs {
    command: String,
    login: Option<String>,
    why: Option<String>,
    stop_after_seconds: Option<u64>,
    plan_step: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct RequestArgs {
    from: Option<i64>,
    address: Option<String>,
    changes: Option<RequestChanges>,
    login: Option<String>,
    why: Option<String>,
    plan_step: Option<String>,
}

#[derive(Deserialize)]
struct SkillArgs {
    /// Called `tool` before there were skills without one.
    #[serde(alias = "tool")]
    skill: String,
}

#[derive(Deserialize)]
struct PlanArgs {
    step: Option<String>,
    phase: Option<String>,
    title: Option<String>,
    state: Option<PlanState>,
    note: Option<String>,
}

#[derive(Clone, Copy, Deserialize)]
#[serde(rename_all = "snake_case")]
enum PlanState {
    Open,
    Done,
    DeadEnd,
}

/// Does what a call asks for, or returns `None` when it isn't an action.
pub(crate) async fn act(
    queue: &Arc<Queue>,
    traffic: &dyn SavedTraffic,
    caller: &Caller<'_>,
    name: &str,
    arguments: &str,
) -> Option<Acted> {
    let result = match name {
        "run_tool" => parse(arguments).and_then(|args: ToolArgs| {
            let what = What::Tool {
                tool_id: args.tool,
                target: args.target,
                options: args.options.unwrap_or_default(),
            };
            ask(queue, caller, what, args.login, args.why, None, args.plan_step)
        }),
        "run_command" => parse(arguments).and_then(|args: CommandArgs| {
            ask(
                queue,
                caller,
                What::Command(args.command),
                args.login,
                args.why,
                args.stop_after_seconds,
                args.plan_step,
            )
        }),
        "send_request" => match parse::<RequestArgs>(arguments) {
            Ok(args) => send_request(queue, traffic, caller, args).await,
            Err(err) => Err(err),
        },
        "read_skill" => parse(arguments).and_then(|args: SkillArgs| read_skill(queue, &args.skill)),
        "update_plan" => parse(arguments).and_then(|args| update_plan(queue, caller, args)),
        _ => return None,
    };
    Some(result.unwrap_or_else(|reason| {
        Acted::Answered(Lookup {
            summary: match name {
                "read_skill" => "Couldn't read that skill".into(),
                "update_plan" => "Couldn't change the plan".into(),
                "send_request" => format!("Couldn't send that: {}", one_line(&reason, 200)),
                _ => format!("Couldn't run that: {}", one_line(&reason, 200)),
            },
            content: reason,
            is_error: true,
        })
    }))
}

fn ask(
    queue: &Arc<Queue>,
    caller: &Caller<'_>,
    what: What,
    login: Option<String>,
    reason: Option<String>,
    stop_after_seconds: Option<u64>,
    plan_step: Option<String>,
) -> Result<Acted, String> {
    // A step that doesn't exist is no reason not to run.
    let plan_check_id = plan_step
        .filter(|step| queue.storage.get_plan_check(caller.engagement_id, step).is_ok());
    queue
        .submit(
            caller.engagement_id,
            Ask {
                what,
                asked_by: AskedBy::Agent,
                call: Some((
                    caller.thread_id.to_string(),
                    caller.turn_id.to_string(),
                    caller.call_id.to_string(),
                )),
                plan_check_id,
                login,
                reason,
                stop_after_seconds,
            },
        )
        .map(|item| Acted::Queued(item.id))
}

async fn send_request(
    queue: &Arc<Queue>,
    traffic: &dyn SavedTraffic,
    caller: &Caller<'_>,
    args: RequestArgs,
) -> Result<Acted, String> {
    let original = match args.from {
        Some(id) => Some(traffic.read(caller.engagement_id, id).await?),
        None => None,
    };
    let request = AgentRequest {
        from: args.from,
        address: args.address,
        changes: args.changes.unwrap_or_default(),
    };
    let composed = compose(&request, original.as_ref())?;
    let what = What::Request(Box::new((request, composed)));
    ask(queue, caller, what, args.login, args.why, None, args.plan_step)
}

fn read_skill(queue: &Queue, wanted: &str) -> Result<Acted, String> {
    if let Some(method) = queue.skills.method(wanted) {
        return Ok(Acted::Answered(Lookup {
            content: method.playbook_markdown.trim().to_string(),
            summary: format!("Read how to go about {}", method.name),
            is_error: false,
        }));
    }
    let skill = queue
        .skills
        .list()
        .into_iter()
        .find(|skill| skill.id == wanted)
        .ok_or_else(|| format!("There is no skill called {wanted}."))?;
    let mut text = format!("{}\n\n# Options\n\n", skill.playbook_markdown.trim());
    if skill.options.is_empty() {
        text.push_str("None.\n");
    }
    for option in &skill.options {
        text.push_str(&format!("- `{}`: {}", option.name, option.help));
        if let Some(default) = &option.default {
            text.push_str(&format!(" Usually `{default}`."));
        }
        text.push('\n');
        for choice in &option.choices {
            text.push_str(&format!("  - `{}`: {}\n", choice.value, choice.help));
        }
    }
    text.push_str(if skill.supports_auth_env {
        "\nIt can sign in with a saved token or cookie.\n"
    } else {
        "\nIt can't sign in.\n"
    });
    Ok(Acted::Answered(Lookup {
        content: text,
        summary: format!("Read how to use {}", skill.name),
        is_error: false,
    }))
}

fn update_plan(queue: &Queue, caller: &Caller<'_>, args: PlanArgs) -> Result<Acted, String> {
    let storage = &queue.storage;
    let failed = |err: core_storage::StorageError| {
        tracing::error!("the agent couldn't change the plan: {err}");
        "Rift couldn't save the plan.".to_string()
    };
    let steps = storage.list_plan_checks(caller.engagement_id).map_err(failed)?;
    let note = args.note.map(|note| one_line(&note, NOTE_CHARS)).filter(|note| !note.is_empty());
    let status = args.state.map(|state| match state {
        PlanState::Open => PlanCheckStatus::Queued,
        PlanState::Done => PlanCheckStatus::Done,
        PlanState::DeadEnd => PlanCheckStatus::DeadEnd,
    });

    let Some(id) = args.step.filter(|step| !step.trim().is_empty()) else {
        let title = args
            .title
            .map(|title| one_line(&title, 200))
            .filter(|title| !title.is_empty())
            .ok_or("A new step needs a title. To change one, give its ID from read_plan.")?;
        let phase = args.phase.map(|phase| one_line(&phase, 80)).filter(|phase| !phase.is_empty());
        let last = steps
            .iter()
            .rfind(|step| phase.as_ref().is_none_or(|phase| &step.phase_name == phase))
            .or(steps.last());
        let step = PlanCheck {
            // The same call can only add it once.
            id: format!("{}-{}", caller.turn_id, caller.call_id),
            engagement_id: caller.engagement_id.to_string(),
            phase_name: phase
                .or_else(|| last.map(|step| step.phase_name.clone()))
                .unwrap_or_else(|| "Testing".into()),
            title: title.clone(),
            subtitle: String::new(),
            tool_id: None,
            status: status.unwrap_or(PlanCheckStatus::Queued),
            sort_order: last.map_or(0, |step| step.sort_order + 1),
            notes: note.unwrap_or_default(),
            last_block_id: None,
            settled_by_user: false,
            updated_at: Utc::now(),
        };
        storage.add_plan_check(&step).map_err(failed)?;
        return Ok(Acted::Answered(Lookup {
            content: format!("Added. Its ID is {}.", step.id),
            summary: format!("Added to the plan: {title}"),
            is_error: false,
        }));
    };

    let step = steps
        .iter()
        .find(|step| step.id == id)
        .ok_or("The plan has no step with that ID. read_plan shows them.")?;
    let changes_state = status.is_some_and(|status| status != step.status);
    if changes_state
        && (step.settled_by_user || step.status == PlanCheckStatus::ConfirmedFinding)
    {
        return Err(
            "The person settled this step themselves, so its state stays. You can add a note.".into(),
        );
    }
    if let Some(status) = status.filter(|_| changes_state) {
        storage
            .update_plan_check_status(caller.engagement_id, &id, status, AskedBy::Agent)
            .map_err(failed)?;
    }
    if let Some(note) = note.filter(|note| !step.notes.contains(note.as_str())) {
        let notes = if step.notes.is_empty() {
            note
        } else {
            format!("{}\n{note}", step.notes)
        };
        storage
            .update_plan_check_notes(caller.engagement_id, &id, &notes)
            .map_err(failed)?;
    }
    let what = match status.filter(|_| changes_state) {
        Some(PlanCheckStatus::Done) => "Marked as done",
        Some(PlanCheckStatus::DeadEnd) => "Marked as a dead end",
        Some(_) => "Opened again",
        None => "Noted in the plan",
    };
    Ok(Acted::Answered(Lookup {
        content: "Saved.".into(),
        summary: format!("{what}: {}", step.title),
        is_error: false,
    }))
}
