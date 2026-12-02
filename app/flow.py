"""The engagement flow: onboarding, plan-first research/testing, commands.

This is the M1 logic, deliberately independent of any presentation. It talks to
the :class:`~app.ui.base.UI` boundary for output and interaction, so the same
flow drives the Desktop app and the legacy Textual UI.
"""

from __future__ import annotations

import asyncio
import json
import difflib
import logging
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, ValidationError
from pydantic_ai.exceptions import ModelHTTPError
from rich import box
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    UserPromptPart,
)

from app.agent.compaction import (
    compact_history,
    estimate_history_tokens,
    is_hard_limit_reached,
    is_soft_limit_reached,
)
from app.agent.deps import AgentDeps, build_agent, record_usage
from app.agent.discuss import build_discuss_agent, render_discuss_context
from app.agent.executor import FINISHED_TEST_OUTCOMES, build_executor_agent, drive_terminal_job, execute_plan, run_test_matrix
from app.agent.onboarding import build_onboarding_agent, draft_to_document
from app.agent.prompts import UNIFIED_SYSTEM_PROMPT, load_prompt, render_scope
from app.agent.research import build_research_agent, generate_research_plan
from app.agent.schemas import (
    Action,
    BrowserAction,
    DiscussTurnOutput,
    HttpAction,
    Plan,
    PlanStep,
    ReadEvidenceAction,
    ReadFileAction,
    ReadSkillAction,
    ResearchPlan,
    RunScriptAction,
    ShellAction,
    TestingPlan,
    WriteFileAction,
    plan_from_yaml,
    plan_to_yaml,
    shell_step_rows,
)
from app.agent.streaming import run_agent_streamed, sanitize_history
from app.agent.testing import build_test_agent, generate_testing_plan

from app.config import THINKING_LEVELS, AppConfig, save_config
from app.db import Database
from app.engagement.models import Engagement, ScopeDocument, ScopeTarget
from app.engagement.onboarding import (
    build_gate,
    clarify_wildcard_scope,
    collect_scope,
    confirm_authorization,
    offer_save,
    persist_engagement,
    system_user,
)
from app.engagement.scope_formats import load_scope_file
from app.exceptions import DylenError, EngagementError
from app.providers.catalog import MODEL_CATALOG, resolve_model_id
from app.providers.factory import build_request_settings
from app.security.permissions import PermissionEngine, PermissionRuleSpec
from app.security.policy import (
    LocalTargetBinding,
    TlsFingerprintTrust,
    DiscoveryPolicy,
    engagement_policy_path,
    global_policy_path,
    load_global_policy,
    load_engagement_policy,
    save_engagement_policy,
    save_global_policy,
    scope_document_from_policy,
)
from app.security.redaction import redact
from app.security.scope import HardDenyPattern, ScopeGate
from app.startup import Runtime
from app.storage.audit import AuditRepository
from app.storage.blobs import BlobStore
from app.storage.models import FrameworkTest, Plan as PlanRow, PlanStep as PlanStepRow, TestOutcome
from app.storage.repositories import Repositories
from app.storage.session_dir import ensure_session_dir, secure_file
from app.telemetry.context import audit_session, llm_call_context
from app.tools.dispatch import OBSERVATION_PROMPT_LIMIT, OBSERVATION_SAVE_LIMIT, ActionDispatcher, Observation, truncate
from app.tools.workspace import write_workspace_file
from app.ui import palette
from app.ui.base import UI
from app.ui.choice import select_option

logger = logging.getLogger(__name__)

COMMANDS = (
    "/research",
    "/test",
    "/report",
    "/pause",
    "/stop",
    "/rerun",
    "/compact",
    "/model",
    "/thinking",
    "/usage",
    "/calls",
    "/resume",
    "/sessions",
    "/status",
    "/scope",
    "/permissions",
    "/policy",
    "/mode",
    "/coach",
    "/help",
    "/exit",
)
COMMAND_SUMMARY = {
    "/research": "plan and execute target research/recon",
    "/test": "plan and run the framework test matrix (e.g. /test, /test 1, /test WSTG-INPV-01)",
    "/report": "save complete pentest report / debrief to disk (e.g. /report [path])",
    "/pause": "pause running execution",
    "/stop": "stop and cancel active execution",
    "/rerun": "rerun research and testing from the beginning",
    "/compact": "compact history when context grows large (500k+ tokens)",
    "/status": "coverage, scope, counts, phase",
    "/scope": "show authorized targets",
    "/permissions": "show or set ask | auto | configured",
    "/policy": "inspect or request a reviewed discovery policy change",
    "/mode": "show or set interactive | auto",
    "/model": "pick a model or switch",
    "/thinking": "set the thinking level",
    "/usage": "tokens and cache-hit ratio",
    "/calls": "recent LLM calls from the audit log",
    "/sessions": "list past sessions",
    "/resume": "resume paused tests or switch session",
    "/coach": "ask mentor for explanation, guidance, or steering",
    "/help": "show this help",
    "/exit": "exit Dylen Rift",
}


class PolicyChangeProposal(BaseModel):
    """Structured, reviewable adjustment suggested from an operator request."""

    reason: str
    local_target_bindings: list[LocalTargetBinding] | None = None
    tls_fingerprint_trust: list[TlsFingerprintTrust] | None = None
    max_concurrency: int | None = None
    min_interval_seconds: float | None = None
    max_auto_requests: int | None = None
    max_response_bytes: int | None = None
    request_extension_size: int | None = None
    response_extension_size: int | None = None
    max_turns_per_objective: int | None = None
    max_request_body_bytes: int | None = None
    automatic_methods: list[str] | None = None
    review_paths: list[str] | None = None
    automatic_dns_lookup: bool | None = None
    browser_enabled: bool | None = None
    browser_timeout_seconds: int | None = None
    scripts_enabled: bool | None = None
    script_timeout_seconds: int | None = None
    permission_mode: Literal["ask", "auto", "configured"] | None = None
    targets: list[ScopeTarget] | None = None
    excluded: list[ScopeTarget] | None = None
    scope_overrides: list[ScopeTarget] | None = None
    hard_deny: list[HardDenyPattern] | None = None
    approved_commands: list[str] | None = None
    permission_rules: list[PermissionRuleSpec] | None = None


MISSING_KEY_MESSAGE = "Model provider is not configured. Set OPENCODE_API_KEY to continue."
FAILURE_MESSAGE = "Something went wrong. Check the session log and try again."
ONBOARDING_TURNS = 20
RESEARCH_FINISHED_STATUSES = {"done", "skipped", "skipped_by_user"}
_SCOPE_SUFFIXES = {".json", ".yaml", ".yml", ".csv"}


def _failure_message(error: Exception, fallback: str = FAILURE_MESSAGE) -> str:
    """Explain provider HTTP failures without exposing response bodies."""
    if isinstance(error, ModelHTTPError):
        if error.status_code == 401:
            if isinstance(error.body, dict) and error.body.get("code") == "api_key_expired":
                return "Your OpenCode API key has expired. Create a new key in OpenCode Console, replace OPENCODE_API_KEY in your configuration, then restart the app."
            return "OpenCode rejected your API key. Check OPENCODE_API_KEY in your configuration, replace it with a valid key, then restart the app."
        if error.status_code in {400, 404}:
            return f"OpenCode rejected the model request (HTTP {error.status_code}). Check the selected model with /model and your OpenCode Go configuration."
        if error.status_code == 403:
            return "OpenCode denied access to the model. Check your workspace permissions, privacy settings, and Go subscription."
        if error.status_code == 429:
            return "OpenCode's request or usage limit was reached. Check your usage in OpenCode Console before retrying."
        if error.status_code >= 500:
            return "OpenCode could not complete the model request because of a provider service error. Try again later."
        return f"OpenCode could not complete the model request (HTTP {error.status_code}). Check your provider configuration."
    return fallback


def _existing_scope_file(text: str) -> Path | None:
    """Return a scope file path if the user pasted one, else None."""
    candidate = Path(text.strip()).expanduser()
    if candidate.suffix.lower() in _SCOPE_SUFFIXES and candidate.is_file():
        return candidate
    return None


def _as_command(text: str) -> str | None:
    """Return the text as a slash command, or None when it is a normal reply.

    Only a bare ``/word`` token is a command. Absolute paths (``/home/x.json``)
    contain further slashes or an extension and therefore stay normal replies.
    """
    stripped = text.strip()
    if not stripped.startswith("/") or "\n" in stripped:
        return None
    token = stripped.split(None, 1)[0]
    name = token[1:]
    if name and all(char.isalnum() or char == "-" for char in name):
        return stripped
    return None


def parse_execution_slice(raw: str, catalog: Sequence[FrameworkTest]) -> tuple[int | None, list[str] | None]:
    """Parse operator input for test matrix execution slicing.

    Supports:
    - Pure counts or natural phrases: "5", "first 5 tests", "5 tests", "run 3", "slice 10", "top 5"
    - "all" or "full": runs entire matrix
    - Specific test IDs or category codes: "WSTG-INPV-01", "inpv-01", "INPV", "WSTG-ATHN-01, WSTG-ATHN-02"
    """
    text = raw.strip()
    if not text:
        return None, None
    text_lower = text.lower()
    if text_lower in ("all", "full", "everything"):
        return None, None

    cat_codes = {t.category_code.upper() for t in catalog}
    all_refs = {t.test_ref.upper() for t in catalog}

    tokens = [tok.strip(",;").upper() for tok in text.split() if tok.strip(",;")]
    matched_refs: list[str] = []
    for tok in tokens:
        if tok in all_refs:
            matched_refs.append(tok)
        elif any(ref.endswith(f"-{tok}") for ref in all_refs):
            for ref in all_refs:
                if ref.endswith(f"-{tok}") and ref not in matched_refs:
                    matched_refs.append(ref)
        elif tok in cat_codes:
            for t in catalog:
                if t.category_code.upper() == tok and t.test_ref.upper() not in matched_refs:
                    matched_refs.append(t.test_ref.upper())

    if matched_refs:
        return None, matched_refs

    match = re.search(r"\b(\d+)\b", text)
    if match:
        count = int(match.group(1))
        if count > 0:
            return count, None

    return None, None


@dataclass
class UsageTracker:
    """In-memory token/cache counters for one run."""

    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def record(self, usage: object) -> None:
        """Accumulate one completed run's usage into session totals."""
        self.requests += int(getattr(usage, "requests", 0))
        self.input_tokens += int(getattr(usage, "input_tokens", 0))
        self.output_tokens += int(getattr(usage, "output_tokens", 0))
        self.cache_read_tokens += int(getattr(usage, "cache_read_tokens", 0))
        self.cache_write_tokens += int(getattr(usage, "cache_write_tokens", 0))

    @property
    def cache_hit_ratio(self) -> float:
        """Return cache-read tokens as a fraction of input tokens."""
        if self.input_tokens == 0:
            return 0.0
        return self.cache_read_tokens / self.input_tokens

    def summary(self) -> str:
        """Compact one-line usage for the status bar."""
        total = self.input_tokens + self.output_tokens
        if self.requests == 0:
            return "no calls"
        compact_hint = " · ⚠️ /compact" if self.input_tokens >= 500_000 else ""
        return f"{total / 1000:.1f}k tok · {self.cache_hit_ratio:.0%} cache{compact_hint}"


class PlanRejected(Exception):
    """Raised when the user denies a whole plan at review."""


class StepDenied(Exception):
    """Raised when the user denies a single step interactively."""


class StepSkipped(Exception):
    """Raised when the user chooses to skip a single step."""


class QuitRun(Exception):
    """Raised when the user quits a plan and drops to the command loop."""


class QuitApp(Exception):
    """Raised when the user exits from any prompt."""


class ResumeRequest(Exception):
    """Raised to switch the running session to a prior one."""

    def __init__(self, session_id: str) -> None:
        super().__init__(session_id)
        self.session_id = session_id


