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
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from app.agent.deps import AgentDeps, record_usage
from app.agent.executor import build_executor_agent, execute_plan, run_executor_loop
from app.agent.onboarding import build_onboarding_agent, draft_to_document
from app.agent.research import build_research_agent, generate_research_plan
from app.agent.schemas import Plan, ResearchPlan, ShellAction, TestingPlan, plan_from_yaml, plan_to_yaml, shell_step_rows
from app.agent.testing import build_test_agent, generate_testing_plan
from app.config import THINKING_LEVELS, AppConfig, save_config
from app.db import Database
from app.engagement.models import Engagement, ScopeDocument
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
from app.security.scope import ScopeGate
from app.startup import Runtime
from app.storage.audit import AuditRepository
from app.storage.blobs import BlobStore
from app.storage.models import Plan as PlanRow
from app.storage.repositories import Repositories
from app.telemetry.context import audit_session, llm_call_context
from app.tools.dispatch import ActionDispatcher
from app.ui import palette
from app.ui.base import UI

logger = logging.getLogger(__name__)

COMMANDS = ("/model", "/thinking", "/usage", "/calls", "/status", "/scope", "/permissions", "/help", "/exit")
COMMAND_SUMMARY = {
    "/status": "coverage, scope, counts, phase",
    "/scope": "show authorized targets",
    "/permissions": "show or set ask | auto | configured",
    "/model": "pick a model or switch",
    "/thinking": "set the thinking level",
    "/usage": "tokens and cache-hit ratio",
    "/calls": "recent LLM calls from the audit log",
    "/help": "show this help",
    "/exit": "exit dylen-pt",
}
MISSING_KEY_MESSAGE = "Model provider is not configured. Set OPENCODE_API_KEY to continue."
FAILURE_MESSAGE = "Something went wrong. Check the session log and try again."
EXECUTOR_TURNS = 12
ONBOARDING_TURNS = 20
_SCOPE_SUFFIXES = {".json", ".yaml", ".yml", ".csv"}


def _existing_scope_file(text: str) -> Path | None:
    """Return a scope file path if the operator pasted one, else None."""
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


class QuitRun(Exception):
    """Raised when the operator quits a plan and drops to the command loop."""


