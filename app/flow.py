"""The engagement flow: onboarding, plan-first research/testing, commands.

This is the M1 logic, deliberately independent of any presentation. It talks to
the :class:`~app.ui.base.UI` boundary for output and interaction, so the same
flow drives the Textual UI (and could drive a future web front end).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import yaml
from pydantic import ValidationError
from rich import box
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from app.agent.deps import AgentDeps, record_usage
from app.agent.discuss import build_discuss_agent, render_discuss_context
from app.agent.executor import MatrixSummary, build_executor_agent, execute_plan, run_test_matrix
from app.agent.onboarding import build_onboarding_agent, draft_to_document
from app.agent.prompts import render_scope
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
from app.agent.streaming import run_agent_streamed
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
from app.storage.models import Plan as PlanRow
from app.storage.repositories import Repositories
from app.telemetry.context import audit_session, llm_call_context
from app.tools.dispatch import OBSERVATION_PROMPT_LIMIT, ActionDispatcher, truncate
from app.ui import palette
from app.ui.base import UI
from app.ui.choice import select_option

logger = logging.getLogger(__name__)

COMMANDS = (
    "/research",
    "/test",
    "/rerun",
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
    "/help",
    "/exit",
)
COMMAND_SUMMARY = {
    "/research": "plan and execute target research/recon",
    "/test": "plan and run the framework test matrix",
    "/rerun": "rerun research and testing from the beginning",
    "/status": "coverage, scope, counts, phase",
    "/scope": "show authorized targets",
    "/permissions": "show or set ask | auto | configured",
    "/mode": "show or set interactive | auto",
    "/model": "pick a model or switch",
    "/thinking": "set the thinking level",
    "/usage": "tokens and cache-hit ratio",
    "/calls": "recent LLM calls from the audit log",
    "/sessions": "list past sessions",
    "/resume": "resume a session (id or list number)",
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
        return f"{total / 1000:.1f}k tok · {self.cache_hit_ratio:.0%} cache"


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
        self.session_id = runtime.session_id
        self.database: Database = runtime.database
        self.repositories: Repositories = runtime.repositories
        self.audit: AuditRepository = runtime.audit
        self.blobs: BlobStore = runtime.blobs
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
        self._discuss_history: list = []
        self._cached_discuss_agent: object = None

    # -- lifecycle -----------------------------------------------------------

    async def run(self) -> None:
        """Run one session; ``/exit`` ends it cleanly from any prompt.

        A session that already exists is resumed; a fresh id goes through
        onboarding. Both paths end at the command loop.
        """
        try:
            with audit_session(self.repositories.llm_calls, self.session_id):
                if await self.repositories.sessions.get(self.session_id) is not None:
                    await self._resume()
                else:
                    await self._run_session()
        except QuitApp:
            self.ui.write(Text("Goodbye.", style=palette.DIM))
        except EngagementError as exc:
            self.ui.write(Text(str(exc), style=palette.ERROR))
            await self._to_command_loop()

    async def _run_session(self) -> None:
        """Onboard, run research and testing, then the command loop.

        Nothing here is allowed to crash the app: unexpected failures are logged
        and reported, and the session always ends at the command loop so the
        operator can inspect state or exit.
        """
        self.ui.set_split_mode(False)
        self._set_phase("onboarding")
        self._refresh_status()
        try:
            await self.onboard()
            self.dispatcher = self._build_dispatcher()
            self._set_phase("research")
            self._refresh_status()
            if self._agent_ready():
                if await self.run_research():
                    await self.run_testing()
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
        self._set_phase("done")
        self._refresh_status()
        try:
            await self.render_status()
        except Exception:
            logger.exception("Status render failed")
        await self.command_loop()

    # -- resume --------------------------------------------------------------

    async def _resume(self) -> None:
        """Restore a prior session and offer to continue its unfinished run."""
        session = await self.repositories.sessions.get(self.session_id)
        if session is None:
            raise EngagementError("Session not found.")
        if session.engagement_id is None:
            raise EngagementError("That session never completed onboarding, so there is nothing to resume.")
        self._session_row_created = True
        await self._restore_engagement(session)
        self.dispatcher = self._build_dispatcher()
        await self._restore_usage()
        await self.repositories.sessions.touch(self.session_id)

        research = await self.repositories.plans.latest(self.session_id, "research")
        testing = await self.repositories.plans.latest(self.session_id, "testing")
        research_steps = await self.repositories.plans.steps(research.id) if research else []

        self._set_phase("resumed")
        self._refresh_status()
        testing_progress = await self._testing_progress(testing)
        self.ui.write(_resume_panel(session, self.engagement, research, research_steps, testing_progress))
        try:
            await self.render_status()
        except Exception:
            logger.exception("Status render failed")

        pending_research = [step for step in research_steps if step.status == "pending"]
        if pending_research:
            if await self._confirm_continue("Continue the research phase?"):
                await self._continue_research(research, pending_research)
                if await self._confirm_continue("Research is complete. Generate and run the testing plan?"):
                    await self.run_testing()
        elif testing:
            plan = TestingPlan.model_validate(testing.body_json)
            remaining = await self._unresolved_tests(plan)
            if not remaining:
                self.ui.write(Text("Testing is complete for the selected tiers.", style=palette.SUCCESS))
            elif await self._confirm_continue(f"Continue testing? {len(remaining)} framework tests remain."):
                await self._run_testing_matrix(plan, await self._research_observations())
        elif research:
            if await self._confirm_continue("Research is complete. Generate and run the testing plan?"):
                await self.run_testing()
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
            body.append(f"{purpose}\n", style=palette.FOREGROUND)
            if target:
                body.append(f"target   {target}\n", style=palette.MUTED)
            body.append(f"$ {command}", style=palette.ACCENT)
            card = self.ui.write(Panel(body, title="Action Needs Approval", box=box.SIMPLE, border_style=palette.WARNING), target="agent")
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
        research = await self.repositories.plans.latest(self.session_id, "research")
        if research is None:
            return []
        return await self._step_observations(research.id)

    async def _continue_research(self, plan_row, steps) -> None:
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
            self.ui.write(Text("Target did not respond; stopping the research phase.", style=palette.ERROR), target="discuss")
            return
        self.research_observations = await self._step_observations(plan_row.id)

    async def _run_testing_matrix(self, plan: TestingPlan, observations: list[str]) -> None:
        """Execute the committed framework catalog for the plan's tiers."""
        self.ui.set_split_mode(True)
        self._set_phase("testing")
        self.ui.activity("running the framework matrix…")
        summary = MatrixSummary()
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
        note = " (stopped early)" if summary.finished_early else ""
        self.ui.write(
            Text(
                f"Testing pass complete{note}: {summary.resolved}/{summary.total} tests resolved · {summary.failed} findings",
                style=palette.SUCCESS,
            ),
            target="discuss",
        )
        self._refresh_status()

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
        # Onboarding LLM turns happen before the session row exists (and before
        # authorization), so their usage is persisted only now that the FK target
        # is present. The per-call audit table has no such dependency.
        await self._persist_usage()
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
        history: list = []
        self.ui.write(Text.assemble(("✦ ", palette.ACCENT), ("Let's set up your target.", palette.FOREGROUND)))
        self.ui.write(Text("  Tell me what you'd like to test (for example, a URL like http://localhost:3000, a host, or an IP).", style=palette.DIM))
        self.ui.write(Text("  We'll map it out together, plan our tests, and walk through each step.", style=palette.DIM))
        self.ui.write(Text("  What target would you like to explore today?"))
        user = await self._read_input("Your reply")
        for _ in range(ONBOARDING_TURNS):
            path = _existing_scope_file(user)
            if path is not None:
                return await self._load_scope_path(path)
            self.ui.activity("thinking…")
            try:
                with llm_call_context(agent="onboarding", purpose="scope collection"):
                    result = await run_agent_streamed(
                        agent, user, deps=None, settings=self._settings(), message_history=history, thinking=self.ui
                    )
            finally:
                self.ui.activity(None)
            history = result.all_messages()
            self.usage.record(result.usage)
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
            return loaded.document
        name = path.stem
        return ScopeDocument(name=name, targets=loaded.targets, excluded=loaded.excluded)

    # -- research ------------------------------------------------------------

    async def run_research(self, guidance: str | None = None) -> bool:
        """Generate, review, persist, and execute the research plan."""
        assert self.scope_document is not None
        self._set_phase("research")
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
                        thinking=self.ui,
                    )
                )
        except Exception:
            logger.exception("Research planning failed")
            self.ui.write(Text(FAILURE_MESSAGE, style=palette.ERROR), target="discuss")
            return False
        finally:
            self.ui.activity(None)

        reviewed = await self._review_plan(plan, ResearchPlan)
        if reviewed is None:
            await self._record_plan_decision(kind="research", decision="rejected")
            return False

        plan_row = await self._persist_plan(reviewed, kind="research")
        await self._record_plan_decision(kind="research", decision="approved", plan_id=plan_row.id)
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
            target = self.scope_document.targets[0].value if self.scope_document.targets else "the target"
            self.ui.write(Text(f"Target {target} did not respond. No test plan until it does.", style=palette.ERROR), target="discuss")
            return False
        self.research_observations = summary.observations
        return True

    # -- testing -------------------------------------------------------------

    async def run_testing(self, guidance: str | None = None) -> bool:
        """Plan the tiered framework commitment, then execute the catalog."""
        assert self.scope_document is not None
        self._set_phase("testing")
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
                        thinking=self.ui,
                    )
                )
        except Exception:
            logger.exception("Test planning failed")
            self.ui.write(Text(FAILURE_MESSAGE, style=palette.ERROR), target="discuss")
            return False
        finally:
            self.ui.activity(None)

        reviewed = await self._review_plan(plan, TestingPlan)
        if reviewed is None:
            await self._record_plan_decision(kind="testing", decision="rejected")
            return False

        plan_row = await self._persist_plan(reviewed, kind="testing")
        await self._record_plan_decision(kind="testing", decision="approved", plan_id=plan_row.id)
        self.ui.set_split_mode(True)
        await self._run_testing_matrix(reviewed, await self._research_observations())
        return True

    # -- plan review ---------------------------------------------------------

    async def _review_plan(self, plan: Plan, model_cls: type[Plan]) -> Plan | None:
        """Show a plan in an accordion and return the approved/edited plan, or None if rejected."""
        self.ui.set_composer_enabled(False)
        try:
            while True:
                accordion = self.ui.mount_collapsible_plan(f"📋 {plan.title}", _plan_document(plan))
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
        if self.engagement is not None:
            await self.repositories.sessions.touch(self.session_id)
            return
        if self._session_row_created:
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

        observations = await self._research_observations()
        findings = await self.repositories.findings.list_for_session(self.session_id)
        context = render_discuss_context(
            entries=self.scope_document.allowed_entries(),
            default_criticality=self.scope_document.default_criticality,
            phase=self.phase,
            observations=observations,
            findings_count=len(findings),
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
                    message_history=self._discuss_history,
                    thinking=self.ui,
                )
        finally:
            self.ui.activity(None)

        self._discuss_history = result.all_messages()
        self.usage.record(result.usage)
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
            await self.run_testing(guidance=turn.guidance)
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
                await self.run_testing(guidance=turn.guidance)
            self._set_phase("done")
            self._refresh_status()
        elif turn.action_trigger == "status":
            await self.render_status()
        elif turn.action_trigger == "scope":
            self.ui.write(_scope_panel(self.scope_document), target="discuss")

    async def handle_command(self, text: str) -> bool:
        """Run a slash command; return False to exit."""
        parts = text.split(None, 1)
        command = parts[0]
        arg = parts[1].strip() if len(parts) > 1 else ""

        if command == "/exit":
            return False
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
            await self.run_testing()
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
            self._set_phase("done")
            self._refresh_status()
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
        if command == "/resume":
            await self._handle_resume(arg)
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
        if target is None:
            self.ui.write(Text("No such session. Run /resume to pick one.", style=palette.WARNING))
            return
        if target.engagement_id is None:
            self.ui.write(Text("That session never completed onboarding, so there is nothing to resume.", style=palette.WARNING))
            return
        if target.id == self.session_id:
            self.ui.write(Text("Already in that session.", style=palette.DIM))
            return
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

    async def _persist_usage(self) -> None:
        """Persist accumulated token usage once the session row exists."""
        if self.usage.requests == 0:
            return
        await self.repositories.usage.add(
            session_id=self.session_id,
            requests=self.usage.requests,
            input_tokens=self.usage.input_tokens,
            output_tokens=self.usage.output_tokens,
            cache_read_tokens=self.usage.cache_read_tokens,
            cache_write_tokens=self.usage.cache_write_tokens,
        )

    async def _run_agent(self, coro):
        plan, usage = await coro
        self.usage.record(usage)
        await record_usage(self.repositories, self.session_id, usage)
        self._refresh_status()
        return plan

    async def _persist_plan(self, plan: Plan, *, kind: str) -> PlanRow:
        version = await self.repositories.plans.next_version(self.session_id, kind)
        plan_row = await self.repositories.plans.create(
            session_id=self.session_id,
            kind=kind,
            version=version,
            body=plan.model_dump(mode="json"),
            source="model",
        )
        if isinstance(plan, ResearchPlan):
            await self.repositories.plans.add_steps(plan_row.id, shell_step_rows(plan))
        await self.repositories.plans.set_status(plan_row.id, "approved", approved_at=datetime.now(timezone.utc))
        return plan_row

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


def _plan_document(plan: Plan) -> str:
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
        lines += [
            "## Framework Matrix Commitment",
            "",
            f"This plan commits to executing the full **{plan.framework} v{plan.framework_version}** test document tier by tier.",
            "",
            "| Scope Tier | Description | Resolution Commitment |",
            "|:---|:---|:---|",
        ]
        for tier in plan.tiers_in_scope:
            lines.append(f"| `{tier}` | Prioritized {tier}-severity test procedures | 100% matrix execution & evidence capture |")
        lines += [
            "",
            "> [!IMPORTANT]",
            "> Every applicable test is resolved with concrete notes and linked evidence (pass / fail / na / skipped / blocked / error).",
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


def _bullet_list(items: list[str]) -> str:
    """Render a list as Markdown bullets, or a placeholder when empty."""
    if not items:
        return "- None stated."
    return "\n".join(f"- {item}" for item in items)


def _session_label(session, name: str | None) -> str:
    """One-line session summary for the resume picker."""
    engagement = name or "(onboarding)"
    return f"{session.id}  ·  {engagement}  ·  {session.model}  ·  {session.started_at:%m-%d %H:%M}"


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