class EngagementFlow:
    """Runs one session's onboarding and plan-first pentest against a UI."""

    def __init__(self, runtime: Runtime, ui: UI) -> None:
        self.ui = ui
        self._runtime_config: AppConfig = runtime.config
        self.config: AppConfig = runtime.config.model_copy(deep=True)
        self.database: Database = runtime.database
        self.repositories: Repositories = runtime.repositories
        self.audit: AuditRepository = runtime.audit
        self.execution = runtime.execution
        self._reset_session_state(runtime.session_id, runtime.blobs)

    def _reset_session_state(self, session_id: str, blobs: BlobStore) -> None:
        """Start with isolated engagement, permissions, usage, and history state."""
        self.session_id = session_id
        self.blobs = blobs
        self.usage = UsageTracker()
        self.engagement: Engagement | None = None
        self.scope_document: ScopeDocument | None = None
        self.scope_gate: ScopeGate | None = None
        self.permission_engine = PermissionEngine("auto")
        self.mode = "interactive"
        self.experience = "learning"
        self._experience_selected: str | None = None
        self.investigation_state: dict = {}
        self.discovery_policy: DiscoveryPolicy | None = None
        self.dispatcher: ActionDispatcher | None = None
        self.research_observations: list[str] = []
        self.phase = "onboarding"
        self._scope_shown = False
        self._session_row_created = False
        self._session_history: list[ModelMessage] = []
        self._soft_compact_warned = False
        self._cached_discuss_agent: object = None
        self._paused_test_queue: list[FrameworkTest] | None = None

    # -- lifecycle -----------------------------------------------------------

    async def run(self) -> None:
        """Run one session; ``/exit`` ends it cleanly from any prompt.

        A session that already exists is resumed; a fresh id goes through
        onboarding. Both paths end at the command loop.
        """
        while True:
            try:
                with audit_session(self.repositories.llm_calls, self.session_id):
                    if await self.repositories.sessions.get(self.session_id) is not None:
                        await self._resume()
                    else:
                        await self._run_session()
                break
            except ResumeRequest as req:
                self._reset_session_state(req.session_id, BlobStore(req.session_id))
                self.ui.clear_pause_request()
                self.ui.clear_stop_request()
                self.phase = "resumed"
                self.ui.set_status(session_id=self.session_id)
                if hasattr(self.ui, "emit"):
                    self.ui.emit("session_resumed", {"session_id": self.session_id})
                continue
            except QuitApp:
                self.ui.write(Text("Goodbye.", style=palette.DIM))
                break
            except EngagementError as exc:
                self.ui.write(Text(str(exc), style=palette.ERROR))
                await self._to_command_loop()
                break

    async def _run_session(self) -> None:
        """Onboard, run research, present debrief gate, then test or command loop.

        Nothing here is allowed to crash the app: unexpected failures are logged
        and reported, and the session always ends at the command loop so the
        user can inspect state or exit.
        """
        self.ui.set_split_mode(False)
        self.ui.set_execution_state("idle")
        self._set_phase("onboarding")
        self._refresh_status()
        if hasattr(self.ui, "emit"):
            self.ui.emit("session_ready", {"session_id": self.session_id})
        try:
            await self.onboard()
            self.dispatcher = self._build_dispatcher()
            self._set_phase("research")
            self._refresh_status()
            if self._agent_ready():
                research_ok = await self.run_research()
                if research_ok:
                    await self._post_research_debrief_and_prompt()
        except (QuitApp, ResumeRequest):
            raise
        except QuitRun:
            self.ui.clear_stop_request()
            self.ui.write(Text("Run ended at your request.", style=palette.DIM), target="discuss")
        except EngagementError as exc:
            self.ui.write(Text(str(exc), style=palette.ERROR), target="discuss")
        except Exception as exc:
            logger.exception("Engagement flow failed")
            self.ui.write(Text(_failure_message(exc), style=palette.ERROR), target="discuss")

        await self._to_command_loop()

    def _build_dispatcher(self) -> ActionDispatcher:
        """Build the gated action dispatcher for the loaded engagement."""
        return ActionDispatcher(
            session_id=self.session_id,
            engagement=self.engagement,
            scope_gate=self.scope_gate,
            permission_engine=self.permission_engine,
            repositories=self.repositories,
            blobs=self.blobs,
            audit=self.audit,
            approver=self,
            discovery_policy=self.discovery_policy,
            workspace_state=self.investigation_state,
            on_workspace_change=self._workspace_changed,
            on_policy_change=self._policy_changed,
            experience=self.experience,
            execution_runtime=self.execution,
            on_terminal_event=self._terminal_event,
        )

    def _policy_changed(self, policy: DiscoveryPolicy) -> None:
        """Keep the flow's cached scope, gate, and permissions aligned with dispatcher updates."""
        self.discovery_policy = policy
        self.scope_document = scope_document_from_policy(policy)
        self.scope_gate = build_gate(self.scope_document, policy.scope_overrides, policy.approved_commands)
        self.permission_engine = PermissionEngine(policy.permission_mode, policy.permission_rules)
        self._refresh_status()

    def _workspace_changed(self, state: dict) -> None:
        """Keep the live UI and flow's cached state aligned with durable state."""
        self.investigation_state = state
        self.ui.set_status(now=state)

    def _terminal_event(self, event: dict) -> None:
        """Forward already-sanitized runtime events without giving UI authority."""
        if hasattr(self.ui, "emit"):
            self.ui.emit(f"terminal_{event.get('event', 'state')}", event)

    async def _to_command_loop(self) -> None:
        """Finish the current phase and hand control to the command loop."""
        if not self._paused_test_queue:
            _, pending_research = await self._pending_research()
            self._set_phase("research" if pending_research else "done")
        self._refresh_status()
        self.ui.set_execution_state("paused" if self._paused_test_queue else "idle")
        await self.command_loop()

    async def _pending_research(self) -> tuple[PlanRow | None, list[PlanStepRow]]:
        """Return research steps that still need execution or an explicit retry."""
        research = await self.repositories.plans.latest(self.session_id, "research")
        if research is None or research.status != "approved":
            return None, []
        steps = await self.repositories.plans.steps(research.id)
        return research, [step for step in steps if step.status not in RESEARCH_FINISHED_STATUSES]

    def _research_continue_prompt(self, steps: Sequence[PlanStepRow]) -> str:
        """Name the exact recovery action before asking to resume research."""
        blocked = [step for step in steps if step.status != "pending"]
        if not blocked:
            return f"Continue {len(steps)} pending research {'step' if len(steps) == 1 else 'steps'}?"
        if len(steps) == 1 and blocked:
            return f"Retry blocked step {steps[0].ordinal}: {steps[0].title}?"
        if len(blocked) == len(steps):
            return f"Retry {len(blocked)} blocked research steps?"
        return f"Continue {len(steps)} unfinished research steps, including {len(blocked)} blocked?"

    async def _continue_current_work(self) -> None:
        """Continue persisted research or the paused testing pass on explicit request."""
        if self._paused_test_queue:
            await self.resume_testing()
            return

        research, pending_research = await self._pending_research()
        if research is None or not pending_research:
            testing = await self.repositories.plans.latest(self.session_id, "testing")
            if testing is None and research is not None and research.status == "approved":
                await self._post_research_debrief_and_prompt()
                return
            self.ui.write(Text("No pending approved research steps or paused testing pass. Check /status or /resume for saved work.", style=palette.DIM), target="discuss")
            return

        if await self._confirm_continue(self._research_continue_prompt(pending_research)):
            if await self._continue_research(research, pending_research):
                await self._post_research_debrief_and_prompt()

        if not self._paused_test_queue:
            _, remaining_research = await self._pending_research()
            self._set_phase("research" if remaining_research else "done")
        self._refresh_status()

    # -- resume --------------------------------------------------------------

    async def _resume(self) -> None:
        """Restore a prior session and offer to continue its unfinished run."""
        session = await self.repositories.sessions.get(self.session_id)
        if session is None:
            raise EngagementError("Session not found.")
        self._session_row_created = True
        if session.engagement_id is None:
            raise EngagementError("That session never completed onboarding, so there is nothing to resume.")
        await self._restore_engagement(session)
        self.experience = self._experience_selected or session.experience
        if self._experience_selected is not None:
            await self.repositories.sessions.set_workspace(self.session_id, experience=self.experience)
        self.investigation_state = session.investigation_state or {}
        self.dispatcher = self._build_dispatcher()
        (
            research,
            testing,
            actions,
            outcomes_list,
            findings,
            evidence_rows,
            llm_calls,
            _,
            _,
        ) = await asyncio.gather(
            self.repositories.plans.latest(self.session_id, "research"),
            self.repositories.plans.latest(self.session_id, "testing"),
            self.repositories.actions.list_for_session(self.session_id),
            self.repositories.test_outcomes.list_for_session(self.session_id),
            self.repositories.findings.list_for_session(self.session_id),
            self.repositories.evidence.list_for_session(self.session_id),
            self.repositories.llm_calls.list_for_session(self.session_id, limit=500, ascending=True),
            self._restore_usage(),
            self.repositories.sessions.touch(self.session_id),
        )
        research_steps = await self.repositories.plans.steps(research.id) if research else []

        self.ui.clear("all")
        self._set_phase("resumed")
        self.ui.set_status(session_id=self.session_id, phase="resumed", model=self.config.default_model)
        self._refresh_status(findings=len(findings))
        if testing is not None:
            await self._publish_coverage_matrix(TestingPlan.model_validate(testing.body_json))
        action_commands = {}
        for action in actions:
            request = action.request_json if isinstance(action.request_json, dict) else {}
            command = request.get("command") or (f"{request.get('method')} {request.get('url')}" if request.get("method") and request.get("url") else None)
            if command:
                action_commands[action.id] = str(command)
        replayed_events = self.ui.replay_transcript(self.session_id, action_commands)

        # Restore actions from sessions that predate persisted activity events.
        self.ui.set_split_mode(True)
        if actions:
            evidence_by_action = {row.action_id: row for row in evidence_rows if row.action_id is not None}
            for action in actions:
                if f"observation_action:{action.id}" in replayed_events:
                    continue
                req = action.request_json if isinstance(action.request_json, dict) else {}
                cmd = req.get("command") or req.get("url") or req.get("name") or getattr(action, "kind", "action")
                status_str = str(action.status or "unknown")
                detail = str(req.get("notes") or ("Action was blocked before execution." if status_str in {"denied", "scope_denied", "permission_denied"} else "No output was recorded."))
                evidence = evidence_by_action.get(action.id)
                if evidence is not None:
                    try:
                        stdout = await asyncio.to_thread(self.blobs.get, evidence.stdout_hash)
                        stderr = await asyncio.to_thread(self.blobs.get, evidence.stderr_hash)
                        captured = (stdout + (b"\n" + stderr if stderr else b"")).decode("utf-8", errors="replace")
                        detail = truncate(redact(captured), OBSERVATION_SAVE_LIMIT) or "No output was recorded."
                    except OSError:
                        logger.exception("Could not restore activity evidence %s", evidence.id)
                        detail = "Captured output could not be opened."
                self.ui.write_observation(Observation(
                    kind=action.kind,
                    status=status_str,
                    summary=detail,
                    action_id=action.id,
                    evidence_id=evidence.id if evidence is not None else None,
                    exit_code=action.exit_code,
                    command=str(cmd),
                    output=detail,
                ), replayed=True)

        # 2. Restore the Plan Progress Tracker widget at top of Discuss panel
        if testing and testing.status == "approved":
            try:
                plan = TestingPlan.model_validate(testing.body_json)
                all_catalog = await self.repositories.framework_tests.list_for_version(plan.framework, plan.framework_version)
                in_scope_catalog = [t for t in all_catalog if t.tier in plan.tiers_in_scope]
                outcomes = {row.test_ref: row.status for row in outcomes_list}
                steps_data = [
                    {
                        "ordinal": idx + 1,
                        "ref": test.test_ref,
                        "title": f"[{test.test_ref}] {test.title}",
                        "execution": "completed" if outcomes.get(test.test_ref) in ("pass", "na", "fail") else "pending",
                        "outcome": outcomes.get(test.test_ref),
                        "status": "done" if outcomes.get(test.test_ref) in ("pass", "na") else outcomes.get(test.test_ref, "pending"),
                        "duration_ms": 0,
                    }
                    for idx, test in enumerate(in_scope_catalog)
                ]
                self.ui.update_plan_progress(phase="testing", total_steps=len(in_scope_catalog), steps_data=steps_data)
            except Exception:
                logger.exception("Failed to restore testing plan progress tracker")
        elif research and research_steps:
            steps_data = [
                {
                    "ordinal": step.ordinal,
                    "ref": f"STEP-{step.ordinal}",
                    "title": step.title,
                    "execution": "completed" if step.status == "done" else step.status,
                    "outcome": step.status,
                    "status": step.status,
                    "duration_ms": 0,
                }
                for step in research_steps
            ]
            self.ui.update_plan_progress(phase="research", total_steps=len(research_steps), steps_data=steps_data)

        # 3. Replay legacy conversation state only when no ordered UI transcript exists.
        if not replayed_events:
            for call in llm_calls:
                if call.agent != "onboarding":
                    continue
                try:
                    user_msg = _extract_user_message_from_audit(call.request_payload, agent=call.agent)
                    say = _extract_say_from_audit(call.response_payload)
                    if user_msg:
                        self.ui.write_user_message(user_msg)
                    if say:
                        self.ui.write_markdown(say, target="discuss")
                except Exception:
                    logger.exception("Failed to parse audited onboarding call for legacy replay")

        # 3a. Target Scope & Authorization
        if not replayed_events and self.scope_document is not None:
            self._present_structured(_scope_panel(self.scope_document), _scope_markdown(self.scope_document), target="discuss")

        # 3b. Reconnaissance History
        if not replayed_events and research:
            if research.status == "approved":
                self.ui.write(Text.assemble(("✦ ", palette.ACCENT), ("Reconnaissance Plan Approved", palette.FOREGROUND)), target="discuss")
                for step in research_steps:
                    st_sym = "✓" if step.status == "done" else ("✗" if step.status == "error" else "•")
                    step_md = f"**Step {step.ordinal}** [{st_sym}]: {step.title}"
                    if step.purpose:
                        step_md += f"\n> *Purpose*: {step.purpose}"
                    self.ui.write_markdown(step_md, target="discuss")
                if research_steps and all(step.status in RESEARCH_FINISHED_STATUSES for step in research_steps):
                    self.ui.write(Text.assemble(("✦ ", palette.ACCENT), ("Reconnaissance complete.", palette.FOREGROUND)), target="discuss")

        # 3c. Testing Execution History & Findings
        matched_finding_ids: set[int] = set()
        if not replayed_events and testing and testing.status == "approved":
            try:
                plan = TestingPlan.model_validate(testing.body_json)
                all_catalog = await self.repositories.framework_tests.list_for_version(plan.framework, plan.framework_version)
                tests_by_ref = {t.test_ref: t for t in all_catalog}
                resolved_outcomes = [r for r in outcomes_list if r.status != "pending"]
                if resolved_outcomes:
                    self.ui.write(Text.assemble(("✦ ", palette.ACCENT), ("Testing Plan Approved — Framework Matrix", palette.FOREGROUND)), target="discuss")
                    for outcome in resolved_outcomes:
                        test_def = tests_by_ref.get(outcome.test_ref)
                        t_title = test_def.title if test_def else outcome.test_ref
                        t_obj = test_def.objective if test_def else ""
                        self.ui.write_markdown(f"**Testing {outcome.test_ref}**: {t_title}\n\n{t_obj}", target="discuss")

                        matching_findings = [
                            f for f in findings
                            if f.id not in matched_finding_ids and (
                                (outcome.notes and f.title in outcome.notes)
                                or (outcome.notes and f.target in outcome.notes)
                            )
                        ]
                        for f in matching_findings:
                            matched_finding_ids.add(f.id)
                            sev_str = str(f.severity or "info").upper()
                            f_md = (
                                f"**Finding identified for {outcome.test_ref}**: {f.title} ({sev_str})\n\n"
                                f"{f.description}\n\n"
                                f"**Impact**: {f.impact}"
                            )
                            if f.remediation:
                                f_md += f"\n\n**Remediation**: {f.remediation}"
                            self.ui.write_markdown(f_md, target="discuss")

                        self.ui.write_markdown(f"**{outcome.test_ref} Concluded**: `{outcome.status}` — {outcome.notes or ''}", target="discuss")
            except Exception:
                logger.exception("Failed to replay testing history")

        # 3d. Additional unattached findings if any
        unattached = [f for f in findings if f.id not in matched_finding_ids]
        if not replayed_events and unattached:
            self.ui.write_markdown(f"### 🚨 Confirmed Findings ({len(unattached)})\n", target="discuss")
            for f in unattached:
                sev_str = str(f.severity or "info").upper()
                f_md = (
                    f"**[{sev_str}] {f.title}** (`{f.target}`)\n\n"
                    f"{f.description}\n\n"
                    f"**Impact**: {f.impact}"
                )
                if f.remediation:
                    f_md += f"\n\n**Remediation**: {f.remediation}"
                self.ui.write_markdown(f_md, target="discuss")

        # 3e. Replay legacy discussion turns with user directionality.
        if not replayed_events:
            for call in llm_calls:
                if call.agent != "discuss":
                    continue
                try:
                    user_msg = _extract_user_message_from_audit(call.request_payload, agent=call.agent)
                    say = _extract_say_from_audit(call.response_payload)
                    if user_msg:
                        self.ui.write_user_message(user_msg)
                    if say:
                        self.ui.write_markdown(say, target="discuss")
                except Exception:
                    logger.exception("Failed to parse audited discussion call for legacy replay")

        # A persisted draft must be visible before the operator chooses Continue.
        if research and research.status == "draft":
            try:
                draft_plan = ResearchPlan.model_validate(research.body_json)
                draft_markdown = _plan_document(draft_plan)
                if f"plan_document:{draft_markdown}" not in replayed_events:
                    self.ui.mount_collapsible_plan(
                        f"📋 {draft_plan.title} [Pending Review]",
                        draft_markdown,
                    )
            except Exception:
                logger.exception("Failed to restore draft research plan")
                self.ui.write(Text("The saved research plan could not be displayed.", style=palette.ERROR), target="discuss")
        elif testing and testing.status == "draft":
            try:
                draft_plan = TestingPlan.model_validate(testing.body_json)
                all_tests = await self.repositories.framework_tests.list_for_version(
                    draft_plan.framework,
                    draft_plan.framework_version,
                )
                catalog = [test for test in all_tests if test.tier in draft_plan.tiers_in_scope]
                draft_markdown = _plan_document(draft_plan, catalog=catalog)
                if f"plan_document:{draft_markdown}" not in replayed_events:
                    self.ui.mount_collapsible_plan(
                        f"📋 {draft_plan.title} [Pending Review]",
                        draft_markdown,
                    )
            except Exception:
                logger.exception("Failed to restore draft testing plan")
                self.ui.write(Text("The saved testing plan could not be displayed.", style=palette.ERROR), target="discuss")

        # 3f. Reconstruct session message history for continuity & prefix cache warm-up
        reconstructed_msgs: list[ModelMessage] = []
        if self.scope_document is not None:
            reconstructed_msgs.append(
                ModelRequest(parts=[UserPromptPart(content=f"# Milestone: Scope Confirmed\n\nAuthorized scope confirmed by operator: {self.scope_document.name}.\n" + render_scope(self.scope_document.allowed_entries(), self.scope_document.default_criticality))])
            )
            reconstructed_msgs.append(
                ModelResponse(parts=[TextPart(content="Scope confirmed and authorized. Ready to begin reconnaissance.")])
            )
        if research:
            reconstructed_msgs.append(
                ModelRequest(parts=[UserPromptPart(content=f"# Milestone: Research Plan ({research.status})\n\n{research.body_json.get('title', 'Reconnaissance')}\nObjective: {research.body_json.get('objective', '')}")])
            )
            reconstructed_msgs.append(
                ModelResponse(parts=[TextPart(content=f"Research plan created with {len(research_steps)} steps.")])
            )
            obs = await self._research_observations()
            if obs:
                reconstructed_msgs.append(
                    ModelRequest(parts=[UserPromptPart(content=f"# Milestone: Reconnaissance Observations ({len(obs)} steps executed)\n\n" + "\n\n".join(obs))])
                )
                reconstructed_msgs.append(
                    ModelResponse(parts=[TextPart(content="Reconnaissance observations collected and analyzed.")])
                )
        if testing:
            reconstructed_msgs.append(
                ModelRequest(parts=[UserPromptPart(content=f"# Milestone: Testing Plan ({testing.status})\n\n{testing.body_json.get('title', 'Testing Plan')}\nObjective: {testing.body_json.get('objective', '')}")])
            )
            reconstructed_msgs.append(
                ModelResponse(parts=[TextPart(content="Testing plan committed to WSTG framework matrix.")])
            )
            recorded_outcomes = [r for r in outcomes_list if r.status != "pending"]
            if recorded_outcomes or findings:
                outcomes_str = "\n".join(f"- {r.test_ref}: {r.status} — {r.notes or ''}" for r in recorded_outcomes)
                findings_str = "\n".join(f"- [{str(f.severity).upper()}] {f.title} ({f.target})" for f in findings)
                outcome_counts = Counter(row.status for row in outcomes_list)
                summary_text = f"# Milestone: Testing Progress\n\n{_format_test_outcomes(outcome_counts, len(outcomes_list))}\n\nRecorded outcomes:\n{outcomes_str}\n\nConfirmed Findings ({len(findings)}):\n{findings_str}"
                reconstructed_msgs.append(
                    ModelRequest(parts=[UserPromptPart(content=summary_text)])
                )
                reconstructed_msgs.append(
                    ModelResponse(parts=[TextPart(content="Testing progress and confirmed findings registered.")])
                )
        self._session_history = reconstructed_msgs

        # Restoring history must never trigger model calls or testing. Wait for
        # an explicit message before entering any of the continuation branches.
        self.ui.set_execution_state("idle")
        if hasattr(self.ui, "emit"):
            self.ui.emit("session_ready", {"session_id": self.session_id})
            self.ui.emit("resume_waiting", {"waiting": True})
        try:
            reply = await self._read_input("Welcome back. Your history is ready. Choose Continue when you're ready, or tell me what you'd like to do.", placeholder="Ask a question, or type continue")
        finally:
            if hasattr(self.ui, "emit"):
                self.ui.emit("resume_waiting", {"waiting": False})
        if reply.strip().lower() != "continue":
            if reply.strip():
                await self.handle_live_message(reply)
            await self.command_loop()
            return

        # 4. Prompt to continue or resume exact step
        # Case A: Research plan was generated and is pending review (draft)
        if research and research.status == "draft":
            self.ui.write(
                Text("Resuming research plan review…", style=palette.ACCENT),
                target="discuss",
            )
            research_ok = await self.run_research(plan_row=research)
            if research_ok:
                await self._post_research_debrief_and_prompt()

        # Case B: Research plan was approved and has pending steps
        elif research and research.status == "approved" and any(step.status not in RESEARCH_FINISHED_STATUSES for step in research_steps):
            pending_research = [step for step in research_steps if step.status not in RESEARCH_FINISHED_STATUSES]
            if await self._confirm_continue(self._research_continue_prompt(pending_research)):
                continued = await self._continue_research(research, pending_research)
                if continued:
                    await self._post_research_debrief_and_prompt()

        # Case C: Testing plan was generated and is pending review (draft)
        elif testing and testing.status == "draft":
            self.ui.write(
                Text("Resuming testing plan review…", style=palette.ACCENT),
                target="discuss",
            )
            await self.run_testing(plan_row=testing)

        # Case D: Testing plan was approved and tests remain or complete
        elif testing and testing.status == "approved":
            plan = TestingPlan.model_validate(testing.body_json)
            remaining = await self._unresolved_tests(plan)
            all_catalog = await self.repositories.framework_tests.list_for_version(plan.framework, plan.framework_version)
            queue_tests = [t for t in all_catalog if t.test_ref in remaining]
            self._paused_test_queue = queue_tests if queue_tests else None
            self.ui.write(await self._resume_coverage_summary(plan), target="discuss")
            if remaining and await self._confirm_continue(f"Continue testing? {len(remaining)} framework tests remain."):
                choice = await self._choose(
                    "How would you like to continue testing?",
                    [
                        ("slice", "Run a quick slice (5 tests)"),
                        ("single", "Run the next 1 test"),
                        ("full", f"Run remaining ({len(remaining)} tests)"),
                        ("custom", "Custom selection / Natural language (e.g. 'do IDOR only', 'tests 4, 8, 92')"),
                    ],
                    default="slice",
                )
                run_limit = 5 if choice == "slice" else (1 if choice == "single" else None)
                run_test_refs = None
                if choice == "custom":
                    in_scope = [t for t in all_catalog if t.tier in plan.tiers_in_scope]
                    answer = (await self.ui.ask(
                        "What would you like to test?",
                        placeholder="e.g. 'do IDOR only', 'tests 4, 8, 92', 'check injection', '10 tests'",
                    )).strip()
                    run_limit, run_test_refs, _ = await self.resolve_test_slice(answer, in_scope)
                await self._run_testing_matrix(
                    plan,
                    await self._research_observations(),
                    limit=run_limit,
                    test_refs=run_test_refs,
                )

        # Case E: Research plan is approved and complete, but testing plan not yet created
        elif research and research.status == "approved":
            await self._post_research_debrief_and_prompt()

        # Case F: Onboarded target exists, but research plan was never created
        elif self.scope_document is not None:
            if await self._confirm_continue("Target is set up. Would you like to plan and execute reconnaissance?"):
                research_ok = await self.run_research()
                if research_ok:
                    await self._post_research_debrief_and_prompt()
            else:
                self.ui.write(Text("Ready in Discuss. Type /research, /test, or ask a question.", style=palette.DIM), target="discuss")

        else:
            self.ui.write(Text("Nothing to continue — inspect with /status, /scope, or /calls.", style=palette.DIM))

        await self._to_command_loop()

    async def _restore_engagement(self, session) -> None:
        """Rebuild the engagement, scope, and model state from storage."""
        orm = await self.repositories.engagements.get(session.engagement_id)
        if orm is None:
            raise EngagementError("The engagement for this session is missing.")
        entries, stored_hard_deny = await asyncio.gather(
            self.repositories.engagements.list_scope_entries(orm.id),
            self.repositories.engagements.list_hard_deny(orm.id),
        )

        def _target(entry) -> ScopeTarget:
            return ScopeTarget(kind=entry.kind, value=entry.value, criticality=entry.criticality, note=entry.note)

        hard_deny = [
            HardDenyPattern(kind=row.kind, pattern=row.pattern, source=row.source, note=row.note)
            for row in stored_hard_deny
        ]
        stored_scope = ScopeDocument(
            name=orm.name,
            operator=orm.operator,
            default_criticality=orm.default_criticality,
            rate_limit_rps=orm.rate_limit_rps,
            targets=[_target(entry) for entry in entries if not entry.excluded],
            excluded=[_target(entry) for entry in entries if entry.excluded],
            hard_deny=hard_deny,
        )
        self.engagement = Engagement(
            id=orm.id,
            name=orm.name,
            operator=orm.operator,
            authorized_at=orm.authorized_at,
            authorization_statement=orm.authorization_statement,
            scope_source=orm.scope_source,
            scope_file_path=orm.scope_file_path,
            default_criticality=orm.default_criticality,
            rate_limit_rps=orm.rate_limit_rps,
        )
        rules: list[PermissionRuleSpec] = []
        for row in await self.repositories.permission_rules.list_for_engagement(self.engagement.id):
            rules.append(PermissionRuleSpec(tool=row.tool, pattern=row.pattern, effect=row.effect, id=row.id, source=row.source))
        try:
            self.discovery_policy = load_engagement_policy(self.engagement.id, stored_scope, rules)
        except (OSError, ValueError, ValidationError) as exc:
            logger.exception("Engagement configuration could not be loaded")
            raise EngagementError("The engagement.yaml configuration is invalid. Repair it in the engagement Files view before continuing.") from exc
        self.scope_document = scope_document_from_policy(self.discovery_policy)
        self.scope_gate = build_gate(self.scope_document, self.discovery_policy.scope_overrides, self.discovery_policy.approved_commands)
        self.permission_engine = PermissionEngine(self.discovery_policy.permission_mode, self.discovery_policy.permission_rules)
        self.config.default_model = session.model
        self.config.thinking_level = session.thinking_level

    async def _restore_usage(self) -> None:
        """Seed the in-memory usage tracker from stored totals."""
        totals = await self.repositories.usage.totals_for_session(self.session_id)
        self.usage.requests = totals["requests"]
        self.usage.input_tokens = totals["input_tokens"]
        self.usage.output_tokens = totals["output_tokens"]
        self.usage.cache_read_tokens = totals["cache_read_tokens"]
        self.usage.cache_write_tokens = totals["cache_write_tokens"]

    async def _confirm_continue(self, question: str) -> bool:
        """Ask one inline yes/no question."""
        return await self._choose(question, [("yes", "Yes"), ("no", "No")], default="no") == "yes"

    async def _choose(self, question: str, options, *, default: str | None = None) -> str:
        """Pick an option inline through the command-aware reader."""
        if hasattr(self.ui, "ask_choice"):
            return await self.ui.ask_choice(
                question=question,
                options=options,
                default=default,
                command_handler=self.handle_command,
            )
        return await select_option(
            question=question, options=options, default=default, write=self.ui.write, ask=self._read_input
        )

    async def ask(
        self, question: str, *, secret: bool = False, default: str | None = None,
        suggested_answers: list[str] | None = None,
    ) -> str:
        """Read an answer without logging secret input or losing suggested choices."""
        if secret:
            return await self.ui.ask(question, default=default, secret=True)
        if suggested_answers:
            options = [(str(index), answer) for index, answer in enumerate(suggested_answers, start=1)]
            options.append(("other", "Other"))
            choice = await self._choose(question, options, default="other")
            if choice != "other":
                return suggested_answers[int(choice) - 1]
            return await self._read_input(question)
        return await self._read_input(question)

    def is_stop_requested(self) -> bool:
        """Expose the UI cancellation flag to the action gate."""
        return self.ui.is_stop_requested()

    async def approve_action(
        self, *, command: str, purpose: str, target: str | None, reason: str,
        config_path: str | None = None, config_version: str | None = None,
        required_change: str | None = None, expected_effect: str | None = None,
        decision_type: str = "action",
        subject_digest: str | None = None,
    ) -> str:
        """Show the controlling configuration and collect one explicit decision."""
        card = None
        try:
            card = self.ui.show_approval_context(
                purpose=purpose, target=target, command=command, verdict=reason,
                config_path=config_path, config_version=config_version,
                required_change=required_change, expected_effect=expected_effect,
            )
            if hasattr(self.ui, "request_trusted_action_decision"):
                return await self.ui.request_trusted_action_decision(
                    command=command,
                    purpose=purpose,
                    target=target,
                    reason=reason,
                    subject_digest=subject_digest or "",
                    decision_type=decision_type,
                    required_change=required_change,
                )
            if decision_type == "budget":
                options = [("extend", "Extend by the configured allowance"), ("skip", "Skip this objective"), ("stop", "Stop")]
                question = "Investigation limit reached"
            elif decision_type == "response_limit":
                options = [("extend", "Extend this response limit"), ("skip", "Skip the remaining response data"), ("stop", "Stop")]
                question = "HTTP response limit reached"
            elif decision_type == "terminal_input":
                options = [("once", "Send once"), ("skip", "Skip")]
                question = "Send this exact terminal input?"
            else:
                options = [
                    ("once", "Run once"),
                    ("engagement", "Allow matching actions for this engagement"),
                    ("skip", "Skip"),
                ]
                question = "This action was blocked by scope or configuration"
            choice_task = asyncio.create_task(self._choose(question, options, default="skip"))
            try:
                while not choice_task.done():
                    await asyncio.wait({choice_task}, timeout=0.2)
                    if self.ui.is_stop_requested():
                        choice_task.cancel()
                        await asyncio.gather(choice_task, return_exceptions=True)
                        raise QuitRun
                choice = choice_task.result()
            finally:
                if not choice_task.done():
                    choice_task.cancel()
                    await asyncio.gather(choice_task, return_exceptions=True)
            if choice == "stop" or self.ui.is_stop_requested():
                raise QuitRun
            return choice if choice in {"once", "engagement", "skip", "extend"} else "skip"
        finally:
            self.ui.clear_approval_context(card)

    async def _step_observations(self, plan_id: int) -> list[str]:
        """Reconstruct model-facing observations from a plan's stored step results.

        Step results are persisted up to ``OBSERVATION_SAVE_LIMIT`` so nothing is
        lost, but a resumed model turn gets the same bounded view a live run had.
        """
        steps = await self.repositories.plans.steps(plan_id)
        return [
            f"[{step.title}]\n{truncate(step.result_summary, OBSERVATION_PROMPT_LIMIT)}"
            for step in steps
            if step.result_summary
        ]

    async def _research_observations(self) -> list[str]:
        """Return the research observations, reloading them from storage if needed.

        During a live run the in-memory list is authoritative. A resumed session
        has none, so they are rebuilt from the persisted research plan's step
        results; the test planner must never be told reconnaissance did not run
        when its output is on disk.
        """
        if self.research_observations:
            return self.research_observations
        research = await self.repositories.plans.latest(self.session_id, "research", status="approved")
        if research is None:
            research = await self.repositories.plans.latest(self.session_id, "research")
        if research is None:
            return []
        obs = await self._step_observations(research.id)
        if obs:
            self.research_observations = obs
        return obs

    async def _continue_research(self, plan_row, steps) -> bool:
        """Execute the remaining research steps."""
        all_steps = await self.repositories.plans.steps(plan_row.id)
        self.ui.set_split_mode(True)
        self._set_phase("research")
        self.ui.activity("executing research…")
        try:
            summary = await execute_plan(
                dispatcher=self.dispatcher,
                steps=steps,
                phase="research",
                repositories=self.repositories,
                ui=self.ui,
                stop_on_failure=True,
                progress_steps=all_steps,
                terminal_driver=self._drive_terminal,
            )
        finally:
            self.ui.activity(None)
        if summary.stopped_early:
            self.ui.write(Text("Research paused or stopped.", style=palette.WARNING), target="discuss")
            return False
        if summary.observations:
            self._session_history.append(
                ModelRequest(parts=[UserPromptPart(content=f"# Milestone: Reconnaissance Execution Results\n\nExecuted {len(summary.observations)} reconnaissance steps.\n\n" + "\n\n".join(summary.observations))])
            )
            self._session_history.append(
                ModelResponse(parts=[TextPart(content="Reconnaissance execution results recorded. Ready for debrief and test planning.")])
            )
        self.research_observations = await self._step_observations(plan_row.id)
        _, unresolved = await self._pending_research()
        if unresolved:
            label = "step needs" if len(unresolved) == 1 else "steps need"
            self.ui.write(Text(f"{len(unresolved)} research {label} attention. Review the Activity result, then choose Continue to retry.", style=palette.WARNING), target="discuss")
        return not unresolved

    async def _run_testing_matrix(
        self,
        plan: TestingPlan,
        observations: list[str],
        *,
        limit: int | None = None,
        test_refs: Sequence[str] | None = None,
    ) -> None:
        """Execute the committed framework catalog for the plan's tiers."""
        self.ui.set_split_mode(True)
        self._set_phase("testing")
        self.ui.activity("running the framework matrix…")
        await self._publish_coverage_matrix(plan)
        try:
            with llm_call_context(agent="executor", purpose="framework test execution"):
                summary = await run_test_matrix(
                    agent=build_executor_agent(self.config.default_model, self.config.opencode_api_key),
                    deps=self._deps(),
                    settings=self._settings(),
                    dispatcher=self.dispatcher,
                    repositories=self.repositories,
                    ui=self.ui,
                    framework=plan.framework,
                    version=plan.framework_version,
                    tiers=plan.tiers_in_scope,
                    observations=observations,
                    scope_text=render_scope(self.scope_document.allowed_entries(), self.scope_document.default_criticality),
                    limit=limit,
                    test_refs=test_refs,
                    priority_refs=plan.priority_refs,
                    planning_context=(
                        f"Testing strategy: {plan.summary}\nOpen application hypotheses:\n"
                        + ("\n".join(f"- {item}" for item in plan.application_hypotheses) or "(none stated)")
                    ),
                    session_history=self._session_history,
                    usage_tracker=self.usage,
                    on_progress=lambda: self._publish_coverage_matrix(plan),
                )
        except (QuitApp, QuitRun, ResumeRequest):
            raise
        except Exception as exc:
            logger.exception("Framework matrix run failed")
            self.ui.write(Text(_failure_message(exc), style=palette.ERROR), target="discuss")
            self._refresh_status()
            return
        finally:
            self.ui.activity(None)
            await self._publish_coverage_matrix(plan)
        if summary.total == 0:
            self.ui.write(
                Text("No framework tests matched the requested selection.", style=palette.WARNING),
                target="discuss",
            )
            self._refresh_status()
            return
        if self.ui.is_stop_requested():
            self.ui.clear_stop_request()
            self.ui.clear_pause_request()
            summary.interruption = "stopped"
        self._paused_test_queue = (summary.remaining_queue or None) if summary.interruption == "paused" else None
        self.ui.set_execution_state("paused" if self._paused_test_queue else "idle")
        pass_status = {
            "paused": "paused",
            "stopped": "stopped",
            "unfinished": "ended early",
            None: "ended",
        }[summary.interruption]
        coverage = _format_test_outcomes(summary.outcomes, summary.total)
        resume_hint = " (type /resume to continue)" if self._paused_test_queue else ""
        finished = sum(summary.outcomes[status] for status in FINISHED_TEST_OUTCOMES)
        self.ui.write(
            Text(
                f"Testing pass {pass_status}: {coverage}{resume_hint}",
                style=palette.SUCCESS if summary.interruption is None and finished == summary.total else palette.WARNING,
            ),
            target="discuss",
        )
        self._refresh_status()

    async def resume_testing(self) -> bool:
        """Resume the remaining paused framework tests deterministically."""
        existing_plan_row = await self.repositories.plans.latest(self.session_id, "testing", status="approved")
        if existing_plan_row is None:
            existing_plan_row = await self.repositories.plans.latest(self.session_id, "testing")
        if existing_plan_row is None:
            self.ui.write(Text("No testing plan found.", style=palette.ERROR), target="discuss")
            return False

        reviewed = TestingPlan.model_validate(existing_plan_row.body_json)
        if self._paused_test_queue:
            remaining_refs = [t.test_ref for t in self._paused_test_queue]
        else:
            remaining_refs = await self._unresolved_tests(reviewed)

        if not remaining_refs:
            self.ui.write(await self._resume_coverage_summary(reviewed), target="discuss")
            return False

        self.ui.write(
            Text(f"Resuming testing pass: continuing {len(remaining_refs)} pending test(s) [{', '.join(remaining_refs[:5])}{'...' if len(remaining_refs) > 5 else ''}]", style=palette.ACCENT),
            target="discuss",
        )
        self._paused_test_queue = None
        self.ui.set_execution_state("running")
        await self._run_testing_matrix(
            reviewed,
            await self._research_observations(),
            test_refs=remaining_refs,
        )
        return True

    async def _unresolved_tests(self, plan: TestingPlan) -> list[str]:
        """Return in-scope catalog tests that have no resolved outcome yet."""
        catalog = await self.repositories.framework_tests.list_for_version(plan.framework, plan.framework_version)
        outcomes = await self.repositories.test_outcomes.list_for_session(self.session_id)
        resolved = {row.test_ref for row in outcomes if row.status != "pending"}
        return [test.test_ref for test in catalog if test.tier in plan.tiers_in_scope and test.test_ref not in resolved]

    async def _coverage_rows(self, plan: TestingPlan | None = None, *, outcomes: dict[str, TestOutcome] | None = None) -> list[dict]:
        """Join the complete in-scope catalog with explicit session outcomes."""
        if plan is None:
            stored = await self.repositories.plans.latest(self.session_id, "testing", status="approved")
            if stored is None:
                return []
            plan = TestingPlan.model_validate(stored.body_json)
        catalog = await self.repositories.framework_tests.list_for_version(plan.framework, plan.framework_version)
        if outcomes is None:
            outcomes = {row.test_ref: row for row in await self.repositories.test_outcomes.list_for_session(self.session_id)}
        return [
            {
                "ref": test.test_ref, "title": test.title, "category": test.category,
                "status": outcomes[test.test_ref].status if test.test_ref in outcomes else "pending",
                "notes": outcomes[test.test_ref].notes if test.test_ref in outcomes else "Not started",
                "evidence_id": outcomes[test.test_ref].evidence_id if test.test_ref in outcomes else None,
            }
            for test in catalog if test.tier in plan.tiers_in_scope
        ]

    async def _publish_coverage_matrix(self, plan: TestingPlan | None = None) -> None:
        """Send the same catalog-backed rows used by the report to the UI."""
        self.ui.set_status(coverage_matrix=await self._coverage_rows(plan))

    async def _resume_coverage_summary(self, plan: TestingPlan) -> Text:
        """Describe recorded coverage independently of which checks the queue can resume."""
        coverage = await self._coverage_rows(plan)
        if not coverage:
            return Text("No framework checks match the selected tiers.", style=palette.WARNING)
        counts = Counter(row["status"] for row in coverage)
        finished = sum(counts[status] for status in FINISHED_TEST_OUTCOMES)
        return Text(
            f"Selected tiers: {_format_test_outcomes(counts, len(coverage))}.",
            style=palette.SUCCESS if finished == len(coverage) else palette.WARNING,
        )

    async def _testing_progress(self, testing: PlanRow | None) -> str:
        """Render the persisted testing plan's matrix progress for resume."""
        if testing is None:
            return "testing plan: none\n"
        plan = TestingPlan.model_validate(testing.body_json)
        coverage = await self._coverage_rows(plan)
        counts = Counter(row["status"] for row in coverage)
        return f"testing plan: v{testing.version} · {_format_test_outcomes(counts, len(coverage))}\n"

    async def resolve_test_slice(
        self,
        raw: str,
        catalog: Sequence[FrameworkTest],
    ) -> tuple[int | None, list[str] | None, str | None]:
        """Resolve a natural language or structured test slice request into (limit, test_refs, guidance)."""
        text = raw.strip()
        if not text:
            return 5, None, None

        # 1. Fast path: "all" / "full" / "everything"
        if text.lower() in ("all", "full", "everything", "all tests", "remaining"):
            return None, None, None

        # 2. Fast path: pure count (e.g. "5", "5 tests", "slice 10", "run 3")
        single_num_match = re.fullmatch(r"(?:run\s+|slice\s+|first\s+|top\s+)?(\d+)(?:\s*tests?)?", text, re.IGNORECASE)
        if single_num_match:
            count = int(single_num_match.group(1))
            if 0 < count <= len(catalog):
                return count, None, None

        # 3. Check for ordinals / comma-separated numbers (e.g. "test 4, 8, 92" or "4, 8, 92")
        ordinal_matches = [int(m) for m in re.findall(r"\b(\d+)\b", text)]
        if ordinal_matches and len(ordinal_matches) >= 2 and re.match(r"^(?:tests?|steps?)?\s*[\d\s,]+$", text, re.IGNORECASE):
            matched_by_ordinal: list[str] = []
            for num in ordinal_matches:
                if 1 <= num <= len(catalog):
                    matched_by_ordinal.append(catalog[num - 1].test_ref)
            if matched_by_ordinal:
                self.ui.write(Text(f"Selected {len(matched_by_ordinal)} test(s) by ordinal: {', '.join(matched_by_ordinal)}", style=palette.SUCCESS), target="discuss")
                return None, matched_by_ordinal, f"Execute requested tests: {', '.join(matched_by_ordinal)}"

        # 4. Agentic / LLM resolution if available
        if self.config.opencode_api_key:
            try:
                catalog_summary = "\n".join(
                    f"{idx+1}. [{t.test_ref}] ({t.tier}/{t.category}) {t.title}"
                    for idx, t in enumerate(catalog)
                )
                prompt = (
                    f"Catalog of framework tests:\n{catalog_summary}\n\n"
                    f"User request: \"{text}\"\n\n"
                    "Match the user's natural language request to matching WSTG test references from the catalog, "
                    "or a limit count, and any tactical testing guidance."
                )

                class _SliceResolution(BaseModel):
                    test_refs: list[str] = Field(default_factory=list, description="Matching WSTG test_ref strings from catalog")
                    limit: int | None = Field(default=None, description="Max count of tests if requested")
                    summary: str = Field(description="Short human explanation of what was matched")
                    guidance: str | None = Field(default=None, description="Testing guidance extracted from request")

                resolver_agent = build_agent(
                    self.config.default_model,
                    self.config.opencode_api_key,
                    UNIFIED_SYSTEM_PROMPT,
                    _SliceResolution,
                    deps_type=type(None),
                )
                self.ui.activity("resolving test selection…")
                try:
                    result = await run_agent_streamed(
                        resolver_agent,
                        prompt,
                        deps=None,
                        settings=self._settings(),
                    )
                    self.usage.record(result.usage)
                    await record_usage(self.repositories, self.session_id, result.usage)
                    self._refresh_status()
                    res: _SliceResolution = result.output
                    valid_refs = [r for r in res.test_refs if any(t.test_ref.upper() == r.upper() for t in catalog)]
                    if valid_refs or res.limit:
                        self.ui.write(Text(f"Selection resolved: {res.summary}", style=palette.SUCCESS), target="discuss")
                        return res.limit, (valid_refs if valid_refs else None), res.guidance
                finally:
                    self.ui.activity(None)
            except Exception:
                logger.exception("Agentic test slice resolution failed, falling back to heuristic")

        # 5. Heuristic fallback (keywords & acronyms)
        parsed_limit, parsed_refs = parse_execution_slice(text, catalog)
        if parsed_limit is not None or parsed_refs is not None:
            return parsed_limit, parsed_refs, None

        keywords = [w.lower() for w in text.split() if len(w) > 2 and w.lower() not in {"the", "and", "for", "only", "test", "tests"}]
        matched_by_kw: list[str] = []
        for t in catalog:
            combined = f"{t.test_ref} {t.title} {t.category} {t.objective}".lower()
            if "idor" in text.lower() and "insecure direct object" in combined:
                matched_by_kw.append(t.test_ref)
                continue
            if any(kw in combined for kw in keywords):
                matched_by_kw.append(t.test_ref)

        if matched_by_kw:
            self.ui.write(Text(f"Matched {len(matched_by_kw)} test(s) by keyword: {', '.join(matched_by_kw[:5])}{'...' if len(matched_by_kw) > 5 else ''}", style=palette.SUCCESS), target="discuss")
            return None, matched_by_kw, f"Focus on user request: {text}"

        self.ui.write(Text(f"Could not match specific tests for '{text}'. Defaulting to next 5 tests.", style=palette.WARNING), target="discuss")
        return 5, None, None

    async def _resolve_unique_engagement_name(self, base_name: str) -> str:
        """Resolve a non-colliding engagement name by incrementing suffix if taken."""
        name = base_name
        counter = 2
        while await self.repositories.engagements.get_by_name(name) is not None:
            name = f"{base_name}-{counter}"
            counter += 1
        return name

    # -- onboarding ----------------------------------------------------------

    async def onboard(self) -> None:
        """Gather scope (LLM chat when configured), authorize, then persist."""
        document = await self._gather_scope()
        document.name = await self._resolve_unique_engagement_name(document.name)
        if not self._scope_shown:
            self._present_structured(_scope_panel(document), _scope_markdown(document))
        authorization = await confirm_authorization(self._choose, document, write=self.ui.write)
        saved = await offer_save(self._read_input, document)
        scope_file_path = str(saved) if saved is not None else None

        engagement = await persist_engagement(
            self.repositories.engagements,
            document,
            authorization,
            scope_source="interactive",
            scope_file_path=scope_file_path,
        )
        selected_experience = self.experience
        await self.repositories.sessions.attach_engagement(
            self.session_id,
            engagement_id=engagement.id,
            model=self.config.default_model,
            thinking_level=self.config.thinking_level,
            experience=selected_experience,
        )
        self._session_row_created = True
        if self.experience != selected_experience:
            await self.repositories.sessions.set_workspace(self.session_id, experience=self.experience)
        self.engagement = engagement
        try:
            self.discovery_policy = load_engagement_policy(engagement.id, document)
        except (OSError, ValueError, ValidationError) as exc:
            logger.exception("New engagement configuration could not be created")
            raise EngagementError("The engagement configuration could not be created. No testing action has run.") from exc
        self.scope_document = scope_document_from_policy(self.discovery_policy)
        self.scope_gate = build_gate(self.scope_document, self.discovery_policy.scope_overrides, self.discovery_policy.approved_commands)
        await self.repositories.sessions.set_workspace(self.session_id, policy_version=self.discovery_policy.fingerprint())
        self.permission_engine = PermissionEngine(self.discovery_policy.permission_mode, self.discovery_policy.permission_rules)
        await self.audit.append(
            engagement_id=engagement.id,
            event_type="engagement_authorized",
            session_id=self.session_id,
            payload={"name": engagement.name, "operator": engagement.operator, "scope_source": "interactive"},
        )
        self.ui.write(Text(f"Target '{engagement.name}' is set up and ready.", style=palette.SUCCESS))

    async def _gather_scope(self) -> ScopeDocument:
        """Use the LLM concierge when a key is set, else deterministic entry."""
        if self.config.opencode_api_key:
            return await self._onboard_chat()
        self.ui.write(Text("No model key set — entering scope directly.", style=palette.WARNING))
        return await self._onboard_manual()

    async def _onboard_manual(self) -> ScopeDocument:
        """Deterministic fallback used only when no provider key is configured."""
        mode = await self._choose(
            "Scope source",
            [("i", "Enter scope interactively"), ("f", "Load a scope file")],
            default="i",
        )
        if mode == "f":
            raw = (await self._read_input("Scope file path", placeholder="/path/to/scope.json")).strip()
            return await self._load_scope_path(Path(raw).expanduser())
        document = await collect_scope(self._read_input, choose=self._choose, notify=self.ui.write)
        return await clarify_wildcard_scope(document, self._choose)

    async def _onboard_chat(self) -> ScopeDocument:
        """Conversational onboarding driven by the concierge agent."""
        agent = build_onboarding_agent(self.config.default_model, self.config.opencode_api_key)
        self.ui.write_markdown("Let's set up your target together.\n\nShare the URL, host, or IP address you'd like to test. We'll confirm the scope and permissions, then work through the plan step by step.\n\nWhat would you like to explore?")
        user = await self._read_input("Your reply")
        for turn_idx in range(ONBOARDING_TURNS):
            path = _existing_scope_file(user)
            if path is not None:
                return await self._load_scope_path(path)
            self.ui.activity("thinking…")
            prompt_input = (
                f"# Task: Onboarding Scope Collection\n\n{load_prompt('onboarding')}\n\nOperator message:\n{user}"
                if turn_idx == 0 and not self._session_history
                else user
            )
            try:
                with llm_call_context(agent="onboarding", purpose="scope collection"):
                    result = await run_agent_streamed(
                        agent,
                        prompt_input,
                        deps=None,
                        settings=self._settings(),
                        message_history=self._session_history,
                        thinking=self.ui,
                    )
            finally:
                self.ui.activity(None)
            self._session_history = sanitize_history(result.all_messages()) or []
            self.usage.record(result.usage)
            await record_usage(self.repositories, self.session_id, result.usage)
            self._refresh_status()
            turn = result.output
            self.ui.write_markdown(turn.say)
            if turn.ready:
                try:
                    document = draft_to_document(turn.draft)
                    document.name = await self._resolve_unique_engagement_name(document.name)
                except EngagementError as exc:
                    self.ui.write(Text(str(exc), style=palette.ERROR))
                else:
                    document = await clarify_wildcard_scope(document, self._choose)
                    self._present_structured(_scope_panel(document), _scope_markdown(document))
                    self._scope_shown = True
                    choice = await self._choose(
                        "Does this scope look right?",
                        [("yes", "Looks right"), ("edit", "Keep editing")],
                        default="yes",
                    )
                    if choice == "yes":
                        self._session_history.append(
                            ModelRequest(parts=[UserPromptPart(content=f"# Milestone: Scope Confirmed\n\nAuthorized scope confirmed by operator: {document.name}.\n" + render_scope(document.allowed_entries(), document.default_criticality))])
                        )
                        return document
            user = await self._read_input("Your reply")
        raise EngagementError("I couldn't finish onboarding. Try again or use a scope file.")

    async def _load_scope_path(self, path: Path) -> ScopeDocument:
        """Import a native/HackerOne/Burp scope file, filling gaps by asking."""
        loaded = load_scope_file(path)
        if loaded.skipped:
            self.ui.write(Text("Skipped (cannot be enforced exactly):", style=palette.WARNING))
            for item in loaded.skipped:
                self.ui.write(Text(f"  - {item}", style=palette.DIM))
        if loaded.document is not None:
            self._session_history.append(
                ModelRequest(parts=[UserPromptPart(content=f"# Milestone: Scope Imported\n\nScope imported from file: {loaded.document.name}.\n" + render_scope(loaded.document.allowed_entries(), loaded.document.default_criticality))])
            )
            return loaded.document
        name = path.stem
        doc = ScopeDocument(name=name, targets=loaded.targets, excluded=loaded.excluded)
        self._session_history.append(
            ModelRequest(parts=[UserPromptPart(content=f"# Milestone: Scope Imported\n\nScope imported from file: {doc.name}.\n" + render_scope(doc.allowed_entries(), doc.default_criticality))])
        )
        return doc


    def _primary_target_url(self) -> str | None:
        """Resolve the primary HTTP/HTTPS target URL from the allowed scope entries."""
        if self.scope_document is None:
            return None
        entries = self.scope_document.allowed_entries()
        for entry in entries:
            if entry.kind == "url" or entry.value.startswith(("http://", "https://")):
                return entry.value
        for entry in entries:
            if entry.kind == "domain":
                return f"https://{entry.value}"
            if entry.kind == "ip":
                return f"http://{entry.value}"
        return None

    # -- research ------------------------------------------------------------

    async def run_research(
        self,
        guidance: str | None = None,
        *,
        plan_row: PlanRow | None = None,
        force_replan: bool = False,
    ) -> bool:
        """Generate (or load draft), review, persist, and execute the research plan."""
        assert self.scope_document is not None
        self._set_phase("research")

        if plan_row is None and not force_replan:
            existing = await self.repositories.plans.latest(self.session_id, "research")
            if existing is not None and existing.status == "draft":
                plan_row = existing

        plan: ResearchPlan | None = None
        if plan_row is not None and plan_row.status == "draft":
            try:
                plan = ResearchPlan.model_validate(plan_row.body_json)
            except Exception:
                logger.exception("Failed to parse stored draft research plan; regenerating")
                plan_row = None
                plan = None

        if plan_row is None or plan is None:
            if self.dispatcher is None:
                self.dispatcher = self._build_dispatcher()

            # Execute initial HTTP baseline probe before building the research plan
            # if we have a primary URL and no observations recorded yet.
            existing_obs = await self._research_observations()
            if not existing_obs:
                primary_url = self._primary_target_url()
                if primary_url:
                    self.ui.activity("probing baseline target HTTP response…")
                    try:
                        probe_action = HttpAction(
                            url=primary_url,
                            method="GET",
                            purpose="Initial baseline target response & reachability check",
                            follow_redirects=True,
                        )
                        obs = await self.dispatcher.dispatch(probe_action, phase="research")
                        if obs and obs.status not in {"denied", "canceled"}:
                            self.ui.write_observation(obs)
                            obs_text = f"[Baseline Target Probe: {primary_url}]\n{obs.persisted or obs.summary}"
                            self.research_observations.append(obs_text)
                            self._session_history.append(
                                ModelRequest(parts=[UserPromptPart(content=f"# Milestone: Baseline Target Probe\n\nInitial baseline HTTP probe performed on {primary_url}:\n\n{obs_text}")])
                            )
                            self._session_history.append(
                                ModelResponse(parts=[TextPart(content=f"Baseline HTTP probe recorded for {primary_url}. Formulating adaptive reconnaissance plan based on target response.")])
                            )
                    except Exception:
                        logger.exception("Initial baseline HTTP probe failed; proceeding to plan generation")
                    finally:
                        self.ui.activity(None)

            self.ui.activity("planning research…")
            try:
                with llm_call_context(agent="research_planner", purpose="research plan"):
                    plan = await self._run_agent(
                        generate_research_plan(
                            agent=build_research_agent(self.config.default_model, self.config.opencode_api_key),
                            deps=self._deps(),
                            settings=self._settings(),
                            entries=self.scope_document.allowed_entries(),
                            default_criticality=self.scope_document.default_criticality,
                            policy=self.discovery_policy,
                            guidance=guidance,
                            observations=await self._research_observations(),
                            message_history=self._session_history,
                            thinking=self.ui,
                        )
                    )
            except QuitRun:
                self.ui.write(Text("Run ended at your request.", style=palette.DIM), target="discuss")
                return False
            except Exception as exc:
                logger.exception("Research planning failed")
                self.ui.write(Text(_failure_message(exc), style=palette.ERROR), target="discuss")
                return False
            finally:
                self.ui.activity(None)

            # Persist draft immediately so continuity is preserved if user exits during review
            plan_row = await self._persist_plan_draft(plan, kind="research")

        # Mount/update progress tracker for the draft research plan
        steps_before_review = await self.repositories.plans.steps(plan_row.id)
        steps_data = [
            {
                "ordinal": s.ordinal,
                "ref": f"STEP-{s.ordinal}",
                "title": s.title,
                "execution": s.status,
                "outcome": s.status,
                "status": s.status,
                "duration_ms": 0,
            }
            for s in steps_before_review
        ]
        self.ui.update_plan_progress(phase="research", total_steps=len(steps_before_review), steps_data=steps_data)

        reviewed = await self._review_plan(plan, ResearchPlan)
        if reviewed is None:
            await self._reject_plan(plan_row.id, kind="research")
            return False

        await self._approve_plan(plan_row.id, reviewed, kind="research")
        steps = await self.repositories.plans.steps(plan_row.id)
        self.ui.set_split_mode(True)
        self.ui.activity("executing research…")
        try:
            summary = await execute_plan(
                dispatcher=self.dispatcher,
                steps=steps,
                phase="research",
                repositories=self.repositories,
                ui=self.ui,
                stop_on_failure=True,
                terminal_driver=self._drive_terminal,
            )
        finally:
            self.ui.activity(None)
        if summary.stopped_early:
            return False
        if summary.observations:
            self._session_history.append(
                ModelRequest(parts=[UserPromptPart(content=f"# Milestone: Reconnaissance Execution Results\n\nExecuted {len(summary.observations)} reconnaissance steps.\n\n" + "\n\n".join(summary.observations))])
            )
            self._session_history.append(
                ModelResponse(parts=[TextPart(content="Reconnaissance execution results recorded. Ready for debrief and test planning.")])
            )
        self.research_observations = summary.observations
        _, unresolved = await self._pending_research()
        if unresolved:
            label = "step needs" if len(unresolved) == 1 else "steps need"
            self.ui.write(Text(f"{len(unresolved)} research {label} attention. Review the Activity result, then choose Continue to retry.", style=palette.WARNING), target="discuss")
        return not unresolved

    # -- testing -------------------------------------------------------------

    async def run_testing(
        self,
        guidance: str | None = None,
        *,
        limit: int | None = None,
        test_refs: Sequence[str] | None = None,
        force_replan: bool = False,
        plan_row: PlanRow | None = None,
    ) -> bool:
        """Plan the tiered framework commitment, then execute the catalog."""
        assert self.scope_document is not None
        self._set_phase("testing")

        if plan_row is None and not force_replan:
            plan_row = await self.repositories.plans.latest(self.session_id, "testing")

        if plan_row is not None and plan_row.status == "approved" and not force_replan:
            reviewed = TestingPlan.model_validate(plan_row.body_json)
        elif plan_row is not None and plan_row.status == "draft" and not force_replan:
            plan = TestingPlan.model_validate(plan_row.body_json)
            reviewed = await self._review_plan(plan, TestingPlan)
            if reviewed is None:
                await self._reject_plan(plan_row.id, kind="testing")
                return False
            await self._approve_plan(plan_row.id, reviewed, kind="testing")
        else:
            self.ui.activity("planning tests…")
            try:
                framework, framework_version, framework_tests = await self._testing_framework_catalog()
                if not framework_tests:
                    raise ValueError(f"No catalog rows are available for {framework} v{framework_version}.")
                planning_guidance = "\n\n".join(
                    item for item in (
                        guidance,
                        f"Use the supplied {framework} v{framework_version} catalog exactly; set framework and framework_version to those values.",
                    ) if item
                )
                with llm_call_context(agent="test_planner", purpose="testing plan"):
                    plan = await self._run_agent(
                        generate_testing_plan(
                            agent=build_test_agent(self.config.default_model, self.config.opencode_api_key),
                            deps=self._deps(),
                            settings=self._settings(),
                            entries=self.scope_document.allowed_entries(),
                            default_criticality=self.scope_document.default_criticality,
                            observations=await self._research_observations(),
                            guidance=planning_guidance,
                            message_history=self._session_history,
                            thinking=self.ui,
                            test_catalog=[(item.test_ref, item.title, item.objective[:300]) for item in framework_tests],
                        )
                    )
                if plan.framework != framework or plan.framework_version != framework_version:
                    raise ValueError("The testing plan did not use the supplied framework catalog.")
            except QuitRun:
                self.ui.write(Text("Run ended at your request.", style=palette.DIM), target="discuss")
                return False
            except Exception as exc:
                logger.exception("Test planning failed")
                self.ui.write(Text(_failure_message(exc), style=palette.ERROR), target="discuss")
                return False
            finally:
                self.ui.activity(None)

            # Persist draft immediately
            plan_row = await self._persist_plan_draft(plan, kind="testing")

            reviewed = await self._review_plan(plan, TestingPlan)
            if reviewed is None:
                await self._reject_plan(plan_row.id, kind="testing")
                return False

            await self._approve_plan(plan_row.id, reviewed, kind="testing")

        all_tests = await self.repositories.framework_tests.list_for_version(reviewed.framework, reviewed.framework_version)
        if not all_tests:
            self.ui.write(
                Text(f"The testing plan uses {reviewed.framework} v{reviewed.framework_version}, but that catalog is not available in this runtime.", style=palette.ERROR),
                target="discuss",
            )
            return False

        self.ui.set_split_mode(True)
        run_limit = limit
        run_test_refs = list(test_refs) if test_refs else None

        if run_limit is None and run_test_refs is None:
            in_scope = [t for t in all_tests if t.tier in reviewed.tiers_in_scope]
            choice = await self._choose(
                "How would you like to run the testing phase?",
                [
                    ("slice", "Run a quick slice (5 tests)"),
                    ("single", "Run the first test (1 test)"),
                    ("full", f"Run full catalog ({len(in_scope)} tests)"),
                    ("custom", "Custom selection / Natural language (e.g. 'do IDOR only', 'tests 4, 8, 92')"),
                ],
                default="slice",
            )
            if choice == "slice":
                run_limit = 5
            elif choice == "single":
                run_limit = 1
            elif choice == "full":
                run_limit = None
            elif choice == "custom":
                user_req = (await self.ui.ask(
                    "What would you like to test?",
                    placeholder="e.g. 'do IDOR only', 'tests 4, 8, 92', 'check injection', '10 tests'",
                )).strip()
                run_limit, run_test_refs, custom_guidance = await self.resolve_test_slice(user_req, in_scope)
                if custom_guidance and not guidance:
                    guidance = custom_guidance

        await self._run_testing_matrix(
            reviewed,
            await self._research_observations(),
            limit=run_limit,
            test_refs=run_test_refs,
        )
        return True

    async def _testing_framework_catalog(self) -> tuple[str, str, list[FrameworkTest]]:
        """Load the selected testing-plan catalog or the bundled catalog metadata."""
        plan_row = await self.repositories.plans.latest(self.session_id, "testing")
        if plan_row is not None:
            plan = TestingPlan.model_validate(plan_row.body_json)
            framework, version = plan.framework, plan.framework_version
        else:
            from app.frameworks.catalog import catalog as load_bundled_catalog

            bundled = load_bundled_catalog()
            framework, version = bundled["framework"], bundled["version"]
        tests = await self.repositories.framework_tests.list_for_version(framework, version)
        return framework, version, tests

    # -- plan review ---------------------------------------------------------

    async def _review_plan(self, plan: Plan, model_cls: type[Plan]) -> Plan | None:
        """Show a plan in an accordion and return the approved/edited plan, or None if rejected."""
        self.ui.set_composer_enabled(False)
        catalog = None
        if isinstance(plan, TestingPlan):
            all_tests = await self.repositories.framework_tests.list_for_version(plan.framework, plan.framework_version)
            catalog = [t for t in all_tests if t.tier in plan.tiers_in_scope]
        try:
            while True:
                accordion = self.ui.mount_collapsible_plan(f"📋 {plan.title}", _plan_document(plan, catalog=catalog))
                choice = await self._choose(
                    "Review plan",
                    [("approve", "Approve"), ("edit", "Edit"), ("reject", "Reject"), ("quit", "Quit")],
                    default="approve",
                )
                if choice == "approve":
                    accordion.collapse(f"▶ 📋 {plan.title} [Approved]")
                    return plan
                if choice == "edit":
                    accordion.collapse(f"▶ 📋 {plan.title} [Editing...]")
                    edited = await self.ui.edit_text(plan_to_yaml(plan), ".yaml")
                    try:
                        plan = plan_from_yaml(edited, model_cls)
                    except (ValidationError, ValueError, yaml.YAMLError) as exc:
                        logger.info("Plan edit validation failed: %s", exc)
                        self.ui.write(Text("That plan is not valid; showing the previous version.", style=palette.ERROR), target="discuss")
                    continue
                if choice == "reject":
                    accordion.collapse(f"▶ 📋 {plan.title} [Rejected]")
                    self.ui.write(Text("Plan rejected.", style=palette.WARNING), target="discuss")
                    return None
                accordion.collapse(f"▶ 📋 {plan.title} [Cancelled]")
                raise QuitRun
        finally:
            self.ui.set_composer_enabled(True)

    # -- commands ------------------------------------------------------------

    async def _read_input(
        self, prompt: str, *, default: str | None = None, placeholder: str | None = None
    ) -> str:
        """Read one line, handling slash commands rather than feeding them to the model.

        Slash commands are valid at every prompt (onboarding, authorization, the
        executor's questions, and the command loop). ``/exit`` aborts the run.
        """
        while True:
            text = await self.ui.ask(prompt, default=default, placeholder=placeholder)
            command = _as_command(text)
            if command is None:
                await self._ensure_session_row()
                return text
            default = None
            try:
                keep_going = await self.handle_command(command)
            except ResumeRequest:
                raise
            except Exception as exc:
                logger.exception("Command failed: %s", command.split(None, 1)[0])
                self.ui.write(Text(_failure_message(exc, "That command failed; see the session log."), style=palette.ERROR))
                continue
            if not keep_going:
                raise QuitApp

    async def _ensure_session_row(self) -> None:
        """Record the session at the first real message, before any engagement exists."""
        if self._session_row_created:
            await self.repositories.sessions.touch(self.session_id)
            return
        selected_experience = self.experience
        await self.repositories.sessions.create(
            session_id=self.session_id,
            model=self.config.default_model,
            thinking_level=self.config.thinking_level,
            experience=selected_experience,
        )
        self._session_row_created = True
        if self.experience != selected_experience:
            await self.repositories.sessions.set_workspace(self.session_id, experience=self.experience)

    async def command_loop(self) -> None:
        """Read input until the operator exits, handling commands and natural requests."""
        while True:
            try:
                text = await self._read_input("", placeholder="Type a message or command (e.g. /research, /test, /rerun)")
            except QuitRun:
                self.ui.write(Text("Run ended at your request.", style=palette.DIM), target="discuss")
                continue
            cleaned = text.strip()
            if not cleaned:
                continue

            if cleaned.lower() == "continue":
                try:
                    await self._continue_current_work()
                except QuitRun:
                    self.ui.write(Text("Run ended at your request.", style=palette.DIM), target="discuss")
                except (QuitApp, ResumeRequest):
                    raise
                except Exception as exc:
                    logger.exception("Could not continue the current run")
                    self.ui.write(Text(_failure_message(exc), style=palette.ERROR), target="discuss")
                continue

            # If an API key is configured and an engagement scope is active, route through the Discuss Agent
            if self.config.opencode_api_key and self.scope_document is not None:
                try:
                    await self._discuss_turn(cleaned)
                except QuitRun:
                    self.ui.write(Text("Run ended at your request.", style=palette.DIM), target="discuss")
                except (QuitApp, ResumeRequest):
                    raise
                except Exception as exc:
                    logger.exception("Discuss turn failed")
                    self.ui.write(Text(_failure_message(exc, "The security specialist encountered an issue. You can try again or use slash commands."), style=palette.ERROR), target="discuss")
                continue

            # Fallback deterministic handlers (used when offline or no API key is configured)
            cleaned_lower = cleaned.lower()
            try:
                # 1. Rerun from the back / start
                if any(phrase in cleaned_lower for phrase in ("from the back", "from the beginning", "from the start", "start over", "rerun all", "run both")) or (
                    cleaned_lower in {"rerun", "restart", "run again"}
                ):
                    self.ui.write(Text("Restarting run from the beginning…", style=palette.ACCENT), target="discuss")
                    await self.handle_command("/rerun")
                    continue

                # 2. Research / recon
                if any(phrase in cleaned_lower for phrase in ("research", "recon", "scan", "reconnaissance")):
                    self.ui.write(Text("Starting research phase…", style=palette.ACCENT), target="discuss")
                    await self.handle_command("/research")
                    continue

                # 3. Testing / matrix
                if any(phrase in cleaned_lower for phrase in ("test", "testing", "matrix", "wstg")):
                    self.ui.write(Text("Starting testing phase…", style=palette.ACCENT), target="discuss")
                    await self.handle_command("/test")
                    continue

                # 4. Status / progress
                if cleaned_lower in {"status", "progress", "coverage"}:
                    await self.render_status()
                    continue

                # 5. Scope / targets
                if cleaned_lower in {"scope", "target", "targets"}:
                    if self.scope_document is None:
                        self.ui.write(Text("No engagement is loaded.", style="dim"), target="discuss")
                    else:
                        self._present_structured(_scope_panel(self.scope_document), _scope_markdown(self.scope_document), target="discuss")
                    continue

                # 6. Help
                if cleaned_lower in {"help", "commands", "options", "?"}:
                    self._present_structured(_help_table(), _help_markdown(), target="discuss")
                    continue

                # Helpful guidance instead of a dead-end message
                self.ui.write(
                    Text.assemble(
                        ("✦ ", palette.ACCENT),
                        ("I'm ready to continue. Here are some actions you can take:\n", palette.FOREGROUND),
                        ("  • ", palette.MUTED), ("/research", palette.ACCENT), (" or ", palette.MUTED), ("\"run research\"", palette.FOREGROUND), (" — Plan and execute target reconnaissance\n", palette.DIM),
                        ("  • ", palette.MUTED), ("/test", palette.ACCENT), (" or ", palette.MUTED), ("\"run testing\"", palette.FOREGROUND), (" — Execute the framework testing matrix\n", palette.DIM),
                        ("  • ", palette.MUTED), ("/rerun", palette.ACCENT), (" or ", palette.MUTED), ("\"rerun from the start\"", palette.FOREGROUND), (" — Run research and testing again\n", palette.DIM),
                        ("  • ", palette.MUTED), ("/help", palette.ACCENT), (" — View all available commands", palette.DIM),
                    ),
                    target="discuss",
                )
            except QuitRun:
                self.ui.write(Text("Run ended at your request.", style=palette.DIM), target="discuss")
            except (QuitApp, ResumeRequest):
                raise
            except Exception as exc:
                logger.exception("Error processing message in command loop")
                self.ui.write(Text(_failure_message(exc), style=palette.ERROR), target="discuss")

    async def _discuss_turn(self, user_message: str) -> None:
        """Handle one conversational turn with the Lead Security Specialist."""
        assert self.scope_document is not None
        if self._cached_discuss_agent is None:
            self._cached_discuss_agent = build_discuss_agent(self.config.default_model, self.config.opencode_api_key)

        # Check compaction thresholds before turn
        if is_hard_limit_reached(self._session_history):
            self.ui.write(
                Text("⚠️ Context size exceeded hard limit (750k tokens). Performing automatic context compaction…", style=palette.WARNING),
                target="discuss",
            )
            compacted, _, _ = compact_history(
                self._session_history,
                scope_summary=self.scope_document.name if self.scope_document else None,
            )
            self._session_history = compacted
            self.ui.write(
                Text("✓ Context successfully compacted.", style=palette.SUCCESS),
                target="discuss",
            )
            self._soft_compact_warned = False
        elif is_soft_limit_reached(self._session_history) and not self._soft_compact_warned:
            self.ui.write(
                Text("💡 Note: Conversation history is nearing 500k tokens. Use /compact to summarize past milestones and preserve cache efficiency.", style=palette.MUTED),
                target="discuss",
            )
            self._soft_compact_warned = True

        observations = await self._research_observations()
        findings = await self.repositories.findings.list_for_session(self.session_id)
        outcomes = await self.repositories.test_outcomes.list_for_session(self.session_id)
        findings_count = len(findings)
        counts = Counter(row.status for row in outcomes)
        tests_summary = f"Saved check outcomes: {_format_test_outcomes(counts, len(outcomes))}" if outcomes else None
        context = render_discuss_context(
            entries=self.scope_document.allowed_entries(),
            default_criticality=self.scope_document.default_criticality,
            phase=self.phase,
            observations=observations,
            findings_count=findings_count,
            tests_summary=tests_summary,
            investigation_state=self.investigation_state,
            experience=self.experience,
        )
        prompt = f"{context}\n\nUser message:\n{user_message}"

        self.ui.activity("thinking…")
        try:
            with llm_call_context(agent="discuss", purpose="strategic guidance"):
                result = await run_agent_streamed(
                    self._cached_discuss_agent,
                    prompt,
                    deps=None,
                    settings=self._settings(),
                    message_history=self._session_history,
                    thinking=self.ui,
                )
        finally:
            self.ui.activity(None)

        self._session_history = sanitize_history(result.all_messages()) or []
        self.usage.record(result.usage)
        await record_usage(self.repositories, self.session_id, result.usage)
        self._refresh_status()

        turn: DiscussTurnOutput = result.output
        if turn.say:
            self.ui.write_markdown(turn.say, target="discuss")
        if self.dispatcher is not None:
            await self.dispatcher.queue_operator_input(user_message, turn.guidance)

        if turn.action_trigger == "research":
            self.ui.write(Text("Initiating research phase…", style=palette.ACCENT), target="discuss")
            self._set_phase("research")
            self._refresh_status()
            research_ok = await self.run_research(guidance=turn.guidance)
            self._set_phase("done" if research_ok else "research")
            self._refresh_status()
        elif turn.action_trigger == "test":
            self.ui.write(Text("Initiating testing matrix…", style=palette.ACCENT), target="discuss")
            self._set_phase("testing")
            self._refresh_status()
            await self.run_testing(
                guidance=turn.guidance,
                limit=turn.test_limit,
                test_refs=turn.test_refs,
            )
            if not self._paused_test_queue:
                self._set_phase("done")
            self._refresh_status()
        elif turn.action_trigger == "repeat":
            recent_outcomes = await self.repositories.test_outcomes.list_for_session(self.session_id)
            target_ref = turn.test_refs[0] if turn.test_refs else (recent_outcomes[-1].test_ref if recent_outcomes else None)
            if target_ref:
                self.ui.write(Text(f"Repeating test {target_ref}…", style=palette.ACCENT), target="discuss")
                self._set_phase("testing")
                self._refresh_status()
                await self.run_testing(
                    guidance=turn.guidance,
                    limit=1,
                    test_refs=[target_ref],
                )
                if not self._paused_test_queue:
                    self._set_phase("done")
                self._refresh_status()
            else:
                self.ui.write(Text("No previous test to repeat.", style=palette.WARNING), target="discuss")
        elif turn.action_trigger == "stop":
            self.ui.write(Text("Testing pass called off by supervisor / operator.", style=palette.WARNING), target="discuss")
            self.ui.request_pause()
            if not self._paused_test_queue:
                self._set_phase("done")
            self._refresh_status()
        elif turn.action_trigger == "rerun":
            self.ui.write(Text("Restarting engagement from the beginning…", style=palette.ACCENT), target="discuss")
            self.research_observations = []
            self._set_phase("research")
            self._refresh_status()
            research_ok = await self.run_research(guidance=turn.guidance)
            if research_ok:
                self._set_phase("testing")
                self._refresh_status()
                await self.run_testing(
                    guidance=turn.guidance,
                    limit=turn.test_limit,
                    test_refs=turn.test_refs,
                    force_replan=True,
                )
            if not self._paused_test_queue:
                self._set_phase("done" if research_ok else "research")
            self._refresh_status()
        elif turn.action_trigger == "status":
            await self.render_status()
        elif turn.action_trigger == "scope":
            self._present_structured(_scope_panel(self.scope_document), _scope_markdown(self.scope_document), target="discuss")

    async def handle_live_message(self, text: str) -> None:
        """Handle a live message from the user during execution."""
        cleaned = text.strip()
        if not cleaned:
            return
        cleaned_lower = cleaned.lower()
        if cleaned_lower in {"stop", "/stop"}:
            self.ui.request_stop()
            self._paused_test_queue = None
            self.ui.set_execution_state("idle")
            return
        if cleaned_lower in {"pause", "/pause"}:
            self.ui.request_pause()
            return
        if cleaned_lower in {"continue", "/continue"}:
            await self._continue_current_work()
            return
        if cleaned_lower in {"resume", "/resume"} or cleaned_lower.startswith(("/resume ", "resume ")):
            if self._paused_test_queue and cleaned_lower in {"resume", "/resume"}:
                await self.resume_testing()
                return
            arg = cleaned.split(None, 1)[1] if " " in cleaned else ""
            await self._handle_resume(arg)
            return
        if cleaned_lower.startswith("/coach"):
            cleaned = cleaned[6:].strip() or "Can you explain what we are currently testing and our approach?"
        if self.config.opencode_api_key and self.scope_document is not None:
            try:
                await self._discuss_turn(cleaned)
            except Exception as exc:
                logger.exception("Live discuss turn failed")
                self.ui.write(Text(_failure_message(exc, "Discussion assistant encountered an error."), style=palette.ERROR), target="discuss")
        elif self.scope_document is None:
            self.ui.write(
                Text("Target is not set up yet. Enter a target URL, IP, or host (e.g. http://localhost:3000) to begin.", style=palette.WARNING),
                target="discuss",
            )
        else:
            self.ui.write(Text(f"Received: {cleaned}", style=palette.DIM), target="discuss")

    async def answer_workspace_file_question(self, name: str, question: str) -> str:
        """Answer about a saved engagement file without triggering testing actions."""
        if self.engagement is None or self.scope_document is None or not self.config.opencode_api_key:
            return "Open an authorized engagement with a configured model to discuss its files."
        from app.tools.workspace import is_workspace_image, read_workspace_file, read_workspace_image

        try:
            image_data = read_workspace_image(self.engagement.id, name) if is_workspace_image(name) else None
            source = "" if image_data is not None else read_workspace_file(self.engagement.id, name)
        except (OSError, UnicodeError, ValueError):
            logger.exception("Could not read engagement file for discussion")
            return "This engagement file could not be opened."
        from app.agent.discuss import build_workspace_file_review_agent

        file_agent = build_workspace_file_review_agent(self.config.default_model, self.config.opencode_api_key)
        context = render_discuss_context(
            entries=self.scope_document.allowed_entries(),
            default_criticality=self.scope_document.default_criticality,
            phase=self.phase,
            observations=await self._research_observations(),
            findings_count=len(await self.repositories.findings.list_for_session(self.session_id)),
            tests_summary=None,
            investigation_state=self.investigation_state,
            experience=self.experience,
        )
        prompt = (
            f"{context}\n\nFile: {name}\n"
            + ("Attached image: inspect only visible details and separate observations from inferences. Do not infer hidden server state.\n" if image_data is not None else f"Source:\n```\n{redact(source)}\n```\n")
            + f"Question: {question}"
        )
        try:
            with llm_call_context(agent="discuss", purpose="explain engagement file"):
                result = await run_agent_streamed(
                    file_agent, prompt, deps=None, settings=self._settings(), message_history=self._session_history,
                    thinking=self.ui, image_inputs=[(image_data, "image/png")] if image_data is not None else (),
                )
        except Exception as exc:
            logger.exception("Engagement file discussion failed")
            return _failure_message(exc, "The question about this engagement file could not be answered right now.")
        self._session_history = sanitize_history(result.all_messages()) or []
        self.usage.record(result.usage)
        await record_usage(self.repositories, self.session_id, result.usage)
        self._refresh_status()
        return result.output.say or "I could not explain that file from the available information."

    async def handle_command(self, text: str) -> bool:
        """Run a slash command; return False to exit."""
        parts = text.split(None, 1)
        command = parts[0]
        arg = parts[1].strip() if len(parts) > 1 else ""

        if command == "/exit":
            return False
        if command == "/coach":
            query = arg or "Can you explain what we are currently testing and our approach?"
            await self.handle_live_message(query)
            return True
        if command in ("/stop", "stop"):
            self.ui.request_stop()
            self._paused_test_queue = None
            self.ui.set_execution_state("idle")
            return True
        if command in ("/pause", "pause"):
            self.ui.request_pause()
            return True
        if command in ("/continue", "continue"):
            await self._continue_current_work()
            return True
        if command in ("/resume", "resume"):
            if self._paused_test_queue and not arg:
                await self.resume_testing()
            else:
                await self._handle_resume(arg)
            return True
        if command == "/help":
            self._present_structured(_help_table(), _help_markdown())
            return True
        if command == "/research":
            if self.scope_document is None:
                self.ui.write(Text("No target loaded. Please set up a target first.", style=palette.WARNING))
                return True
            if not self._agent_ready():
                return True
            if self.dispatcher is None:
                self.dispatcher = self._build_dispatcher()
            self._set_phase("research")
            self._refresh_status()
            research_ok = await self.run_research()
            self._set_phase("done" if research_ok else "research")
            self._refresh_status()
            return True
        if command == "/test":
            if self.scope_document is None:
                self.ui.write(Text("No target loaded. Please set up a target first.", style=palette.WARNING))
                return True
            if not self._agent_ready():
                return True
            if self.dispatcher is None:
                self.dispatcher = self._build_dispatcher()
            self._set_phase("testing")
            self._refresh_status()
            limit = None
            test_refs = None
            guidance = None
            if arg:
                _, _, all_tests = await self._testing_framework_catalog()
                limit, test_refs, guidance = await self.resolve_test_slice(arg, all_tests)
            await self.run_testing(limit=limit, test_refs=test_refs, guidance=guidance)
            if not self._paused_test_queue:
                self._set_phase("done")
            self._refresh_status()
            return True
        if command == "/rerun":
            if self.scope_document is None:
                self.ui.write(Text("No target loaded. Please set up a target first.", style=palette.WARNING))
                return True
            if not self._agent_ready():
                return True
            if self.dispatcher is None:
                self.dispatcher = self._build_dispatcher()
            self._set_phase("research")
            self._refresh_status()
            research_ok = await self.run_research()
            if research_ok:
                await self.run_testing()
            if not self._paused_test_queue:
                self._set_phase("done" if research_ok else "research")
            self._refresh_status()
            return True
        if command == "/compact":
            await self._handle_compact()
            return True
        if command in ("/report", "/export"):
            await self._handle_report(arg)
            return True
        if command == "/usage":
            self._present_structured(_usage_table(self.usage), _usage_markdown(self.usage))
            return True
        if command == "/calls":
            await self._handle_calls(arg)
            return True
        if command == "/sessions":
            await self._handle_sessions(arg)
            return True
        if command == "/status":
            await self.render_status()
            return True
        if command == "/scope":
            if self.scope_document is None:
                self.ui.write(Text("No engagement is loaded.", style="dim"))
            else:
                self._present_structured(_scope_panel(self.scope_document), _scope_markdown(self.scope_document))
            return True
        if command in ("/permissions", "/whitelist", "/rules"):
            await self._handle_permissions(arg)
            return True
        if command == "/policy":
            await self._handle_policy(arg)
            return True
        if command == "/mode":
            await self._handle_mode(arg)
            return True
        if command == "/model":
            await self._handle_model(arg)
            return True
        if command == "/thinking":
            await self._handle_thinking(arg)
            return True
        self.ui.write(Text(f"Unknown command: {command}. Type /help.", style=palette.WARNING))
        return True

    async def _handle_compact(self) -> None:
        """Manually compact conversation history when it grows large."""
        if not self._session_history:
            self.ui.write(Text("Session history is empty; nothing to compact.", style=palette.DIM), target="discuss")
            return

        self.ui.activity("compacting session history…")
        try:
            compacted, before_tokens, after_tokens = compact_history(
                self._session_history,
                scope_summary=self.scope_document.name if self.scope_document else None,
            )
            self._session_history = compacted
            self._soft_compact_warned = False
            reduction = max(0, before_tokens - after_tokens)
            self.ui.write(
                Text(
                    f"✓ Session context compacted: ~{before_tokens:,} tokens → ~{after_tokens:,} tokens (reduced by ~{reduction:,} tokens).",
                    style=palette.SUCCESS,
                ),
                target="discuss",
            )
            self._refresh_status()
        except Exception as exc:
            logger.exception("Manual compaction failed")
            self.ui.write(Text(_failure_message(exc, "Failed to compact session history; check logs."), style=palette.ERROR), target="discuss")
        finally:
            self.ui.activity(None)

    async def _handle_mode(self, arg: str) -> None:
        """Show or set the autonomy mode (interactive | auto)."""
        if not arg:
            self.ui.write(Text(f"Current mode: {self.mode}"))
            return
        m = arg.strip().lower()
        if m not in {"interactive", "auto"}:
            self.ui.write(Text("Use interactive or auto.", style=palette.WARNING))
            return
        self.mode = m
        self._refresh_status()

    def set_mode(self, mode: str) -> None:
        """Set the autonomy mode programmatically from the UI."""
        self.mode = mode
        self._refresh_status()

    def select_experience(self, experience: str) -> None:
        """Keep an explicit UI choice even while a session is being restored."""
        if experience not in {"professional", "learning"}:
            return
        self._experience_selected = experience
        self.experience = experience

    async def set_experience(self, experience: str) -> None:
        """Switch teaching presentation before the next agent decision."""
        self.select_experience(experience)
        if experience not in {"professional", "learning"}:
            return
        if self.dispatcher is not None:
            self.dispatcher.experience = experience
            await self.dispatcher.publish_state(experience=experience)
        if self._session_row_created:
            await self.repositories.sessions.set_workspace(self.session_id, experience=experience)
        self._refresh_status()

    async def set_permissions_preset(self, preset: str) -> None:
        """Set the permission preset programmatically from the UI."""
        await self._handle_permissions(preset)

    async def _sync_execution_policy(self, policy: DiscoveryPolicy) -> bool:
        """Update the active gateway or revoke running target work on mismatch."""
        if self.engagement is None:
            return True
        try:
            await self.execution.update_policy(str(self.engagement.id), policy)
            return True
        except (OSError, RuntimeError, ValueError):
            logger.exception("Could not apply the saved engagement policy to the active runtime")
            await self.execution.revoke_engagement(str(self.engagement.id))
            self.ui.write(Text("The policy was saved, but the active runtime could not apply it. Running target jobs were stopped.", style=palette.ERROR), target="discuss")
            return False

    async def _handle_permissions(self, arg: str) -> None:
        """Show or update the config-backed action permission mode."""
        policy = self.discovery_policy or load_global_policy()
        if not arg:
            rules = policy.permission_rules
            text = Text()
            text.append("Permission preset: ", style=palette.FOREGROUND)
            text.append(f"[{policy.permission_mode}]", style=palette.ACCENT)
            text.append(" · Mode: ", style=palette.MUTED)
            text.append(f"[{self.mode}]\n", style=palette.ACCENT)
            text.append("\nApproval rules are stored in engagement.yaml. In auto mode, only configured automatic HTTP methods and bounded DNS lookups run without individual review. Browser state changes and scripts ask unless an exact rule allows them.\n", style=palette.DIM)
            if rules:
                text.append(f"Configured action rules: {len(rules)}\n", style=palette.ACCENT)
            text.append(f"Configuration: {engagement_policy_path(self.engagement.id) if self.engagement else global_policy_path()}\n", style=palette.DIM)
            text.append(f"Policy version: {policy.fingerprint()}", style=palette.ACCENT)
            self.ui.write(Panel(text, title="Permissions", box=box.SIMPLE, border_style=palette.BORDER_SUBTLE))
            return
        preset = arg.strip().lower()
        if preset not in {"ask", "auto", "configured"}:
            self.ui.write(Text("Use ask, auto, or configured.", style=palette.WARNING))
            return
        proposed = policy.model_copy(update={"permission_mode": preset})
        if self.engagement is not None and hasattr(self.ui, "request_trusted_policy_decision"):
            decision = await self.ui.request_trusted_policy_decision(
                title="Review permission preset",
                message=f"Set this engagement's permission preset to {preset}?",
                current_fingerprint=policy.fingerprint(),
                proposed=proposed.model_dump(mode="json"),
            )
            if decision != "apply":
                return
        if self.engagement is not None:
            save_engagement_policy(self.engagement.id, proposed)
            self.discovery_policy = proposed
            self.permission_engine = PermissionEngine(proposed.permission_mode, proposed.permission_rules)
        else:
            save_global_policy(proposed)
            self.permission_engine = PermissionEngine(proposed.permission_mode, proposed.permission_rules)
        if self.dispatcher is not None:
            self.dispatcher.set_discovery_policy(proposed)
        if self.engagement is not None and not await self._sync_execution_policy(proposed):
            return
        self._refresh_status()

    async def _handle_policy(self, arg: str) -> None:
        """Inspect or propose a policy diff, applying only after explicit review."""
        request = arg.strip()
        update_global = request.lower().startswith("global ")
        if update_global:
            request = request[7:].strip()
        if not update_global and (self.engagement is None or self.discovery_policy is None):
            if request:
                self.ui.write(Text("Use `/policy global <change>` to edit the template before starting an engagement.", style=palette.WARNING), target="discuss")
                return
            policy = load_global_policy()
            self.ui.write_markdown(
                f"**Global policy {policy.fingerprint()}** — automatic methods: {', '.join(policy.automatic_methods)}; "
                f"review paths: {', '.join(policy.review_paths) or 'none'}; {policy.max_auto_requests} managed requests; "
                f"browser: {'on' if policy.browser_enabled else 'off'}; scripts: {'on' if policy.scripts_enabled else 'off'}. "
                f"Configuration: `{global_policy_path()}`. Use `/policy global edit` to review the YAML.", target="discuss",
            )
            return
        if not request:
            policy = load_global_policy() if update_global else self.discovery_policy
            policy_title = "Global" if update_global else "Engagement"
            self.ui.write_markdown(
                f"**{policy_title} policy {policy.fingerprint()}** — automatic methods: {', '.join(policy.automatic_methods)}; "
                f"review paths: {', '.join(policy.review_paths) or 'none'}; {policy.max_concurrency} concurrent request(s), "
                f"one every {policy.min_interval_seconds:g}s, {policy.max_auto_requests} managed requests, "
                f"{policy.max_response_bytes:,} bytes maximum response. "
                f"DNS lookup: {'on' if policy.automatic_dns_lookup else 'off'}; browser: {'on' if policy.browser_enabled else 'off'}; "
                f"scripts: {'on' if policy.scripts_enabled else 'off'}; permission mode: {policy.permission_mode}. "
                "Use `/policy <change>` for a reviewable engagement change, or `/policy global <change>` to update only the global template.",
                target="discuss",
            )
            return
        current = load_global_policy() if update_global else self.discovery_policy
        try:
            if request == "edit":
                proposed_text = await self.ui.edit_text(yaml.safe_dump(current.model_dump(mode="json"), sort_keys=False), ".yaml")
                proposed = DiscoveryPolicy.model_validate(yaml.safe_load(proposed_text))
                reason = "operator edited policy YAML"
            else:
                if not self.config.opencode_api_key:
                    self.ui.write(Text("Natural-language policy editing needs a configured model; use /policy edit for direct YAML review.", style=palette.WARNING), target="discuss")
                    return
                proposed, reason = await self._propose_policy_change(current, request)
        except (ValidationError, ValueError, yaml.YAMLError):
            self.ui.write(Text("That policy change exceeds the allowed safe discovery limits or contains invalid fields.", style=palette.ERROR), target="discuss")
            return

        before = yaml.safe_dump(current.model_dump(mode="json"), sort_keys=False).splitlines(keepends=True)
        after = yaml.safe_dump(proposed.model_dump(mode="json"), sort_keys=False).splitlines(keepends=True)
        diff = "".join(difflib.unified_diff(before, after, fromfile="current", tofile="proposed"))
        if not diff:
            self.ui.write(Text("No policy fields would change.", style=palette.DIM), target="discuss")
            return
        target_label = "global template" if update_global else "this engagement only"
        self.ui.write_markdown(f"**Proposed policy change ({target_label})** — {reason}\n\n```diff\n{diff}\n```", target="discuss")
        if hasattr(self.ui, "request_trusted_policy_decision"):
            choice = await self.ui.request_trusted_policy_decision(
                title="Review global policy" if update_global else "Review engagement policy",
                message="Apply this exact policy change to the global template?" if update_global else "Apply this exact policy change to the engagement?",
                current_fingerprint=current.fingerprint(),
                proposed=proposed.model_dump(mode="json"),
            )
        else:
            choice = await self._choose("Apply this exact policy diff?", [("apply", "Apply change"), ("cancel", "Cancel")], default="cancel")
        if choice != "apply":
            return
        if update_global:
            save_global_policy(proposed)
        else:
            save_engagement_policy(self.engagement.id, proposed)
            self.discovery_policy = proposed
            if self.dispatcher is not None:
                self.dispatcher.set_discovery_policy(proposed)
                await self.dispatcher.publish_state(policy_version=proposed.fingerprint())
            if not await self._sync_execution_policy(proposed):
                return
            await self.repositories.sessions.set_workspace(self.session_id, policy_version=proposed.fingerprint())
        await self.audit.append(
            engagement_id=self.engagement.id, event_type="discovery_policy_changed", session_id=self.session_id,
            payload={"target": target_label, "old_version": current.fingerprint(), "new_version": proposed.fingerprint(), "diff": diff},
        )
        self._refresh_status()
        self.ui.write(Text(f"Policy updated for {target_label}.", style=palette.SUCCESS), target="discuss")

    async def _propose_policy_change(self, current: DiscoveryPolicy, request: str, *, show_thinking: bool = True) -> tuple[DiscoveryPolicy, str]:
        """Use the shared, validated policy proposal path without saving changes."""
        if not self.config.opencode_api_key:
            raise ValueError("A configured model is needed for policy chat.")
        editor = build_agent(self.config.default_model, self.config.opencode_api_key, UNIFIED_SYSTEM_PROMPT + "\n\n" + load_prompt("policy_editor"), PolicyChangeProposal, deps_type=type(None))
        prompt = f"Current discovery policy:\n{yaml.safe_dump(current.model_dump(mode='json'), sort_keys=False)}\nOperator request: {request}"
        with llm_call_context(agent="policy_editor", purpose="propose discovery policy change"):
            result = await run_agent_streamed(editor, prompt, deps=None, settings=self._settings(), thinking=self.ui if show_thinking else None)
        await record_usage(self.repositories, self.session_id, result.usage)
        self.usage.record(result.usage)
        self.ui.set_status(usage=self.usage.summary())
        proposal: PolicyChangeProposal = result.output
        changes = proposal.model_dump(exclude_none=True, exclude={"reason"})
        proposed = DiscoveryPolicy.model_validate({**current.model_dump(), **changes})
        return proposed, proposal.reason

    async def propose_policy_edit(self, source: str, request: str) -> tuple[str, str, str]:
        """Suggest a draft YAML edit for the desktop policy dialog without applying it."""
        if self.engagement is None or self.discovery_policy is None or not request.strip():
            raise ValueError("An active engagement and a policy request are required.")
        current = DiscoveryPolicy.model_validate(yaml.safe_load(source))
        proposed, reason = await self._propose_policy_change(current, request.strip(), show_thinking=False)
        before = yaml.safe_dump(current.model_dump(mode="json"), sort_keys=False)
        after = yaml.safe_dump(proposed.model_dump(mode="json"), sort_keys=False)
        diff = "".join(difflib.unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True), fromfile="draft", tofile="suggested"))
        return after, reason, diff

    async def _handle_report(self, arg: str) -> None:
        """Generate and save a comprehensive Markdown penetration test report / debrief to disk."""
        if self.scope_document is None:
            self.ui.write(Text("No engagement is loaded to generate a report from.", style=palette.WARNING))
            return

        target_path_str = arg.strip()
        if target_path_str:
            report_path = Path(target_path_str).expanduser().resolve()
            report_path.parent.mkdir(parents=True, exist_ok=True)
        else:
            report_path = ensure_session_dir(self.session_id) / "report.md"

        findings = await self.repositories.findings.list_for_session(self.session_id)
        outcomes = {row.test_ref: row for row in await self.repositories.test_outcomes.list_for_session(self.session_id)}
        coverage_rows = await self._coverage_rows(outcomes=outcomes)
        obs = await self._research_observations()
        eng_name = self.engagement.name if self.engagement else self.scope_document.name
        now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

        counts = Counter(row["status"] for row in coverage_rows)
        testing_recorded = bool(outcomes or findings)
        if not testing_recorded:
            evidence = await self.repositories.evidence.list_for_session(self.session_id)
            testing_recorded = any(record.meta_json.get("phase") == "testing" for record in evidence)
        finished = sum(counts[status] for status in FINISHED_TEST_OUTCOMES)
        if not testing_recorded:
            testing_summary = "No testing was recorded for this session."
        elif coverage_rows and finished == len(coverage_rows):
            testing_summary = "Testing was completed for the selected framework tiers."
        else:
            testing_summary = "Testing coverage is incomplete for the selected framework tiers."

        lines: list[str] = [
            f"# Penetration Testing Report & Executive Debrief — {eng_name}",
            "",
            f"**Generated**: {now_utc}  ",
            f"**Session ID**: `{self.session_id}`  ",
            f"**Environment Criticality**: `{self.scope_document.default_criticality.upper()}`  ",
            "",
            "---",
            "",
            "## 1. Executive Summary & Scope",
            "",
            testing_summary,
            "",
            "### Authorized In-Scope Targets",
            "",
            "| Kind | Target | Criticality |",
            "|---|---|---|",
        ]

        for entry in self.scope_document.allowed_entries():
            lines.append(f"| `{entry.kind}` | `{entry.value}` | `{entry.criticality}` |")

        if self.scope_document.excluded_entries():
            lines.extend(["", "### Explicit Exclusions", ""])
            for entry in self.scope_document.excluded_entries():
                lines.append(f"- `{entry.kind}`: `{entry.value}` (Excluded)")

        lines.extend([
            "",
            "---",
            "",
            "## 2. Infrastructure Topography & Reconnaissance Profile",
            "",
        ])

        if obs:
            lines.append("### Key Reconnaissance Observations")
            lines.append("")
            for item in obs:
                lines.append(f"- {item.strip()}")
            lines.append("")
        else:
            lines.append("No separate reconnaissance observations were recorded in this session.\n")

        lines.extend([
            "---",
            "",
            "## 3. Security Testing Matrix & Framework Coverage",
            "",
            f"- **Framework tests in scope**: `{len(coverage_rows)}`",
            f"- **Clean / Passed**: `{counts['pass']}`",
            f"- **Confirmed finding**: `{counts['fail']}`",
            f"- **Not applicable**: `{counts['na']}`",
            f"- **Unresolved / pending**: `{counts['pending']}`",
            f"- **Operator skipped**: `{counts['skipped']}`",
            f"- **Blocked by controls**: `{counts['blocked']}`",
            f"- **Technical errors**: `{counts['error']}`",
            "",
        ])

        if coverage_rows:
            lines.extend([
                "### Detailed Framework Test Outcomes",
                "",
                "| Test Reference | Status | Evidence | Technical Notes |",
                "|---|---|---|---|",
            ])
            for row in coverage_rows:
                notes_clean = (row["notes"] or "").replace("|", "\\|").replace("\n", " ")
                evidence_label = f"#{row['evidence_id']}" if row["evidence_id"] is not None else "—"
                lines.append(f"| `{row['ref']}` | `{row['status']}` | {evidence_label} | {notes_clean} |")
            lines.append("")

        lines.extend([
            "---",
            "",
            f"## 4. Confirmed Vulnerability Findings ({len(findings)})",
            "",
        ])

        if findings:
            for f in findings:
                sev_str = str(f.severity or "info").upper()
                evidence_labels = ", ".join(f"`#{evidence_id}`" for evidence_id in f.evidence_ids)
                lines.extend([
                    f"### [{sev_str}] {f.title}",
                    "",
                    f"- **Target**: `{f.target}`",
                    f"- **Severity**: **{sev_str}**",
                    f"- **Evidence IDs**: {evidence_labels or 'None recorded'}",
                    "",
                    "#### Technical Description & Proof",
                    f"{f.description}",
                    "",
                    "#### Impact",
                    f"{f.impact}",
                    "",
                ])
                if f.remediation:
                    lines.extend([
                        "#### Root-Cause Remediation",
                        f"{f.remediation}",
                        "",
                    ])
                lines.append("---")
                lines.append("")
        else:
            lines.append("No confirmed findings were recorded for this session.\n")

        lines.extend([
            "## 5. Epistemic Classification & Strategic Recommendations",
            "",
            "- **Evidence**: Confirmed findings cite evidence. Pending, skipped, blocked, and error rows remain separate; an empty evidence cell means no capture is linked to that outcome.",
            "- **Hypotheses & Next Steps**: Unverified surfaces and deferred framework categories should be scheduled for future test passes or verified with provisioned role credentials.",
            "",
        ])

        report_content = "\n".join(lines)
        with open(report_path, "w", encoding="utf-8") as f_out:
            f_out.write(report_content)
        secure_file(report_path)

        success_text = Text()
        success_text.append("✔ Penetration test report successfully generated and saved:\n", style=palette.SUCCESS)
        success_text.append(f"{report_path}\n", style=palette.ACCENT)
        self.ui.write(Panel(success_text, title="Report Saved", border_style=palette.BORDER_SUBTLE))

    async def _handle_calls(self, arg: str) -> None:
        """Show the most recent audited LLM calls for this session."""
        limit = 20
        if arg.strip().isdigit():
            limit = max(1, min(200, int(arg.strip())))
        rows = await self.repositories.llm_calls.list_for_session(self.session_id, limit=limit)
        if not rows:
            self.ui.write(Text("No LLM calls recorded for this session yet.", style=palette.DIM))
            return
        headers = ["Time", "Agent", "Purpose", "Model", "Status", "In", "Out", "Cache", "ms"]
        call_rows = [
            [
                row.started_at.strftime("%H:%M:%S"),
                row.agent,
                row.purpose or "-",
                row.model,
                row.status,
                str(row.input_tokens or 0),
                str(row.output_tokens or 0),
                str(row.cache_read_tokens or 0),
                str(row.duration_ms or 0),
            ]
            for row in rows
        ]
        table = Table(title=f"LLM calls (last {len(rows)})", box=box.SIMPLE, expand=True)
        for header, index in zip(headers, range(len(headers)), strict=True):
            table.add_column(header, justify="right" if index >= 5 else "left")
        for call_row in call_rows:
            table.add_row(*call_row)
        self._present_structured(
            table,
            f"### LLM calls (last {len(rows)})\n\n" + _md_table(headers, call_rows, right=frozenset(range(5, 9))),
        )

    async def _handle_sessions(self, arg: str) -> None:
        """List recent sessions, newest first."""
        limit = 20
        if arg.strip().isdigit():
            limit = max(1, min(100, int(arg.strip())))
        rows = await self.repositories.sessions.list_recent(limit=limit)
        if not rows:
            self.ui.write(Text("No past sessions found.", style=palette.DIM))
            return
        table = Table(title=f"Sessions (last {len(rows)})", box=box.SIMPLE, expand=True)
        table.add_column("#", justify="right")
        table.add_column("Session")
        table.add_column("Engagement")
        table.add_column("Model")
        table.add_column("Started")
        table.add_column("Last seen")
        table.add_column("Status")
        for index, (session, name) in enumerate(rows, start=1):
            marker = " *" if session.id == self.session_id else ""
            table.add_row(
                str(index),
                session.id + marker,
                name or "(onboarding)",
                session.model,
                session.started_at.strftime("%m-%d %H:%M"),
                session.last_seen_at.strftime("%m-%d %H:%M"),
                session.status,
            )
        self.ui.write(table)
        self.ui.write(Text("Resume with /resume (picker) or /resume <session id> (* is current).", style=palette.DIM))

    async def _handle_resume(self, arg: str) -> None:
        """Resume a prior session: open a scrollable picker, or accept an id."""
        arg = arg.strip()
        target = None
        if arg:
            if arg.isdigit():
                rows = await self.repositories.sessions.list_recent(limit=100)
                index = int(arg) - 1
                if 0 <= index < len(rows):
                    target = rows[index][0]
            else:
                target = await self.repositories.sessions.get(arg)
        else:
            rows = await self.repositories.sessions.list_recent(limit=200)
            if not rows:
                self.ui.write(Text("No past sessions found.", style=palette.DIM))
                return
            options = [(session.id, _session_label(session, name)) for session, name in rows]
            selected = await self.ui.select_list("Resume a session", options)
            if selected:
                target = await self.repositories.sessions.get(selected)
        if target is None and arg:
            from app.config import dylen_home
            for base_dir in [dylen_home() / "sessions", Path.home() / ".dylen" / "sessions"]:
                candidate = base_dir / arg
                if candidate.exists() and candidate.is_dir():
                    try:
                        await self.repositories.sessions.create(
                            session_id=arg,
                            model=self.config.default_model,
                            thinking_level=self.config.thinking_level,
                            experience=self.experience,
                        )
                        target = await self.repositories.sessions.get(arg)
                        break
                    except Exception:
                        pass
        if target is None:
            if arg and arg.startswith("ses_"):
                self.ui.write(Text(f"Starting new session {arg}…", style=palette.ACCENT))
                raise ResumeRequest(arg)
            self.ui.write(Text("No such session. Run /resume to pick one.", style=palette.WARNING))
            return
        if target.engagement_id is None:
            # If engagement_id is None but it's a disk session with files, we can still switch to it
            self.ui.write(Text(f"Resuming session {target.id}…", style=palette.ACCENT))
            raise ResumeRequest(target.id)
        self.ui.write(Text(f"Resuming session {target.id}…", style=palette.ACCENT))
        raise ResumeRequest(target.id)

    async def _handle_model(self, arg: str) -> None:
        """Pick a model from a dialog (then a thinking level), or set one directly."""
        if arg:
            await self._apply_model(arg)
            return
        options = [
            (info.id, f"{info.id}  ·  {info.wire}  ·  {info.retention}  ·  {info.description}")
            for info in MODEL_CATALOG.values()
        ]
        choice = await self._choose("Select a model", options, default=self.config.default_model)
        if await self._apply_model(choice):
            await self._handle_thinking("")

    async def _handle_thinking(self, arg: str) -> None:
        """Pick or set the thinking level."""
        if arg:
            await self._apply_thinking(arg)
            return
        options = [(level, level) for level in THINKING_LEVELS]
        choice = await self._choose("Thinking level", options, default=self.config.thinking_level)
        await self._apply_thinking(choice)

    async def _apply_model(self, model_id: str) -> bool:
        """Resolve and persist a model choice; return True on success."""
        try:
            canonical = resolve_model_id(model_id)
        except DylenError as exc:
            self.ui.write(Text(str(exc), style=palette.WARNING))
            return False
        self.config.default_model = canonical
        self._runtime_config.default_model = canonical
        self._cached_discuss_agent = None
        await self.repositories.sessions.set_model_preferences(self.session_id, model=canonical)
        self._refresh_status()
        self._save_config()
        return True

    async def _apply_thinking(self, level: str) -> None:
        """Persist a thinking level if valid."""
        normalized = level.strip().lower()
        if normalized not in THINKING_LEVELS:
            self.ui.write(Text(f"Use one of: {', '.join(THINKING_LEVELS)}", style=palette.WARNING))
            return
        self.config.thinking_level = normalized
        await self.repositories.sessions.set_model_preferences(self.session_id, thinking_level=normalized)
        self._refresh_status()

    def _save_config(self) -> None:
        """Persist non-secret settings, reporting a failure without crashing."""
        try:
            save_config(self._runtime_config)
        except OSError:
            logger.exception("Failed to persist config")
            self.ui.write(Text("Saved for this run, but config.toml could not be written.", style=palette.WARNING))

    def _uses_markdown_tables(self) -> bool:
        """Return whether this UI renders structured commands as GFM tables."""
        return bool(getattr(self.ui, "markdown_tables", False))

    def _present_structured(self, renderable: object, markdown: str, *, target: str = "discuss") -> None:
        """Write a Rich renderable, or GFM when the Desktop UI is attached."""
        if self._uses_markdown_tables():
            self.ui.write_markdown(markdown, target=target)
            return
        self.ui.write(renderable, target=target)

    async def render_status(self) -> None:
        """Show coverage, scope counts, findings, and phase."""
        coverage = await self.repositories.coverage.list_for_session(self.session_id)
        actions = await self.repositories.actions.summary_for_session(self.session_id)
        scope = await self.repositories.scope_decisions.summary_for_session(self.session_id)
        findings = await self.repositories.findings.list_for_session(self.session_id)

        await self._render_matrix()
        headers = ["Status", "Target", "Phase", "Reason"]
        coverage_rows = [
            [record.status, record.target, record.phase, record.reason[:80]]
            for record in coverage
        ] or [["(none)", "-", "-", "-"]]
        table = Table(title="Coverage", box=box.SIMPLE, expand=True)
        for header in headers:
            table.add_column(header)
        for coverage_row in coverage_rows:
            table.add_row(*(str(cell) for cell in coverage_row))
        self._present_structured(table, "### Coverage\n\n" + _md_table(headers, coverage_rows))
        summary = (
            f"phase {self.phase} · findings {len(findings)} · scope allow/deny "
            f"{scope.get('allow', 0)}/{scope.get('deny', 0)} · actions "
            f"{', '.join(f'{key}={value}' for key, value in sorted(actions.items())) or 'none'}"
        )
        if self._uses_markdown_tables():
            self.ui.write_markdown(_md_cell(summary))
        else:
            self.ui.write(Text(summary, style="dim"))
        self._refresh_status(len(findings))

    async def _render_matrix(self) -> None:
        """Render the framework test matrix: per-section pass/fail/N-A status."""
        framework, version, catalog = await self._testing_framework_catalog()
        if not catalog:
            return
        outcomes = {
            row.test_ref: row.status
            for row in await self.repositories.test_outcomes.list_for_session(self.session_id)
        }
        statuses = ("pass", "fail", "na", "skipped", "blocked", "error", "pending")
        sections: list[str] = []
        section_labels: dict[str, str] = {}
        counts: dict[str, dict[str, int]] = {}
        for test in catalog:
            sec_key = test.category_code or test.category
            if sec_key not in sections:
                sections.append(sec_key)
                code_short = sec_key.replace("WSTG-", "")
                cat_name = test.category.replace(" Testing", "").replace("Testing for ", "").replace(" Management Management", " Management")
                section_labels[sec_key] = f"{code_short} · {cat_name}"
            bucket = counts.setdefault(sec_key, {name: 0 for name in statuses})
            bucket[outcomes.get(test.test_ref, "pending")] += 1

        headers = ["Section", *[name.capitalize() for name in statuses]]
        matrix_rows = [
            [section_labels[sec], *[counts[sec][name] for name in statuses]]
            for sec in sections
        ]
        matrix_rows.append(["Total", *[sum(counts[sec][name] for sec in sections) for name in statuses]])
        table = Table(
            title=f"Framework matrix — {framework} v{version}",
            box=box.SIMPLE,
            expand=True,
            border_style=palette.BORDER_SUBTLE,
            header_style=palette.ACCENT,
        )
        table.add_column("Section", style=palette.FOREGROUND)
        for name in statuses:
            table.add_column(name.capitalize(), justify="right")
        for index, matrix_row in enumerate(matrix_rows):
            cells = [str(cell) for cell in matrix_row]
            if index == len(matrix_rows) - 1:
                table.add_row(*cells, style=palette.FOREGROUND)
            else:
                table.add_row(*cells)
        self._present_structured(
            table,
            f"### Framework matrix — {_md_cell(framework)} v{_md_cell(version)}\n\n"
            + _md_table(headers, matrix_rows, right=frozenset(range(1, len(headers)))),
        )

    # -- helpers -------------------------------------------------------------

    def _agent_ready(self) -> bool:
        if not self.config.opencode_api_key:
            self.ui.write(Text(MISSING_KEY_MESSAGE, style=palette.WARNING))
            return False
        return self.engagement is not None

    async def _drive_terminal(self, observation: Observation) -> Observation:
        """Continue only the currently approved research terminal job."""
        if self.dispatcher is None:
            return observation
        with llm_call_context(agent="executor", purpose="approved terminal continuation"):
            return await drive_terminal_job(agent=build_executor_agent(self.config.default_model, self.config.opencode_api_key), deps=self._deps(), settings=self._settings(), dispatcher=self.dispatcher, ui=self.ui, observation=observation, phase="research", usage_tracker=self.usage)

    def _deps(self) -> AgentDeps:
        if self.engagement is None or self.scope_gate is None:
            raise EngagementError("No engagement is loaded.")
        return AgentDeps(
            engagement=self.engagement,
            session_id=self.session_id,
            scope_gate=self.scope_gate,
            permission_engine=self.permission_engine,
            repositories=self.repositories,
            config=self.config,
        )

    def _settings(self):
        return build_request_settings(
            self.config.default_model,
            session_id=self.session_id,
            level=self.config.thinking_level,
            retention=self.config.cache_retention,
        )

    async def _run_agent(self, coro):
        """Run a planner with cancellation before a partial plan can be saved."""
        task = asyncio.create_task(coro)
        self.ui.set_execution_state("running")
        try:
            while not task.done() and not self.ui.is_stop_requested():
                await asyncio.wait({task}, timeout=0.2)
            stopped = self.ui.is_stop_requested()
            if stopped and (not task.done() or task.cancelled() or task.exception() is not None):
                self.ui.clear_stop_request()
                raise QuitRun
            plan, usage, messages = task.result()
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.ui.end_thinking()
            self.ui.set_execution_state("idle")
        await record_usage(self.repositories, self.session_id, usage)
        self.usage.record(usage)
        if stopped or self.ui.is_stop_requested():
            self.ui.clear_stop_request()
            self.ui.set_status(usage=self.usage.summary())
            raise QuitRun
        self._session_history = sanitize_history(messages) or []
        self._refresh_status()
        return plan

    @staticmethod
    def _carry_research_step_state(step_rows: list[dict], previous_steps: list[PlanStepRow]) -> list[dict]:
        """Carry unchanged research-step outcomes into a new plan version."""
        available: dict[str, list[dict]] = {}

        def signature(action_json: dict) -> str:
            """Compare execution content while allowing descriptive purpose text to change."""
            action = {key: value for key, value in action_json.items() if key != "purpose"}
            return json.dumps(action, sort_keys=True, separators=(",", ":"), ensure_ascii=False)

        for step in step_rows:
            available.setdefault(signature(step["action_json"]), []).append(step)
        for previous in previous_steps:
            matches = available.get(signature(previous.action_json), [])
            if matches:
                current = matches.pop(0)
                current["status"] = previous.status
                current["result_summary"] = previous.result_summary
            elif previous.status == "done":
                raise ValueError("Completed research steps cannot be removed or changed in a new plan version.")
        return step_rows

    async def _persist_plan_draft(self, plan: Plan, *, kind: str, source: str = "model", previous_plan: PlanRow | None = None) -> PlanRow:
        """Persist a newly generated plan as draft with its initial steps."""
        steps = shell_step_rows(plan) if isinstance(plan, ResearchPlan) else None
        if steps is not None and previous_plan is not None:
            steps = self._carry_research_step_state(steps, await self.repositories.plans.steps(previous_plan.id))
        version = await self.repositories.plans.next_version(self.session_id, kind)
        plan_row = await self.repositories.plans.create(
            session_id=self.session_id,
            kind=kind,
            version=version,
            body=plan.model_dump(mode="json"),
            source=source,
            status="draft",
        )
        if steps is not None:
            await self.repositories.plans.add_steps(plan_row.id, steps)
        self._write_plan_file(plan, kind=kind, version=version)
        return plan_row

    async def _approve_plan(self, plan_id: int, plan: Plan, *, kind: str) -> None:
        """Mark a plan approved, update any edits made during review, and record approval."""
        plan_row = await self.repositories.plans.get(plan_id)
        if plan_row is None:
            raise EngagementError("The plan could not be loaded for approval.")
        steps = shell_step_rows(plan) if isinstance(plan, ResearchPlan) else None
        if steps is not None:
            previous_steps = await self.repositories.plans.steps(plan_id)
            try:
                steps = self._carry_research_step_state(steps, previous_steps)
            except ValueError as exc:
                raise EngagementError("Completed research steps cannot be removed or changed; preserve them and edit only unfinished work.") from exc
        await self.repositories.plans.update_body_and_steps(
            plan_id, plan.model_dump(mode="json"), steps=steps
        )
        self._write_plan_file(plan, kind=kind, version=plan_row.version)
        await self.repositories.plans.set_status(plan_id, "approved", approved_at=datetime.now(timezone.utc))
        await self._record_plan_decision(kind=kind, decision="approved", plan_id=plan_id)

    def _write_plan_file(self, plan: Plan, *, kind: str, version: int) -> str:
        """Save the validated plan beside the engagement's other working files."""
        if self.engagement is None:
            raise EngagementError("An engagement is required to save a plan file.")
        name = f"{kind}-plan-v{version}-{self.session_id[:8]}.yaml"
        try:
            write_workspace_file(self.engagement.id, name, plan_to_yaml(plan))
        except (OSError, UnicodeError, ValueError) as exc:
            logger.exception("Could not save %s plan version %s to the engagement workspace", kind, version)
            raise EngagementError("The plan remains in session history, but its Files copy could not be saved.") from exc
        return name

    async def save_plan_from_files(self, name: str, content: str) -> str:
        """Validate a Files-view plan edit and save it as a new draft version."""
        match = re.fullmatch(r"(research|testing)-plan-v([1-9][0-9]*)-([A-Za-z0-9_-]{8})\.yaml", name)
        if match is None or match.group(3) != self.session_id[:8]:
            raise ValueError("Only the active session's current plan file can be edited.")
        kind, version_text, _ = match.groups()
        version = int(version_text)
        latest = await self.repositories.plans.latest(self.session_id, kind)
        if latest is None or latest.version != version:
            raise ValueError("Older plan versions are retained as history and cannot be overwritten.")
        existing = await self.repositories.plans.get_version(self.session_id, kind, version)
        if existing is None:
            raise ValueError("The plan version is not available in this session.")
        model_cls = ResearchPlan if kind == "research" else TestingPlan
        try:
            plan = plan_from_yaml(content, model_cls)
        except (ValidationError, ValueError, yaml.YAMLError) as exc:
            raise ValueError("The plan YAML is invalid; correct it before saving.") from exc
        saved = await self._persist_plan_draft(plan, kind=kind, source="operator", previous_plan=existing)
        await self.audit.append(
            engagement_id=self.engagement.id,
            event_type="plan_file_edited",
            session_id=self.session_id,
            payload={"kind": kind, "source_version": version, "new_version": saved.version},
        )
        return f"{kind}-plan-v{saved.version}-{self.session_id[:8]}.yaml"

    async def _reject_plan(self, plan_id: int, *, kind: str) -> None:
        """Mark a plan rejected and record the decision."""
        await self.repositories.plans.set_status(plan_id, "rejected")
        await self._record_plan_decision(kind=kind, decision="rejected", plan_id=plan_id)

    async def _persist_plan(self, plan: Plan, *, kind: str) -> PlanRow:
        """Persist an approved plan directly."""
        plan_row = await self._persist_plan_draft(plan, kind=kind)
        await self._approve_plan(plan_row.id, plan, kind=kind)
        return plan_row

    async def _post_research_debrief_and_prompt(self) -> None:
        """Present reconnaissance debrief synthesized by the Lead Security Specialist and prompt how to proceed with testing."""
        self.ui.write(Text.assemble(("✦ ", palette.ACCENT), ("Reconnaissance complete.", palette.FOREGROUND)), target="discuss")
        obs = await self._research_observations()
        if obs:
            if self._cached_discuss_agent is None:
                self._cached_discuss_agent = build_discuss_agent(self.config.default_model, self.config.opencode_api_key)

            context = render_discuss_context(
                entries=self.scope_document.allowed_entries() if self.scope_document else [],
                default_criticality=self.scope_document.default_criticality if self.scope_document else "medium",
                phase="research",
                observations=obs,
                findings_count=0,
                tests_summary=None,
                investigation_state=self.investigation_state,
                experience=self.experience,
            )
            debrief_prompt = (
                f"{context}\n\n"
                "Summarize reconnaissance in at most five short bullets: evidence-linked observed facts, "
                "unverified leads, what remains unknown, and the next evidence-driven WSTG area. "
                "Cite evidence IDs when supplied. Do not infer reachability from robots entries or file contents from listings."
            )

            self.ui.activity("synthesizing reconnaissance debrief…")
            try:
                with llm_call_context(agent="discuss", purpose="reconnaissance debrief"):
                    result = await run_agent_streamed(
                        self._cached_discuss_agent,
                        debrief_prompt,
                        deps=None,
                        settings=self._settings(),
                        message_history=self._session_history,
                        thinking=self.ui,
                    )
                self._session_history = sanitize_history(result.all_messages()) or []
                self.usage.record(result.usage)
                await record_usage(self.repositories, self.session_id, result.usage)
                self._refresh_status()
                turn: DiscussTurnOutput = result.output
                if turn.say:
                    self.ui.write_markdown(turn.say, target="discuss")
            except Exception:
                logger.exception("Failed to generate dynamic reconnaissance debrief; providing fallback summary")
                fallback_md = ["### 🔎 Reconnaissance Summary\n"]
                for item in obs:
                    lines = item.strip().split("\n", 1)
                    title = lines[0].strip("[]")
                    fallback_md.append(f"- **{title}**: Observation recorded.")
                self.ui.write_markdown("\n".join(fallback_md), target="discuss")
            finally:
                self.ui.activity(None)

        choice = await self._choose(
            "How would you like to proceed with testing?",
            [
                ("plan", "Proceed to Test Planning (Generate full WSTG plan)"),
                ("slice", "Targeted Slice / Custom Focus (e.g. 'authentication only', 'IDOR')"),
                ("discuss", "Hold & Discuss with Mentor (ask questions or explore)"),
            ],
            default="plan",
        )
        if choice == "plan":
            await self.run_testing()
        elif choice == "slice":
            user_req = (await self.ui.ask(
                "What would you like to test?",
                placeholder="e.g. 'do IDOR only', 'authentication and login', '5 tests'",
            )).strip()
            _, _, all_tests = await self._testing_framework_catalog()
            limit, test_refs, custom_guidance = await self.resolve_test_slice(user_req, all_tests)
            await self.run_testing(limit=limit, test_refs=test_refs, guidance=custom_guidance)
        elif choice == "discuss":
            self.ui.write(
                Text("Holding in Discuss. Type your questions or describe what you'd like to test next.", style=palette.ACCENT),
                target="discuss",
            )

    async def _record_plan_decision(self, *, kind: str, decision: str, plan_id: int | None = None) -> None:
        await self.repositories.approvals.add(
            session_id=self.session_id,
            subject_kind="plan",
            subject_id=str(plan_id) if plan_id is not None else None,
            prompt=f"{kind} plan",
            options=["approve", "edit", "reject", "quit"],
            decision=decision,
        )

    def _set_phase(self, phase: str) -> None:
        self.phase = phase
        self.ui.set_status(phase=phase)

    def _refresh_status(self, findings: int | None = None, coverage: list | None = None) -> None:
        parts: list[str] = []
        if coverage is not None:
            counts: dict[str, int] = {}
            for record in coverage:
                counts[record.status] = counts.get(record.status, 0) + 1
            tested = counts.get("tested_clean", 0) + counts.get("tested_finding", 0)
            parts.append(f"cov {tested} tested · {counts.get('tested_finding', 0)} findings")
        self.ui.set_status(
            model=self.config.default_model,
            permissions=self.permission_engine.preset,
            mode=self.mode,
            experience=self.experience,
            now=self.investigation_state,
            policy_version=self.discovery_policy.fingerprint() if self.discovery_policy else None,
            usage=self.usage.summary(),
            coverage=parts[0] if parts else "cov —",
        )


