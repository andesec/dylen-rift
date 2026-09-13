"""Plan execution and the adaptive executor loop.

Approved plan steps are dispatched 1:1. After the plan is exhausted the executor
agent may propose additional shell steps (each requiring approval and appended
as a new plan version) or record findings and coverage, until it finishes.
Presentation goes through the :class:`~app.ui.base.UI` boundary.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass, field

from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage
from pydantic_ai.settings import ModelSettings
from rich.text import Text

from app.agent.deps import AgentDeps, build_agent, record_usage
from app.agent.prompts import EXECUTOR_SYSTEM, matching_skill_material
from app.agent.schemas import AgentDecision, FindingAction, FinishAction, RecordTestAction, ShellAction, action_from_json
from app.agent.streaming import run_agent_streamed
from app.storage.models import FrameworkTest, PlanStep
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
    sorted_steps = sorted(steps, key=lambda item: item.ordinal)
    steps_data = [
        {
            "ordinal": s.ordinal,
            "title": s.title,
            "status": "pending",
            "duration_ms": 0,
        }
        for s in sorted_steps
    ]
    ui.update_plan_progress(phase=phase, total_steps=len(sorted_steps), steps_data=steps_data)

    for position, step in enumerate(sorted_steps):
        steps_data[position]["status"] = "running"
        ui.update_plan_progress(phase=phase, total_steps=len(sorted_steps), steps_data=steps_data)
        started_step = time.monotonic()

        ui.write(Text.assemble((f"{phase} {step.ordinal}  ", palette.MUTED), (step.title, palette.ACCENT)), target="agent")
        ui.write_markdown(f"**Step {step.ordinal}**: {step.title}", target="discuss")
        try:
            action = action_from_json(step.action_json)
        except Exception:
            logger.exception("Stored plan step action could not be parsed")
            await repositories.plans.set_step_status(step.id, "error", "invalid stored action")
            steps_data[position]["status"] = "error"
            ui.update_plan_progress(phase=phase, total_steps=len(sorted_steps), steps_data=steps_data)
            continue

        if isinstance(action, ShellAction):
            stream = ui.start_live_command(action.command)
            observation = await dispatcher.dispatch(
                action,
                plan_step_id=step.id,
                phase=phase,
                target=step.target,
                on_chunk=stream.append_chunk,
            )
            step_duration_ms = int((time.monotonic() - started_step) * 1000)
            stream.finish(observation.status, observation.exit_code, step_duration_ms)
        else:
            observation = await dispatcher.dispatch(
                action,
                plan_step_id=step.id,
                phase=phase,
                target=step.target,
            )
            step_duration_ms = int((time.monotonic() - started_step) * 1000)
            ui.write(_observation_text(observation), target="agent")

        saved = observation.persisted or observation.summary
        status_mapped = _step_status(observation.status)
        await repositories.plans.set_step_status(step.id, status_mapped, saved)
        summary.observations.append(f"[{step.title}]\n{observation.summary}")
        summary.action_count += 1

        steps_data[position]["status"] = status_mapped
        steps_data[position]["duration_ms"] = step_duration_ms
        ui.update_plan_progress(phase=phase, total_steps=len(sorted_steps), steps_data=steps_data)

        if stop_on_failure and position == 0 and observation.status in (FAILURE_STATUSES - {"denied", "skipped"}):
            summary.stopped_early = True
            return summary
    return summary


TEST_TURNS = 6
TIER_ORDER = ("critical", "high", "medium", "low")


@dataclass
class MatrixSummary:
    """Accumulated result of a framework-matrix run."""

    total: int = 0
    resolved: int = 0
    failed: int = 0
    finished_early: bool = False


async def run_test_matrix(
    *,
    agent: Agent,
    deps: AgentDeps,
    settings: ModelSettings,
    dispatcher: ActionDispatcher,
    repositories: Repositories,
    ui: UI,
    framework: str,
    version: str,
    tiers: Sequence[str],
    observations: Sequence[str],
    scope_text: str,
    max_turns_per_test: int = TEST_TURNS,
) -> MatrixSummary:
    """Run the framework catalog tier by tier, resolving every test.

    Tiers always execute critical → high → medium → low. Tests already resolved
    by an earlier run are skipped, so the matrix is resumable; a test that reaches
    no conclusion inside its turn budget is recorded ``skipped`` with a reason so
    nothing is silently dropped.
    """
    summary = MatrixSummary()
    everything = await repositories.framework_tests.list_for_version(framework, version)
    catalog = [test for test in everything if test.tier in tiers]
    summary.total = len(catalog)

    steps_data = [
        {
            "ordinal": idx + 1,
            "ref": test.test_ref,
            "title": f"[{test.test_ref}] {test.title}",
            "status": "pending",
            "duration_ms": 0,
        }
        for idx, test in enumerate(catalog)
    ]
    for idx, test in enumerate(catalog):
        existing = await repositories.test_outcomes.get(dispatcher.session_id, test.test_ref)
        if existing is not None and existing.status != "pending":
            steps_data[idx]["status"] = "done" if existing.status in ("pass", "na") else ("fail" if existing.status == "fail" else existing.status)
    ui.update_plan_progress(phase="testing", total_steps=len(catalog), steps_data=steps_data)

    for tier in [tier for tier in TIER_ORDER if tier in tiers]:
        tests = [test for test in catalog if test.tier == tier]
        if not tests:
            continue
        ui.write(Text.assemble((f"tier {tier}  ", palette.SECONDARY), (f"{len(tests)} framework tests", palette.ACCENT)), target="agent")
        ui.write_markdown(f"**Starting Tier {tier.capitalize()}** — {len(tests)} framework tests", target="discuss")
        for test in tests:
            existing = await repositories.test_outcomes.get(dispatcher.session_id, test.test_ref)
            if existing is not None and existing.status != "pending":
                summary.resolved += 1
                if existing.status == "fail":
                    summary.failed += 1
                continue
            step_idx = catalog.index(test)
            steps_data[step_idx]["status"] = "running"
            ui.update_plan_progress(phase="testing", total_steps=len(catalog), steps_data=steps_data)
            started_test = time.monotonic()
            status = await _run_single_test(
                agent=agent,
                deps=deps,
                settings=settings,
                dispatcher=dispatcher,
                repositories=repositories,
                ui=ui,
                test=test,
                observations=observations,
                scope_text=scope_text,
                max_turns=max_turns_per_test,
            )
            duration_ms = int((time.monotonic() - started_test) * 1000)
            summary.resolved += 1
            if status == "fail":
                summary.failed += 1
            mapped = "done" if status in ("pass", "na", "finish") else ("fail" if status == "fail" else status)
            steps_data[step_idx]["status"] = mapped
            steps_data[step_idx]["duration_ms"] = duration_ms
            ui.update_plan_progress(phase="testing", total_steps=len(catalog), steps_data=steps_data)
            if status == "finish":
                summary.finished_early = True
                return summary
    return summary


async def _run_single_test(
    *,
    agent: Agent,
    deps: AgentDeps,
    settings: ModelSettings,
    dispatcher: ActionDispatcher,
    repositories: Repositories,
    ui: UI,
    test: FrameworkTest,
    observations: Sequence[str],
    scope_text: str,
    max_turns: int,
) -> str:
    """Run one framework test to a recorded conclusion and return its status."""
    ui.write(Text.assemble((f"  {test.test_ref}  ", palette.MUTED), (test.title, palette.ACCENT)), target="agent")
    ui.write_markdown(f"**Testing {test.test_ref}**: {test.title}\n\n{test.objective}", target="discuss")
    history: list[ModelMessage] = []
    next_input = _test_prompt(test, observations, scope_text)
    for _ in range(max_turns):
        try:
            result = await run_agent_streamed(
                agent, next_input, deps=deps, settings=settings, message_history=history, thinking=ui
            )
        except Exception:
            logger.exception("Executor turn failed for %s", test.test_ref)
            await _conclude(repositories, dispatcher.session_id, test.test_ref, "error", "the executor could not continue")
            ui.write(Text(f"  {test.test_ref}: error", style=palette.ERROR), target="agent")
            ui.write_markdown(f"**{test.test_ref} Encountered an Error**: The executor could not complete the test.", target="discuss")
            return "error"
        history = result.all_messages()
        await record_usage(repositories, dispatcher.session_id, result.usage)
        decision: AgentDecision = result.output
        if decision.say:
            ui.write_markdown(decision.say, target="discuss")
        action = decision.action
        if isinstance(action, (RecordTestAction, FindingAction)):
            action.test_ref = test.test_ref
            observation = await dispatcher.dispatch(action, phase="testing", target=None)
            ui.write(_observation_text(observation), target="agent")
            if observation.status == "recorded":
                if isinstance(action, FindingAction):
                    ui.write_markdown(f"**Finding identified for {test.test_ref}**: {action.title} ({action.severity})\n\n{action.description}", target="discuss")
                    return "fail"
                ui.write_markdown(f"**{test.test_ref} Concluded**: `{action.status}` — {action.notes}", target="discuss")
                return action.status
            next_input = f"The conclusion was rejected: {observation.summary}. Provide a corrected conclusion."
            continue
        if isinstance(action, FinishAction):
            ui.write_markdown(action.summary, target="discuss")
            await _conclude(repositories, dispatcher.session_id, test.test_ref, "skipped", f"run stopped: {action.summary}")
            return "finish"
        if isinstance(action, ShellAction):
            stream = ui.start_live_command(action.command)
            started_cmd = time.monotonic()
            observation = await dispatcher.dispatch(action, phase="testing", target=None, on_chunk=stream.append_chunk)
            cmd_duration_ms = int((time.monotonic() - started_cmd) * 1000)
            stream.finish(observation.status, observation.exit_code, cmd_duration_ms)
        else:
            observation = await dispatcher.dispatch(action, phase="testing", target=None)
            ui.write(_observation_text(observation), target="agent")
        next_input = observation.to_prompt()
    await _conclude(repositories, dispatcher.session_id, test.test_ref, "skipped", "turn budget exhausted without a conclusion")
    ui.write(Text(f"  {test.test_ref}: skipped (turn budget)", style=palette.WARNING), target="agent")
    ui.write_markdown(f"**{test.test_ref} Skipped**: Turn budget exhausted without a conclusion.", target="discuss")
    return "skipped"


async def _conclude(repositories: Repositories, session_id: str, test_ref: str, status: str, notes: str) -> None:
    """Record an outcome the executor did not reach on its own."""
    await repositories.test_outcomes.set(session_id=session_id, test_ref=test_ref, status=status, notes=notes)


def _test_prompt(test: FrameworkTest, observations: Sequence[str], scope_text: str) -> str:
    """Build the prompt that frames one framework test for the executor."""
    body = "\n\n".join(observations) or "(none)"
    skill_guidance = matching_skill_material(test.test_ref)
    parts = [
        scope_text,
        f"Framework test: {test.test_ref} — {test.title}\nCategory: {test.category}\nTier: {test.tier}\nReference: {test.url}",
        f"Objective:\n{test.objective}",
    ]
    if skill_guidance:
        parts.append(skill_guidance)
    parts.append(f"Framework Procedure Reference:\n{test.procedure}")
    parts.append(f"Research observations:\n{body}")
    parts.append(
        "Thinking & Decision Protocol (Plan in thoughts before acting):\n"
        "1. Assess applicability: Check the target's verified technology and architecture from reconnaissance. If the attack surface or technology is absent (e.g. LDAP, XPath, or WebSockets on a standard REST app), conclude immediately with record_test (status: 'na') and explain why in notes. Do not run junk probes.\n"
        "2. Reconnaissance evaluation: If existing evidence from reconnaissance already satisfies the test objective, conclude immediately with record_test or record_finding.\n"
        "3. Hypothesis and decisive probe: If active testing is needed, formulate your hypothesis, establish a baseline, and run a single decisive probe. Conclude as soon as the signal confirms or clears the hypothesis.\n\n"
        "Conclude with record_test (pass/na/skipped/blocked/error) or record_finding when evidence confirms a vulnerability."
    )
    return "\n\n".join(parts)


def _step_status(status: str) -> str:
    """Map an observation status to a stored step status."""
    if status in _OK_STATUSES:
        return "done"
    if status == "denied":
        return "denied"
    return status


def _observation_text(observation: Observation) -> Text:
    """Render an observation with a structured execution card format.

    The operator sees what the action actually returned, clearly structured
    with status indicators, bold command headers, and clean output formatting.
    """
    if observation.status in _OK_STATUSES:
        dot_style = palette.SUCCESS
    elif observation.status in FAILURE_STATUSES:
        dot_style = palette.ERROR
    else:
        dot_style = palette.DIM
    lines = observation.summary.splitlines() or [""]
    text = Text()
    if lines[0].startswith("command: "):
        cmd = lines[0][len("command: "):]
        status_line = lines[1] if len(lines) > 1 else observation.status
        prefix = "$ " if not cmd.startswith("$ ") else ""
        text.append(f"{prefix}{cmd} ", style=palette.FOREGROUND)
        text.append(f"[{status_line}]", style=dot_style)
        output_start = 3 if len(lines) > 2 and lines[2].startswith("output:") else 2
        body_lines = lines[output_start:]
        if body_lines:
            text.append("\n")
            for bline in body_lines:
                text.append(f"  {bline}\n", style=palette.MUTED)
    else:
        for index, line in enumerate(lines):
            if index:
                text.append("\n  ")
            if index == 0:
                text.append(line, style=palette.FOREGROUND)
            else:
                text.append(line, style=palette.MUTED)
    return text
