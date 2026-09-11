"""Plan execution and the adaptive executor loop.

Approved plan steps are dispatched 1:1. After the plan is exhausted the executor
agent may propose additional shell steps (each requiring approval and appended
as a new plan version) or record findings and coverage, until it finishes.
Presentation goes through the :class:`~app.ui.base.UI` boundary.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field

from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage
from pydantic_ai.settings import ModelSettings
from rich.text import Text

from app.agent.deps import AgentDeps, build_agent, record_usage
from app.agent.prompts import EXECUTOR_SYSTEM
from app.agent.schemas import AgentDecision, FinishAction, ShellAction, action_from_json
from app.storage.models import Plan, PlanStep
from app.storage.repositories import Repositories
from app.tools.dispatch import ActionDispatcher, Observation
from app.ui import palette
from app.ui.base import UI

logger = logging.getLogger(__name__)

FAILURE_STATUSES = {"error", "timeout", "denied", "scope_denied", "permission_denied"}
_OK_STATUSES = {"ok", "recorded", "answered", "finished"}


@dataclass
class ExecutionSummary:
    """Accumulated result of executing a plan or executor loop."""

    observations: list[str] = field(default_factory=list)
    action_count: int = 0
    finished: bool = False
    stopped_early: bool = False
    finish_summary: str | None = None


def build_executor_agent(model_id: str, api_key: str) -> Agent:
    """Build the executor agent."""
    return build_agent(model_id, api_key, EXECUTOR_SYSTEM, AgentDecision)


async def execute_plan(
    *,
    dispatcher: ActionDispatcher,
    steps: Sequence[PlanStep],
    phase: str,
    repositories: Repositories,
    ui: UI,
    stop_on_failure: bool = False,
) -> ExecutionSummary:
    """Dispatch each approved plan step in order and record its outcome."""
    summary = ExecutionSummary()
    for position, step in enumerate(sorted(steps, key=lambda item: item.ordinal)):
        ui.write(Text.assemble((f"{phase} {step.ordinal}  ", "bold"), (step.title, palette.ACCENT)))
        try:
            action = action_from_json(step.action_json)
        except Exception:
            logger.exception("Stored plan step action could not be parsed")
            await repositories.plans.set_step_status(step.id, "error", "invalid stored action")
            continue
        observation = await dispatcher.dispatch(action, plan_step_id=step.id, phase=phase, target=step.target)
        await repositories.plans.set_step_status(step.id, _step_status(observation.status), observation.summary[:500])
        summary.observations.append(f"[{step.title}]\n{observation.summary}")
        summary.action_count += 1
        ui.write(_observation_text(observation))
        if stop_on_failure and position == 0 and observation.status in FAILURE_STATUSES:
            summary.stopped_early = True
            return summary
    return summary


async def run_executor_loop(
    *,
    agent: Agent,
    deps: AgentDeps,
    settings: ModelSettings,
    dispatcher: ActionDispatcher,
    repositories: Repositories,
    ui: UI,
    plan_summary: str,
    observations: Sequence[str],
    phase: str,
    plan: Plan | None = None,
    approve_additional: Callable[[ShellAction], Awaitable[bool]] | None = None,
    max_turns: int = 12,
) -> ExecutionSummary:
    """Loop the executor until it finishes, recording findings and coverage."""
    summary = ExecutionSummary()
    history: list[ModelMessage] = []
    next_input = _initial_prompt(plan_summary, observations)
    for _ in range(max_turns):
        try:
            result = await agent.run(next_input, deps=deps, model_settings=settings, message_history=history)
        except Exception:
            logger.exception("Executor turn failed")
            ui.write(Text("The executor could not continue; stopping this phase.", style="error"))
            break
        history = result.all_messages()
        await record_usage(repositories, dispatcher.session_id, result.usage)
        decision: AgentDecision = result.output
        if decision.say:
            ui.write(Text.assemble(("✦ ", palette.ACCENT), (decision.say, "")))
        action = decision.action
        if isinstance(action, FinishAction):
            summary.finished = True
            summary.finish_summary = action.summary
            ui.write(Text(action.summary, style="success"))
            return summary
        if isinstance(action, ShellAction) and approve_additional is not None:
            if not await approve_additional(action):
                next_input = "The operator rejected the additional step. Choose a different action or finish."
                continue
            if plan is not None:
                await _append_step(repositories, plan, action)
        observation = await dispatcher.dispatch(action, phase=phase, target=None)
        summary.observations.append(observation.summary)
        summary.action_count += 1
        ui.write(_observation_text(observation))
        next_input = observation.to_prompt()
    else:
        ui.write(Text("Executor reached its turn limit; stopping this phase.", style="warning"))
    return summary


async def _append_step(repositories: Repositories, plan: Plan, action: ShellAction) -> None:
    """Append an approved additional step as a new plan version."""
    version = await repositories.plans.next_version(plan.session_id, plan.kind)
    new_plan = await repositories.plans.create(
        session_id=plan.session_id, kind=plan.kind, version=version, body=plan.body_json, source="model"
    )
    prior = await repositories.plans.steps(plan.id)
    rows = [
        {
            "ordinal": step.ordinal,
            "title": step.title,
            "purpose": step.purpose,
            "action_kind": step.action_kind,
            "action_json": step.action_json,
            "target": step.target,
            "expected_info": step.expected_info,
        }
        for step in prior
    ]
    rows.append(
        {
            "ordinal": len(rows) + 1,
            "title": action.purpose,
            "purpose": action.purpose,
            "action_kind": "shell",
            "action_json": action.model_dump(mode="json"),
            "target": None,
            "expected_info": None,
        }
    )
    await repositories.plans.add_steps(new_plan.id, rows)


def _initial_prompt(plan_summary: str, observations: Sequence[str]) -> str:
    """Build the executor's first prompt with the plan and prior observations."""
    body = "\n\n".join(observations) or "(none yet)"
    return (
        f"Approved plan:\n{plan_summary}\n\n"
        f"Observations so far:\n{body}\n\n"
        "Return the next single action (run a step, record a finding or coverage, ask a question, or finish)."
    )


def _step_status(status: str) -> str:
    """Map an observation status to a stored step status."""
    if status in _OK_STATUSES:
        return "done"
    if status == "denied":
        return "denied"
    return status


def _observation_text(observation: Observation, limit: int = 240) -> Text:
    """Render one observation as a compact, status-coloured line."""
    first = observation.summary.strip().splitlines()
    head = (first[0] if first else "")[:limit]
    if observation.status in _OK_STATUSES:
        style = palette.SUCCESS
    elif observation.status in FAILURE_STATUSES:
        style = palette.ERROR
    else:
        style = palette.DIM
    return Text.assemble(("  ", ""), (head, style))
