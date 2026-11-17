"""Plan execution and the adaptive executor loop.

Approved plan steps are dispatched 1:1. After the plan is exhausted the executor
agent may propose additional shell steps (each requiring approval and appended
as a new plan version) or record findings and coverage, until it finishes.
Presentation goes through the :class:`~app.ui.base.UI` boundary.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field

from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage
from pydantic_ai.settings import ModelSettings

from app.agent.deps import AgentDeps, build_agent, record_usage
from app.agent.prompts import EXECUTOR_SYSTEM, skill_catalog_material
from app.agent.schemas import (
    Action,
    AgentDecision,
    FindingAction,
    FinishAction,
    HttpAction,
    RecordTestAction,
    ShellAction,
    TerminalAction,
    WriteFileAction,
    action_from_json,
)
from app.agent.streaming import run_agent_streamed, sanitize_history
from app.security.redaction import redact
from app.storage.models import FrameworkTest, PlanStep
from app.storage.repositories import Repositories
from app.tools.dispatch import ActionDispatcher, Observation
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
    progress_steps: Sequence[PlanStep] | None = None,
    terminal_driver: Callable[[Observation], Awaitable[Observation]] | None = None,
) -> ExecutionSummary:
    """Dispatch each approved plan step in order and record its outcome."""
    summary = ExecutionSummary()
    sorted_steps = sorted(steps, key=lambda item: item.ordinal)
    visible_steps = sorted(progress_steps or steps, key=lambda item: item.ordinal)
    progress_index = {step.id: index for index, step in enumerate(visible_steps)}
    steps_data = [
        {
            "ordinal": s.ordinal,
            "title": s.title,
            "status": s.status,
            "duration_ms": 0,
        }
        for s in visible_steps
    ]
    ui.update_plan_progress(phase=phase, total_steps=len(visible_steps), steps_data=steps_data)
    ui.set_execution_state("running")

    try:
        for position, step in enumerate(sorted_steps):
            if ui.is_pause_requested() or ui.is_stop_requested():
                summary.stopped_early = True
                if ui.is_pause_requested():
                    ui.clear_pause_request()
                    ui.set_execution_state("paused")
                    ui.write_agent("Research paused by user.")
                    ui.write_markdown("**Research Paused**: Execution paused at your request.", target="discuss")
                if ui.is_stop_requested():
                    ui.clear_stop_request()
                    ui.set_execution_state("idle")
                    ui.write_agent("Research stopped by user.")
                    ui.write_markdown("**Research Stopped**: Execution stopped at your request.", target="discuss")
                return summary

            display_position = progress_index[step.id]
            steps_data[display_position]["status"] = "running"
            ui.update_plan_progress(phase=phase, total_steps=len(visible_steps), steps_data=steps_data)
            started_step = time.monotonic()
            ui.activity(f"{phase.capitalize()} {step.ordinal}: {step.title[:25]}…")

            step_md = f"**Step {step.ordinal}**: {step.title}"
            if step.purpose:
                step_md += f"\n\n*Objective*: {step.purpose}"
            if step.expected_info:
                step_md += f"\n\n*Signal to observe*: {step.expected_info}"
            if dispatcher.experience == "learning":
                ui.write_markdown(step_md, target="discuss")
            try:
                action = action_from_json(step.action_json)
            except Exception:
                logger.exception("Stored plan step action could not be parsed")
                await repositories.plans.set_step_status(step.id, "error", "invalid stored action")
                steps_data[display_position]["status"] = "error"
                ui.update_plan_progress(phase=phase, total_steps=len(visible_steps), steps_data=steps_data)
                continue

            if isinstance(action, ShellAction):
                current_action = redact(action.command)
            elif isinstance(action, HttpAction):
                current_action = redact(f"{action.method} {action.url}")
            else:
                current_action = action.kind.upper()

            await dispatcher.publish_state(
                objective=step.title,
                hypothesis=step.purpose,
                expected_signal=step.expected_info or "",
                current_action=current_action,
                next_proposed_step=sorted_steps[position + 1].title if position + 1 < len(sorted_steps) else "Review the evidence and choose testing priorities",
                next_checkpoint="After this observation",
                scope=step.target or "authorized engagement",
                experience=dispatcher.experience,
                status="running",
            )

            if ui.is_pause_requested() or ui.is_stop_requested():
                summary.stopped_early = True
                if ui.is_pause_requested():
                    ui.clear_pause_request()
                    ui.set_execution_state("paused")
                    ui.write_agent("Research paused by user.")
                    ui.write_markdown("**Research Paused**: Execution paused at your request.", target="discuss")
                if ui.is_stop_requested():
                    ui.clear_stop_request()
                    ui.set_execution_state("idle")
                    ui.write_agent("Research stopped by user.")
                    ui.write_markdown("**Research Stopped**: Execution stopped at your request.", target="discuss")
                return summary

            if isinstance(action, ShellAction):
                def _start_stream(cmd: str) -> Any:
                    ui.write_agent(f"{phase} {step.ordinal}  {step.title}")
                    return ui.start_live_command(cmd)

                observation = await dispatcher.dispatch(
                    action,
                    plan_step_id=step.id,
                    phase=phase,
                    target=step.target,
                    on_start_stream=_start_stream,
                )
                if observation.status == "running" and observation.job_id:
                    observation = await terminal_driver(observation) if terminal_driver is not None else await dispatcher.wait_terminal(observation.job_id)
                step_duration_ms = int((time.monotonic() - started_step) * 1000)

                ui.write_observation(observation)
            else:
                observation = await dispatcher.dispatch(
                    action,
                    plan_step_id=step.id,
                    phase=phase,
                    target=step.target,
                )
                if observation.status == "running" and observation.job_id:
                    observation = await terminal_driver(observation) if terminal_driver is not None else await dispatcher.wait_terminal(observation.job_id)
                step_duration_ms = int((time.monotonic() - started_step) * 1000)
                ui.write_observation(observation)

            ui.write_step_result(
                ordinal=step.ordinal,
                title=step.title,
                status=observation.status,
                summary=_step_result_summary(action, observation),
                action_id=observation.action_id,
            )

            saved = observation.persisted or observation.summary
            status_mapped = _step_status(observation.status)
            await repositories.plans.set_step_status(step.id, status_mapped, saved)
            summary.observations.append(f"[{step.title}]\n{observation.summary}")
            summary.action_count += 1
            refs = list(dispatcher.workspace_state.get("evidence_refs", []))
            if observation.evidence_id is not None:
                refs.append(observation.evidence_id)
            await dispatcher.publish_state(
                evidence_refs=refs,
                last_evidence=_step_result_summary(action, observation),
                status=observation.status,
                unresolved_questions=[] if observation.status == "ok" else [step.expected_info or step.purpose],
            )

            steps_data[display_position]["status"] = status_mapped
            steps_data[display_position]["duration_ms"] = step_duration_ms
            ui.update_plan_progress(phase=phase, total_steps=len(visible_steps), steps_data=steps_data)

            if ui.is_stop_requested():
                summary.stopped_early = True
                ui.clear_stop_request()
                ui.set_execution_state("idle")
                ui.write_agent(f"{phase.capitalize()} stopped by user.")
                ui.write_markdown(f"**{phase.capitalize()} Stopped**: Execution stopped at your request.", target="discuss")
                return summary

            if stop_on_failure and visible_steps and step.id == visible_steps[0].id and observation.status in (FAILURE_STATUSES - {"denied", "skipped"}):
                ui.write_markdown(
                    "⚠️ **Reconnaissance Interrupted**: Primary reachability probe failed to confirm target availability. Halting further steps to prevent ungrounded operations.",
                    target="discuss",
                )
                summary.stopped_early = True
                return summary

            await asyncio.sleep(0.35)
    finally:
        ui.activity(None)
        if not summary.stopped_early:
            ui.set_execution_state("idle")
    return summary


TIER_ORDER = ("critical", "high", "medium", "low")


@dataclass
class MatrixSummary:
    """Accumulated result of a framework-matrix run."""

    total: int = 0
    resolved: int = 0
    failed: int = 0
    finished_early: bool = False
    remaining_queue: list[FrameworkTest] = field(default_factory=list)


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
    max_turns_per_test: int | None = None,
    limit: int | None = None,
    test_refs: Sequence[str] | None = None,
    priority_refs: Sequence[str] = (),
    planning_context: str | None = None,
    session_history: list[ModelMessage] | None = None,
    usage_tracker: object | None = None,
    on_progress: Callable[[], Awaitable[None]] | None = None,
) -> MatrixSummary:

    """Run the framework catalog tier by tier, resolving tests in the requested slice.

    Planned priority references run first, followed by the remaining selected
    catalog in tier and framework order. A priority never removes coverage.
    Tests already resolved by an earlier run are skipped during full runs.
    """
    summary = MatrixSummary()
    everything = await repositories.framework_tests.list_for_version(framework, version)
    outcomes = {
        row.test_ref: row.status
        for row in await repositories.test_outcomes.list_for_session(dispatcher.session_id)
    }

    if test_refs:
        ref_set = {ref.strip().upper() for ref in test_refs}
        catalog = [
            test for test in everything
            if test.test_ref.upper() in ref_set
            or any(test.test_ref.upper().endswith(f"-{ref}") for ref in ref_set)
            or any(test.category_code.upper() == ref for ref in ref_set)
        ]
    else:
        catalog = [test for test in everything if test.tier in tiers]

    tier_weights = {tier: idx for idx, tier in enumerate(TIER_ORDER)}
    priority_order = {ref.strip().upper(): index for index, ref in enumerate(priority_refs) if ref.strip()}
    catalog.sort(
        key=lambda test: (
            0 if test.test_ref.upper() in priority_order else 1,
            priority_order.get(test.test_ref.upper(), 0),
            tier_weights.get(test.tier, 99),
            test.ordinal,
        )
    )
    if not test_refs:
        if limit is not None and limit > 0:
            unresolved = [t for t in catalog if outcomes.get(t.test_ref) in (None, "pending", "blocked", "error")]
            if unresolved:
                catalog = unresolved[:limit]
            else:
                catalog = catalog[:limit]

    summary.total = len(catalog)

    if not catalog:
        ui.write_agent("No framework tests match the requested selection.")
        ui.write_markdown("No framework tests matched the selected slice or tiers.", target="discuss")
        return summary

    queue = list(catalog)
    steps_data = [
        {
            "ordinal": idx + 1,
            "ref": test.test_ref,
            "title": f"[{test.test_ref}] {test.title}",
            "execution": "pending",
            "outcome": None,
            "status": "pending",
            "duration_ms": 0,
        }
        for idx, test in enumerate(queue)
    ]
    for idx, test in enumerate(queue):
        existing_status = outcomes.get(test.test_ref)
        if existing_status and existing_status != "pending" and not test_refs:
            steps_data[idx]["execution"] = "completed" if existing_status in ("pass", "na", "fail") else existing_status
            steps_data[idx]["outcome"] = existing_status
            steps_data[idx]["status"] = "done" if existing_status in ("pass", "na") else existing_status
    ui.update_plan_progress(phase="testing", total_steps=len(queue), steps_data=steps_data)
    ui.set_execution_state("running")

    current_tier: str | None = None

    try:
        for queue_idx, test in enumerate(queue):
            if ui.is_pause_requested() or ui.is_stop_requested():
                summary.finished_early = True
                summary.remaining_queue = queue[queue_idx:]
                if ui.is_pause_requested():
                    ui.clear_pause_request()
                    ui.set_execution_state("paused")
                    ui.write_agent("Testing paused by user.")
                    ui.write_markdown(f"**Testing Paused**: Paused before `{test.test_ref}`. {len(summary.remaining_queue)} tests remaining in queue.", target="discuss")
                if ui.is_stop_requested():
                    ui.clear_stop_request()
                    ui.set_execution_state("idle")
                    ui.write_agent("Testing stopped by user.")
                    ui.write_markdown(f"**Testing Stopped**: Testing was canceled by user before `{test.test_ref}`.", target="discuss")
                return summary

            if test.tier != current_tier:
                current_tier = test.tier
                ui.write_agent(f"tier {test.tier}  {test.test_ref} — {test.title}")
                ui.write_markdown(f"**Starting Tier {test.tier.capitalize()}** — {test.test_ref}", target="discuss")

            existing_status = outcomes.get(test.test_ref)
            if not test_refs and existing_status and existing_status != "pending":
                summary.resolved += 1
                if existing_status == "fail":
                    summary.failed += 1
                continue

            steps_data[queue_idx]["execution"] = "running"
            steps_data[queue_idx]["status"] = "running"
            ui.update_plan_progress(phase="testing", total_steps=len(queue), steps_data=steps_data)

            completed_outcomes = [
                f"- {s.get('ref')}: {s.get('outcome') or s.get('status')}"
                for s in steps_data[:queue_idx]
                if s.get("outcome") or s.get("status") not in ("pending", "running")
            ]
            completed_summary = "\n".join(completed_outcomes) if completed_outcomes else "(none yet)"
            upcoming_summary = ", ".join(t.test_ref for t in queue[queue_idx + 1:queue_idx + 4]) or "(none)"
            plan_context = (
                f"Testing Plan Progress: Test {queue_idx + 1} of {len(queue)} in this execution pass.\n"
                f"Prior Test Outcomes in Session:\n{completed_summary}\n"
                f"Upcoming Tests in Queue: {upcoming_summary}"
            )
            if planning_context:
                plan_context += f"\n\nCommitted testing strategy and open application hypotheses:\n{planning_context}"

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
                plan_context=plan_context,
                session_history=session_history,
                usage_tracker=usage_tracker,
            )
            duration_ms = int((time.monotonic() - started_test) * 1000)

            if status in ("paused", "stopped"):
                summary.finished_early = True
                summary.remaining_queue = queue[queue_idx:]
                steps_data[queue_idx]["execution"] = "pending"
                steps_data[queue_idx]["status"] = "pending"
                ui.update_plan_progress(phase="testing", total_steps=len(queue), steps_data=steps_data)
                if ui.is_pause_requested() or status == "paused":
                    ui.clear_pause_request()
                    ui.set_execution_state("paused")
                    ui.write_agent("Testing paused by user.")
                    ui.write_markdown(f"**Testing Paused**: Paused during `{test.test_ref}`. {len(summary.remaining_queue)} test(s) remaining in queue.", target="discuss")
                if ui.is_stop_requested() or status == "stopped":
                    ui.clear_stop_request()
                    ui.set_execution_state("idle")
                    ui.write_agent("Testing stopped by user.")
                    ui.write_markdown(f"**Testing Stopped**: Testing was canceled by user during `{test.test_ref}`.", target="discuss")
                return summary

            if status not in {"pending"}:
                summary.resolved += 1
            if status == "fail":
                summary.failed += 1
            mapped_exec = "completed" if status in ("pass", "na", "fail", "finish") else status
            mapped_status = "done" if status in ("pass", "na", "finish") else status
            steps_data[queue_idx]["execution"] = mapped_exec
            steps_data[queue_idx]["outcome"] = status
            steps_data[queue_idx]["status"] = mapped_status
            steps_data[queue_idx]["duration_ms"] = duration_ms
            ui.update_plan_progress(phase="testing", total_steps=len(queue), steps_data=steps_data)
            if on_progress is not None:
                await on_progress()

            if status == "finish":
                summary.finished_early = True
                return summary

            if ui.is_pause_requested() or ui.is_stop_requested():
                summary.finished_early = True
                summary.remaining_queue = queue[queue_idx + 1:]
                if ui.is_pause_requested():
                    ui.clear_pause_request()
                    ui.set_execution_state("paused")
                    ui.write_agent("Testing paused by user.")
                    ui.write_markdown(f"**Testing Paused**: Paused after `{test.test_ref}`. {len(summary.remaining_queue)} test(s) remaining in queue.", target="discuss")
                if ui.is_stop_requested():
                    ui.clear_stop_request()
                    ui.set_execution_state("idle")
                    ui.write_agent("Testing stopped by user.")
                    ui.write_markdown(f"**Testing Stopped**: Testing was canceled by user after `{test.test_ref}`.", target="discuss")
                return summary

            if limit is not None and queue_idx + 1 >= limit:
                ui.write_agent(f"Targeted slice of {limit} test(s) complete.")
                ui.write_markdown(f"**Slice Complete**: Finished {limit} framework test(s).", target="discuss")
                return summary
    finally:
        if not summary.finished_early:
            ui.set_execution_state("idle")

    return summary



async def drive_terminal_job(*, agent: Agent, deps: AgentDeps, settings: ModelSettings, dispatcher: ActionDispatcher, ui: UI, observation: Observation, phase: str, usage_tracker: object | None = None) -> Observation:
    """Let the executor interact only with its approved job, with bounded model use."""
    runtime = dispatcher.execution_runtime
    if runtime is None or observation.job_id not in runtime.jobs:
        return observation
    job = runtime.jobs[observation.job_id]
    history: list[ModelMessage] = []
    cursor = 0
    continuations = 0
    while not job.done.is_set():
        if ui.is_stop_requested():
            await runtime.stop(job.job_id)
            break
        if job.owner == "operator":
            await runtime.wait_terminal_event(job.job_id, cursor, until="exit")
            continue
        await runtime.wait_terminal_event(job.job_id, cursor)
        if job.done.is_set() or job.owner != "agent":
            continue
        if continuations >= 6:
            ui.write_agent("The terminal input decision budget is exhausted. Take control to answer the running program, or stop it.")
            break
        latest = await dispatcher.dispatch(TerminalAction(operation="read", job_id=job.job_id, generation=job.generation, cursor=cursor), phase=phase)
        cursor = latest.cursor or cursor
        try:
            result = await run_agent_streamed(agent, json.dumps({"terminal_job": {"job_id": job.job_id, "generation": job.generation, "owner_revision": job.owner_revision, "cursor": cursor}, "observation": latest.to_prompt(), "allowed_action_kind": "terminal"}), deps=deps, settings=settings, message_history=history, thinking=ui)
            history = result.messages
            await record_usage(deps, agent="executor", usage=result.usage, messages=history)
            if usage_tracker is not None and hasattr(usage_tracker, "record"):
                usage_tracker.record(result.usage)
            continuations += 1
            action = result.output.action
            if not isinstance(action, TerminalAction) or action.job_id != job.job_id or action.generation != job.generation:
                ui.write_agent("The terminal decision did not address the approved job. No additional command was run.")
                continue
            outcome = await dispatcher.dispatch(action, phase=phase)
            cursor = outcome.cursor if outcome.cursor is not None else cursor
            ui.write_observation(outcome)
        except Exception:
            logger.exception("Terminal continuation failed for job %s", job.job_id)
            ui.write_agent("Agent input could not continue. Take control of the terminal or stop the running program.")
            break
    return await dispatcher.wait_terminal(job.job_id)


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
    max_turns: int | None,
    plan_context: str | None = None,
    session_history: list[ModelMessage] | None = None,
    usage_tracker: object | None = None,
) -> str:
    """Run one framework test to a recorded conclusion and return its status."""
    ui.write_agent(f"{test.test_ref}  {test.title}")
    ui.write_markdown(f"**Testing {test.test_ref}**: {test.title}", target="discuss")
    history: list[ModelMessage] = sanitize_history(session_history) or []
    has_prior_history = bool(history)
    next_input = _test_prompt(
        test,
        observations,
        scope_text,
        plan_context=plan_context,
        include_full_context=not has_prior_history,
        investigation_state=dispatcher.workspace_state,
    )
    image_inputs: list[tuple[bytes, str]] = []
    ui.activity(f"Testing {test.test_ref}…")
    partial_evidence_ids: list[int] = []
    turn_limit = max_turns if max_turns is not None else (dispatcher.discovery_policy.max_turns_per_objective if dispatcher.discovery_policy else 6)
    await _save_test_plan(
        dispatcher, ui, test,
        objective=test.objective,
        hypothesis=test.objective,
        next_step="Map the observed application surface and choose the most direct check for this objective.",
        reason="Initial adaptive test plan",
    )
    await dispatcher.publish_state(
        objective=f"{test.test_ref}: {test.title}", hypothesis=test.objective,
        expected_signal="Evidence that confirms or clears this framework test",
        current_action="Choosing the next safe check", next_proposed_step="Continue or conclude from the observation",
        next_checkpoint="A meaningful observation or decision", experience=dispatcher.experience,
        unresolved_questions=[test.objective], status="running",
    )
    try:
        for _ in range(turn_limit):
            if ui.is_pause_requested():
                return "paused"
            if ui.is_stop_requested():
                return "stopped"

            operator_input = await dispatcher.take_operator_input()
            if operator_input:
                next_input += "\n\nOperator input since the last decision:\n" + "\n".join(
                    f"- {item['message']}" + (f" (direction: {item['guidance']})" if item.get("guidance") else "")
                    for item in operator_input
                )

            try:
                result = await run_agent_streamed(
                    agent, next_input, deps=deps, settings=settings, message_history=history, thinking=ui,
                    image_inputs=image_inputs,
                )
            except Exception:
                logger.exception("Executor turn failed for %s", test.test_ref)
                await _conclude(repositories, dispatcher.session_id, test.test_ref, "error", "the executor could not continue")
                ui.write_agent(f"{test.test_ref}: error")
                ui.write_markdown(f"**{test.test_ref} Encountered an Error**: The executor could not complete the test.", target="discuss")
                return "error"

            if ui.is_pause_requested():
                return "paused"
            if ui.is_stop_requested():
                return "stopped"

            history = sanitize_history(result.all_messages()) or []
            image_inputs = []
            if session_history is not None:
                session_history.clear()
                session_history.extend(history)
            await record_usage(repositories, dispatcher.session_id, result.usage)
            if usage_tracker is not None and hasattr(usage_tracker, "record"):
                usage_tracker.record(result.usage)
            decision: AgentDecision = result.output
            state_changes: dict[str, object] = {
                "current_objective": decision.current_objective or dispatcher.workspace_state.get("objective", test.title),
                "hypothesis": decision.hypothesis or dispatcher.workspace_state.get("hypothesis", ""),
                "expected_signal": decision.expected_signal or dispatcher.workspace_state.get("expected_signal", ""),
                "unresolved_questions": decision.unresolved_questions or dispatcher.workspace_state.get("unresolved_questions", []),
                "next_proposed_step": decision.next_proposed_step or getattr(decision.action, "purpose", decision.action.kind),
                "current_action": getattr(decision.action, "purpose", decision.action.kind),
                "next_checkpoint": decision.checkpoint,
                "plan_change_reason": decision.plan_change_reason or dispatcher.workspace_state.get("plan_change_reason", ""),
                "application_observation": decision.application_observation or dispatcher.workspace_state.get("application_observation", ""),
                "evidence_refs": list(dict.fromkeys([*dispatcher.workspace_state.get("evidence_refs", []), *decision.evidence_refs])),
                "framework_refs": list(dict.fromkeys([*dispatcher.workspace_state.get("framework_refs", []), *decision.framework_refs])),
            }
            if decision.application_surface is not None:
                surfaces = list(dispatcher.workspace_state.get("application_surfaces", []))
                surface = decision.application_surface.model_dump(mode="json")
                if surface not in surfaces:
                    surfaces.append(surface)
                state_changes["application_surfaces"] = surfaces[-100:]
            if decision.hypothesis_update is not None:
                hypotheses = list(dispatcher.workspace_state.get("hypothesis_updates", []))
                hypothesis = decision.hypothesis_update.model_dump(mode="json")
                hypotheses.append(hypothesis)
                state_changes["hypothesis_updates"] = hypotheses[-100:]
            await dispatcher.publish_state(**state_changes)
            if decision.plan_change_reason or decision.application_surface is not None:
                await _save_test_plan(
                    dispatcher, ui, test,
                    objective=decision.current_objective or test.title,
                    hypothesis=decision.hypothesis or test.objective,
                    next_step=decision.next_proposed_step or getattr(decision.action, "purpose", decision.action.kind),
                    reason=decision.plan_change_reason or "Application surface updated from the latest observation",
                )
            if decision.say and decision.checkpoint != "continue":
                ui.write_markdown(decision.say, target="discuss")
            action = decision.action
            if isinstance(action, (RecordTestAction, FindingAction)):
                action.test_ref = test.test_ref
                observation = await dispatcher.dispatch(action, phase="testing", target=None)
                ui.write_observation(observation)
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
                await _conclude(repositories, dispatcher.session_id, test.test_ref, "pending", f"unresolved: {action.summary}", evidence_id=partial_evidence_ids[-1] if partial_evidence_ids else None)
                return "finish"

            if ui.is_pause_requested():
                return "paused"
            if ui.is_stop_requested():
                return "stopped"

            if isinstance(action, ShellAction):
                def _start_test_stream(cmd: str) -> Any:
                    return ui.start_live_command(cmd)

                observation = await dispatcher.dispatch(
                    action,
                    phase="testing",
                    target=None,
                    on_start_stream=_start_test_stream,
                )
                ui.write_observation(observation)
            else:
                observation = await dispatcher.dispatch(action, phase="testing", target=None)
                ui.write_observation(observation)

            if observation.status == "running" and observation.job_id:
                observation = await drive_terminal_job(agent=agent, deps=deps, settings=settings, dispatcher=dispatcher, ui=ui, observation=observation, phase="testing", usage_tracker=usage_tracker)
                ui.write_observation(observation)
            if ui.is_pause_requested():
                return "paused"
            if ui.is_stop_requested():
                return "stopped"

            next_input = observation.to_prompt()
            if observation.image_data is not None and observation.image_media_type is not None:
                image_inputs = [(observation.image_data, observation.image_media_type)]
            if observation.evidence_id is not None:
                partial_evidence_ids.append(observation.evidence_id)
            await dispatcher.publish_state(
                last_evidence=_step_result_summary(action, observation),
                evidence_refs=list(dispatcher.workspace_state.get("evidence_refs", [])) + ([observation.evidence_id] if observation.evidence_id is not None else []),
                status=observation.status,
            )

        await _conclude(repositories, dispatcher.session_id, test.test_ref, "pending", "turn budget exhausted; partial evidence retained", evidence_id=partial_evidence_ids[-1] if partial_evidence_ids else None)
        ui.write_agent(f"{test.test_ref}: unresolved (turn budget)")
        ui.write_markdown(f"**{test.test_ref} Unresolved**: Turn budget exhausted. Partial evidence is retained for continuation.", target="discuss")
        return "pending"
    finally:
        ui.activity(None)


async def _save_test_plan(
    dispatcher: ActionDispatcher, ui: UI, test: FrameworkTest, *, objective: str,
    hypothesis: str, next_step: str, reason: str,
) -> None:
    """Keep the current adaptive objective and next decision in the engagement files."""
    safe_ref = re.sub(r"[^a-z0-9-]+", "-", test.test_ref.lower()).strip("-")
    name = f"test-{safe_ref}-{dispatcher.session_id[:8]}.md"[:80]
    surfaces = json.dumps(dispatcher.workspace_state.get("application_surfaces", [])[-10:], ensure_ascii=False, indent=2)
    content = (
        f"# Adaptive test plan: {test.test_ref}\n\n"
        f"**Objective:** {redact(objective)}\n\n"
        f"**Current hypothesis:** {redact(hypothesis)}\n\n"
        f"**Next decision:** {redact(next_step)}\n\n"
        f"**Reason for current direction:** {redact(reason)}\n\n"
        f"**Observed application surfaces:**\n\n```json\n{redact(surfaces)[:12_000]}\n```\n"
    )
    result = await dispatcher.dispatch(
        WriteFileAction(name=name, content=content, purpose="save the current adaptive test plan"),
        phase="testing",
    )
    if result.status != "ok":
        logger.warning("Could not save the adaptive plan file for %s", test.test_ref)
        ui.write_markdown(f"The adaptive plan note for `{test.test_ref}` could not be saved to the engagement workspace.", target="discuss")


async def _conclude(repositories: Repositories, session_id: str, test_ref: str, status: str, notes: str, evidence_id: int | None = None) -> None:
    """Record an outcome the executor did not reach on its own."""
    await repositories.test_outcomes.set(session_id=session_id, test_ref=test_ref, status=status, notes=notes, evidence_id=evidence_id)


def _test_prompt(
    test: FrameworkTest,
    observations: Sequence[str],
    scope_text: str,
    plan_context: str | None = None,
    include_full_context: bool = True,
    investigation_state: dict | None = None,
) -> str:
    """Build the prompt that frames one framework test for the executor."""
    parts: list[str] = []
    if include_full_context:
        parts.append(scope_text)
        if observations:
            parts.append(f"Research observations:\n" + "\n\n".join(observations))
    if plan_context:
        parts.append(f"Engagement & Plan Context:\n{plan_context}")
    state = investigation_state or {}
    surfaces = state.get("application_surfaces", [])
    if surfaces:
        surface_text = json.dumps(surfaces[-20:], ensure_ascii=False, indent=2)
        parts.append("Observed application surface map (derive routes and auth workflows from this evidence; do not guess endpoint names):\n" + surface_text[:16_000])
    current_state = {
        key: state[key] for key in ("current_objective", "hypothesis", "expected_signal", "application_observation", "plan_change_reason", "next_proposed_step", "last_evidence")
        if state.get(key)
    }
    if current_state:
        parts.append("Current investigation state:\n" + json.dumps(current_state, ensure_ascii=False, indent=2))
    if state.get("hypothesis_updates"):
        parts.append("Current evidence-linked hypothesis updates:\n" + json.dumps(state["hypothesis_updates"][-20:], ensure_ascii=False, indent=2))
    if state.get("pending_operator_input"):
        parts.append("Operator direction:\n" + json.dumps(state["pending_operator_input"][-5:], ensure_ascii=False, indent=2))
    parts.extend([
        f"Framework test: {test.test_ref} — {test.title}\nCategory: {test.category}\nTier: {test.tier}\nReference: {test.url}",
        f"Objective:\n{test.objective}",
        skill_catalog_material(),
    ])
    parts.append(f"Framework Procedure Reference:\n{test.procedure}")
    parts.append(
        "Adaptive investigation protocol:\n"
        "Use evidence to choose the next action; do not precommit to a fixed number or canned sequence of vectors. Identify the application and reachable surfaces before deciding whether a test applies. For web authentication and account workflows, inspect the current rendered page, forms, links, controls, and observed network requests with the browser actions; derive selectors and destinations from that map. Do not assume `/login`, `/signup`, or a particular framework exists. If no page has been mapped yet, navigate to the authorized web root and inspect it before concluding that a surface is absent.\n"
        "Use `ask_user` for missing test-account details, credentials, or decisions; request secrets with `secret: true` and pass only the returned reference to HTTP or browser actions. Use separate `identity_ref` values to isolate browser sessions and HTTP cookies. Load a skill body only when it helps the current hypothesis. Reuse prior observations, read evidence when summaries are insufficient, and update or abandon a hypothesis when evidence changes it.\n"
        "If an action is blocked, explain the displayed configuration or scope reason and ask the operator through the approval action; do not disguise, retry, or switch tools to evade it. If approval is skipped, mark the test blocked or skipped with the exact reason.\n"
        "Save a concise plan-change reason when changing direction. Stop when the objective has sufficient evidence, the surface is demonstrably absent, or a prerequisite is unavailable. Record pass only with evidence that actually clears the test; record findings only with reproducible proof."
    )
    return "\n\n".join(parts)


def _step_status(status: str) -> str:
    """Map an observation status to a stored step status."""
    if status in _OK_STATUSES:
        return "done"
    if status == "denied":
        return "denied"
    return status


def _diagnose_failure(status: str, exit_code: int | None, output: str) -> str:
    """Provide a technical diagnosis of why a command or probe failed."""
    out_lower = output.lower()
    if status == "timeout" or exit_code == 28 or "timed out" in out_lower:
        return "The request timed out; the cause is not established."
    if exit_code == 7 or "failed to connect" in out_lower or "connection refused" in out_lower:
        return "The tested connection was refused; another service or port has not been verified."
    if exit_code in (35, 60) or "certificate" in out_lower or "ssl" in out_lower or "tls" in out_lower:
        return "TLS negotiation or certificate validation failed; the exact cause needs inspection."
    if exit_code == 6 or "could not resolve host" in out_lower:
        return "DNS resolution failure. Target hostname could not be resolved to an IP address."
    if exit_code == 127 or "command not found" in out_lower:
        return "Required CLI binary is not installed in the execution environment."
    if "403" in output or "forbidden" in out_lower:
        return "HTTP 403 Forbidden was observed; the rejecting layer is not established."
    if "429" in output or "too many requests" in out_lower:
        return "HTTP 429 Rate Limit encountered. Target is throttling requests."
    if "500" in output or "internal server error" in out_lower:
        return "HTTP 500 Internal Server Error triggered on the target backend."
    return f"Command concluded with non-zero status ({status}, exit {exit_code}). Review raw output for diagnostic details."


def _step_result_summary(action: Action, observation: Observation) -> str:
    """Describe the outcome once without repeating the command or storage reference."""
    if observation.status in {"ok", "recorded"}:
        if isinstance(action, HttpAction):
            match = re.search(r"-> HTTP (\d{3})", observation.summary)
            return f"HTTP {match.group(1)}" if match else "Completed"
        if "No matches found." in observation.summary:
            return "No matches found"
        return f"Exit {observation.exit_code}" if observation.exit_code is not None else "Completed"
    if observation.status in {"skipped", "skipped_by_user"}:
        return "Skipped by operator"
    if observation.status in {"denied", "denied_by_user", "scope_denied", "permission_denied", "policy_denied"}:
        return observation.summary[:180]
    if observation.status in {"blocked", "canceled", "interrupted"} or observation.exit_code is None:
        return observation.summary[:180]
    return _diagnose_failure(observation.status, observation.exit_code, observation.summary)