# -- Rich renderables --------------------------------------------------------


def _format_test_outcomes(counts: Counter[str], total: int) -> str:
    """Describe coverage using the same outcome categories across summaries."""
    finished = sum(counts[status] for status in FINISHED_TEST_OUTCOMES)
    pending = counts["pending"] + total - counts.total()
    return (
        f"{finished}/{total} checks finished ({counts['na']} not applicable, {counts['fail']} with findings) · "
        f"{counts['blocked']} blocked · {counts['error']} ended in error · {counts['skipped']} skipped · {pending} pending"
    )


def _format_step_command(step: PlanStep) -> str:
    """Format the executable command or action description for a plan step."""
    if step.command:
        return step.command
    if step.action is not None:
        action = step.action
        if isinstance(action, ShellAction):
            return action.command
        if isinstance(action, HttpAction):
            return f"{action.method} {action.url}"
        if isinstance(action, BrowserAction):
            parts = [f"browser {action.operation}"]
            if action.url:
                parts.append(action.url)
            if action.selector:
                parts.append(f'"{action.selector}"')
            if action.value:
                parts.append(f'"{action.value}"')
            return " ".join(parts)
        if isinstance(action, ReadEvidenceAction):
            return f"read_evidence {action.evidence_id}"
        if isinstance(action, ReadSkillAction):
            return f"read_skill {action.skill_name}"
        if isinstance(action, ReadFileAction):
            return f"read_file {action.name}"
        if isinstance(action, WriteFileAction):
            return f"write_file {action.name}"
        if isinstance(action, RunScriptAction):
            return f"run_script {action.name}"
        return getattr(action, "purpose", action.kind)
    if step.http_url:
        return f"{step.http_method} {step.http_url}"
    if step.target and step.target.startswith(("http://", "https://")):
        return f"{step.http_method} {step.target}"
    return f"inspect {step.target or 'target'}"