class QuitApp(Exception):
    """Raised when the operator exits from any prompt."""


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
        self.dispatcher: ActionDispatcher | None = None
        self.research_observations: list[str] = []
        self.phase = "onboarding"

    # -- lifecycle -----------------------------------------------------------

    async def run(self) -> None:
        """Run one session; ``/exit`` ends it cleanly from any prompt."""
        try:
            with audit_session(self.repositories.llm_calls, self.session_id):
                await self._run_session()
        except QuitApp:
            self.ui.write(Text("Goodbye.", style=palette.DIM))

    async def _run_session(self) -> None:
        """Onboard, run research and testing, then the command loop.

        Nothing here is allowed to crash the app: unexpected failures are logged
        and reported, and the session always ends at the command loop so the
        operator can inspect state or exit.
        """
        self._set_phase("onboarding")
        self._refresh_status()
        try:
            await self.onboard()
            self.dispatcher = ActionDispatcher(
                session_id=self.session_id,
                engagement=self.engagement,
                scope_gate=self.scope_gate,
                permission_engine=self.permission_engine,
                repositories=self.repositories,
                blobs=self.blobs,
                audit=self.audit,
                approver=self.ui,
                ask_user=self._read_input,
            )
            self._set_phase("research")
            self._refresh_status()
            if self._agent_ready():
                if await self.run_research():
                    await self.run_testing()
        except QuitApp:
            raise
        except QuitRun:
            self.ui.write(Text("Run ended at your request.", style=palette.DIM))
        except EngagementError as exc:
            self.ui.write(Text(str(exc), style=palette.ERROR))
        except Exception:
            logger.exception("Engagement flow failed")
            self.ui.write(Text(FAILURE_MESSAGE, style=palette.ERROR))

        self._set_phase("done")
        self._refresh_status()
        try:
            await self.render_status()
        except Exception:
            logger.exception("Status render failed")
        await self.command_loop()

    # -- onboarding ----------------------------------------------------------

    async def onboard(self) -> None:
        """Gather scope (LLM chat when configured), authorize, then persist."""
        document = await self._gather_scope()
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
        await self.repositories.sessions.create(
            session_id=self.session_id,
            engagement_id=engagement.id,
            model=self.config.default_model,
            thinking_level=self.config.thinking_level,
        )
        # Onboarding LLM turns happen before the session row exists (and before
        # authorization), so their usage is persisted only now that the FK target
        # is present. The per-call audit table has no such dependency.
        await self._persist_usage()
        self.engagement = engagement
        self.scope_document = document
        self.scope_gate = build_gate(document)
        await self.audit.append(
            engagement_id=engagement.id,
            event_type="engagement_authorized",
            session_id=self.session_id,
            payload={"name": engagement.name, "operator": engagement.operator, "scope_source": "interactive"},
        )
        self.ui.write(Text(f"Authorized engagement '{engagement.name}'.", style=palette.SUCCESS))

    async def _gather_scope(self) -> ScopeDocument:
        """Use the LLM concierge when a key is set, else deterministic entry."""
        if self.config.opencode_api_key:
            return await self._onboard_chat()
        self.ui.write(Text("No model key set — entering scope directly.", style=palette.WARNING))
        return await self._onboard_manual()

    async def _onboard_manual(self) -> ScopeDocument:
        """Deterministic fallback used only when no provider key is configured."""
        mode = await self.ui.choose(
            "Scope source",
            [("i", "Enter scope interactively"), ("f", "Load a scope file")],
            default="i",
        )
        if mode == "f":
            raw = (await self._read_input("Scope file path", placeholder="/path/to/scope.json")).strip()
            return await self._load_scope_path(Path(raw).expanduser())
        return await collect_scope(self._read_input, choose=self.ui.choose, notify=self.ui.write)

    async def _onboard_chat(self) -> ScopeDocument:
        """Conversational onboarding driven by the concierge agent."""
        agent = build_onboarding_agent(self.config.default_model, self.config.opencode_api_key)
        history: list = []
        self.ui.write(
            Text.assemble(
                ("✦ ", palette.ACCENT),
                ("Let's set up this engagement. What would you like to test?", ""),
            )
        )
        user = await self._read_input("Your reply")
        for _ in range(ONBOARDING_TURNS):
            path = _existing_scope_file(user)
            if path is not None:
                return await self._load_scope_path(path)
            self.ui.activity("thinking…")
            try:
                with llm_call_context(agent="onboarding", purpose="scope collection"):
                    result = await agent.run(user, deps=None, model_settings=self._settings(), message_history=history)
            finally:
                self.ui.activity(None)
            history = result.all_messages()
            self.usage.record(result.usage)
            self._refresh_status()
            turn = result.output
            self.ui.write(Text.assemble(("✦ ", palette.ACCENT), (turn.say, "")))
            if turn.ready:
                try:
                    document = draft_to_document(turn.draft)
                except EngagementError as exc:
                    self.ui.write(Text(str(exc), style=palette.ERROR))
                else:
                    self.ui.write(_scope_panel(document))
                    choice = await self.ui.choose(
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
        default_operator = system_user()
        name = (await self._read_input("Engagement name", default=path.stem)).strip() or path.stem
        operator = (await self._read_input("Operator", default=default_operator)).strip() or default_operator
        return ScopeDocument(name=name, operator=operator, targets=loaded.targets, excluded=loaded.excluded)

    # -- research ------------------------------------------------------------

    async def run_research(self) -> bool:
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
                    )
                )
        except Exception:
            logger.exception("Research planning failed")
            self.ui.write(Text(FAILURE_MESSAGE, style=palette.ERROR))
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
            self.ui.write(Text(f"Target {target} did not respond. No test plan until it does.", style=palette.ERROR))
            return False
        self.research_observations = summary.observations
        return True

    # -- testing -------------------------------------------------------------

    async def run_testing(self) -> bool:
        """Generate, review, persist, and execute the testing plan and executor loop."""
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
                        observations=self.research_observations,
                    )
                )
        except Exception:
            logger.exception("Test planning failed")
            self.ui.write(Text(FAILURE_MESSAGE, style=palette.ERROR))
            return False
        finally:
            self.ui.activity(None)

        reviewed = await self._review_plan(plan, TestingPlan)
        if reviewed is None:
            await self._record_plan_decision(kind="testing", decision="rejected")
            return False

        plan_row = await self._persist_plan(reviewed, kind="testing")
        await self._record_plan_decision(kind="testing", decision="approved", plan_id=plan_row.id)
        steps = await self.repositories.plans.steps(plan_row.id)
        self.ui.activity("executing tests…")
        try:
            summary = await execute_plan(
                dispatcher=self.dispatcher,
                steps=steps,
                phase="testing",
                repositories=self.repositories,
                ui=self.ui,
            )
        finally:
            self.ui.activity(None)

        async def approve_additional(action: ShellAction) -> bool:
            choice = await self.ui.choose(
                f"Executor proposes an extra step:\n{action.purpose}\n$ {action.command}",
                [("run", "Run it"), ("skip", "Skip")],
                default="skip",
            )
            return choice == "run"

        self.ui.activity("executor working…")
        try:
            with llm_call_context(agent="executor", purpose="test execution"):
                await run_executor_loop(
                    agent=build_executor_agent(self.config.default_model, self.config.opencode_api_key),
                    deps=self._deps(),
                    settings=self._settings(),
                    dispatcher=self.dispatcher,
                    repositories=self.repositories,
                    ui=self.ui,
                    plan_summary=_plan_summary(reviewed),
                    observations=summary.observations,
                    phase="testing",
                    plan=plan_row,
                    approve_additional=approve_additional,
                    max_turns=EXECUTOR_TURNS,
                )
        except (QuitApp, QuitRun):
            raise
        except Exception:
            logger.exception("Executor loop failed")
            self.ui.write(Text(FAILURE_MESSAGE, style=palette.ERROR))
            return False
        finally:
            self.ui.activity(None)
        self._refresh_status()
        return True

    # -- plan review ---------------------------------------------------------

    async def _review_plan(self, plan: Plan, model_cls: type[Plan]) -> Plan | None:
        """Show a plan and return the approved/edited plan, or None if rejected."""
        while True:
            self.ui.write(_plan_panel(plan))
            choice = await self.ui.choose(
                "Review plan",
                [("approve", "Approve"), ("edit", "Edit"), ("reject", "Reject"), ("quit", "Quit")],
                default="approve",
            )
            if choice == "approve":
                return plan
            if choice == "edit":
                edited = await self.ui.edit_text(plan_to_yaml(plan), ".yaml")
                try:
                    plan = plan_from_yaml(edited, model_cls)
                except (ValidationError, ValueError, yaml.YAMLError) as exc:
                    logger.info("Plan edit validation failed: %s", exc)
                    self.ui.write(Text("That plan is not valid; showing the previous version.", style=palette.ERROR))
                continue
            if choice == "reject":
                self.ui.write(Text("Plan rejected.", style=palette.WARNING))
                return None
            raise QuitRun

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
                return text
            default = None
            try:
                keep_going = await self.handle_command(command)
            except Exception:
                logger.exception("Command failed: %s", command.split(None, 1)[0])
                self.ui.write(Text("That command failed; see the session log.", style=palette.ERROR))
                continue
            if not keep_going:
                raise QuitApp

    async def command_loop(self) -> None:
        """Read input until the operator exits, handling commands inline."""
        while True:
            text = await self._read_input("", placeholder="Type a message, or /help for commands")
            if not text.strip():
                continue
            self.ui.write(Text("I run approved plans only. Type /help for commands.", style=palette.DIM))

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
        if command == "/usage":
            self.ui.write(_usage_table(self.usage))
            return True
        if command == "/calls":
            await self._handle_calls(arg)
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
        if command == "/permissions":
            await self._handle_permissions(arg)
            return True
        if command == "/model":
            await self._handle_model(arg)
            return True
        if command == "/thinking":
            await self._handle_thinking(arg)
            return True
        self.ui.write(Text(f"Unknown command: {command}. Type /help.", style=palette.WARNING))
        return True

    async def _handle_permissions(self, arg: str) -> None:
        """Show or set the permission preset, loading rules for configured."""
        if not arg:
            self.ui.write(Text(f"Permission preset: {self.permission_engine.preset}"))
            return
        preset = arg.strip().lower()
        if preset not in {"ask", "auto", "configured"}:
            self.ui.write(Text("Use ask, auto, or configured.", style=palette.WARNING))
            return
        rules: list[PermissionRuleSpec] = []
        if preset == "configured" and self.engagement is not None:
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
        table = Table(title=f"LLM calls (last {len(rows)})", expand=True)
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

    async def _handle_model(self, arg: str) -> None:
        """Pick a model from a dialog (then a thinking level), or set one directly."""
        if arg:
            await self._apply_model(arg)
            return
        options = [
            (info.id, f"{info.id}  ·  {info.wire}  ·  {info.retention}  ·  {info.description}")
            for info in MODEL_CATALOG.values()
        ]
        choice = await self.ui.choose("Select a model", options, default=self.config.default_model)
        if await self._apply_model(choice):
            await self._handle_thinking("")

    async def _handle_thinking(self, arg: str) -> None:
        """Pick or set the thinking level."""
        if arg:
            await self._apply_thinking(arg)
            return
        options = [(level, level) for level in THINKING_LEVELS]
        choice = await self.ui.choose("Thinking level", options, default=self.config.thinking_level)
        await self._apply_thinking(choice)

    async def _apply_model(self, model_id: str) -> bool:
        """Resolve and persist a model choice; return True on success."""
        try:
            canonical = resolve_model_id(model_id)
        except DylenError as exc:
            self.ui.write(Text(str(exc), style=palette.WARNING))
            return False
        self.config.default_model = canonical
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

        table = Table(title="Coverage", expand=True)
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
        self._refresh_status(len(findings), coverage)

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
            usage=self.usage.summary(),
            coverage=parts[0] if parts else "cov none",
        )


