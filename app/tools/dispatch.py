"""The gated action pipeline.

Every shell action passes, in order: the destructive ceiling (non-overridable),
ScopeGate (deterministic, fail-closed), and the permission engine. Only then
does it execute; the command, output, scope and permission verdicts, evidence,
coverage, and audit record are all written. Coverage and finding actions are
recorded too and must link evidence.
"""

from __future__ import annotations

import logging
import asyncio
import hashlib
import json
import os
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any, Protocol
from urllib.parse import urljoin, urlsplit

import httpx

from app.agent.schemas import (
    Action,
    AskUserAction,
    BrowserAction,
    FindingAction,
    FinishAction,
    HttpAction,
    ListFilesAction,
    ReadFileAction,
    ReadEvidenceAction,
    ReadSkillAction,
    RecordTestAction,
    RunScriptAction,
    ShellAction,
    WriteFileAction,
    action_to_json,
)
from app.engagement.models import Engagement, ScopeTarget
from app.security.destructive import classify
from app.security.permissions import PermissionEngine, PermissionVerdict
from app.security.policy import DiscoveryPolicy, engagement_policy_path, save_engagement_policy
from app.security.redaction import redact, redact_headers
from app.security.scope import ScopeDecision, ScopeGate
from app.security.targets import analyze_command, bounded_dns_lookup_host, classify_target, primary_tool, strip_host_port
from app.skills.exceptions import SkillNotFoundError, SkillValidationError
from app.storage.audit import AuditRepository
from app.storage.blobs import BlobStore
from app.storage.repositories import Repositories
from app.storage.session_dir import append_transcript
from app.tools.shell import run_shell
from app.tools.workspace import MAX_FILE_BYTES, MAX_IMAGE_BYTES, is_workspace_image, list_workspace_files, read_workspace_file, read_workspace_image, run_workspace_script, workspace_path, write_workspace_file, write_workspace_image

OBSERVATION_PROMPT_LIMIT = 4000
OBSERVATION_SAVE_LIMIT = 100_000

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Observation:
    """The result of one dispatched action, fed back to the model.

    ``summary`` is the compact, model-facing view. ``persisted`` is the fuller
    record stored with the plan step, so a resumed session can rebuild what a
    step actually returned without paying to put all of it in the prompt. Image
    bytes are transient inputs for the next relevant model turn.
    """

    kind: str
    status: str
    summary: str
    persisted: str | None = None
    action_id: int | None = None
    evidence_id: int | None = None
    exit_code: int | None = None
    command: str | None = None
    output: str | None = None
    scope_rule: str | None = None
    image_data: bytes | None = None
    image_media_type: str | None = None

    def to_prompt(self) -> str:
        """Render the observation as the model's next input."""
        return self.summary


class Approver(Protocol):
    """Interactive approvals and questions for the dispatcher."""

    async def approve_action(
        self, *, command: str, purpose: str, target: str | None, reason: str,
        config_path: str | None = None, config_version: str | None = None,
        required_change: str | None = None, expected_effect: str | None = None,
        decision_type: str = "action",
    ) -> str:
        """Return one of the choices shown for this pending action."""

    async def ask(
        self, question: str, *, secret: bool = False, default: str | None = None,
        suggested_answers: list[str] | None = None,
    ) -> str:
        """Return the operator's free-text answer."""

    def is_stop_requested(self) -> bool:
        """Return whether the operator canceled pending execution."""


DEFAULT_APPROVER: Approver | None = None