def _step_tool_name(step: PlanStep) -> str:
    """Return the primary tool name for a plan step."""
    if step.command:
        return step.command.split()[0]
    if step.action is not None:
        if isinstance(step.action, ShellAction):
            return step.action.command.split()[0] if step.action.command else "shell"
        return step.action.kind
    if step.http_url or (step.target and step.target.startswith(("http://", "https://"))):
        return "http"
    return "inspect"


def _plan_document(plan: Plan, catalog: Sequence[FrameworkTest] | None = None) -> str:
    """Render a plan as a beautifully formatted Markdown document for operator review."""
    kind = "Research" if isinstance(plan, ResearchPlan) else "Testing"
    lines = [
        f"# {plan.title}",
        "",
        "> [!NOTE]",
        f"> **{kind} Plan Summary:** {plan.summary}",
        "",
        "## Executive Summary & Objective",
        f"> {plan.objective}",
        "",
        "## Methodology & Background",
        plan.methodology or plan.background,
        "",
        "---",
        "",
    ]
    if isinstance(plan, TestingPlan):
        framework_label = f"{plan.framework} v{plan.framework_version}"
        if plan.framework.upper() == "WSTG":
            framework_label = f"OWASP Web Security Testing Guide ({plan.framework} v{plan.framework_version})"

        lines += [
            "## Testing Framework & Category Coverage",
            "",
            f"This plan commits to testing against **{framework_label}**.",
            "",
        ]
        if plan.priority_refs:
            lines += [
                "### Initial Priorities",
                "",
                "These references guide the investigation order; they do not reduce framework coverage.",
                "",
                ", ".join(f"`{ref}`" for ref in plan.priority_refs),
                "",
            ]
        if plan.application_hypotheses:
            lines += ["### Application Hypotheses", ""]
            lines.extend(f"- {hypothesis}" for hypothesis in plan.application_hypotheses)
            lines.append("")
        if catalog:
            category_counts: dict[tuple[str, str, str], int] = {}
            for test in catalog:
                key = (test.framework, test.category_code, test.category)
                category_counts[key] = category_counts.get(key, 0) + 1

            lines += [
                "| Framework | Code | Category | Test Items |",
                "|:---|:---|:---|:---|",
            ]
            total_items = 0
            for (fw, code, cat_name), count in category_counts.items():
                fw_name = f"{fw} v{plan.framework_version}" if fw == plan.framework else fw
                lines.append(f"| {fw_name} | `{code}` | {cat_name} | {count} |")
                total_items += count

            lines += [
                f"| **Total** | | | **{total_items}** |",
                "",
                "> [!IMPORTANT]",
                "> Every applicable test item is resolved with concrete observations and linked evidence (pass / fail / na / skipped / blocked / error).",
                "",
                "---",
                "",
                f"### Framework Test Inventory ({len(catalog)} items)",
                "",
                "| Ref | Category | Test Title |",
                "|:---|:---|:---|",
            ]
            for test in catalog:
                lines.append(f"| `{test.test_ref}` | {test.category} | {test.title} |")
            lines += [
                "",
                "---",
                "",
            ]
        else:
            lines += [
                f"- **Framework:** {framework_label}",
                "",
                "> [!IMPORTANT]",
                "> Every applicable test item is resolved with concrete observations and linked evidence.",
                "",
                "---",
                "",
            ]
    else:
        lines += [
            "## Planned Steps Index",
            "",
            "| # | Step Title | Target | Command Tool |",
            "|:---|:---|:---|:---|",
        ]
        for step in sorted(plan.steps, key=lambda item: item.ordinal):
            cmd_tool = _step_tool_name(step)
            lines.append(f"| **{step.ordinal}** | {step.title} | `{step.target or 'scope target'}` | `{cmd_tool}` |")
        lines += [
            "",
            "---",
            "",
            "## Detailed Step Execution Plan",
            "",
        ]
        for step in sorted(plan.steps, key=lambda item: item.ordinal):
            lines.append(f"### {step.ordinal}. {step.title}")
            lines.append(f"**Purpose:** {step.purpose}")
            if step.target:
                lines.append(f"**Target:** `{step.target}`")
            if step.expected_info:
                lines.append(f"**Expected Finding / Info:** {step.expected_info}")
            if step.refs:
                lines.append(f"**References:** {', '.join(step.refs)}")
            lines.append("")
            lines.append("```bash")
            lines.append(_format_step_command(step))
            lines.append("```")
            lines.append("")
            lines.append("---")
            lines.append("")

    lines += [
        "## Boundaries & Constraints",
        "",
        "**Assumptions:**",
        _bullet_list(plan.assumptions),
        "",
        "**Out of Scope:**",
        _bullet_list(plan.out_of_scope),
        "",
        "## References",
        "",
    ]
    for ref in plan.references:
        lines.append(f"- {ref.label}" + (f" — [{ref.url}]({ref.url})" if ref.url else ""))
    if not plan.references:
        lines.append("- None cited.")
    return "\n".join(lines)