# -- Rich renderables --------------------------------------------------------


def _plan_panel(plan: Plan) -> Panel:
    body = Text()
    body.append(plan.summary + "\n\n", style="italic dim")
    for step in sorted(plan.steps, key=lambda item: item.ordinal):
        body.append(f"{step.ordinal}. {step.title}", style="bold")
        if step.target:
            body.append(f"  {step.target}", style="dim")
        body.append("\n")
        body.append(f"   {step.purpose}\n", style="")
        body.append(f"   $ {step.command}\n", style="dim")
    title = "Research plan" if isinstance(plan, ResearchPlan) else "Testing plan"
    return Panel(body, title=title, border_style=palette.ACCENT)


def _plan_summary(plan: Plan) -> str:
    lines = [plan.summary, ""]
    for step in sorted(plan.steps, key=lambda item: item.ordinal):
        lines.append(f"{step.ordinal}. {step.title} — {step.purpose}")
        lines.append(f"   $ {step.command}")
    return "\n".join(lines)


def _scope_panel(document: ScopeDocument) -> Panel:
    body = Text()
    body.append(f"engagement {document.name} · operator {document.operator}\n", style="bold")
    body.append(f"default criticality {document.default_criticality}\n", style="dim")
    for target in document.targets:
        body.append(f"  + {target.kind}: {target.value}", style="")
        if target.criticality != "medium":
            body.append(f" ({target.criticality})", style="dim")
        body.append("\n")
    for target in document.excluded:
        body.append(f"  - {target.kind}: {target.value}  excluded\n", style=palette.WARNING)
    return Panel(body, title="Authorized scope", border_style=palette.ACCENT)