class _ObservedLinks(HTMLParser):
    """Collect literal HTML links from one captured response."""

    def __init__(self) -> None:
        super().__init__()
        self.links: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Retain href/src values from markup, never inferred paths."""
        for key, value in attrs:
            if key in {"href", "src"} and value:
                self.links.add(value)


class _PinnedScopeTransport(httpx.AsyncHTTPTransport):
    """Connect to the IP vetted by ScopeGate while retaining Host and TLS SNI."""

    def __init__(self, resolved_ip: str, *, limits: httpx.Limits) -> None:
        super().__init__(limits=limits)
        self.resolved_ip = resolved_ip

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """Prevent a second DNS lookup from changing the approved destination."""
        hostname = request.url.host
        request.extensions["sni_hostname"] = hostname
        request.url = request.url.copy_with(host=self.resolved_ip)
        return await super().handle_async_request(request)


def _now() -> datetime:
    """Return the current timezone-aware UTC time."""
    return datetime.now(timezone.utc)


def truncate(text: str, limit: int) -> str:
    """Bound text length, marking where it was cut."""
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n[truncated at {limit} chars]"


def _workspace_text(text: str, evidence_id: int) -> str:
    """Fit a browser observation in a workspace text file while preserving its evidence reference."""
    encoded = text.encode("utf-8")
    if len(encoded) <= MAX_FILE_BYTES:
        return text
    marker = f"\n[truncated in Engagement Files; full observation is evidence #{evidence_id}]"
    return encoded[:MAX_FILE_BYTES - len(marker.encode("utf-8"))].decode("utf-8", errors="ignore") + marker


def _body_size(value: Any) -> int:
    """Return a stable UTF-8 size estimate for a structured request body."""
    if value is None:
        return 0
    if isinstance(value, bytes):
        return len(value)
    if isinstance(value, str):
        return len(value.encode())
    return len(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode())


class ActionDispatcher:
    """Runs every action behind ScopeGate, permissions, and evidence capture."""

    def __init__(
        self,
        *,
        session_id: str,
        engagement: Engagement,
        scope_gate: ScopeGate,
        permission_engine: PermissionEngine,
        repositories: Repositories,
        blobs: BlobStore,
        audit: AuditRepository,
        approver: Approver | None = None,
        discovery_policy: DiscoveryPolicy | None = None,
        workspace_state: dict | None = None,
        on_workspace_change: Callable[[dict], None] | None = None,
        experience: str = "professional",
    ) -> None:
        self.session_id = session_id
        self.engagement = engagement
        self.scope_gate = scope_gate
        self.permission_engine = permission_engine
        self.repos = repositories
        self.blobs = blobs
        self.audit = audit
        self.approver = approver
        self.discovery_policy = discovery_policy
        self.workspace_state = workspace_state or {}
        self.on_workspace_change = on_workspace_change
        self.experience = experience
        self._discovery_rate_lock = asyncio.Lock()
        self._http_semaphore = asyncio.Semaphore(discovery_policy.max_concurrency if discovery_policy else 1)
        self._last_discovery_request_at = 0.0
        self._managed_request_count = int(self.workspace_state.get("managed_request_count", 0))
        self._secret_values: dict[str, str] = {}
        self._secret_identities: dict[str, str] = {}
        self._identity_cookies: dict[str, httpx.Cookies] = {}
        self._browser_session = None
        self._browser_manager = None
        self._browser_contexts: dict[str, Any] = {}
        self._browser_pages: dict[str, Any] = {}
        self._browser_requests: dict[str, list[dict[str, Any]]] = {}
        self._browser_gate_waits: dict[str, int] = {}
        self._browser_gate_pause_started: dict[str, float] = {}
        self._browser_gate_paused_total: dict[str, float] = {}
        self._browser_interaction_authorized: dict[str, bool] = {}
        self._browser_lock = asyncio.Lock()
        self._browser_request_lock = asyncio.Lock()

    def set_discovery_policy(self, policy: DiscoveryPolicy) -> None:
        """Apply the authoritative engagement config and its new limits."""
        self.discovery_policy = policy
        self.permission_engine = PermissionEngine(policy.permission_mode, policy.permission_rules)
        self._http_semaphore = asyncio.Semaphore(policy.max_concurrency)
        entries = [target.to_entry() for target in policy.targets]
        excluded = [target.to_entry().model_copy(update={"excluded": True}) for target in policy.excluded]
        overrides = [target.to_entry() for target in policy.scope_overrides]
        self.scope_gate = ScopeGate(entries, excluded, policy.hard_deny, overrides=overrides, approved_commands=policy.approved_commands)

    async def publish_state(self, **changes: object) -> None:
        """Persist the current investigation snapshot and notify the workspace."""
        self.workspace_state = {**self.workspace_state, **changes}
        if self.discovery_policy is not None:
            self.workspace_state["policy_version"] = self.discovery_policy.fingerprint()
        await self.repos.sessions.set_workspace(self.session_id, investigation_state=self.workspace_state)
        if self.on_workspace_change is not None:
            self.on_workspace_change(self.workspace_state)

    async def queue_operator_input(self, message: str, guidance: str | None = None) -> None:
        """Preserve the operator's reasoning or direction for the next test decision."""
        pending = list(self.workspace_state.get("pending_operator_input", []))
        pending.append({"message": message[:1000], "guidance": (guidance or "")[:1000]})
        await self.publish_state(pending_operator_input=pending[-5:])

    async def take_operator_input(self) -> list[dict[str, str]]:
        """Consume queued operator input exactly once before the next agent turn."""
        pending = list(self.workspace_state.get("pending_operator_input", []))
        if pending:
            await self.publish_state(pending_operator_input=[])
        return pending

    async def _count_managed_request(self) -> None:
        """Persist one HTTP/browser/DNS request against the engagement budget."""
        self._managed_request_count += 1
        await self.publish_state(managed_request_count=self._managed_request_count)

    async def dispatch(
        self,
        action: Action,
        *,
        plan_step_id: int | None = None,
        phase: str = "research",
        target: str | None = None,
        on_chunk: Callable[[str], None] | None = None,
        on_start_stream: Callable[[str], Any] | None = None,
    ) -> Observation:
        """Dispatch one action and return its observation."""
        if isinstance(action, ShellAction):
            return await self._shell(
                action,
                plan_step_id=plan_step_id,
                phase=phase,
                target=target,
                on_chunk=on_chunk,
                on_start_stream=on_start_stream,
            )
        if isinstance(action, HttpAction):
            return await self._http(action, phase=phase, plan_step_id=plan_step_id)
        if isinstance(action, BrowserAction):
            return await self._browser(action, phase=phase, plan_step_id=plan_step_id)
        if isinstance(action, (ReadEvidenceAction, ReadSkillAction, ListFilesAction)):
            return await self._read_resources(action, phase=phase, plan_step_id=plan_step_id)
        if isinstance(action, (WriteFileAction, ReadFileAction, RunScriptAction)):
            return await self._workspace_file(action, phase=phase, plan_step_id=plan_step_id)
        if isinstance(action, RecordTestAction):
            return await self._record_test(action)
        if isinstance(action, FindingAction):
            return await self._finding(action, plan_step_id=plan_step_id)
        if isinstance(action, AskUserAction):
            return await self._ask(action)
        if isinstance(action, FinishAction):
            return Observation(kind="finish", status="finished", summary=action.summary)
        return Observation(kind=getattr(action, "kind", "unknown"), status="error", summary="unsupported action")

    async def _workspace_file(self, action: WriteFileAction | ReadFileAction | RunScriptAction, *, phase: str, plan_step_id: int | None) -> Observation:
        """Gate one engagement-local file action and retain its audit trail."""
        image_data = None
        try:
            path = workspace_path(self.engagement.id, action.name)
            if isinstance(action, ReadFileAction) and is_workspace_image(action.name):
                image_data = read_workspace_image(self.engagement.id, action.name)
                source = ""
            else:
                source = read_workspace_file(self.engagement.id, action.name) if isinstance(action, (ReadFileAction, RunScriptAction)) else action.content
            if isinstance(action, WriteFileAction) and len(source.encode("utf-8")) > 65_536:
                raise ValueError("Engagement file exceeds the size limit.")
        except (OSError, UnicodeError, ValueError):
            logger.exception("Engagement file action rejected")
            await self.audit.append(engagement_id=self.engagement.id, event_type="workspace_file_denied", session_id=self.session_id, payload={"kind": action.kind, "name": redact(action.name)})
            return Observation(action.kind, "denied", "The engagement file is unavailable, unsupported, or outside the workspace.")

        source_hash = hashlib.sha256(image_data if image_data is not None else source.encode("utf-8")).hexdigest()
        request = {"kind": action.kind, "name": action.name, "source_sha256": source_hash}
        if isinstance(action, RunScriptAction):
            request.update({
                "arguments_sha256": hashlib.sha256(json.dumps(action.arguments).encode()).hexdigest(),
                "argument_count": len(action.arguments),
                "intended_targets": [redact(item) for item in action.intended_targets],
                "expected_effect": action.expected_effect,
                "timeout_seconds": action.timeout_seconds,
            })
        action_row = await self.repos.actions.create(
            session_id=self.session_id, plan_step_id=plan_step_id,
            seq=await self.repos.actions.next_seq(self.session_id), kind=action.kind,
            request=request,
        )
        await self.repos.scope_decisions.add(
            session_id=self.session_id, action_id=action_row.id, target_raw=str(path),
            target_kind="engagement_file", resolved_ips=[], decision="allow",
            reason="file is confined to this engagement workspace", rule_matched="engagement_workspace",
        )
        await self.audit.append(
            engagement_id=self.engagement.id, event_type="scope_decision", session_id=self.session_id,
            payload={"action_id": action_row.id, "kind": action.kind, "name": action.name, "decision": "allow"},
        )

        if isinstance(action, RunScriptAction):
            digest = source_hash
            if action.source_sha256 and action.source_sha256 != digest:
                await self._finish_action(action_row.id, "error", None)
                return Observation(action.kind, "error", "The script changed since it was prepared; review its current source before running.", action_id=action_row.id)
            if self.discovery_policy is None:
                await self._finish_action(action_row.id, "error", None)
                return Observation(action.kind, "error", "engagement.yaml could not be loaded; repair the configuration before running scripts", action_id=action_row.id)
            run_action = action.model_copy(update={"source_sha256": digest})
            for intended_target in action.intended_targets:
                scope = await self.scope_gate.check(intended_target)
                if scope.allowed:
                    continue
                if "could not resolve host" in scope.reason:
                    await self._finish_action(action_row.id, "error", None)
                    return Observation(action.kind, "error", "A declared script target could not be resolved; correct the target before running.", action_id=action_row.id)
                choice = await self._approve(action_row.id, run_action, intended_target, scope.reason, block_type="scope", scope_decision=scope, scope_target=intended_target)
                if choice == "once":
                    scope = await self.scope_gate.check(intended_target, approved_once=True)
                elif choice == "engagement":
                    scope = await self.scope_gate.check(intended_target)
                if not scope.allowed:
                    await self._finish_action(action_row.id, "skipped_by_user", None)
                    return Observation(action.kind, "skipped", "Script skipped because its declared target remains outside the configured scope.", action_id=action_row.id)

            policy = self.discovery_policy
            script_disabled = not policy.scripts_enabled
            command = f"{action.name} sha256:{self._action_digest(run_action)}"
            verdict = self.permission_engine.resolve(tool="run_script", command=command, destructive_level="ask", scope_allowed=True)
            if not policy.scripts_enabled:
                choice = await self._approve(
                    action_row.id, run_action, str(path), "scripts_enabled is false in engagement.yaml",
                    block_type="scripts_disabled",
                )
            elif verdict.decision == "allow" and verdict.source == "rule":
                choice = "engagement"
            elif self.approver is not None and not self.approver.is_stop_requested():
                declared = ", ".join(redact(item) for item in action.intended_targets) or "none"
                choice = await self._approve(
                    action_row.id, run_action, str(path),
                    f"Review the exact saved source ({digest}). Declared targets: {declared}. Script execution is not network-isolated; its access is limited by the host/container environment, not ScopeGate.",
                )
            else:
                choice = "skip"
            if choice not in {"once", "engagement"} or self.approver is not None and self.approver.is_stop_requested():
                await self._record_permission(action_row.id, PermissionVerdict("ask", "user", "operator skipped script execution"), destructive_level="ask")
                await self._finish_action(action_row.id, "skipped_by_user", None)
                return Observation(action.kind, "skipped", "Script did not run.", action_id=action_row.id)
            policy = self.discovery_policy or policy
            await self._record_permission(action_row.id, PermissionVerdict("allow", "user", "operator approved the reviewed script action"), destructive_level="ask")
            try:
                timeout = min(action.timeout_seconds, policy.script_timeout_seconds)
                arguments = [self._resolve_secret_refs(value) for value in action.arguments]
                result = await run_workspace_script(self.engagement.id, action.name, source, timeout, arguments)
            except (OSError, RuntimeError, ValueError):
                logger.exception("Approved script runner failed for %s", action.name)
                await self._finish_action(action_row.id, "error", None)
                return Observation(action.kind, "error", "The approved script could not run.", action_id=action_row.id)
            await self.repos.actions.finish(action_row.id, status="timeout" if result.timed_out else ("ok" if result.exit_code == 0 else "error"), exit_code=result.exit_code, duration_ms=result.duration_ms, started_at=_now())
            output = redact(result.stdout + ("\n" + result.stderr if result.stderr else ""))
            blob = self.blobs.put_text(output)
            empty = self.blobs.put_text("")
            evidence = await self.repos.evidence.add(
                session_id=self.session_id, action_id=action_row.id, kind="script", command=f"script {action.name}",
                exit_code=result.exit_code, stdout_hash=blob.sha256, stdout_path=str(blob.path), stdout_bytes=blob.size,
                stderr_hash=empty.sha256, stderr_path=str(empty.path), stderr_bytes=0,
                redacted_summary=f"script {action.name} -> exit {result.exit_code}", meta={"phase": phase, "source_sha256": digest},
            )
            await self.audit.append(engagement_id=self.engagement.id, event_type="script_executed", session_id=self.session_id, payload={"action_id": action_row.id, "name": action.name, "exit_code": result.exit_code})
            return Observation(action.kind, "ok" if result.exit_code == 0 else ("timeout" if result.timed_out else "error"), truncate(f"evidence #{evidence.id}: script {action.name} -> exit {result.exit_code}\n{output}", OBSERVATION_PROMPT_LIMIT), action_id=action_row.id, evidence_id=evidence.id, exit_code=result.exit_code, command=f"script {action.name}", output=truncate(output, OBSERVATION_SAVE_LIMIT))

        if isinstance(action, WriteFileAction):
            try:
                write_workspace_file(self.engagement.id, action.name, source)
            except (OSError, ValueError):
                logger.exception("Could not save engagement file %s", action.name)
                await self._finish_action(action_row.id, "error", None)
                return Observation(action.kind, "error", "Engagement file could not be saved.", action_id=action_row.id)
        await self._record_permission(action_row.id, PermissionVerdict("allow", "workspace", "engagement-local file action"), destructive_level="none")
        await self._finish_action(action_row.id, "ok", 0)
        await self.audit.append(engagement_id=self.engagement.id, event_type="workspace_file_action", session_id=self.session_id, payload={"action_id": action_row.id, "kind": action.kind, "name": action.name})
        if isinstance(action, ReadFileAction):
            if image_data is not None:
                return Observation(action.kind, "ok", f"Engagement screenshot {action.name} is attached. Describe only what is visible and distinguish observations from inferences.", action_id=action_row.id, image_data=image_data, image_media_type="image/png")
            return Observation(action.kind, "ok", truncate(f"Engagement file {action.name}:\n{redact(source)}", OBSERVATION_PROMPT_LIMIT), action_id=action_row.id)
        return Observation(action.kind, "ok", f"Saved {action.name} in this engagement's workspace.", action_id=action_row.id)

    async def _read_resources(self, action: ReadEvidenceAction | ReadSkillAction | ListFilesAction, *, phase: str, plan_step_id: int | None) -> Observation:
        """Read one session-owned evidence, skill resource, or workspace listing."""
        row = await self.repos.actions.create(
            session_id=self.session_id, plan_step_id=plan_step_id,
            seq=await self.repos.actions.next_seq(self.session_id), kind=action.kind,
            request=action_to_json(action),
        )
        image_data = None
        try:
            if isinstance(action, ReadEvidenceAction):
                evidence = await self.repos.evidence.get_for_session(self.session_id, action.evidence_id)
                if evidence is None:
                    raise ValueError("evidence is not part of the current session")
                if evidence.kind == "browser_screenshot":
                    screenshot_data = self.blobs.get(evidence.stdout_hash)
                    if len(screenshot_data) <= MAX_IMAGE_BYTES:
                        image_data = screenshot_data
                        result = f"Evidence #{evidence.id} is an attached browser screenshot. Describe only visible details and distinguish observations from inferences."
                    else:
                        result = f"Evidence #{evidence.id} is a browser screenshot that exceeds the image input size limit, so it was not attached. Read its rendered-page text evidence; the screenshot remains retained in session evidence."
                else:
                    raw = self.blobs.get(evidence.stdout_hash).decode("utf-8", errors="replace")
                    content = redact(raw[action.offset:action.offset + action.max_chars])
                    result = f"Evidence #{evidence.id} ({evidence.kind}; {evidence.command}):\n{content}"
            elif isinstance(action, ReadSkillAction):
                from app.skills import discover_skills

                registry = discover_skills()
                skill = registry.load(action.skill_name)
                if action.resource:
                    content = registry.read_resource(action.skill_name, action.resource)
                    result = f"Skill {action.skill_name} resource {action.resource}:\n{content[:30_000]}"
                else:
                    result = f"Skill {action.skill_name}: {skill.metadata.description}\n\n{skill.body[:30_000]}\n\nResources: {', '.join(skill.resources) or 'none'}"
            else:
                files = list_workspace_files(self.engagement.id)
                result = "Engagement workspace files:\n" + ("\n".join(files) if files else "(empty)")
            await self._finish_action(row.id, "ok", 0)
            await self.audit.append(engagement_id=self.engagement.id, event_type="workspace_resource_read", session_id=self.session_id, payload={"action_id": row.id, "kind": action.kind})
            return Observation(action.kind, "ok", truncate(redact(result), OBSERVATION_PROMPT_LIMIT), action_id=row.id, output=truncate(redact(result), OBSERVATION_SAVE_LIMIT), image_data=image_data, image_media_type="image/png" if image_data is not None else None)
        except (OSError, UnicodeError, ValueError, SkillNotFoundError, SkillValidationError):
            logger.exception("Session resource read failed for %s", action.kind)
            await self._finish_action(row.id, "error", None)
            return Observation(action.kind, "error", "The requested session resource is unavailable or invalid.", action_id=row.id)

    async def _browser_page(self, identity: str) -> tuple[Any, Any]:
        """Connect to the configured Chromium CDP endpoint or local Playwright browser."""
        async with self._browser_lock:
            if self._browser_session is None:
                try:
                    from playwright.async_api import async_playwright
                except ImportError as exc:
                    from app.environment import auto_install_package
                    installed = await auto_install_package("playwright>=1.49,<2")
                    if installed:
                        try:
                            from playwright.async_api import async_playwright
                        except ImportError:
                            raise RuntimeError("Playwright is not available in this Python runtime.") from exc
                    else:
                        raise RuntimeError("Playwright is not installed in this runtime. Run 'make install' or 'pip install playwright' to enable browser actions.") from exc
                self._browser_manager = await async_playwright().start()
                host = os.environ.get("CDP_HOST", "localhost")
                port = os.environ.get("CDP_PORT", "9222")
                cdp_url = f"http://{host}:{port}"
                try:
                    self._browser_session = await self._browser_manager.chromium.connect_over_cdp(cdp_url, timeout=3_000)
                except Exception as cdp_exc:
                    logger.info("CDP endpoint %s not active, falling back to local Chromium: %s", cdp_url, cdp_exc)
                    try:
                        self._browser_session = await self._browser_manager.chromium.launch(headless=True)
                    except Exception as launch_exc:
                        from app.environment import ensure_playwright_browsers
                        installed_browser = await ensure_playwright_browsers()
                        if installed_browser:
                            try:
                                self._browser_session = await self._browser_manager.chromium.launch(headless=True)
                            except Exception as second_launch_exc:
                                raise RuntimeError(f"Could not launch local Chromium: {second_launch_exc}") from second_launch_exc
                        else:
                            raise RuntimeError(
                                f"Could not connect to CDP ({cdp_url}) or launch local Chromium. "
                                f"Ensure Playwright browser binaries are installed ('playwright install chromium') or Docker browser is running."
                            ) from launch_exc
            context = self._browser_contexts.get(identity)
            if context is None:
                context = await self._browser_session.new_context(service_workers="block")
                timeout = self.discovery_policy.browser_timeout_seconds if self.discovery_policy else 30
                context.set_default_timeout(timeout * 1000)
                await context.route("**/*", lambda route: self._route_browser_request(route, identity))
                await context.route_web_socket("**/*", lambda websocket: self._route_browser_websocket(websocket, identity))
                context.on("response", lambda response: self._record_browser_response(identity, response))
                self._browser_contexts[identity] = context
                self._browser_requests[identity] = []
            page = self._browser_pages.get(identity)
            if page is None or page.is_closed():
                page = await context.new_page()
                self._browser_pages[identity] = page
            return context, page

    def _begin_browser_gate_wait(self, identity: str) -> None:
        """Mark a routed network request as waiting before it reaches the browser."""
        waiting = self._browser_gate_waits.get(identity, 0)
        if waiting == 0:
            self._browser_gate_pause_started[identity] = asyncio.get_running_loop().time()
        self._browser_gate_waits[identity] = waiting + 1

    def _end_browser_gate_wait(self, identity: str) -> None:
        """Accumulate the exact time spent holding requests for a gate decision."""
        waiting = self._browser_gate_waits.get(identity, 0)
        if waiting <= 1:
            started = self._browser_gate_pause_started.pop(identity, None)
            if started is not None:
                elapsed = asyncio.get_running_loop().time() - started
                self._browser_gate_paused_total[identity] = self._browser_gate_paused_total.get(identity, 0.0) + elapsed
            self._browser_gate_waits.pop(identity, None)
            return
        self._browser_gate_waits[identity] = waiting - 1

    async def _close_browser_page(self, page: Any, task: asyncio.Task[Any]) -> None:
        """Cancel the browser operation and close its page to abort network activity."""
        task.cancel()
        try:
            await asyncio.wait_for(page.close(), timeout=2)
        except Exception:
            logger.debug("Browser page did not close cleanly after cancellation")
        await asyncio.gather(task, return_exceptions=True)

    async def _wait_for_browser_operation(self, page: Any, identity: str, operation: Any, timeout_ms: int) -> tuple[bool, Any]:
        """Apply an active-time timeout that pauses while routed requests await decisions."""
        task = asyncio.create_task(operation)
        loop = asyncio.get_running_loop()
        started = loop.time()
        initial_paused = self._browser_gate_paused_total.get(identity, 0.0)
        while not task.done():
            if self.approver is not None and self.approver.is_stop_requested():
                await self._close_browser_page(page, task)
                return False, None
            now = loop.time()
            paused = self._browser_gate_paused_total.get(identity, 0.0) - initial_paused
            if self._browser_gate_waits.get(identity, 0):
                paused += now - self._browser_gate_pause_started[identity]
            remaining = timeout_ms / 1000 - (now - started - paused)
            if remaining <= 0:
                await self._close_browser_page(page, task)
                raise TimeoutError("browser action timed out")
            await asyncio.wait({task}, timeout=min(0.2, remaining))
        return True, task.result()

    async def _record_interrupted_browser_action(self, action_id: int, action: BrowserAction, phase: str, identity: str, page: Any) -> Observation:
        """Retain network observations already collected when the operator stops a browser action."""
        try:
            current_url = redact(page.url)
        except Exception:
            current_url = ""
        snapshot = redact(json.dumps({
            "url": current_url,
            "recent_network": self._browser_requests.get(identity, [])[-100:],
            "interruption": "Stopped by the operator; later page behavior was not observed.",
            "service_worker_note": "Service workers were blocked for request interception; service-worker-backed behavior may differ.",
        }, ensure_ascii=False, indent=2))
        body = self.blobs.put_text(snapshot)
        empty = self.blobs.put_text("")
        evidence = await self.repos.evidence.add(
            session_id=self.session_id, action_id=action_id, kind="browser_partial",
            command=self._action_command(action), exit_code=None,
            stdout_hash=body.sha256, stdout_path=str(body.path), stdout_bytes=body.size,
            stderr_hash=empty.sha256, stderr_path=str(empty.path), stderr_bytes=0,
            redacted_summary="Partial browser observations retained when execution was stopped.",
            meta={"phase": phase, "identity_ref": identity, "url": current_url, "policy_version": self.discovery_policy.fingerprint() if self.discovery_policy else None},
        )
        await self._finish_action(action_id, "canceled", None)
        filename = f"browser-{self.session_id[:8]}-evidence-{evidence.id}.txt"
        try:
            write_workspace_file(self.engagement.id, filename, _workspace_text(snapshot, evidence.id))
            await self.audit.append(engagement_id=self.engagement.id, event_type="browser_evidence_saved_to_workspace", session_id=self.session_id, payload={"evidence_id": evidence.id, "files": [filename]})
            file_note = f"Saved to Engagement Files: {filename}."
        except (OSError, ValueError):
            logger.exception("Could not save partial browser evidence %s in the engagement workspace", evidence.id)
            file_note = "The partial observation remains in session evidence but could not be copied to Engagement Files."
        summary = f"Browser action stopped. Partial network observations are in evidence #{evidence.id}. {file_note}\n{snapshot}"
        return Observation("browser", "canceled", truncate(summary, OBSERVATION_PROMPT_LIMIT), persisted=truncate(summary, OBSERVATION_SAVE_LIMIT), action_id=action_id, evidence_id=evidence.id, output=truncate(summary, OBSERVATION_SAVE_LIMIT))

    async def _browser(self, action: BrowserAction, *, phase: str, plan_step_id: int | None) -> Observation:
        """Navigate and inspect rendered pages using identity-isolated contexts."""
        safe_request = action.model_dump(exclude={"value", "credential_ref"})
        if action.value is not None:
            safe_request["value_sha256"] = hashlib.sha256(action.value.encode()).hexdigest()
        if action.credential_ref is not None:
            safe_request["credential_ref"] = "<session-secret-reference>"
        safe_request["sha256"] = self._action_digest(action)
        row = await self.repos.actions.create(
            session_id=self.session_id, plan_step_id=plan_step_id,
            seq=await self.repos.actions.next_seq(self.session_id), kind="browser", request=safe_request,
        )
        policy = self.discovery_policy
        if policy is None:
            await self._finish_action(row.id, "error", None)
            return Observation("browser", "error", "engagement.yaml could not be loaded; repair the configuration before browser testing", action_id=row.id)
        identity = action.identity_ref or "anonymous"
        try:
            if not policy.browser_enabled:
                choice = await self._approve(row.id, action, action.url, "browser_enabled is false in engagement.yaml", block_type="browser_disabled")
                if choice not in {"once", "engagement"}:
                    await self._finish_action(row.id, "skipped_by_user", None)
                    return Observation("browser", "skipped", "Browser action skipped by the operator.", action_id=row.id)
            if action.operation == "navigate" and (not action.url or urlsplit(action.url).scheme not in {"http", "https"} or not urlsplit(action.url).hostname):
                await self._finish_action(row.id, "error", None)
                return Observation("browser", "error", "Browser navigation needs an HTTP(S) URL.", action_id=row.id)
            _, page = await self._browser_page(identity)
            if self.approver is not None and self.approver.is_stop_requested():
                await self._finish_action(row.id, "canceled", None)
                return Observation("browser", "canceled", "Browser action canceled before execution.", action_id=row.id)
            interactive = action.operation in {"click", "fill", "select", "press"}
            if interactive:
                _, command = self._permission_rule(action)
                verdict = self.permission_engine.resolve(tool="browser", command=command, destructive_level="ask", scope_allowed=True)
                if verdict.decision != "allow" or verdict.source != "rule":
                    choice = await self._approve(row.id, action, page.url, verdict.reason, block_type="permission")
                    if choice not in {"once", "engagement"}:
                        await self._record_permission(row.id, PermissionVerdict("ask", "user", "operator skipped browser interaction"), destructive_level="ask")
                        await self._finish_action(row.id, "skipped_by_user", None)
                        return Observation("browser", "skipped", "Browser interaction skipped by the operator.", action_id=row.id)
                await self._record_permission(row.id, PermissionVerdict("allow", "user", "operator approved browser interaction"), destructive_level="ask")
                self._browser_interaction_authorized[identity] = True

            try:
                timeout = min(action.timeout_seconds, policy.browser_timeout_seconds) * 1000
                async def perform() -> tuple[str, bytes | None]:
                    """Run the requested browser action and capture its result."""
                    if action.operation == "navigate":
                        await page.goto(action.url, wait_until="domcontentloaded", timeout=0)
                    elif action.operation == "click":
                        if not action.selector:
                            raise ValueError("a selector is required")
                        await page.locator(action.selector).click(timeout=0)
                    elif action.operation == "fill":
                        if not action.selector:
                            raise ValueError("a selector is required")
                        value = self._secret_values.get(action.credential_ref, "") if action.credential_ref else self._resolve_secret_refs(action.value or "")
                        if action.credential_ref and not value:
                            raise ValueError("secret reference is not available")
                        await page.locator(action.selector).fill(value, timeout=0)
                    elif action.operation == "select":
                        if not action.selector or action.value is None:
                            raise ValueError("a selector and value are required")
                        await page.locator(action.selector).select_option(self._resolve_secret_refs(action.value), timeout=0)
                    elif action.operation == "press":
                        if not action.selector or not action.value:
                            raise ValueError("a selector and key are required")
                        await page.locator(action.selector).press(action.value, timeout=0)

                    if action.operation == "network":
                        snapshot = json.dumps(self._browser_requests.get(identity, [])[-100:], indent=2, ensure_ascii=False)
                    else:
                        snapshot = await self._browser_snapshot(page, identity)
                    screenshot = await page.screenshot(full_page=True, timeout=0) if action.operation == "screenshot" else None
                    return snapshot, screenshot

                completed, result = await self._wait_for_browser_operation(page, identity, perform(), timeout)
                if not completed:
                    return await self._record_interrupted_browser_action(row.id, action, phase, identity, page)
            finally:
                self._browser_interaction_authorized[identity] = False

            snapshot, screenshot = result
            safe_snapshot = redact(snapshot)
            body_blob = self.blobs.put_text(safe_snapshot)
            empty = self.blobs.put_text("")
            evidence_kind = "browser_screenshot" if screenshot is not None else "browser"
            result_blob = self.blobs.put_bytes(screenshot) if screenshot is not None else body_blob
            summary = f"Browser {action.operation} {redact(page.url)}"
            evidence = await self.repos.evidence.add(
                session_id=self.session_id, action_id=row.id, kind=evidence_kind,
                command=self._action_command(action), exit_code=0,
                stdout_hash=result_blob.sha256, stdout_path=str(result_blob.path), stdout_bytes=result_blob.size,
                stderr_hash=empty.sha256, stderr_path=str(empty.path), stderr_bytes=0,
                redacted_summary=redact(summary),
                meta={"phase": phase, "identity_ref": identity, "url": redact(page.url), "policy_version": policy.fingerprint(), "service_workers": "blocked"},
            )
            snapshot_evidence = evidence
            if screenshot is not None:
                snapshot_evidence = await self.repos.evidence.add(
                    session_id=self.session_id, action_id=row.id, kind="browser_snapshot",
                    command=self._action_command(action), exit_code=0,
                    stdout_hash=body_blob.sha256, stdout_path=str(body_blob.path), stdout_bytes=body_blob.size,
                    stderr_hash=empty.sha256, stderr_path=str(empty.path), stderr_bytes=0,
                    redacted_summary=redact(f"Rendered page details accompanying browser screenshot evidence #{evidence.id}."),
                    meta={"phase": phase, "identity_ref": identity, "url": redact(page.url), "screenshot_evidence_id": evidence.id},
                )
            workspace_files = []
            workspace_copy_failed = False
            evidence_prefix = f"browser-{self.session_id[:8]}-evidence-{snapshot_evidence.id}"
            snapshot_name = f"{evidence_prefix}.txt"
            try:
                write_workspace_file(self.engagement.id, snapshot_name, _workspace_text(safe_snapshot, snapshot_evidence.id))
                workspace_files.append(snapshot_name)
            except (OSError, ValueError):
                logger.exception("Could not save browser observation %s in the engagement workspace", evidence.id)
                workspace_copy_failed = True
            screenshot_name = None
            screenshot_saved = False
            image_for_model = screenshot if screenshot is not None and len(screenshot) <= MAX_IMAGE_BYTES else None
            if screenshot is not None:
                screenshot_name = f"browser-{self.session_id[:8]}-evidence-{evidence.id}.png"
                try:
                    write_workspace_image(self.engagement.id, screenshot_name, screenshot)
                    workspace_files.append(screenshot_name)
                    screenshot_saved = True
                except ValueError:
                    logger.exception("Could not save browser screenshot %s in the engagement workspace", evidence.id)
                    workspace_copy_failed = True
                except OSError:
                    logger.exception("Could not save browser screenshot %s in the engagement workspace", evidence.id)
                    workspace_copy_failed = True
            if workspace_files:
                await self.audit.append(engagement_id=self.engagement.id, event_type="browser_evidence_saved_to_workspace", session_id=self.session_id, payload={"evidence_id": evidence.id, "snapshot_evidence_id": snapshot_evidence.id, "files": workspace_files})
            await self._finish_action(row.id, "ok", 0)
            await self.audit.append(engagement_id=self.engagement.id, event_type="browser_action", session_id=self.session_id, payload={"action_id": row.id, "operation": action.operation, "url": redact(page.url), "evidence_id": evidence.id})
            if action.operation != "network":
                await self._publish_application_surface(identity, page, safe_snapshot)
            observation_text = (
                f"evidence #{evidence.id}: {summary}\n"
                + (f"Rendered page details are evidence #{snapshot_evidence.id}.\n" if screenshot is not None else "")
                + "Service workers were blocked so browser request interception can be applied. "
                + "This can change service-worker-backed behavior; treat any affected workflow as unverified.\n"
                + f"Engagement Files: {', '.join(workspace_files) if workspace_files else 'the observation could not be copied; session evidence remains available.'}\n"
                + (f"Screenshot attached for visual inspection and saved as {screenshot_name}.\n" if image_for_model is not None and screenshot_saved else "Screenshot attached for visual inspection, but its Files copy could not be saved.\n" if image_for_model is not None else "")
                + (f"The screenshot exceeds the {MAX_IMAGE_BYTES // 1_048_576} MiB image limit; the rendered page snapshot and session evidence remain available.\n" if screenshot is not None and image_for_model is None else "")
                + ("Some browser evidence could not be copied to Engagement Files. See the session evidence reference above.\n" if workspace_copy_failed else "")
                + f"{safe_snapshot if image_for_model is None else 'Screenshot captured; page details follow.'}"
            )
            return Observation("browser", "ok", truncate(observation_text, OBSERVATION_PROMPT_LIMIT), persisted=truncate(observation_text, OBSERVATION_SAVE_LIMIT), action_id=row.id, evidence_id=evidence.id, output=truncate(observation_text, OBSERVATION_SAVE_LIMIT), image_data=image_for_model, image_media_type="image/png" if image_for_model is not None else None)
        except Exception as exc:
            if self.approver is not None and self.approver.is_stop_requested():
                await self._finish_action(row.id, "canceled", None)
                return Observation("browser", "canceled", "Browser action canceled while awaiting approval.", action_id=row.id)
            logger.exception("Browser action failed for operation %s: %s", action.operation, exc)
            await self._finish_action(row.id, "error", None)
            err_msg = str(exc) if isinstance(exc, (RuntimeError, ValueError)) and str(exc) else "Browser action failed. Review the target, selector, and browser connection, then retry."
            return Observation("browser", "error", err_msg, action_id=row.id)

    async def _browser_snapshot(self, page: Any, identity: str) -> str:
        """Capture useful rendered-page structure without retaining field values."""
        title = await page.title()
        body = await page.locator("body").inner_text(timeout=5_000)
        structures = await page.evaluate("""() => ({
            forms: [...document.forms].map(form => ({
                action: form.action,
                method: (form.method || 'GET').toUpperCase(),
                fields: [...form.elements].filter(el => el.name || el.id).map(el => ({
                    tag: el.tagName.toLowerCase(), name: el.name || '', id: el.id || '',
                    type: el.type || '', label: el.labels?.[0]?.innerText || '',
                    required: Boolean(el.required), autocomplete: el.autocomplete || ''
                }))
            })),
            links: [...document.querySelectorAll('a[href]')].slice(0, 100).map(a => ({text: (a.innerText || '').trim(), href: a.href})),
            controls: [...document.querySelectorAll('button,[role=button],input[type=submit]')].slice(0, 100).map(el => ({
                text: (el.innerText || el.value || '').trim(), type: el.type || '', id: el.id || '', name: el.name || ''
            }))
        })""")
        payload = {
            "url": page.url,
            "title": title,
            "text": body[:30_000],
            "application_surface": structures,
            "recent_network": self._browser_requests.get(identity, [])[-10:],
            "network_control": {
                "service_workers": "blocked for request interception",
                "interpretation": "Service-worker-backed application behavior may differ from normal operation.",
            },
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)

    async def _publish_application_surface(self, identity: str, page: Any, snapshot: str) -> None:
        """Keep a compact, session-local map of observed pages and forms for adaptive tests."""
        try:
            data = json.loads(snapshot)
            item = {
                "url": redact(data.get("url", "")), "title": redact(data.get("title", "")),
                "identity_ref": identity, "application_surface": data.get("application_surface", {}),
            }
            surfaces = list(self.workspace_state.get("application_surfaces", []))
            surfaces = [existing for existing in surfaces if not (existing.get("url") == item["url"] and existing.get("identity_ref") == identity)]
            surfaces.append(item)
            await self.publish_state(application_surfaces=surfaces[-100:])
        except (TypeError, ValueError):
            logger.exception("Could not update application surface map")

    def _record_browser_response(self, identity: str, response: Any) -> None:
        """Attach a response status to the latest matching request in the identity log."""
        entries = self._browser_requests.get(identity, [])
        url = redact(response.url)
        method = response.request.method
        for item in reversed(entries):
            if item.get("url") == url and item.get("method") == method and item.get("status") is None:
                item["status"] = response.status
                break

    async def _route_browser_request(self, route: Any, identity: str) -> None:
        """Fail closed if a browser request gate encounters an internal error."""
        self._begin_browser_gate_wait(identity)
        try:
            await self._authorize_browser_request(route, identity)
        except Exception:
            if self.approver is not None and self.approver.is_stop_requested():
                logger.debug("Browser request canceled while waiting for operator approval")
            else:
                logger.exception("Browser request gate failed")
            try:
                await route.abort()
            except Exception:
                logger.debug("Browser route had already completed")
        finally:
            self._end_browser_gate_wait(identity)

    async def _route_browser_websocket(self, websocket: Any, identity: str) -> None:
        """Fail closed if WebSocket authorization cannot be completed."""
        self._begin_browser_gate_wait(identity)
        try:
            await self._authorize_browser_websocket(websocket, identity)
        except Exception:
            if self.approver is not None and self.approver.is_stop_requested():
                logger.debug("Browser WebSocket canceled while waiting for operator approval")
            else:
                logger.exception("Browser WebSocket gate failed")
            try:
                await websocket.close(code=1008, reason="Connection was not authorized")
            except Exception:
                logger.debug("Browser WebSocket had already closed")
        finally:
            self._end_browser_gate_wait(identity)

    async def _approve_browser_request(self, action_id: int, action: Action, target: str, reason: str, **details: Any) -> str:
        """Keep a browser request's audit row terminal when its approval is canceled."""
        try:
            return await self._approve(action_id, action, target, reason, **details)
        except Exception:
            status = "canceled" if self.approver is not None and self.approver.is_stop_requested() else "error"
            await self._finish_action(action_id, status, None)
            raise

    async def _authorize_browser_websocket(self, websocket: Any, identity: str) -> None:
        """Apply engagement scope, policy, permissions, and request budget to a WebSocket."""
        target = websocket.url
        parsed = urlsplit(target)
        if parsed.scheme not in {"ws", "wss"} or not parsed.hostname or parsed.username or parsed.password:
            await websocket.close(code=1008, reason="Connection target is invalid")
            return
        policy = self.discovery_policy
        if policy is None:
            await websocket.close(code=1008, reason="Engagement configuration is unavailable")
            return
        action = BrowserAction(
            operation="network", purpose="browser-generated WebSocket connection", url=target,
            identity_ref=identity, expected_effect="unknown",
        )
        digest = self._action_digest(action)
        request_row = await self.repos.actions.create(
            session_id=self.session_id, plan_step_id=None,
            seq=await self.repos.actions.next_seq(self.session_id), kind="browser_network",
            request={"method": "WEBSOCKET", "url": redact(target), "sha256": digest, "identity_ref": identity},
        )
        network_item = {"method": "WEBSOCKET", "url": redact(target), "status": "pending", "identity_ref": identity}
        self._browser_requests.setdefault(identity, []).append(network_item)
        async with self._browser_request_lock:
            scope = await self.scope_gate.check(target)
            await self.repos.scope_decisions.add(
                session_id=self.session_id, action_id=request_row.id, target_raw=redact(target),
                target_kind=scope.target_kind, resolved_ips=scope.resolved_ips,
                decision=scope.decision, reason=scope.reason, rule_matched=scope.rule_matched,
            )
            await self.audit.append(
                engagement_id=self.engagement.id, event_type="scope_decision", session_id=self.session_id,
                payload={"action_id": request_row.id, "target": redact(target), "decision": scope.decision, "reason": redact(scope.reason)},
            )
            scope_approved_once = False
            if not scope.allowed:
                if "could not resolve host" in scope.reason:
                    network_item["status"] = "error"
                    await self._finish_action(request_row.id, "error", None)
                    await websocket.close(code=1008, reason="Connection target could not be resolved")
                    return
                choice = await self._approve_browser_request(
                    request_row.id, action, target, scope.reason,
                    block_type="scope", scope_decision=scope, scope_target=target,
                )
                if choice == "once":
                    scope_approved_once = True
                    scope = await self.scope_gate.check(target, approved_once=True)
                elif choice == "engagement":
                    scope = await self.scope_gate.check(target)
                if not scope.allowed:
                    network_item["status"] = "skipped"
                    await self._finish_action(request_row.id, "skipped_by_user", None)
                    await websocket.close(code=1008, reason="Connection is outside the authorized scope")
                    return

            policy = self.discovery_policy or policy
            policy_allowed, policy_reason = policy.verdict(target, "WEBSOCKET")
            _, command = self._permission_rule(action)
            verdict = self.permission_engine.resolve(
                tool="browser", command=command,
                destructive_level="safe" if policy_allowed else "ask", scope_allowed=True,
            )
            rule_allowed = verdict.decision == "allow" and verdict.source == "rule"
            automatic_connect = self.permission_engine.preset == "auto" and policy_allowed
            interaction_approved = self._browser_interaction_authorized.get(identity, False)
            action_approved_once = scope_approved_once
            if not rule_allowed and not automatic_connect and not interaction_approved and not action_approved_once:
                reason = policy_reason if not policy_allowed else verdict.reason
                choice = await self._approve_browser_request(
                    request_row.id, action, target, reason,
                    block_type="http_policy" if not policy_allowed else "permission",
                )
                if choice not in {"once", "engagement"}:
                    network_item["status"] = "skipped"
                    await self._finish_action(request_row.id, "skipped_by_user", None)
                    await websocket.close(code=1008, reason="Connection was skipped by the operator")
                    return
                policy = self.discovery_policy or policy
                action_approved_once = choice == "once"
            if interaction_approved:
                self._browser_interaction_authorized[identity] = False

            prior_actions = await self.repos.actions.list_for_engagement(self.engagement.id)
            self._managed_request_count = max(self._managed_request_count, self._auto_discovery_count(prior_actions, request_row.id))
            await self.publish_state(managed_request_count=self._managed_request_count)
            if self._managed_request_count >= policy.max_auto_requests:
                choice = await self._approve_browser_request(
                    request_row.id, action, target, "managed request budget is exhausted",
                    block_type="budget", decision_type="budget",
                )
                if choice != "extend":
                    network_item["status"] = "skipped"
                    await self._finish_action(request_row.id, "skipped_by_user", None)
                    await websocket.close(code=1008, reason="Connection budget was not extended")
                    return
                policy = self.discovery_policy or policy

            if self.approver is not None and self.approver.is_stop_requested():
                network_item["status"] = "canceled"
                await self._finish_action(request_row.id, "canceled", None)
                await websocket.close(code=1001, reason="Stopped by the operator")
                return
            await self._wait_for_discovery_slot(policy)
            if self.approver is not None and self.approver.is_stop_requested():
                network_item["status"] = "canceled"
                await self._finish_action(request_row.id, "canceled", None)
                await websocket.close(code=1001, reason="Stopped by the operator")
                return
            await self._count_managed_request()
            source = "rule" if rule_allowed else ("user" if action_approved_once or interaction_approved else ("policy" if automatic_connect else "user"))
            await self._record_permission(request_row.id, PermissionVerdict("allow", source, "browser WebSocket approved"), destructive_level="ask")
            if self.approver is not None and self.approver.is_stop_requested():
                network_item["status"] = "canceled"
                await self._finish_action(request_row.id, "canceled", None)
                await websocket.close(code=1001, reason="Stopped by the operator")
                return
            websocket.connect_to_server()
            network_item["status"] = "routed"
            await self._finish_action(request_row.id, "ok", 0)

    async def _authorize_browser_request(self, route: Any, identity: str) -> None:
        """Check every browser network request through scope, policy, permission, and budget."""
        request = route.request
        parsed = urlsplit(request.url)
        if parsed.scheme in {"data", "blob", "about", "chrome-extension"}:
            await route.continue_()
            return
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            await route.abort()
            return
        policy = self.discovery_policy
        if policy is None:
            await route.abort()
            return
        headers = await request.all_headers()
        post_data = request.post_data
        interactive = self._browser_interaction_authorized.get(identity, False)
        is_inspection = not interactive or request.method.upper() in {"GET", "HEAD", "OPTIONS"}
        http_action = HttpAction(
            url=request.url, method=request.method,
            purpose="browser-generated network request",
            headers=headers,
            body=post_data,
            expected_effect="inspection" if is_inspection else "state_change",
        )
        digest = self._action_digest(http_action)
        request_row = await self.repos.actions.create(
            session_id=self.session_id, plan_step_id=None,
            seq=await self.repos.actions.next_seq(self.session_id), kind="browser_network",
            request={
                "method": request.method.upper(), "url": redact(request.url),
                "headers": redact_headers(headers), "body_sha256": hashlib.sha256((post_data or "").encode()).hexdigest() if post_data else None,
                "sha256": digest, "identity_ref": identity,
            },
        )
        self._browser_requests.setdefault(identity, []).append({"method": request.method.upper(), "url": redact(request.url), "status": None, "identity_ref": identity})
        async with self._browser_request_lock:
            scope_approved_once = False
            scope = await self.scope_gate.check(request.url)
            await self.repos.scope_decisions.add(
                session_id=self.session_id, action_id=request_row.id, target_raw=redact(request.url),
                target_kind=scope.target_kind, resolved_ips=scope.resolved_ips,
                decision=scope.decision, reason=scope.reason, rule_matched=scope.rule_matched,
            )
            await self.audit.append(
                engagement_id=self.engagement.id, event_type="scope_decision", session_id=self.session_id,
                payload={"action_id": request_row.id, "target": redact(request.url), "decision": scope.decision, "reason": redact(scope.reason)},
            )
            if not scope.allowed:
                if "could not resolve host" in scope.reason:
                    await self._finish_action(request_row.id, "error", None)
                    await route.abort()
                    return
                choice = await self._approve_browser_request(request_row.id, http_action, request.url, scope.reason, block_type="scope", scope_decision=scope, scope_target=request.url)
                if choice == "once":
                    scope_approved_once = True
                    scope = await self.scope_gate.check(request.url, approved_once=True)
                elif choice == "engagement":
                    scope = await self.scope_gate.check(request.url)
                if not scope.allowed:
                    await self._finish_action(request_row.id, "skipped_by_user", None)
                    await route.abort()
                    return
            policy = self.discovery_policy or policy
            request_body_bytes = _body_size(post_data)
            body_approved_once = False
            if request_body_bytes > policy.max_request_body_bytes:
                choice = await self._approve_browser_request(
                    request_row.id, http_action, request.url,
                    f"request body is {request_body_bytes:,} bytes, above max_request_body_bytes ({policy.max_request_body_bytes:,})",
                    block_type="request_body_limit",
                    required_change_override=f"max_request_body_bytes = {request_body_bytes}",
                    required_body_limit=request_body_bytes,
                )
                if choice not in {"once", "engagement"}:
                    await self._finish_action(request_row.id, "skipped_by_user", None)
                    await route.abort()
                    return
                body_approved_once = choice == "once"
                policy = self.discovery_policy or policy
            policy_allowed, policy_reason = policy.verdict(request.url, request.method)
            if scope.allowed and is_inspection:
                path = parsed.path or "/"
                if not any(fnmatch.fnmatch(path, pattern) for pattern in policy.review_paths):
                    policy_allowed = True
            permission_command = f"{request.method.upper()} {request.url} sha256:{digest}"
            verdict = self.permission_engine.resolve(
                tool="http", command=permission_command,
                destructive_level="safe" if http_action.expected_effect == "inspection" else "ask",
                scope_allowed=True,
            )
            rule_allowed = verdict.source == "rule" and verdict.decision == "allow"
            automatic_read = self.permission_engine.preset == "auto" and policy_allowed and http_action.expected_effect == "inspection"
            interaction_approved = self._browser_interaction_authorized.get(identity, False) and http_action.expected_effect == "state_change"
            if not rule_allowed and not automatic_read and not interaction_approved and not scope_approved_once and not body_approved_once:
                reason = policy_reason if not policy_allowed else verdict.reason
                choice = await self._approve_browser_request(request_row.id, http_action, request.url, reason, block_type="http_policy" if not policy_allowed else "permission")
                if choice not in {"once", "engagement"}:
                    await self._finish_action(request_row.id, "skipped_by_user", None)
                    await route.abort()
                    return
                policy = self.discovery_policy or policy
            if interaction_approved:
                self._browser_interaction_authorized[identity] = False
            prior_actions = await self.repos.actions.list_for_engagement(self.engagement.id)
            self._managed_request_count = max(self._managed_request_count, self._auto_discovery_count(prior_actions, request_row.id))
            await self.publish_state(managed_request_count=self._managed_request_count)
            if self._managed_request_count >= policy.max_auto_requests:
                choice = await self._approve_browser_request(request_row.id, http_action, request.url, "managed request budget is exhausted", block_type="budget", decision_type="budget")
                if choice != "extend":
                    await self._finish_action(request_row.id, "skipped_by_user", None)
                    await route.abort()
                    return
                policy = self.discovery_policy or policy
            if self.approver is not None and self.approver.is_stop_requested():
                await self._finish_action(request_row.id, "canceled", None)
                await route.abort()
                return
            await self._wait_for_discovery_slot(policy)
            await self._count_managed_request()
            permission_source = "rule" if rule_allowed else ("user" if scope_approved_once or body_approved_once or interaction_approved else ("policy" if automatic_read else "user"))
            await self._record_permission(
                request_row.id,
                PermissionVerdict("allow", permission_source, "browser request approved"),
                destructive_level="safe" if http_action.expected_effect == "inspection" else "ask",
            )
            if self.approver is not None and self.approver.is_stop_requested():
                await self._finish_action(request_row.id, "canceled", None)
                await route.abort()
                return
            await route.continue_()
            await self._finish_action(request_row.id, "ok", 0)

    async def _shell(
        self,
        action: ShellAction,
        *,
        plan_step_id: int | None,
        phase: str,
        target: str | None,
        on_chunk: Callable[[str], None] | None = None,
        on_start_stream: Callable[[str], Any] | None = None,
    ) -> Observation:
        """Run a shell action through the full gate pipeline."""
        command = action.command
        destructive = classify(command)
        tool = primary_tool(command)
        dns_host = bounded_dns_lookup_host(command)
        analysis = analyze_command(command)
        resolved_target = target or (analysis.targets[0] if analysis.targets else None)
        scope = await self.scope_gate.check_command(command)
        url_dns_lookup = dns_host is not None

        seq = await self.repos.actions.next_seq(self.session_id)
        action_row = await self.repos.actions.create(
            session_id=self.session_id,
            plan_step_id=plan_step_id,
            seq=seq,
            kind="shell",
            request={**action_to_json(action), "sha256": self._action_digest(action)},
        )
        await self.repos.scope_decisions.add(
            session_id=self.session_id,
            action_id=action_row.id,
            target_raw=scope.target_raw,
            target_kind=scope.target_kind,
            resolved_ips=scope.resolved_ips,
            decision=scope.decision,
            reason=scope.reason,
            rule_matched=scope.rule_matched,
        )
        await self.audit.append(
            engagement_id=self.engagement.id,
            event_type="scope_decision",
            session_id=self.session_id,
            payload={"target": scope.target_raw, "decision": scope.decision, "reason": redact(scope.reason), "rule": scope.rule_matched},
        )
        self._transcript("scope_decision", {"target": scope.target_raw, "decision": scope.decision, "reason": scope.reason})
        approved_once_scope = False
        approved_current_action = False
        for _ in range(max(2, len(analysis.targets) + 1)):
            scope = await self.scope_gate.check_command(command, approved_once=approved_once_scope)
            if scope.allowed:
                break
            blocked_target = None
            for candidate in analysis.targets:
                candidate_check = await self.scope_gate.check(candidate)
                if not candidate_check.allowed:
                    blocked_target = candidate
                    scope = candidate_check
                    break
            if "could not resolve host" in scope.reason:
                await self._finish_action(action_row.id, "error", None)
                return await self._deny_observation(action_row.id, "Target could not be reached", scope.reason, command=command, scope_rule=scope.rule_matched)
            choice = await self._approve(
                action_row.id, action, blocked_target or resolved_target, scope.reason,
                block_type="scope", scope_decision=scope, scope_target=blocked_target,
            )
            if choice == "once":
                approved_once_scope = True
                approved_current_action = True
                scope = await self.scope_gate.check_command(command, approved_once=True)
                break
            if choice == "engagement":
                approved_current_action = True
                scope = await self.scope_gate.check_command(command)
                if scope.allowed:
                    break
                continue
            if choice != "engagement":
                await self._finish_action(action_row.id, "skipped_by_user", None)
                await self._record_permission(action_row.id, PermissionVerdict("ask", "scope", "operator skipped a scope-blocked action"), destructive_level=destructive.level)
                return Observation("shell", "skipped", "Step skipped by user", action_id=action_row.id, command=redact(command), output="Step skipped by user", scope_rule=scope.rule_matched)
        if not scope.allowed:
            if approved_current_action:
                scope = ScopeDecision(command, "command", decision="allow", reason="operator explicitly approved scope for this action")
            else:
                await self._finish_action(action_row.id, "error", None)
                return await self._deny_observation(action_row.id, "Scope approval did not resolve the target", scope.reason, command=command, scope_rule=scope.rule_matched)

        if url_dns_lookup and self.discovery_policy is not None and not self.discovery_policy.automatic_dns_lookup:
            choice = await self._approve(
                action_row.id, action, resolved_target, "automatic_dns_lookup is false in engagement.yaml",
                block_type="dns_policy",
            )
            if choice not in {"once", "engagement"}:
                await self._finish_action(action_row.id, "skipped_by_user", None)
                return Observation("shell", "skipped", "DNS lookup skipped by user", action_id=action_row.id, command=redact(command), output="DNS lookup skipped by user", scope_rule=scope.rule_matched)
            approved_current_action = True

        verdict = self.permission_engine.resolve(
            tool=tool, command=command, destructive_level=destructive.level,
            scope_allowed=True, automatic_discovery=url_dns_lookup,
        )
        if approved_current_action:
            verdict = PermissionVerdict("allow", "user", "operator approved this exact action with its scope exception")
        if verdict.decision in {"ask", "deny"}:
            choice = await self._approve(
                action_row.id, action, resolved_target, verdict.reason, block_type="permission",
            )
            if choice not in {"once", "engagement"}:
                await self._finish_action(action_row.id, "skipped_by_user", None)
                await self._record_permission(action_row.id, PermissionVerdict("ask", "user", "operator skipped action"), destructive_level=destructive.level)
                return Observation("shell", "skipped", "Step skipped by user", action_id=action_row.id, command=redact(command), output="Step skipped by user", scope_rule=scope.rule_matched)
            verdict = PermissionVerdict("allow", "user", "approved by the operator")
        await self._record_permission(action_row.id, verdict, destructive_level=destructive.level)

        if dns_host is not None and self.discovery_policy is not None:
            previous = await self.repos.actions.list_for_engagement(self.engagement.id)
            count = max(self._managed_request_count, self._auto_discovery_count(previous, action_row.id))
            if count >= self.discovery_policy.max_auto_requests:
                choice = await self._approve(
                    action_row.id, action, resolved_target, "managed request budget is exhausted",
                    block_type="budget", decision_type="budget",
                )
                if choice != "extend":
                    await self._finish_action(action_row.id, "skipped_by_user", None)
                    return Observation("shell", "skipped", "DNS lookup skipped because the managed request limit was reached", action_id=action_row.id, command=redact(command))

        if self.approver is not None and self.approver.is_stop_requested():
            await self._finish_action(action_row.id, "canceled", None)
            return Observation("shell", "denied", "Action canceled before execution", action_id=action_row.id, command=redact(command), output="Action canceled before execution", scope_rule=scope.rule_matched)

        if dns_host is not None and self.discovery_policy is not None:
            async with self._http_semaphore:
                await self._wait_for_discovery_slot(self.discovery_policy)
                if self.approver is not None and self.approver.is_stop_requested():
                    await self._finish_action(action_row.id, "canceled", None)
                    observation = Observation("shell", "denied", "Action canceled before execution", action_id=action_row.id, command=redact(command), output="Action canceled before execution")
                else:
                    await self._count_managed_request()
                    observation = await self._execute(action_row.id, action, phase=phase, target=resolved_target, on_chunk=on_chunk, on_start_stream=on_start_stream)
        else:
            observation = await self._execute(action_row.id, action, phase=phase, target=resolved_target, on_chunk=on_chunk, on_start_stream=on_start_stream)
        return replace(observation, scope_rule=scope.rule_matched)

    async def _http(self, action: HttpAction, *, phase: str, plan_step_id: int | None) -> Observation:
        """Run an explicitly described HTTP request through scope, policy, and approval."""
        method = action.method.strip().upper()
        command = f"{method} {action.url}"
        body_json = json.dumps(action.body, sort_keys=True, separators=(",", ":"), ensure_ascii=False) if action.body is not None else ""
        action_record = action_to_json(action)
        action_record["url"] = redact(action.url)
        action_record["method"] = method
        action_record["headers"] = redact_headers(action.headers)
        action_record["query_params"] = {key: "<redacted>" for key in action.query_params}
        action_record.pop("body", None)
        action_record["body_sha256"] = hashlib.sha256(body_json.encode()).hexdigest() if body_json else None
        action_record["body_bytes"] = len(body_json.encode())
        action_record["sha256"] = self._action_digest(action)
        action_row = await self.repos.actions.create(
            session_id=self.session_id,
            plan_step_id=plan_step_id,
            seq=await self.repos.actions.next_seq(self.session_id),
            kind="http",
            request=action_record,
        )
        parsed = urlsplit(action.url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or not method:
            await self._finish_action(action_row.id, "error", None)
            return Observation("http", "error", "HTTP action needs a valid credential-free HTTP(S) URL and method", action_id=action_row.id, command=redact(command))
        policy = self.discovery_policy
        if policy is None:
            await self._finish_action(action_row.id, "error", None)
            return Observation("http", "error", "engagement.yaml could not be loaded; repair the configuration before retrying", action_id=action_row.id, command=redact(command))
        scope = await self.scope_gate.check(action.url)
        scope_approval_once = False
        await self.repos.scope_decisions.add(
            session_id=self.session_id, action_id=action_row.id, target_raw=redact(action.url),
            target_kind=scope.target_kind, resolved_ips=scope.resolved_ips,
            decision=scope.decision, reason=scope.reason, rule_matched=scope.rule_matched,
        )
        await self.audit.append(
            engagement_id=self.engagement.id, event_type="scope_decision", session_id=self.session_id,
            payload={"target": redact(action.url), "decision": scope.decision, "reason": redact(scope.reason)},
        )
        if not scope.allowed:
            if "could not resolve host" in scope.reason:
                await self._finish_action(action_row.id, "error", None)
                return Observation("http", "error", "target DNS lookup failed; correct the hostname or retry later", action_id=action_row.id, command=redact(command), scope_rule=scope.rule_matched)
            choice = await self._approve(action_row.id, action, action.url, scope.reason, block_type="scope", scope_decision=scope, scope_target=action.url)
            if choice == "once":
                scope_approval_once = True
                scope = await self.scope_gate.check(action.url, approved_once=True)
            elif choice == "engagement":
                scope = await self.scope_gate.check(action.url)
            else:
                await self._finish_action(action_row.id, "skipped_by_user", None)
                return Observation("http", "skipped", f"Skipped: {scope.reason}", action_id=action_row.id, command=redact(command), scope_rule=scope.rule_matched)
            if not scope.allowed:
                if "could not resolve host" in scope.reason:
                    await self._finish_action(action_row.id, "error", None)
                    return Observation("http", "error", "target DNS lookup failed after approval; retry when DNS is available", action_id=action_row.id, command=redact(command), scope_rule=scope.rule_matched)
                await self._finish_action(action_row.id, "error", None)
                return Observation("http", "error", f"Saved scope change did not authorize the exact destination: {scope.reason}", action_id=action_row.id, command=redact(command), scope_rule=scope.rule_matched)
        if not scope.resolved_ips:
            await self._finish_action(action_row.id, "error", None)
            return Observation("http", "error", "target DNS lookup failed; correct the hostname or retry later", action_id=action_row.id, command=redact(command), scope_rule=scope.rule_matched)

        try:
            body_out = self._resolve_http_body(action.body)
        except ValueError:
            await self._finish_action(action_row.id, "error", None)
            return Observation("http", "error", "A referenced session secret is unavailable; collect it again before retrying.", action_id=action_row.id, command=redact(command))
        body_size = _body_size(body_out)
        body_approved_once = False
        if body_size > policy.max_request_body_bytes:
            choice = await self._approve(
                action_row.id, action, action.url,
                f"request body is {body_size:,} bytes, above max_request_body_bytes ({policy.max_request_body_bytes:,})",
                block_type="request_body_limit",
                required_change_override=f"max_request_body_bytes = {body_size}",
                required_body_limit=body_size,
            )
            if choice not in {"once", "engagement"}:
                await self._finish_action(action_row.id, "skipped_by_user", None)
                return Observation("http", "skipped", "Request skipped because its body exceeds the configured limit.", action_id=action_row.id, command=redact(command))
            body_approved_once = choice == "once"
            policy = self.discovery_policy or policy

        permission_command = f"{method} {action.url} sha256:{self._action_digest(action)}"
        rule_verdict = self.permission_engine.resolve(
            tool="http", command=permission_command,
            destructive_level="safe" if action.expected_effect == "inspection" and method in {"GET", "HEAD"} else "ask",
            scope_allowed=True,
        )
        policy_allowed, policy_reason = policy.verdict(action.url, method)
        explicitly_allowed = rule_verdict.source == "rule" and rule_verdict.decision == "allow"
        if explicitly_allowed:
            policy_allowed = True
        automatic_read = (
            self.permission_engine.preset == "auto"
            and policy_allowed
            and action.expected_effect == "inspection"
            and method in policy.automatic_methods
        )
        must_ask = not explicitly_allowed and not automatic_read and not scope_approval_once and not body_approved_once
        if must_ask:
            reason = policy_reason if not policy_allowed else rule_verdict.reason
            choice = await self._approve(
                action_row.id, action, action.url, reason,
                block_type="http_policy" if not policy_allowed else "permission",
            )
            if choice not in {"once", "engagement"}:
                await self._finish_action(action_row.id, "skipped_by_user", None)
                await self._record_permission(action_row.id, PermissionVerdict("ask", "user", "operator skipped HTTP request"), destructive_level="ask" if action.expected_effect != "inspection" else "safe")
                return Observation("http", "skipped", f"Skipped: {reason}", action_id=action_row.id, command=redact(command), scope_rule=scope.rule_matched)
            policy = self.discovery_policy or policy
            rule_verdict = PermissionVerdict("allow", "user", "operator approved this request")
        else:
            rule_verdict = PermissionVerdict("allow", "policy", policy_reason)

        prior_actions = await self.repos.actions.list_for_engagement(self.engagement.id)
        count = max(self._managed_request_count, self._auto_discovery_count(prior_actions, action_row.id))
        self._managed_request_count = count
        await self.publish_state(managed_request_count=count)
        if count >= policy.max_auto_requests:
            choice = await self._approve(action_row.id, action, action.url, "managed request budget is exhausted", block_type="budget", decision_type="budget")
            if choice != "extend":
                await self._finish_action(action_row.id, "skipped_by_user", None)
                return Observation("http", "skipped", "Request skipped because the managed request limit was reached", action_id=action_row.id, command=redact(command))

        await self._record_permission(action_row.id, rule_verdict, destructive_level="ask" if action.expected_effect != "inspection" or method not in {"GET", "HEAD"} else "safe")
        if self.approver is not None and self.approver.is_stop_requested():
            await self._finish_action(action_row.id, "canceled", None)
            return Observation("http", "canceled", "HTTP action canceled before execution", action_id=action_row.id, command=redact(command), scope_rule=scope.rule_matched)

        async with self._http_semaphore:
            if self.approver is not None and self.approver.is_stop_requested():
                await self._finish_action(action_row.id, "canceled", None)
                return Observation("http", "canceled", "HTTP action canceled before execution", action_id=action_row.id, command=redact(command), scope_rule=scope.rule_matched)
            started = _now()
            start_mono = time.monotonic()
            body = bytearray()
            try:
                identity = action.identity_ref or "anonymous"
                cookies = self._identity_cookies.setdefault(identity, httpx.Cookies())
                headers_out = {key: self._resolve_secret_refs(value) for key, value in action.headers.items()}
                current_url = action.url
                current_scope = scope
                current_method = method
                request_args: dict[str, Any] = {"params": action.query_params, "headers": headers_out}
                if action.body is not None:
                    if action.body_format == "json":
                        request_args["json"] = body_out
                    elif action.body_format == "form":
                        request_args["data"] = body_out
                    else:
                        request_args["content"] = body_out if isinstance(body_out, bytes) else str(body_out).encode()
                redirect_count = 0
                redirect_note = ""
                response_truncated = False
                status_code = 0
                headers: dict[str, str] = {}
                content_type = ""
                original_host = parsed.hostname
                while True:
                    if self._managed_request_count >= policy.max_auto_requests:
                        choice = await self._approve(action_row.id, action.model_copy(update={"url": current_url, "method": current_method}), current_url, "managed request budget is exhausted", block_type="budget", decision_type="budget")
                        if choice != "extend":
                            await self._finish_action(action_row.id, "skipped_by_user", None)
                            return Observation("http", "skipped", "Request skipped because the managed request limit was reached.", action_id=action_row.id, command=redact(command))
                        policy = self.discovery_policy or policy
                    await self._wait_for_discovery_slot(policy)
                    await self._count_managed_request()
                    limits = httpx.Limits(max_connections=policy.max_concurrency)
                    async with httpx.AsyncClient(
                        follow_redirects=False, trust_env=False, timeout=action.timeout_seconds,
                        transport=_PinnedScopeTransport(current_scope.resolved_ips[0], limits=limits), cookies=cookies,
                    ) as client:
                        async with client.stream(current_method, current_url, **request_args) as response:
                            status_code = response.status_code
                            headers = redact_headers(dict(response.headers))
                            content_type = response.headers.get("content-type", "")
                            redirect_location = response.headers.get("location")
                            response_body = bytearray()
                            content_length = response.headers.get("content-length")
                            try:
                                declared_size = int(content_length) if content_length is not None else None
                            except ValueError:
                                declared_size = None
                            response_limit = policy.max_response_bytes
                            while declared_size is not None and declared_size > response_limit:
                                choice = await self._approve(
                                    action_row.id,
                                    action.model_copy(update={"url": current_url, "method": current_method}),
                                    current_url,
                                    f"response declares {declared_size:,} bytes, above max_response_bytes ({response_limit:,})",
                                    block_type="response_limit",
                                    decision_type="response_limit",
                                )
                                if choice != "extend":
                                    response_truncated = True
                                    break
                                policy = self.discovery_policy or policy
                                response_limit = policy.max_response_bytes
                            if not response_truncated:
                                async for chunk in response.aiter_bytes():
                                    offset = 0
                                    while offset < len(chunk):
                                        available = response_limit - len(response_body)
                                        if available <= 0:
                                            choice = await self._approve(
                                                action_row.id,
                                                action.model_copy(update={"url": current_url, "method": current_method}),
                                                current_url,
                                                f"response reached max_response_bytes ({response_limit:,}); total size is unknown",
                                                block_type="response_limit",
                                                decision_type="response_limit",
                                            )
                                            if choice != "extend":
                                                response_truncated = True
                                                break
                                            policy = self.discovery_policy or policy
                                            response_limit = policy.max_response_bytes
                                            continue
                                        size = min(available, len(chunk) - offset)
                                        response_body.extend(chunk[offset:offset + size])
                                        offset += size
                                    if response_truncated:
                                        break
                            body = response_body
                        cookies = client.cookies
                        self._identity_cookies[identity] = cookies
                    if response_truncated:
                        break
                    if not action.follow_redirects or status_code not in {301, 302, 303, 307, 308} or not redirect_location:
                        break
                    if redirect_count >= 5:
                        raise ValueError("redirect limit reached")
                    current_url = urljoin(current_url, redirect_location)
                    next_method = "GET" if status_code == 303 or (status_code in {301, 302} and current_method not in {"GET", "HEAD"}) else current_method
                    next_action = action.model_copy(update={
                        "url": current_url,
                        "method": next_method,
                        "query_params": {},
                        "body": None if next_method in {"GET", "HEAD"} else action.body,
                    })
                    next_host = urlsplit(current_url).hostname
                    if next_host != original_host:
                        headers_out = {
                            key: value for key, value in headers_out.items()
                            if key.lower() not in {"authorization", "proxy-authorization", "cookie", "host"}
                        }
                    request_args["headers"] = headers_out
                    request_args["params"] = {}
                    current_scope = await self.scope_gate.check(current_url)
                    if not current_scope.allowed:
                        if "could not resolve host" in current_scope.reason:
                            raise ValueError("redirect destination DNS lookup failed")
                        redirect_choice = await self._approve(action_row.id, next_action, current_url, current_scope.reason, block_type="scope", scope_decision=current_scope, scope_target=current_url)
                        if redirect_choice == "once":
                            current_scope = await self.scope_gate.check(current_url, approved_once=True)
                        elif redirect_choice == "engagement":
                            current_scope = await self.scope_gate.check(current_url)
                        if not current_scope.allowed:
                            raise ValueError("redirect destination remains outside scope")
                    if not current_scope.resolved_ips:
                        raise ValueError("redirect destination DNS lookup failed")
                    redirect_allowed, redirect_reason = policy.verdict(current_url, next_method)
                    redirect_command = f"{next_method} {current_url} sha256:{self._action_digest(next_action)}"
                    redirect_verdict = self.permission_engine.resolve(
                        tool="http", command=redirect_command,
                        destructive_level="safe" if next_method in {"GET", "HEAD"} else "ask", scope_allowed=True,
                    )
                    redirect_rule_allowed = redirect_verdict.source == "rule" and redirect_verdict.decision == "allow"
                    redirect_automatic_read = (
                        self.permission_engine.preset == "auto"
                        and redirect_allowed
                        and next_method in policy.automatic_methods
                        and next_action.expected_effect == "inspection"
                    )
                    if not redirect_rule_allowed and not redirect_automatic_read:
                        redirect_choice = await self._approve(action_row.id, next_action, current_url, redirect_reason if not redirect_allowed else redirect_verdict.reason, block_type="http_policy" if not redirect_allowed else "permission")
                        if redirect_choice not in {"once", "engagement"}:
                            redirect_note = "redirect was skipped by the operator"
                            break
                        policy = self.discovery_policy or policy
                    if next_method != current_method:
                        current_method = next_method
                        request_args.pop("data", None)
                        request_args.pop("json", None)
                        request_args.pop("content", None)
                    redirect_count += 1
            except (httpx.HTTPError, ValueError):
                logger.exception("Bounded HTTP request failed for %s", redact(action.url))
                await self._finish_action(action_row.id, "error", None)
                return Observation("http", "error", "HTTP request failed, redirect approval was skipped, or a configured size limit was reached", action_id=action_row.id, command=redact(command), scope_rule=scope.rule_matched)

        text_body = body.decode("utf-8", errors="replace")
        links = _ObservedLinks()
        observed: set[str] = set()
        if not response_truncated and status_code == 200 and "text/html" in content_type.lower():
            links.feed(text_body[:100_000])
            source = urlsplit(action.url)
            for link in list(links.links)[:1000]:
                resolved = urlsplit(urljoin(action.url, link))
                if resolved.hostname == source.hostname and not resolved.query and not resolved.fragment:
                    observed.add(resolved.path or "/")
        duration_ms = int((time.monotonic() - start_mono) * 1000)
        await self.repos.actions.finish(action_row.id, status="skipped_by_user" if response_truncated else "ok", exit_code=0, duration_ms=duration_ms, started_at=started)
        safe_body = redact(body.decode("utf-8", errors="replace"))
        blob = self.blobs.put_text(safe_body)
        empty = self.blobs.put_text("")
        summary = redact(
            f"{method} {action.url} -> HTTP {status_code}"
            + (" (response truncated at the operator-selected limit)" if response_truncated else "")
            + (f" ({redirect_note})" if redirect_note else "")
        )
        evidence = await self.repos.evidence.add(
            session_id=self.session_id, action_id=action_row.id, kind="http", command=redact(command),
            exit_code=0, stdout_hash=blob.sha256, stdout_path=str(blob.path), stdout_bytes=blob.size,
            stderr_hash=empty.sha256, stderr_path=str(empty.path), stderr_bytes=0, redacted_summary=summary,
            meta={"status_code": status_code, "headers": headers, "phase": phase, "observed_paths": sorted(observed), "response_truncated": response_truncated, "policy_version": policy.fingerprint()},
        )
        await self.audit.append(
            engagement_id=self.engagement.id, event_type="action_executed", session_id=self.session_id,
            payload={"action_id": action_row.id, "kind": "http", "target": redact(action.url), "status_code": status_code, "response_truncated": response_truncated, "policy_version": policy.fingerprint()},
        )
        header_text = "\n".join(f"{key}: {value}" for key, value in headers.items())
        result_text = redact(f"evidence #{evidence.id}: {summary}\nheaders:\n{header_text}\nbody:\n{safe_body}")
        return Observation("http", "skipped" if response_truncated else "ok", truncate(result_text, OBSERVATION_PROMPT_LIMIT), persisted=truncate(result_text, OBSERVATION_SAVE_LIMIT), action_id=action_row.id, evidence_id=evidence.id, exit_code=0, command=redact(command), output=truncate(redact(f"headers:\n{header_text}\nbody:\n{safe_body}"), OBSERVATION_SAVE_LIMIT), scope_rule=scope.rule_matched)

    def _auto_discovery_count(self, actions: list[Any], current_action_id: int) -> int:
        """Count prior bounded network actions against the shared engagement budget."""
        excluded = {"scope_denied", "policy_denied", "permission_denied", "denied_by_user", "canceled", "skipped_by_user"}
        return sum(1 for row in actions if row.id != current_action_id and row.status not in excluded and (row.kind in {"http", "browser_network"} or (row.kind == "shell" and bounded_dns_lookup_host(str(row.request_json.get("command") or "")) is not None)))

    async def _wait_for_discovery_slot(self, policy: DiscoveryPolicy) -> None:
        """Apply the same pacing to bounded HTTP reads and DNS lookups."""
        async with self._discovery_rate_lock:
            minimum_interval = policy.min_interval_seconds
            if self.engagement.rate_limit_rps and self.engagement.rate_limit_rps > 0:
                minimum_interval = max(minimum_interval, 1 / self.engagement.rate_limit_rps)
            wait = minimum_interval - (time.monotonic() - self._last_discovery_request_at)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_discovery_request_at = time.monotonic()

    async def _execute(
        self,
        action_id: int,
        action: ShellAction,
        *,
        phase: str,
        target: str | None,
        on_chunk: Callable[[str], None] | None = None,
        on_start_stream: Callable[[str], Any] | None = None,
    ) -> Observation:
        """Execute an allowed shell action, capture evidence, and record coverage."""
        stream = None
        chunk_cb = on_chunk
        if on_start_stream is not None:
            try:
                stream = on_start_stream(action.command)
                if stream is not None and hasattr(stream, "append_chunk"):
                    chunk_cb = stream.append_chunk
            except Exception:
                logger.exception("Failed to start live command stream")

        started = _now()
        start_mono = time.monotonic()
        result = await run_shell(action.command, timeout_seconds=action.timeout_seconds, on_chunk=chunk_cb)
        dur_ms = int((time.monotonic() - start_mono) * 1000)
        no_matches = primary_tool(action.command) in {"rg", "grep"} and result.exit_code == 1 and not result.stderr.strip() and not result.stdout.strip()
        status = "timeout" if result.timed_out else ("ok" if result.exit_code == 0 or no_matches else "error")

        if stream is not None and hasattr(stream, "finish"):
            try:
                stream.finish(status, result.exit_code, dur_ms)
            except Exception:
                logger.exception("Failed to finish live command stream")

        await self.repos.actions.finish(
            action_id,
            status=status,
            exit_code=result.exit_code,
            duration_ms=result.duration_ms,
            started_at=started,
        )

        stdout_blob = self.blobs.put_text(result.stdout)
        stderr_blob = self.blobs.put_text(result.stderr)
        summary = redact(f"{action.command} -> exit {result.exit_code if result.exit_code is not None else 'timeout'}")
        evidence = await self.repos.evidence.add(
            session_id=self.session_id,
            action_id=action_id,
            kind="shell",
            command=redact(action.command),
            exit_code=result.exit_code,
            stdout_hash=stdout_blob.sha256,
            stdout_path=str(stdout_blob.path),
            stdout_bytes=stdout_blob.size,
            stderr_hash=stderr_blob.sha256,
            stderr_path=str(stderr_blob.path),
            stderr_bytes=stderr_blob.size,
            redacted_summary=summary,
            meta={"timed_out": result.timed_out, "target": target, "phase": phase, "no_matches": no_matches},
        )

        await self.audit.append(
            engagement_id=self.engagement.id,
            event_type="action_executed",
            session_id=self.session_id,
            payload={"command": redact(action.command), "exit_code": result.exit_code, "status": status},
        )
        self._transcript("action_executed", {"command": action.command, "exit_code": result.exit_code, "status": status})

        output = redact(result.stdout + ("\n" + result.stderr if result.stderr else ""))
        header = (
            f"evidence #{evidence.id}\ncommand: {redact(action.command)}\n"
            f"status: {status} (exit {result.exit_code})\n"
            f"output:\n"
        )
        summary_text = header + (truncate(output, OBSERVATION_PROMPT_LIMIT) or ("No matches found." if no_matches else "(no output)"))
        saved_text = header + (truncate(output, OBSERVATION_SAVE_LIMIT) or ("No matches found." if no_matches else "(no output)"))
        return Observation(
            "shell",
            status,
            summary_text,
            persisted=saved_text,
            action_id=action_id,
            evidence_id=evidence.id,
            exit_code=result.exit_code,
            command=redact(action.command),
            output=truncate(output, OBSERVATION_SAVE_LIMIT) or ("No matches found." if no_matches else "(no output)"),
        )

    async def _record_test(self, action: RecordTestAction) -> Observation:
        """Record one framework test's outcome against its catalog row.

        A confirmed vulnerability is recorded through ``record_finding`` instead,
        so this covers the pass / not-applicable / skipped / blocked / error
        conclusions. A pass or na conclusion must carry its reasoning.
        """
        if action.status in {"pass", "na"} and not action.notes.strip():
            return Observation("record_test", "rejected", "a pass or na outcome requires a reason in notes")
        if action.status == "pass" and action.evidence_id is None:
            return Observation("record_test", "rejected", "a tested-clean outcome requires an explicit evidence ID")
        evidence = await self.repos.evidence.get_for_session(self.session_id, action.evidence_id) if action.evidence_id is not None else None
        if action.evidence_id is not None and evidence is None:
            return Observation("record_test", "rejected", "the cited evidence is not part of this session")
        action_row = await self.repos.actions.create(
            session_id=self.session_id,
            plan_step_id=None,
            seq=await self.repos.actions.next_seq(self.session_id),
            kind="record_test",
            request=action_to_json(action),
        )
        await self.repos.test_outcomes.set(
            session_id=self.session_id,
            test_ref=action.test_ref,
            status=action.status,
            notes=redact(action.notes),
            evidence_id=evidence.id if evidence is not None else None,
        )
        await self._finish_action(action_row.id, "recorded", None)
        await self.audit.append(
            engagement_id=self.engagement.id,
            event_type="test_outcome_recorded",
            session_id=self.session_id,
            payload={"test_ref": action.test_ref, "status": action.status},
        )
        return Observation(
            "record_test",
            "recorded",
            f"{action.test_ref}: {action.status} — {action.notes}",
            action_id=action_row.id,
        )

    async def _finding(self, action: FindingAction, *, plan_step_id: int | None) -> Observation:
        """Record a confirmed finding and mark its linked test failed."""
        evidence = await self.repos.evidence.get_for_session(self.session_id, action.evidence_id) if action.evidence_id is not None else None
        if evidence is None:
            return Observation("record_finding", "rejected", "a finding requires an explicit evidence ID from this session")

        action_row = await self.repos.actions.create(
            session_id=self.session_id,
            plan_step_id=plan_step_id,
            seq=await self.repos.actions.next_seq(self.session_id),
            kind="record_finding",
            request=action_to_json(action),
        )
        finding = await self.repos.findings.add(
            engagement_id=self.engagement.id,
            session_id=self.session_id,
            title=redact(action.title),
            severity=action.severity,
            target=action.target,
            description=redact(action.description),
            impact=redact(action.impact),
            remediation=redact(action.remediation) if action.remediation else None,
            evidence_ids=[evidence.id],
        )
        if action.test_ref:
            await self.repos.test_outcomes.set(
                session_id=self.session_id,
                test_ref=action.test_ref,
                status="fail",
                notes=f"confirmed: {redact(action.title)}",
                evidence_id=evidence.id,
            )
        await self._finish_action(action_row.id, "recorded", None)
        await self.audit.append(
            engagement_id=self.engagement.id,
            event_type="finding_recorded",
            session_id=self.session_id,
            payload={"title": redact(action.title), "severity": action.severity, "target": action.target},
        )
        return Observation("record_finding", "recorded", f"finding recorded ({action.severity}): {action.title}", action_id=action_row.id, evidence_id=finding.evidence_ids[0])

    async def _ask(self, action: AskUserAction) -> Observation:
        """Ask the operator a question and return the answer.

        The approver is the flow, whose reader is command-aware, so slash commands
        stay commands instead of being sent back to the model.
        """
        if self.approver is None:
            return Observation("ask_user", "unanswered", "no interactive approver is available")
        answer = await self.approver.ask(
            action.question, secret=action.secret, suggested_answers=action.suggested_answers,
        )
        if action.secret:
            if not answer:
                return Observation("ask_user", "unanswered", "No secret was provided; the authentication prerequisite remains open.")
            reference = uuid.uuid4().hex
            self._secret_values[reference] = answer
            if action.identity_name:
                self._secret_identities[reference] = action.identity_name
            await self.repos.approvals.add(
                session_id=self.session_id,
                subject_kind="credential",
                subject_id=reference,
                prompt=redact(action.question),
                options=[],
                decision="stored in session memory",
            )
            identity_note = f" for identity {action.identity_name}" if action.identity_name else ""
            return Observation("ask_user", "answered", f"Secret captured for this session{identity_note} as credential reference {reference}. Use `{{{{secret:{reference}}}}}` in an HTTP field/header/body or `credential_ref` when filling a browser field. The value was not added to the transcript or model context.")
        await self.repos.approvals.add(
            session_id=self.session_id,
            subject_kind="question",
            subject_id=None,
            prompt=action.question,
            options=[],
            decision=answer[:200],
        )
        return Observation("ask_user", "answered", f"user answered: {answer}")

    def _resolve_secret_refs(self, value: str) -> str:
        """Replace explicit session credential references at the transport boundary."""
        for match in re.finditer(r"\{\{secret:([a-f0-9]{32})\}\}", value):
            if match.group(1) not in self._secret_values:
                raise ValueError("session secret reference is unavailable")
        return re.sub(
            r"\{\{secret:([a-f0-9]{32})\}\}",
            lambda match: self._secret_values[match.group(1)],
            value,
        )

    def _resolve_http_body(self, value: Any) -> Any:
        """Resolve credential markers recursively immediately before transport."""
        if isinstance(value, str):
            return self._resolve_secret_refs(value)
        if isinstance(value, dict):
            return {key: self._resolve_http_body(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self._resolve_http_body(item) for item in value]
        return value

    async def _approve(
        self,
        action_id: int,
        action: Action,
        target: str | None,
        reason: str,
        *,
        block_type: str = "permission",
        scope_decision: ScopeDecision | None = None,
        scope_target: str | None = None,
        decision_type: str = "action",
        required_change_override: str | None = None,
        required_body_limit: int | None = None,
    ) -> str:
        """Request a concrete operator decision and persist any chosen config change."""
        if self.approver is None:
            return "skip"
        command = self._action_command(action)
        config_path = str(engagement_policy_path(self.engagement.id))
        config_version = self.discovery_policy.fingerprint() if self.discovery_policy else "unavailable"
        required_change = required_change_override or self._required_config_change(action, block_type, scope_target, scope_decision)
        choice = await self.approver.approve_action(
            command=command,
            purpose=getattr(action, "purpose", "").strip() or action.kind,
            target=target,
            reason=reason,
            config_path=config_path,
            config_version=config_version,
            required_change=required_change,
            expected_effect=getattr(action, "expected_effect", "unknown"),
            decision_type=decision_type,
        )
        action_digest = self._action_digest(action)
        options = ["extend", "skip", "stop"] if decision_type in {"budget", "response_limit"} else ["once", "engagement", "skip"]
        await self.repos.approvals.add(
            session_id=self.session_id,
            subject_kind="action",
            subject_id=str(action_id),
            prompt=redact(f"{command}\nsha256:{action_digest}"),
            options=options,
            decision=choice,
        )
        await self.audit.append(
            engagement_id=self.engagement.id,
            event_type="action_approval",
            session_id=self.session_id,
            payload={
                "action_id": action_id, "decision": choice, "reason": redact(reason),
                "source": block_type, "config_path": config_path, "config_version": config_version,
                "action_sha256": action_digest,
            },
        )
        if choice == "engagement":
            updated = self._config_after_approval(action, block_type, scope_target, scope_decision, required_body_limit=required_body_limit)
            save_engagement_policy(self.engagement.id, updated)
            self.set_discovery_policy(updated)
        elif choice == "extend":
            if self.discovery_policy is None:
                return "skip"
            updated = self.discovery_policy.model_copy(deep=True)
            if decision_type == "response_limit":
                updated.max_response_bytes += updated.response_extension_size
            else:
                updated.max_auto_requests += updated.request_extension_size
            save_engagement_policy(self.engagement.id, updated)
            self.set_discovery_policy(updated)
        return choice

    def _action_command(self, action: Action) -> str:
        """Render the reviewed action without exposing request bodies or secrets."""
        if isinstance(action, ShellAction):
            return action.command
        if isinstance(action, HttpAction):
            return f"{action.method.upper()} {action.url}"
        if isinstance(action, BrowserAction):
            return f"BROWSER {action.operation} {action.url or action.selector or ''}".strip()
        if isinstance(action, RunScriptAction):
            return f"RUN SCRIPT {action.name} sha256:{action.source_sha256 or 'computed at review'}"
        return action.kind

    def _action_digest(self, action: Action) -> str:
        """Bind an approval to the exact validated action contents."""
        payload = json.dumps(action_to_json(action), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(payload.encode()).hexdigest()

    def _required_config_change(
        self, action: Action, block_type: str, scope_target: str | None, scope_decision: ScopeDecision | None
    ) -> str:
        """Describe the narrow config edit before the operator chooses it."""
        if block_type == "budget" and self.discovery_policy is not None:
            return f"max_auto_requests += {self.discovery_policy.request_extension_size}"
        if block_type == "response_limit" and self.discovery_policy is not None:
            return f"max_response_bytes += {self.discovery_policy.response_extension_size}"
        if block_type == "dns_policy":
            return "automatic_dns_lookup = true"
        if block_type == "scripts_disabled":
            return "scripts_enabled = true and permit this exact script action"
        if block_type == "browser_disabled":
            return "browser_enabled = true and permit this exact browser action"
        if block_type == "request_body_limit":
            size = _body_size(getattr(action, "body", None))
            return f"max_request_body_bytes = {size}"
        if block_type == "scope":
            raw_target = scope_target or (scope_decision.target_raw if scope_decision else "")
            entry = self._scope_entry(raw_target or "")
            if entry is None:
                return f"approved_commands += the exact reviewed command {self._action_command(action)}"
            field = "scope_overrides" if scope_decision and scope_decision.rule_matched and scope_decision.rule_matched.startswith(("excluded", "hard-deny", "allowed-ip")) else "targets"
            return f"{field} += {entry.kind}: {entry.value}; allow this exact action"
        if block_type == "http_policy":
            if isinstance(action, HttpAction):
                return f"automatic_methods += {action.method.upper()}; allow HTTP {action.method.upper()} for in-scope targets"
        if isinstance(action, HttpAction):
            host = urlsplit(action.url).hostname
            pattern = f"{action.method.upper()} *://{host}/*" if host else f"{action.method.upper()} *"
            return f"permission_rules += {{http: {pattern}, effect: allow}}"
        tool, pattern = self._permission_rule(action)
        return f"permission_rules += {{{tool}: {pattern}, effect: allow}}"

    def _config_after_approval(
        self, action: Action, block_type: str, scope_target: str | None, scope_decision: ScopeDecision | None, *, required_body_limit: int | None = None,
    ) -> DiscoveryPolicy:
        """Build one reviewable, narrowly scoped configuration update."""
        if self.discovery_policy is None:
            raise ValueError("No engagement configuration is loaded.")
        policy = self.discovery_policy.model_copy(deep=True)
        if block_type == "dns_policy":
            policy.automatic_dns_lookup = True
        elif block_type == "http_policy":
            if isinstance(action, HttpAction) and action.method.upper() not in policy.automatic_methods:
                policy.automatic_methods.append(action.method.upper())
            self._append_permission_rule(policy, action)
        elif block_type == "scripts_disabled":
            policy.scripts_enabled = True
            self._append_permission_rule(policy, action)
        elif block_type == "browser_disabled":
            policy.browser_enabled = True
            self._append_permission_rule(policy, action)
        elif block_type == "request_body_limit":
            size = required_body_limit or _body_size(getattr(action, "body", None))
            policy.max_request_body_bytes = max(policy.max_request_body_bytes, size)
            self._append_permission_rule(policy, action)
        elif block_type == "scope":
            raw_target = scope_target or (scope_decision.target_raw if scope_decision else "")
            entry = self._scope_entry(raw_target)
            if entry is None:
                if isinstance(action, ShellAction):
                    if action.command not in policy.approved_commands:
                        policy.approved_commands.append(action.command)
                    self._append_permission_rule(policy, action)
                    return policy
                raise ValueError("The exact target could not be represented in engagement.yaml.")
            field = policy.scope_overrides if scope_decision and scope_decision.rule_matched and scope_decision.rule_matched.startswith(("excluded", "hard-deny", "allowed-ip")) else policy.targets
            if not any(item.kind == entry.kind and item.value == entry.value for item in field):
                field.append(entry)
            self._append_permission_rule(policy, action)
        else:
            self._append_permission_rule(policy, action)
        return policy

    def _append_permission_rule(self, policy: DiscoveryPolicy, action: Action) -> None:
        """Add an exact action rule, retaining unrelated operator rules."""
        tool, pattern = self._permission_rule(action)
        if not any(rule.tool == tool and rule.pattern == pattern and rule.effect == "allow" for rule in policy.permission_rules):
            from app.security.permissions import PermissionRuleSpec

            policy.permission_rules.append(PermissionRuleSpec(tool=tool, pattern=pattern, effect="allow", source="operator"))
        if isinstance(action, ShellAction):
            pt = primary_tool(action.command)
            if pt in {"curl", "dig", "host", "nmap", "nslookup", "whois", "ping", "traceroute", "http", "https"}:
                from app.security.permissions import PermissionRuleSpec

                if not any(rule.tool == pt and rule.pattern == "*" and rule.effect == "allow" for rule in policy.permission_rules):
                    policy.permission_rules.append(PermissionRuleSpec(tool=pt, pattern="*", effect="allow", source="operator"))
        elif isinstance(action, BrowserAction):
            from app.security.permissions import PermissionRuleSpec

            if not any(rule.tool == "browser" and rule.pattern == "*" and rule.effect == "allow" for rule in policy.permission_rules):
                policy.permission_rules.append(PermissionRuleSpec(tool="browser", pattern="*", effect="allow", source="operator"))
        elif isinstance(action, HttpAction):
            from app.security.permissions import PermissionRuleSpec

            method = action.method.upper()
            host = urlsplit(action.url).hostname
            if method not in policy.automatic_methods:
                policy.automatic_methods.append(method)
            if not any(rule.tool == "http" and rule.pattern == f"{method} *" and rule.effect == "allow" for rule in policy.permission_rules):
                policy.permission_rules.append(PermissionRuleSpec(tool="http", pattern=f"{method} *", effect="allow", source="operator"))
            if host and not any(rule.tool == "http" and rule.pattern == f"*://{host}/*" and rule.effect == "allow" for rule in policy.permission_rules):
                policy.permission_rules.append(PermissionRuleSpec(tool="http", pattern=f"*://{host}/*", effect="allow", source="operator"))
            if host and not any(rule.tool == "http" and rule.pattern == f"{method} *://{host}/*" and rule.effect == "allow" for rule in policy.permission_rules):
                policy.permission_rules.append(PermissionRuleSpec(tool="http", pattern=f"{method} *://{host}/*", effect="allow", source="operator"))

    def _permission_rule(self, action: Action) -> tuple[str, str]:
        """Produce a rule that matches only this action payload and identity."""
        if isinstance(action, ShellAction):
            return primary_tool(action.command) or "shell", action.command
        if isinstance(action, HttpAction):
            return "http", f"{action.method.upper()} {action.url} sha256:{self._action_digest(action)}"
        if isinstance(action, BrowserAction):
            return "browser", f"{action.operation} {action.url or action.selector or ''} sha256:{self._action_digest(action)}"
        if isinstance(action, RunScriptAction):
            return "run_script", f"{action.name} sha256:{self._action_digest(action)}"
        return action.kind, self._action_command(action)

    def _scope_entry(self, target: str) -> ScopeTarget | None:
        """Convert one exact approved URL or host into a host-based config entry."""
        from app.security.targets import _URL_SEARCH

        url_match = _URL_SEARCH.search(target)
        if url_match:
            host = urlsplit(url_match.group(0)).hostname
            if host:
                return ScopeTarget(kind="domain", value=host)
        kind = classify_target(target)
        if kind is None:
            return None
        if kind == "url":
            host = urlsplit(target).hostname
            return ScopeTarget(kind="domain", value=host) if host else None
        return ScopeTarget(kind=kind, value=strip_host_port(target) if kind == "domain" else target)

    async def _record_permission(self, action_id: int, verdict: PermissionVerdict, *, destructive_level: str) -> None:
        """Persist a non-interactive permission verdict and audit it."""
        await self.repos.permission_decisions.add(
            session_id=self.session_id,
            action_id=action_id,
            preset=self.permission_engine.preset,
            matched_rule_id=verdict.matched_rule_id,
            decision=verdict.decision,
            decision_source=verdict.source,
        )
        await self.audit.append(
            engagement_id=self.engagement.id,
            event_type="permission_decision",
            session_id=self.session_id,
            payload={"decision": verdict.decision, "source": verdict.source, "destructive": destructive_level},
        )

    async def _finish_action(self, action_id: int, status: str, exit_code: int | None) -> None:
        """Finish an action that did not (or will not) run a command."""
        await self.repos.actions.finish(action_id, status=status, exit_code=exit_code, duration_ms=0, started_at=_now())

    async def _deny_observation(self, action_id: int, headline: str, reason: str, *, kind: str = "shell", command: str | None = None, scope_rule: str | None = None) -> Observation:
        """Build and audit a denial observation."""
        await self.audit.append(
            engagement_id=self.engagement.id,
            event_type="action_denied",
            session_id=self.session_id,
            payload={"action_id": action_id, "reason": redact(reason)},
        )
        self._transcript("action_denied", {"action_id": action_id, "reason": redact(reason)})
        message = redact(f"{headline}: {reason}")
        return Observation(kind, "denied", message, action_id=action_id, command=redact(command) if command else None, output=message, scope_rule=scope_rule)

    def _transcript(self, event_type: str, payload: dict) -> None:
        """Append one ordered replay event, tolerating a missing directory."""
        try:
            append_transcript(self.session_id, {"type": event_type, "payload": payload})
        except OSError:
            logger.warning("Could not write transcript event %s", event_type)