def _bullet_list(items: list[str]) -> str:
    """Render a list as Markdown bullets, or a placeholder when empty."""
    if not items:
        return "- None stated."
    return "\n".join(f"- {item}" for item in items)


def _session_label(session, name: str | None) -> str:
    """One-line session summary for the resume picker."""
    engagement = name or "(onboarding)"
    started = session.started_at.strftime("%Y-%m-%d %H:%M")
    return f"{engagement:<32}  ·  {started}  ·  {session.model:<20}  ·  ({session.id[:10]})"


def _plan_progress(kind: str, plan_row, steps) -> str:
    """Render one plan's progress line for the resume panel."""
    if plan_row is None:
        return f"{kind} plan: none\n"
    done = sum(1 for step in steps if step.status == "done")
    return f"{kind} plan: v{plan_row.version} · {done}/{len(steps)} steps done · {plan_row.status}\n"


def _resume_panel(session, engagement, research_row, research_steps, testing_progress: str) -> Panel:
    """Summarize a resumed session and where it left off."""
    body = Text()
    body.append(f"engagement {engagement.name}\n", style=palette.FOREGROUND)
    body.append(f"session {session.id} · model {session.model}\n", style=palette.DIM)
    body.append(
        f"started {session.started_at:%Y-%m-%d %H:%M} · last seen {session.last_seen_at:%Y-%m-%d %H:%M}\n",
        style=palette.DIM,
    )
    body.append(_plan_progress("research", research_row, research_steps))
    body.append(testing_progress)
    return Panel(body, title="Resumed Session", box=box.SIMPLE, border_style=palette.BORDER_SUBTLE)


