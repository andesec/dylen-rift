"""The engagement flow: onboarding, plan-first research/testing, commands.

This is the M1 logic, deliberately independent of any presentation. It talks to
the :class:`~app.ui.base.UI` boundary for output and interaction, so the same
flow drives the Textual UI (and could drive a future web front end).
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, ValidationError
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
from app.agent.executor import MatrixSummary, build_executor_agent, execute_plan, run_test_matrix
from app.agent.onboarding import build_onboarding_agent, draft_to_document
from app.agent.prompts import UNIFIED_SYSTEM_PROMPT, load_prompt, render_scope
from app.agent.research import build_research_agent, generate_research_plan
from app.agent.schemas import (
    DiscussTurnOutput,
    Plan,
    ResearchPlan,
    TestingPlan,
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
from app.security.scope import HardDenyPattern, ScopeGate
from app.startup import Runtime
from app.storage.audit import AuditRepository
from app.storage.blobs import BlobStore
from app.storage.models import FrameworkTest, Plan as PlanRow
from app.storage.repositories import Repositories
from app.storage.session_dir import ensure_session_dir, secure_file
from app.telemetry.context import audit_session, llm_call_context
from app.tools.dispatch import OBSERVATION_PROMPT_LIMIT, ActionDispatcher, truncate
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
    "/mode": "show or set interactive | auto",
    "/model": "pick a model or switch",
    "/thinking": "set the thinking level",
    "/usage": "tokens and cache-hit ratio",
    "/calls": "recent LLM calls from the audit log",
    "/sessions": "list past sessions",
    "/resume": "resume paused tests or switch session",
    "/coach": "ask mentor for explanation, guidance, or steering",
    "/help": "show this help",
    "/exit": "exit dylen-pt",
}
MISSING_KEY_MESSAGE = "Model provider is not configured. Set OPENCODE_API_KEY to continue."
FAILURE_MESSAGE = "Something went wrong. Check the session log and try again."
ONBOARDING_TURNS = 20
_SCOPE_SUFFIXES = {".json", ".yaml", ".yml", ".csv"}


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
        self.config: AppConfig = runtime.config
        self.database: Database = runtime.database
        self.repositories: Repositories = runtime.repositories
        self.audit: AuditRepository = runtime.audit
        self._reset_session_state(runtime.session_id, runtime.blobs)

    def _reset_session_state(self, session_id: str, blobs: BlobStore) -> None:
        """Start with isolated engagement, permissions, usage, and history state."""
        self.session_id = session_id
        self.blobs = blobs
        self.usage = UsageTracker()
        self.engagement: Engagement | None = None
        self.scope_document: ScopeDocument | None = None
        self.scope_gate: ScopeGate | None = None
        self.permission_engine = PermissionEngine("ask")
        self.mode = "interactive"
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
            self.ui.write(Text("Run ended at your request.", style=palette.DIM), target="discuss")
        except EngagementError as exc:
            self.ui.write(Text(str(exc), style=palette.ERROR), target="discuss")
        except Exception:
            logger.exception("Engagement flow failed")
            self.ui.write(Text(FAILURE_MESSAGE, style=palette.ERROR), target="discuss")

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
        )

    async def _to_command_loop(self) -> None:
        """Finish the current phase and hand control to the command loop."""
        if not self._paused_test_queue:
            self._set_phase("done")
        self._refresh_status()
        self.ui.set_execution_state("paused" if self._paused_test_queue else "idle")
        await self.command_loop()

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
        self.dispatcher = self._build_dispatcher()
        await self._restore_usage()
        await self.repositories.sessions.touch(self.session_id)

        research = await self.repositories.plans.latest(self.session_id, "research")
        testing = await self.repositories.plans.latest(self.session_id, "testing")
        research_steps = await self.repositories.plans.steps(research.id) if research else []
        actions = await self.repositories.actions.list_for_session(self.session_id)
        outcomes_list = await self.repositories.test_outcomes.list_for_session(self.session_id)
        findings = await self.repositories.findings.list_for_session(self.session_id)
        llm_calls = await self.repositories.llm_calls.list_for_session(self.session_id, limit=500, ascending=True)

        self.ui.clear("all")
        self._set_phase("resumed")
        self.ui.set_status(session_id=self.session_id, phase="resumed", model=self.config.default_model)
        self._refresh_status(findings=len(findings))
        replayed_events = self.ui.replay_transcript(self.session_id)

        # 1. Replay Agent activity history into Left Panel & enable dual-panel split mode
        self.ui.set_split_mode(True)
        if actions:
            for action in actions:
                req = action.request_json if isinstance(action.request_json, dict) else {}
                cmd = req.get("command") or req.get("url") or getattr(action, "kind", "action")
                dur = f" · {action.duration_ms/1000:.1f}s" if isinstance(action.duration_ms, (int, float)) else ""
                status_str = str(action.status or "unknown")
                if action.kind == "shell":
                    status_style = (
                        palette.SUCCESS if status_str in ("ok", "done", "recorded", "pass")
                        else (palette.ERROR if status_str in ("error", "denied", "permission_denied", "scope_denied") else palette.MUTED)
                    )
                    body = Text()
                    body.append(f"$ {cmd} ", style=palette.FOREGROUND)
                    body.append(f"[{status_str} exit {action.exit_code or 0}{dur}]", style=status_style)
                    if getattr(action, "error_message", None):
                        body.append(f"\n  {action.error_message}", style=palette.ERROR)
                    self.ui.write(Panel(body, box=box.SIMPLE, border_style=palette.BORDER_SUBTLE), target="agent")
                elif action.kind == "record_finding":
                    title = req.get("title", "Finding")
                    sev = str(req.get("severity", "")).upper()
                    body = Text()
                    body.append("[FINDING] ", style=palette.ERROR)
                    body.append(f"{title} ({sev})\n", style=palette.FOREGROUND)
                    body.append("status: recorded", style=palette.SUCCESS)
                    self.ui.write(Panel(body, box=box.SIMPLE, border_style=palette.BORDER_SUBTLE), target="agent")
                elif action.kind == "record_test":
                    test_ref = req.get("test_ref", "TEST")
                    st = req.get("status", "done")
                    notes = req.get("notes", "")
                    body = Text()
                    body.append(f"[TEST] {test_ref}: ", style=palette.ACCENT)
                    body.append(f"{st}\n", style=palette.SUCCESS if st in ("pass", "na") else palette.WARNING)
                    if notes:
                        body.append(f"notes: {notes}", style=palette.MUTED)
                    self.ui.write(Panel(body, box=box.SIMPLE, border_style=palette.BORDER_SUBTLE), target="agent")
                else:
                    body = Text()
                    body.append(f"[{action.kind.upper()}] ", style=palette.ACCENT)
                    body.append(f"{cmd}\n", style=palette.FOREGROUND)
                    body.append(f"status: {status_str}", style=palette.MUTED)
                    self.ui.write(Panel(body, box=box.SIMPLE, border_style=palette.BORDER_SUBTLE), target="agent")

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
            self.ui.write(_scope_panel(self.scope_document), target="discuss")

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
                if any(step.status == "done" for step in research_steps):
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
            resolved_outcomes = [r for r in outcomes_list if r.status != "pending"]
            if resolved_outcomes or findings:
                outcomes_str = "\n".join(f"- {r.test_ref}: {r.status} — {r.notes or ''}" for r in resolved_outcomes)
                findings_str = "\n".join(f"- [{str(f.severity).upper()}] {f.title} ({f.target})" for f in findings)
                summary_text = f"# Milestone: Testing Progress\n\nResolved Tests ({len(resolved_outcomes)}):\n{outcomes_str}\n\nConfirmed Findings ({len(findings)}):\n{findings_str}"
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
        elif research and research.status == "approved" and any(step.status == "pending" for step in research_steps):
            pending_research = [step for step in research_steps if step.status == "pending"]
            if await self._confirm_continue(f"Continue the research phase? ({len(pending_research)} steps remaining)"):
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
            if not remaining:
                self.ui.write(Text("Testing is complete for the selected tiers.", style=palette.SUCCESS))
            elif await self._confirm_continue(f"Continue testing? {len(remaining)} framework tests remain."):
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
        entries = await self.repositories.engagements.list_scope_entries(orm.id)
        stored_hard_deny = await self.repositories.engagements.list_hard_deny(orm.id)

        def _target(entry) -> ScopeTarget:
            return ScopeTarget(kind=entry.kind, value=entry.value, criticality=entry.criticality, note=entry.note)

        # Builtins are re-added by build_gate, so only carry user-supplied entries.
        hard_deny = [
            HardDenyPattern(kind=row.kind, pattern=row.pattern, source=row.source, note=row.note)
            for row in stored_hard_deny
            if row.source != "builtin"
        ]
        self.scope_document = ScopeDocument(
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
        self.scope_gate = build_gate(self.scope_document)
        rules: list[PermissionRuleSpec] = []
        for row in await self.repositories.permission_rules.list_for_engagement(self.engagement.id):
            rules.append(PermissionRuleSpec(tool=row.tool, pattern=row.pattern, effect=row.effect, id=row.id, source=row.source))
        self.permission_engine = PermissionEngine(self.permission_engine.preset, rules)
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

    async def ask(self, question: str) -> str:
        """Approver protocol: read free text from the operator."""
        return await self._read_input(question)

    async def approve_action(self, *, command: str, purpose: str, target: str | None, reason: str) -> str:
        """Approver protocol: show one action and ask how to proceed."""
        self.ui.set_composer_enabled(False)
        card = None
        try:
            body = Text()
            body.append(f"{purpose}\n\n", style=palette.FOREGROUND)
            if target:
                body.append(f"**Target**: `{target}`\n\n", style=palette.MUTED)
            body.append(f"```bash\n{command}\n```", style=palette.ACCENT)
            card = self.ui.write(Panel(body, title="Action Needs Approval", box=box.SIMPLE, border_style=palette.WARNING), target="discuss")
            choice = await self._choose(
                "Permission decision",
                [
                    ("once", "Allow once"),
                    ("engagement", "Always allow"),
                    ("skip", "Skip this step"),
                    ("deny", "Deny & pause"),
                ],
                default="once",
            )
            if choice == "deny":
                pause_choice = await self._choose(
                    "Execution paused on denied action",
                    [
                        ("continue", "Continue (from next step)"),
                        ("end_test", "End Test (stop execution & maximize Discuss)"),
                    ],
                    default="continue",
                )
                if pause_choice == "end_test":
                    self.ui.set_split_mode(False)
                    self.ui.write(Text("Testing ended by user.", style=palette.WARNING), target="discuss")
                    raise QuitRun
                return "deny"
            return choice
        finally:
            if card is not None and hasattr(card, "remove"):
                try:
                    card.remove()
                except Exception:
                    pass
            self.ui.set_composer_enabled(True)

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
        return True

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
                    session_history=self._session_history,
                    usage_tracker=self.usage,
                )
        except (QuitApp, QuitRun, ResumeRequest):
            raise
        except Exception:
            logger.exception("Framework matrix run failed")
            self.ui.write(Text(FAILURE_MESSAGE, style=palette.ERROR), target="discuss")
            self._refresh_status()
            return
        finally:
            self.ui.activity(None)
        if summary.total == 0:
            self.ui.write(
                Text("No framework tests matched the requested selection.", style=palette.WARNING),
                target="discuss",
            )
            self._refresh_status()
            return
        if summary.finished_early and summary.remaining_queue:
            self._paused_test_queue = summary.remaining_queue
            self.ui.set_execution_state("paused")
            self.ui.write(
                Text(
                    f"Testing pass paused: {summary.resolved}/{summary.total} tests resolved · {summary.failed} findings (type /resume to continue)",
                    style=palette.WARNING,
                ),
                target="discuss",
            )
        elif summary.finished_early:
            self._paused_test_queue = None
            self.ui.set_execution_state("idle")
            self.ui.write(
                Text(
                    f"Testing pass stopped: {summary.resolved}/{summary.total} tests resolved · {summary.failed} findings",
                    style=palette.WARNING,
                ),
                target="discuss",
            )
        else:
            self._paused_test_queue = None
            self.ui.set_execution_state("idle")
            self.ui.write(
                Text(
                    f"Testing pass complete: {summary.resolved}/{summary.total} tests resolved · {summary.failed} findings",
                    style=palette.SUCCESS,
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
            self.ui.write(Text("All in-scope framework tests are already completed.", style=palette.SUCCESS), target="discuss")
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

    async def _testing_progress(self, testing: PlanRow | None) -> str:
        """Render the persisted testing plan's matrix progress for resume."""
        if testing is None:
            return "testing plan: none\n"
        plan = TestingPlan.model_validate(testing.body_json)
        catalog = await self.repositories.framework_tests.list_for_version(plan.framework, plan.framework_version)
        total = len([test for test in catalog if test.tier in plan.tiers_in_scope])
        remaining = len(await self._unresolved_tests(plan))
        return f"testing plan: v{testing.version} · {total - remaining}/{total} framework tests resolved\n"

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
            self.ui.write(_scope_panel(document))
        authorization = await confirm_authorization(self._read_input, document, write=self.ui.write)
        saved = await offer_save(self._read_input, document)
        scope_file_path = str(saved) if saved is not None else None

        engagement = await persist_engagement(
            self.repositories.engagements,
            document,
            authorization,
            scope_source="interactive",
            scope_file_path=scope_file_path,
        )
        await self.repositories.sessions.attach_engagement(
            self.session_id,
            engagement_id=engagement.id,
            model=self.config.default_model,
            thinking_level=self.config.thinking_level,
        )
        self._session_row_created = True
        self.engagement = engagement
        self.scope_document = document
        self.scope_gate = build_gate(document)
        rules: list[PermissionRuleSpec] = []
        for row in await self.repositories.permission_rules.list_for_engagement(engagement.id):
            rules.append(PermissionRuleSpec(tool=row.tool, pattern=row.pattern, effect=row.effect, id=row.id, source=row.source))
        self.permission_engine = PermissionEngine(self.permission_engine.preset, rules)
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
        return await collect_scope(self._read_input, choose=self._choose, notify=self.ui.write)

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
                    self.ui.write(_scope_panel(document))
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
                            guidance=guidance,
                            message_history=self._session_history,
                            thinking=self.ui,
                        )
                    )
            except Exception:
                logger.exception("Research planning failed")
                self.ui.write(Text(FAILURE_MESSAGE, style=palette.ERROR), target="discuss")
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
        return True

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
                with llm_call_context(agent="test_planner", purpose="testing plan"):
                    plan = await self._run_agent(
                        generate_testing_plan(
                            agent=build_test_agent(self.config.default_model, self.config.opencode_api_key),
                            deps=self._deps(),
                            settings=self._settings(),
                            entries=self.scope_document.allowed_entries(),
                            default_criticality=self.scope_document.default_criticality,
                            observations=await self._research_observations(),
                            guidance=guidance,
                            message_history=self._session_history,
                            thinking=self.ui,
                        )
                    )
            except Exception:
                logger.exception("Test planning failed")
                self.ui.write(Text(FAILURE_MESSAGE, style=palette.ERROR), target="discuss")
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

        self.ui.set_split_mode(True)
        run_limit = limit
        run_test_refs = list(test_refs) if test_refs else None

        if run_limit is None and run_test_refs is None:
            all_tests = await self.repositories.framework_tests.list_for_version(reviewed.framework, reviewed.framework_version)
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
            except Exception:
                logger.exception("Command failed: %s", command.split(None, 1)[0])
                self.ui.write(Text("That command failed; see the session log.", style=palette.ERROR))
                continue
            if not keep_going:
                raise QuitApp

    async def _ensure_session_row(self) -> None:
        """Record the session at the first real message, before any engagement exists."""
        if self._session_row_created:
            await self.repositories.sessions.touch(self.session_id)
            return
        await self.repositories.sessions.create(
            session_id=self.session_id,
            model=self.config.default_model,
            thinking_level=self.config.thinking_level,
        )
        self._session_row_created = True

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

            # If an API key is configured and an engagement scope is active, route through the Discuss Agent
            if self.config.opencode_api_key and self.scope_document is not None:
                try:
                    await self._discuss_turn(cleaned)
                except QuitRun:
                    self.ui.write(Text("Run ended at your request.", style=palette.DIM), target="discuss")
                except (QuitApp, ResumeRequest):
                    raise
                except Exception:
                    logger.exception("Discuss turn failed")
                    self.ui.write(Text("The security specialist encountered an issue. You can try again or use slash commands.", style=palette.ERROR), target="discuss")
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
                        self.ui.write(_scope_panel(self.scope_document), target="discuss")
                    continue

                # 6. Help
                if cleaned_lower in {"help", "commands", "options", "?"}:
                    self.ui.write(_help_table(), target="discuss")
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
            except Exception:
                logger.exception("Error processing message in command loop")
                self.ui.write(Text(FAILURE_MESSAGE, style=palette.ERROR), target="discuss")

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
        resolved_count = len([r for r in outcomes if r.status != "pending"])
        findings_count = len(findings)
        tests_summary = f"{resolved_count} tests resolved, {findings_count} findings recorded" if resolved_count else None
        context = render_discuss_context(
            entries=self.scope_document.allowed_entries(),
            default_criticality=self.scope_document.default_criticality,
            phase=self.phase,
            observations=observations,
            findings_count=findings_count,
            tests_summary=tests_summary,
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

        if turn.action_trigger == "research":
            self.ui.write(Text("Initiating research phase…", style=palette.ACCENT), target="discuss")
            self._set_phase("research")
            self._refresh_status()
            await self.run_research(guidance=turn.guidance)
            self._set_phase("done")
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
            if await self.run_research(guidance=turn.guidance):
                self._set_phase("testing")
                self._refresh_status()
                await self.run_testing(
                    guidance=turn.guidance,
                    limit=turn.test_limit,
                    test_refs=turn.test_refs,
                    force_replan=True,
                )
            if not self._paused_test_queue:
                self._set_phase("done")
            self._refresh_status()
        elif turn.action_trigger == "status":
            await self.render_status()
        elif turn.action_trigger == "scope":
            self.ui.write(_scope_panel(self.scope_document), target="discuss")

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
            if self._paused_test_queue:
                await self.resume_testing()
            else:
                self.ui.write(Text("No paused testing pass to resume.", style=palette.WARNING), target="discuss")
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
            except Exception:
                logger.exception("Live discuss turn failed")
                self.ui.write(Text("Discussion assistant encountered an error.", style=palette.ERROR), target="discuss")
        elif self.scope_document is None:
            self.ui.write(
                Text("Target is not set up yet. Enter a target URL, IP, or host (e.g. http://localhost:3000) to begin.", style=palette.WARNING),
                target="discuss",
            )
        else:
            self.ui.write(Text(f"Received: {cleaned}", style=palette.DIM), target="discuss")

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
            if self._paused_test_queue:
                await self.resume_testing()
            else:
                self.ui.write(Text("No paused testing pass to resume.", style=palette.WARNING), target="discuss")
            return True
        if command in ("/resume", "resume"):
            if self._paused_test_queue and not arg:
                await self.resume_testing()
            else:
                await self._handle_resume(arg)
            return True
        if command == "/help":
            self.ui.write(_help_table())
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
            await self.run_research()
            self._set_phase("done")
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
                all_tests = await self.repositories.framework_tests.list_for_version("WSTG", "4.2")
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
            if await self.run_research():
                await self.run_testing()
            if not self._paused_test_queue:
                self._set_phase("done")
            self._refresh_status()
            return True
        if command == "/compact":
            await self._handle_compact()
            return True
        if command in ("/report", "/export"):
            await self._handle_report(arg)
            return True
        if command == "/usage":
            self.ui.write(_usage_table(self.usage))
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
                self.ui.write(_scope_panel(self.scope_document))
            return True
        if command in ("/permissions", "/whitelist", "/rules"):
            await self._handle_permissions(arg)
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
        except Exception:
            logger.exception("Manual compaction failed")
            self.ui.write(Text("Failed to compact session history; check logs.", style=palette.ERROR), target="discuss")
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
        self.ui.write(Text(f"Mode set to {self.mode}.", style=palette.SUCCESS))

    def set_mode(self, mode: str) -> None:
        """Set the autonomy mode programmatically from the UI."""
        self.mode = mode
        self._refresh_status()

    async def set_permissions_preset(self, preset: str) -> None:
        """Set the permission preset programmatically from the UI."""
        await self._handle_permissions(preset)

    async def _handle_permissions(self, arg: str) -> None:
        """Show or set the permission preset, and display whitelisted commands."""
        if not arg:
            preset = self.permission_engine.preset
            rules = self.permission_engine.rules
            text = Text()
            text.append("Permission preset: ", style=palette.FOREGROUND)
            text.append(f"[{preset}]", style=palette.ACCENT)
            text.append(" · Mode: ", style=palette.MUTED)
            text.append(f"[{self.mode}]\n", style=palette.ACCENT)
            if rules:
                text.append(f"\nWhitelisted commands for this engagement ({len(rules)}):\n", style=palette.SUCCESS)
                for r in rules:
                    text.append(f"  • {r.tool}: {r.pattern}\n", style=palette.FOREGROUND)
            else:
                text.append("\nNo commands whitelisted yet. (Select 'Always allow' on an approval prompt to whitelist).", style=palette.DIM)
            self.ui.write(Panel(text, title="Permissions & Whitelist", box=box.SIMPLE, border_style=palette.BORDER_SUBTLE))
            return
        preset = arg.strip().lower()
        if preset not in {"ask", "auto", "configured"}:
            self.ui.write(Text("Use ask, auto, or configured.", style=palette.WARNING))
            return
        rules: list[PermissionRuleSpec] = []
        if self.engagement is not None:
            for row in await self.repositories.permission_rules.list_for_engagement(self.engagement.id):
                rules.append(PermissionRuleSpec(tool=row.tool, pattern=row.pattern, effect=row.effect, id=row.id, source=row.source))
        self.permission_engine = PermissionEngine(preset, rules)
        if self.dispatcher is not None:
            self.dispatcher.permission_engine = self.permission_engine
        self._refresh_status()
        self.ui.write(Text(f"Permission preset set to {preset}.", style=palette.SUCCESS))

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
        outcomes = await self.repositories.test_outcomes.list_for_session(self.session_id)
        obs = await self._research_observations()
        eng_name = self.engagement.name if self.engagement else self.scope_document.name
        now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

        resolved_outcomes = [o for o in outcomes if o.status != "pending"]
        passed_count = len([o for o in outcomes if o.status == "pass"])
        na_count = len([o for o in outcomes if o.status == "na"])
        skipped_count = len([o for o in outcomes if o.status == "skipped"])
        blocked_count = len([o for o in outcomes if o.status == "blocked"])
        error_count = len([o for o in outcomes if o.status == "error"])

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
            "This document presents the methodology, infrastructure topography, technical observations, framework verification results, and verified findings for the authorized penetration testing assessment.",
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
            "The assessment began with phased, non-destructive reconnaissance to discover the target's infrastructure topography, host profiling, route surface, and trust boundaries.",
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
            f"- **Total Framework Tests Resolved**: `{len(resolved_outcomes)}`",
            f"- **Clean / Passed (`pass`)**: `{passed_count}`",
            f"- **Not Applicable (`na`)**: `{na_count}`",
            f"- **Skipped (`skipped`)**: `{skipped_count}`",
            f"- **Blocked by Controls (`blocked`)**: `{blocked_count}`",
            f"- **Technical Errors (`error`)**: `{error_count}`",
            "",
        ])

        if resolved_outcomes:
            lines.extend([
                "### Detailed Framework Test Outcomes",
                "",
                "| Test Reference | Status | Technical Notes |",
                "|---|---|---|",
            ])
            for out in resolved_outcomes:
                notes_clean = (out.notes or "").replace("|", "\\|").replace("\n", " ")
                lines.append(f"| `{out.test_ref}` | `{out.status}` | {notes_clean} |")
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
                cvss_str = f" (`{f.cvss_vector}`)" if f.cvss_vector else ""
                lines.extend([
                    f"### [{sev_str}] {f.title}",
                    "",
                    f"- **Target**: `{f.target}`",
                    f"- **Severity**: **{sev_str}**{cvss_str}",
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
            lines.append("No confirmed vulnerabilities were identified during this assessment.\n")

        lines.extend([
            "## 5. Epistemic Classification & Strategic Recommendations",
            "",
            "- **Observed**: All findings and test outcomes listed in this report are substantiated by reproducible command captures stored in content-addressed session storage.",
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
        table = Table(title=f"LLM calls (last {len(rows)})", box=box.SIMPLE, expand=True)
        table.add_column("Time")
        table.add_column("Agent")
        table.add_column("Purpose")
        table.add_column("Model")
        table.add_column("Status")
        table.add_column("In", justify="right")
        table.add_column("Out", justify="right")
        table.add_column("Cache", justify="right")
        table.add_column("ms", justify="right")
        for row in rows:
            table.add_row(
                row.started_at.strftime("%H:%M:%S"),
                row.agent,
                row.purpose or "-",
                row.model,
                row.status,
                str(row.input_tokens or 0),
                str(row.output_tokens or 0),
                str(row.cache_read_tokens or 0),
                str(row.duration_ms or 0),
            )
        self.ui.write(table)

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
        self._cached_discuss_agent = None
        self._refresh_status()
        self._save_config()
        self.ui.write(Text(f"Model: {canonical}", style=palette.SUCCESS))
        return True

    async def _apply_thinking(self, level: str) -> None:
        """Persist a thinking level if valid."""
        normalized = level.strip().lower()
        if normalized not in THINKING_LEVELS:
            self.ui.write(Text(f"Use one of: {', '.join(THINKING_LEVELS)}", style=palette.WARNING))
            return
        self.config.thinking_level = normalized
        self._refresh_status()
        self._save_config()
        self.ui.write(Text(f"Thinking: {normalized}", style=palette.SUCCESS))

    def _save_config(self) -> None:
        """Persist non-secret settings, reporting a failure without crashing."""
        try:
            save_config(self.config)
        except OSError:
            logger.exception("Failed to persist config")
            self.ui.write(Text("Saved for this run, but config.toml could not be written.", style=palette.WARNING))

    async def render_status(self) -> None:
        """Show coverage, scope counts, findings, and phase."""
        coverage = await self.repositories.coverage.list_for_session(self.session_id)
        actions = await self.repositories.actions.summary_for_session(self.session_id)
        scope = await self.repositories.scope_decisions.summary_for_session(self.session_id)
        findings = await self.repositories.findings.list_for_session(self.session_id)

        await self._render_matrix()
        table = Table(title="Coverage", box=box.SIMPLE, expand=True)
        table.add_column("Status")
        table.add_column("Target")
        table.add_column("Phase")
        table.add_column("Reason")
        if coverage:
            for record in coverage:
                table.add_row(record.status, record.target, record.phase, record.reason[:80])
        else:
            table.add_row("(none)", "-", "-", "-")
        self.ui.write(table)
        self.ui.write(
            Text(
                f"phase {self.phase} · findings {len(findings)} · scope allow/deny "
                f"{scope.get('allow', 0)}/{scope.get('deny', 0)} · actions "
                f"{', '.join(f'{key}={value}' for key, value in sorted(actions.items())) or 'none'}",
                style="dim",
            )
        )
        self._refresh_status(len(findings))

    async def _render_matrix(self) -> None:
        """Render the framework test matrix: per-section pass/fail/N-A status."""
        testing = await self.repositories.plans.latest(self.session_id, "testing")
        if testing is not None:
            plan = TestingPlan.model_validate(testing.body_json)
            framework, version = plan.framework, plan.framework_version
        else:
            framework, version = "WSTG", "4.2"
        catalog = await self.repositories.framework_tests.list_for_version(framework, version)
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
        for sec in sections:
            table.add_row(section_labels[sec], *(str(counts[sec][name]) for name in statuses))
        table.add_row("Total", *(str(sum(counts[s][name] for s in sections)) for name in statuses), style=palette.FOREGROUND)
        self.ui.write(table)

    # -- helpers -------------------------------------------------------------

    def _agent_ready(self) -> bool:
        if not self.config.opencode_api_key:
            self.ui.write(Text(MISSING_KEY_MESSAGE, style=palette.WARNING))
            return False
        return self.engagement is not None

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
        plan, usage, messages = await coro
        self.usage.record(usage)
        await record_usage(self.repositories, self.session_id, usage)
        self._session_history = sanitize_history(messages) or []
        self._refresh_status()
        return plan

    async def _persist_plan_draft(self, plan: Plan, *, kind: str) -> PlanRow:
        """Persist a newly generated plan as draft with its initial steps."""
        version = await self.repositories.plans.next_version(self.session_id, kind)
        plan_row = await self.repositories.plans.create(
            session_id=self.session_id,
            kind=kind,
            version=version,
            body=plan.model_dump(mode="json"),
            source="model",
            status="draft",
        )
        if isinstance(plan, ResearchPlan):
            await self.repositories.plans.add_steps(plan_row.id, shell_step_rows(plan))
        return plan_row

    async def _approve_plan(self, plan_id: int, plan: Plan, *, kind: str) -> None:
        """Mark a plan approved, update any edits made during review, and record approval."""
        steps = shell_step_rows(plan) if isinstance(plan, ResearchPlan) else None
        await self.repositories.plans.update_body_and_steps(
            plan_id, plan.model_dump(mode="json"), steps=steps
        )
        await self.repositories.plans.set_status(plan_id, "approved", approved_at=datetime.now(timezone.utc))
        await self._record_plan_decision(kind=kind, decision="approved", plan_id=plan_id)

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
            )
            debrief_prompt = (
                f"{context}\n\n"
                "All reconnaissance steps have concluded. As the Leading Cyber Security Specialist, "
                "synthesize the collected observations into an articulate, comprehensive, and structured Reconnaissance Debrief "
                "for the user in Discuss.\n\n"
                "Cover these technical aspects thoroughly:\n"
                "- **Host & Infrastructure Profile**: Web server software, DNS/CDN infrastructure (e.g. Vercel, Cloudflare), IP addressing, OS/platform indicators.\n"
                "- **Technology Stack & Runtimes**: Detected backend languages, frameworks, runtime versions, client-side libraries, API architectures.\n"
                "- **Security Posture & Controls**: Observed security headers (CSP directives, HSTS, CORS configuration, X-Frame-Options, Cache-Control), cookie security attributes, and information leakages.\n"
                "- **Identified Attack Surface**: Exposed routes, high-signal API endpoints, parameters, authentication surfaces, and potential risk vectors.\n"
                "- **Recommended Testing Strategy**: Strategic guidance on which OWASP WSTG categories and specific test areas should be prioritized next based on the evidence.\n\n"
                "Format your debrief clearly using Markdown with distinct headings, bulleted points, and bold technical terms so it is easy to read and understand."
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
            all_tests = await self.repositories.framework_tests.list_for_version("WSTG", "4.2")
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
            usage=self.usage.summary(),
            coverage=parts[0] if parts else "cov —",
        )


# -- Rich renderables --------------------------------------------------------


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
        "## Plan Flow",
        "",
        "```mermaid",
        *_plan_mermaid_lines(plan, catalog),
        "```",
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
            cmd_tool = step.command.split()[0] if step.command else "shell"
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
            lines.append(step.command)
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


def _plan_mermaid_lines(plan: Plan, catalog: Sequence[FrameworkTest] | None = None) -> list[str]:
    """Build a compact Mermaid flow for the rendered plan document."""
    if isinstance(plan, ResearchPlan):
        lines = ['flowchart TD', '    scope["Authorized scope"]']
        previous = "scope"
        for index, step in enumerate(sorted(plan.steps, key=lambda item: item.ordinal), start=1):
            node = f"step{index}"
            title = re.sub(r"\s+", " ", step.title).strip().replace('"', "&quot;")
            lines.append(f'    {node}["{step.ordinal}. {title}"]')
            lines.append(f"    {previous} --> {node}")
            previous = node
        lines.append('    evidence["Evidence & coverage"]')
        lines.append(f"    {previous} --> evidence")
        return lines

    framework = re.sub(r"\s+", " ", f"{plan.framework} v{plan.framework_version}").strip().replace('"', "&quot;")
    inventory = f"{len(catalog)} framework tests" if catalog is not None else "Framework test inventory"
    return [
        "flowchart LR",
        '    scope["Authorized scope"]',
        f'    framework["{framework}"]',
        f'    inventory["{inventory}"]',
        '    evidence["Evidence & coverage"]',
        "    scope --> framework --> inventory --> evidence",
    ]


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


def _scope_panel(document: ScopeDocument) -> Panel:
    body = Text()
    body.append(f"engagement {document.name}\n", style=palette.FOREGROUND)
    body.append(f"default criticality {document.default_criticality}\n", style="dim")
    for target in document.targets:
        body.append(f"  + {target.kind}: {target.value}", style="")
        if target.criticality != "medium":
            body.append(f" ({target.criticality})", style="dim")
        body.append("\n")
    for target in document.excluded:
        body.append(f"  - {target.kind}: {target.value}  excluded\n", style=palette.WARNING)
    return Panel(body, title="Target Scope", box=box.SIMPLE, border_style=palette.BORDER_SUBTLE)


def _usage_table(usage: UsageTracker) -> Table:
    table = Table(title="Usage (this run)", box=box.SIMPLE, expand=True, border_style=palette.BORDER_SUBTLE)
    table.add_column("Metric", style=palette.FOREGROUND)
    table.add_column("Value", justify="right")
    table.add_row("Requests", str(usage.requests))
    table.add_row("Input tokens", str(usage.input_tokens))
    table.add_row("Output tokens", str(usage.output_tokens))
    table.add_row("Cache-read tokens", str(usage.cache_read_tokens))
    table.add_row("Cache-write tokens", str(usage.cache_write_tokens))
    table.add_row("Cache-hit ratio", f"{usage.cache_hit_ratio:.1%}")
    return table


def _help_table() -> Table:
    table = Table(title="Commands", box=box.SIMPLE, expand=True, border_style=palette.BORDER_SUBTLE)
    table.add_column("Command", style=palette.ACCENT)
    table.add_column("Purpose")
    table.add_row("/research", "Plan and execute target reconnaissance")
    table.add_row("/test", "Plan and run the framework testing matrix")
    table.add_row("/report [path]", "Save penetration testing report to disk")
    table.add_row("/compact", "Compact history when context grows large (500k+ tokens)")
    table.add_row("/stop", "Call off the active testing or research pass")
    table.add_row("/rerun", "Rerun research and testing from the beginning")
    table.add_row("/status", "Coverage, scope, action/denial counts, phase")
    table.add_row("/scope", "Show authorized targets")
    table.add_row("/permissions [ask|auto|configured]", "Show or set the permission preset")
    table.add_row("/mode [interactive|auto]", "Show or set the autonomy mode")
    table.add_row("/model [id]", "Pick a model (and thinking level), or set one directly")
    table.add_row("/thinking [level]", "Pick or set the thinking level")
    table.add_row("/usage", "Tokens and cache-hit ratio for this run")
    table.add_row("/calls [n]", "Recent LLM calls from the audit log (default 20)")
    table.add_row("/sessions [n]", "List past sessions")
    table.add_row("/resume <#|id>", "Resume a prior session and offer to continue its run")
    table.add_row("/help", "Show this help")
    table.add_row("/exit", "Exit")
    return table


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