def _usage_table(usage: UsageTracker) -> Table:
    table = Table(title="Usage (this run)", expand=True)
    table.add_column("Metric")
    table.add_column("Value", justify="right")
    table.add_row("Requests", str(usage.requests))
    table.add_row("Input tokens", str(usage.input_tokens))
    table.add_row("Output tokens", str(usage.output_tokens))
    table.add_row("Cache-read tokens", str(usage.cache_read_tokens))
    table.add_row("Cache-write tokens", str(usage.cache_write_tokens))
    table.add_row("Cache-hit ratio", f"{usage.cache_hit_ratio:.1%}")
    return table


def _help_table() -> Table:
    table = Table(title="Commands", expand=True)
    table.add_column("Command")
    table.add_column("Purpose")
    table.add_row("/status", "Coverage, scope, action/denial counts, phase")
    table.add_row("/scope", "Show authorized targets")
    table.add_row("/permissions [ask|auto|configured]", "Show or set the permission preset")
    table.add_row("/model [id]", "Pick a model (and thinking level), or set one directly")
    table.add_row("/thinking [level]", "Pick or set the thinking level")
    table.add_row("/usage", "Tokens and cache-hit ratio for this run")
    table.add_row("/calls [n]", "Recent LLM calls from the audit log (default 20)")
    table.add_row("/help", "Show this help")
    table.add_row("/exit", "Exit")
    return table