def _md_cell(value: object) -> str:
    """Redact a dynamic value and escape pipes and newlines so a GFM row stays intact."""
    text = redact("" if value is None else str(value))
    text = text.replace("\\", "\\\\").replace("|", "\\|")
    return text.replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\n")


def _md_table(headers: Sequence[str], rows: Sequence[Sequence[object]], *, right: frozenset[int] = frozenset()) -> str:
    """Render a GFM table. Every body cell is redacted and escaped."""
    head = "| " + " | ".join(headers) + " |"
    separators = ["---:" if index in right else "---" for index in range(len(headers))]
    body = ["| " + " | ".join(_md_cell(cell) for cell in row) + " |" for row in rows]
    return "\n".join([head, "| " + " | ".join(separators) + " |", *body])


def _scope_kind_label(kind: str) -> str:
    """Return the scope-panel label for a target kind."""
    if kind == "wildcard":
        return "Subdomains"
    if kind == "domain":
        return "Domain"
    return kind


def _scope_panel(document: ScopeDocument) -> Panel:
    body = Text()
    body.append(f"engagement {document.name}\n", style=palette.FOREGROUND)
    body.append(f"default criticality {document.default_criticality}\n", style="dim")
    for target in document.targets:
        label = _scope_kind_label(target.kind)
        body.append(f"  + {label}: {target.value}", style="")
        if target.criticality != "medium":
            body.append(f" ({target.criticality})", style="dim")
        body.append("\n")
    for target in document.excluded:
        body.append(f"  - {target.kind}: {target.value}  excluded\n", style=palette.WARNING)
    return Panel(body, title="Target Scope", box=box.SIMPLE, border_style=palette.BORDER_SUBTLE)


def _scope_markdown(document: ScopeDocument) -> str:
    """Render authorized and excluded targets as a GFM table."""
    rows: list[list[object]] = [
        ["+", _scope_kind_label(target.kind), target.value, target.criticality if target.criticality != "medium" else ""]
        for target in document.targets
    ]
    rows.extend(["-", target.kind, target.value, "excluded"] for target in document.excluded)
    if not rows:
        rows.append(["", "", "(none)", ""])
    intro = (
        f"engagement {_md_cell(document.name)} · default criticality {_md_cell(document.default_criticality)}"
    )
    return f"### Target scope\n\n{intro}\n\n" + _md_table(["", "Kind", "Target", "Note"], rows)


def _usage_rows(usage: UsageTracker) -> list[tuple[str, str]]:
    """Return the usage metrics shown by both the Rich table and the Markdown table."""
    return [
        ("Requests", str(usage.requests)),
        ("Input tokens", str(usage.input_tokens)),
        ("Output tokens", str(usage.output_tokens)),
        ("Cache-read tokens", str(usage.cache_read_tokens)),
        ("Cache-write tokens", str(usage.cache_write_tokens)),
        ("Cache-hit ratio", f"{usage.cache_hit_ratio:.1%}"),
    ]


def _usage_table(usage: UsageTracker) -> Table:
    table = Table(title="Usage (this run)", box=box.SIMPLE, expand=True, border_style=palette.BORDER_SUBTLE)
    table.add_column("Metric", style=palette.FOREGROUND)
    table.add_column("Value", justify="right")
    for metric, value in _usage_rows(usage):
        table.add_row(metric, value)
    return table


def _usage_markdown(usage: UsageTracker) -> str:
    """Render this run's token and cache totals as a GFM table."""
    return "### Usage (this run)\n\n" + _md_table(["Metric", "Value"], _usage_rows(usage), right=frozenset({1}))


_HELP_ROWS: tuple[tuple[str, str], ...] = (
    ("/research", "Plan and execute target reconnaissance"),
    ("/test", "Plan and run the framework testing matrix"),
    ("/report [path]", "Save penetration testing report to disk"),
    ("/compact", "Compact history when context grows large (500k+ tokens)"),
    ("/stop", "Call off the active testing or research pass"),
    ("/rerun", "Rerun research and testing from the beginning"),
    ("/status", "Coverage, scope, action/denial counts, phase"),
    ("/scope", "Show authorized targets"),
    ("/permissions [ask|auto|configured]", "Show or set the permission preset"),
    ("/mode [interactive|auto]", "Show or set the autonomy mode"),
    ("/model [id]", "Pick a model (and thinking level), or set one directly"),
    ("/thinking [level]", "Pick or set the thinking level"),
    ("/usage", "Tokens and cache-hit ratio for this run"),
    ("/calls [n]", "Recent LLM calls from the audit log (default 20)"),
    ("/sessions [n]", "List past sessions"),
    ("/resume <#|id>", "Resume a prior session and offer to continue its run"),
    ("/help", "Show this help"),
    ("/exit", "Exit"),
)


def _help_table() -> Table:
    table = Table(title="Commands", box=box.SIMPLE, expand=True, border_style=palette.BORDER_SUBTLE)
    table.add_column("Command", style=palette.ACCENT)
    table.add_column("Purpose")
    for command, purpose in _HELP_ROWS:
        table.add_row(command, purpose)
    return table


def _help_markdown() -> str:
    """Render the command list as a GFM table."""
    return "### Commands\n\n" + _md_table(["Command", "Purpose"], _HELP_ROWS)


def _extract_user_message_from_audit(request_payload: str, *, agent: str) -> str | None:
    """Extract only the operator-authored portion of an audited agent request."""
    if not request_payload:
        return None
    try:
        data = json.loads(request_payload)
    except (json.JSONDecodeError, TypeError):
        logger.info("Skipping malformed audited %s request during legacy replay", agent)
        return None
    messages = data if isinstance(data, list) else [data]
    for message in reversed(messages):
        if not isinstance(message, dict):
            continue
        parts = message.get("parts")
        if not isinstance(parts, list):
            continue
        for part in reversed(parts):
            if not isinstance(part, dict) or part.get("part_kind") != "user-prompt":
                continue
            content = part.get("content")
            if not isinstance(content, str):
                continue
            for marker in ("User message:\n", "Operator message:\n"):
                if marker in content:
                    return content.rsplit(marker, 1)[1].strip() or None
            trimmed = content.strip()
            if agent == "onboarding" and not trimmed.startswith(("# Task:", "# Milestone:")):
                return trimmed or None
            return None
    return None


def _say_from_audit_value(value: object) -> str | None:
    """Return a structured ``say`` field without treating free-form reasoning as output."""
    if isinstance(value, dict):
        say = value.get("say")
        return say if isinstance(say, str) and say.strip() else None
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        nested = json.loads(value)
    except json.JSONDecodeError:
        return None
    return _say_from_audit_value(nested)


def _extract_say_from_audit(response_payload: str | None) -> str | None:
    """Extract structured assistant narrative while excluding thinking parts."""
    if not response_payload:
        return None
    try:
        data = json.loads(response_payload)
    except (json.JSONDecodeError, TypeError):
        logger.info("Skipping malformed audited response during legacy replay")
        return None
    if not isinstance(data, dict):
        return None
    direct = _say_from_audit_value(data)
    if direct:
        return direct
    parts = data.get("parts")
    if not isinstance(parts, list):
        return None
    for part in parts:
        if not isinstance(part, dict) or part.get("part_kind") in {"thinking", "reasoning"}:
            continue
        for field in ("args", "arguments", "content"):
            say = _say_from_audit_value(part.get(field))
            if say:
                return say
    return None
