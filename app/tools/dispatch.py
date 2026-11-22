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
import base64
import hashlib
import json
import os
import re
import shlex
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
    TcpConnectAction,
    TerminalAction,
    WriteFileAction,
    action_to_json,
)
from app.engagement.models import Engagement, ScopeTarget
from app.exceptions import RuntimeSetupError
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
from app.tools.workspace import MAX_FILE_BYTES, MAX_IMAGE_BYTES, is_workspace_image, list_workspace_files, read_workspace_file, read_workspace_image, workspace_path, write_workspace_file, write_workspace_image
from app.tools.workspace import workspace_dir
from app.runtime.execution import ExecutionRuntime, TerminalJob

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
    job_id: str | None = None
    runtime_generation: str | None = None
    cursor: int | None = None
    test_entry: str | None = None

    def to_prompt(self) -> str:
        """Render the observation as the model's next input."""
        return self.summary


_TEST_HEADER_NAMES = (
    "content-type",
    "content-length",
    "content-encoding",
    "server",
    "location",
    "cache-control",
    "strict-transport-security",
)
_TEST_TEXT_MARKERS = ("text/", "json", "xml", "javascript", "x-www-form-urlencoded", "graphql")
_BODY_PREVIEW_CHARS = 280


def _display_size(size: int) -> str:
    """Format a byte count compactly for the Tests tab."""
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def _header_value(headers: dict[str, str], name: str) -> str:
    """Read one response header without depending on its wire casing."""
    lowered = name.lower()
    for key, value in headers.items():
        if str(key).lower() == lowered:
            return str(value)
    return ""


def _one_line(value: object, limit: int) -> str:
    """Collapse untrusted text into one printable, bounded line."""
    text = "".join(character for character in " ".join(str(value).split()) if character.isprintable())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _name_text(pairs: object) -> str:
    """Render bounded certificate name pairs, preferring CN, O and C."""
    if not isinstance(pairs, list):
        return ""
    values: dict[str, str] = {}
    for item in pairs:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip()
        value = _one_line(item.get("value"), 80)
        if key and value and key not in values:
            values[key] = value
    ordered = [f"{key}={values[key]}" for key in ("CN", "O", "C") if key in values]
    ordered.extend(f"{key}={value}" for key, value in values.items() if key not in {"CN", "O", "C"})
    return _one_line(", ".join(ordered), 160)


def _certificate_summary(target_tls: dict[str, Any]) -> str:
    """Return the compact certificate line used by the Tests tab."""
    if not target_tls:
        return ""
    parts: list[str] = []
    subject = _name_text(target_tls.get("subject"))
    if subject:
        parts.append(subject)
    issuer = _name_text(target_tls.get("issuer"))
    if issuer:
        parts.append(f"issuer {issuer}")
    version = _one_line(target_tls.get("version"), 32)
    if version:
        parts.append(version)
    expires = str(target_tls.get("not_after") or "")[:10]
    if expires:
        parts.append(f"expires {expires}")
    return _one_line(" · ".join(parts), 240)


def _target_tls_block(target_tls: dict[str, Any]) -> str:
    """Render the certificate details stored with an HTTPS result."""
    if not target_tls:
        return ""
    lines: list[str] = []
    fingerprint = str(target_tls.get("fingerprint_sha256") or "").strip()
    if fingerprint:
        lines.append(f"  fingerprint sha256:{fingerprint}")
    subject = _name_text(target_tls.get("subject"))
    if subject:
        lines.append(f"  subject {subject}")
    issuer = _name_text(target_tls.get("issuer"))
    if issuer:
        lines.append(f"  issuer {issuer}")
    not_before = str(target_tls.get("not_before") or "")
    not_after = str(target_tls.get("not_after") or "")
    if not_before and not_after:
        lines.append(f"  valid {not_before} to {not_after}")
    alt_names = target_tls.get("alt_names")
    if isinstance(alt_names, list) and alt_names:
        names = ", ".join(_one_line(name, 128) for name in alt_names[:12])
        if names:
            lines.append(f"  sans {names}")
    detail: list[str] = []
    version = str(target_tls.get("version") or "")
    if version:
        detail.append(version)
    cipher = str(target_tls.get("cipher") or "")
    if cipher:
        detail.append(f"cipher {cipher}")
    chain = target_tls.get("chain_length")
    if isinstance(chain, int):
        detail.append(f"chain {chain}")
    if detail:
        lines.append(f"  {' · '.join(detail)}")
    return "\n".join(["tls:", *lines]) if lines else ""


def _http_test_entry(*, method: str, url: str, status_code: int, duration_ms: int, headers: dict[str, str], content_type: str, body_text: str | None, body_bytes: int, truncated: bool, target_tls: dict[str, Any]) -> str:
    """Build the compact Tests-tab entry for one managed HTTP exchange."""
    summary = f"{_one_line(method, 12)} {_one_line(url, 300)}  ·  {status_code}  ·  {duration_ms} ms  ·  {_display_size(body_bytes)}"
    if truncated:
        summary += "  ·  truncated"
    lines = [summary]
    certificate = _certificate_summary(target_tls)
    if certificate:
        lines.append(f"  tls   {certificate}")
    for name, value in headers.items():
        if len(lines) >= 8:
            break
        if str(name).lower() in _TEST_HEADER_NAMES:
            lines.append(f"  hdr   {_one_line(name, 40)}: {_one_line(value, 160)}")
    lowered = content_type.lower()
    if body_text and any(marker in lowered for marker in _TEST_TEXT_MARKERS):
        lines.append(f"  body  {_one_line(body_text, _BODY_PREVIEW_CHARS)}")
    elif body_bytes == 0:
        lines.append("  body  (empty)")
    else:
        lines.append(f"  body  binary · {_display_size(body_bytes)}")
    return "\n".join(lines)


def _browser_test_entry(*, operation: str, url: str, status: str, duration_ms: int, requests: int, title: str, error: str) -> str:
    """Build the compact Tests-tab entry for one managed browser action."""
    line = f"BROWSER {_one_line(operation, 20)} {_one_line(url, 300)}  ·  {_one_line(status, 20)}  ·  {duration_ms} ms"
    if requests:
        line += f"  ·  {requests} request{'s' if requests != 1 else ''}"
    lines = [line]
    if title:
        lines.append(f"  title {_one_line(title, 160)}")
    if error:
        lines.append(f"  {_one_line(error, 200)}")
    return "\n".join(lines)


class Approver(Protocol):
    """Interactive approvals and questions for the dispatcher."""

    async def approve_action(
        self, *, command: str, purpose: str, target: str | None, reason: str,
        config_path: str | None = None, config_version: str | None = None,
        required_change: str | None = None, expected_effect: str | None = None,
        decision_type: str = "action",
        subject_digest: str | None = None,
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
        on_policy_change: Callable[[DiscoveryPolicy], None] | None = None,
        experience: str = "professional",
        execution_runtime: ExecutionRuntime | None = None,
        on_terminal_event: Callable[[dict[str, Any]], None] | None = None,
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
        self.on_policy_change = on_policy_change
        self.experience = experience
        self.execution_runtime = execution_runtime
        self.on_terminal_event = on_terminal_event
        self._terminal_context: dict[str, tuple[int, ShellAction | RunScriptAction, str]] = {}
        self._terminal_finalize_tasks: dict[str, asyncio.Task[Observation]] = {}
        self._terminal_results: dict[str, Observation] = {}
        self._discovery_rate_lock = asyncio.Lock()
        self._http_semaphore = asyncio.Semaphore(discovery_policy.max_concurrency if discovery_policy else 1)
        self._last_discovery_request_at = 0.0
        self._managed_request_count = int(self.workspace_state.get("managed_request_count", 0))
        self._secret_values: dict[str, str] = {}
        self._secret_identities: dict[str, str] = {}
        self._identity_cookies: dict[str, httpx.Cookies] = {}

    def set_discovery_policy(self, policy: DiscoveryPolicy) -> None:
        """Apply the authoritative engagement config and its new limits."""
        self.discovery_policy = policy
        self.permission_engine = PermissionEngine(policy.permission_mode, policy.permission_rules)
        self._http_semaphore = asyncio.Semaphore(policy.max_concurrency)
        entries = [target.to_entry() for target in policy.targets]
        excluded = [target.to_entry().model_copy(update={"excluded": True}) for target in policy.excluded]
        overrides = [target.to_entry() for target in policy.scope_overrides]
        self.scope_gate = ScopeGate(entries, excluded, policy.hard_deny, overrides=overrides, approved_commands=policy.approved_commands)
        if self.on_policy_change is not None:
            self.on_policy_change(policy)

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
        if isinstance(action, TerminalAction):
            return await self._terminal(action)
        if isinstance(action, TcpConnectAction):
            return await self._tcp_connect(action, phase=phase, plan_step_id=plan_step_id)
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
                    f"Review the exact saved source ({digest}). Declared targets: {declared}. Managed HTTP traffic remains subject to the engagement gateway; unsupported raw traffic is blocked by worker isolation.",
                )
            else:
                choice = "skip"
            if choice not in {"once", "engagement"} or self.approver is not None and self.approver.is_stop_requested():
                await self._record_permission(action_row.id, PermissionVerdict("ask", "user", "operator skipped script execution"), destructive_level="ask")
                await self._finish_action(action_row.id, "skipped_by_user", None)
                return Observation(action.kind, "skipped", "Script did not run.", action_id=action_row.id)
            policy = self.discovery_policy or policy
            await self._record_permission(action_row.id, PermissionVerdict("allow", "user", "operator approved the reviewed script action"), destructive_level="ask")
            if self.execution_runtime is None:
                await self._finish_action(action_row.id, "blocked", None)
                return Observation(action.kind, "blocked", "The controlled script runtime is unavailable.", action_id=action_row.id)
            try:
                timeout = min(action.timeout_seconds, policy.script_timeout_seconds)
                arguments = [self._resolve_secret_refs(value) for value in action.arguments]
                interpreter = "python" if path.suffix.lower() == ".py" else "/bin/bash"
                runtime_command = shlex.join([interpreter, f"/workspace/{action.name}", *arguments])
                job = await self.execution_runtime.start_job(
                    engagement_id=str(self.engagement.id),
                    session_id=self.session_id,
                    action_id=action_row.id,
                    command=runtime_command,
                    workspace=workspace_dir(self.engagement.id),
                    wall_timeout_seconds=timeout,
                    registered_secrets=list(self._secret_values.values()),
                    immutable_files={action.name: source.encode("utf-8")},
                    output_files=action.output_files,
                    policy=policy,
                )
            except RuntimeSetupError as exc:
                logger.warning("Controlled script setup is unavailable: %s", exc)
                await self._finish_action(action_row.id, "blocked", None)
                return Observation(action.kind, "blocked", str(exc), action_id=action_row.id)
            except (OSError, RuntimeError, ValueError):
                logger.exception("Approved script runner failed for %s", action.name)
                await self._finish_action(action_row.id, "blocked", None)
                return Observation(action.kind, "blocked", "The approved script could not start in the controlled runtime.", action_id=action_row.id)
            run_key = job.job_id
            if self.on_terminal_event is not None and self.on_terminal_event not in job.listeners:
                job.listeners.append(self.on_terminal_event)
            self._terminal_context.setdefault(run_key, (action_row.id, run_action, phase))
            self._schedule_terminal_finalization(run_key, job.job_id)
            await self.repos.actions.mark_running(action_row.id, started_at=_now())
            return Observation(
                action.kind,
                "running",
                f"Controlled script terminal job {job.job_id} started.",
                action_id=action_row.id,
                command=f"script {action.name}",
                job_id=job.job_id,
                runtime_generation=job.generation,
                cursor=0,
            )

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
        return await self._managed_browser(action, row.id, phase=phase)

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

    async def _managed_browser(self, action: BrowserAction, action_id: int, *, phase: str) -> Observation:
        """Run an identity-specific browser in Docker with per-request authorization."""
        policy = self.discovery_policy
        runtime = self.execution_runtime
        if policy is None or runtime is None:
            await self._finish_action(action_id, "blocked", None)
            return Observation("browser", "blocked", "The controlled browser runtime is unavailable.", action_id=action_id)
        if not policy.browser_enabled:
            choice = await self._approve(action_id, action, action.url, "Browser actions are disabled in the engagement policy.", block_type="browser_disabled")
            if choice not in {"once", "engagement"}:
                await self._finish_action(action_id, "skipped_by_user", None)
                return Observation("browser", "skipped", "Browser action skipped.", action_id=action_id)
        if action.operation in {"click", "fill", "select", "press"}:
            choice = await self._approve(action_id, action, action.url, "Review this browser interaction and its expected effect.", block_type="permission")
            if choice not in {"once", "engagement"}:
                await self._finish_action(action_id, "skipped_by_user", None)
                return Observation("browser", "skipped", "Browser interaction skipped.", action_id=action_id)

        async def authorize(message: dict[str, Any]) -> dict[str, Any] | None:
            """Bind approval to the actual outgoing method, URL and body hash."""
            url = str(message.get("url") or "")
            method = str(message.get("method") or "").upper()
            parsed = urlsplit(url)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
                return None
            scope = await self.scope_gate.check_preliminary(url)
            await self.repos.scope_decisions.add(session_id=self.session_id, action_id=action_id, target_raw=redact(url), target_kind=scope.target_kind, resolved_ips=scope.resolved_ips, decision=scope.decision, reason=scope.reason, rule_matched=scope.rule_matched)
            if not scope.allowed:
                await self.audit.append(engagement_id=self.engagement.id, event_type="browser_request_denied", session_id=self.session_id, payload={"action_id": action_id, "url": redact(url), "reason": redact(scope.reason)})
                return None
            current = self.discovery_policy
            if current is None or int(message.get("body_bytes", 0)) > current.max_request_body_bytes:
                return None
            automatic, reason = current.verdict(url, method)
            inspected = HttpAction(url=url, method=method, purpose=action.purpose, expected_effect="inspection" if method in {"GET", "HEAD"} else "unknown")
            if not (automatic and method in {"GET", "HEAD"} and self.permission_engine.preset == "auto"):
                choice = await self._approve(action_id, inspected, url, f"{reason}; request body SHA-256: {message.get('body_sha256', '')}", block_type="permission", subject_digest_override=str(message.get("body_sha256") or ""))
                if choice not in {"once", "engagement"}:
                    return None
            if self.approver is not None and self.approver.is_stop_requested():
                return None
            await self.audit.append(engagement_id=self.engagement.id, event_type="browser_request_authorized", session_id=self.session_id, payload={"action_id": action_id, "url": redact(url), "method": method, "body_sha256": message.get("body_sha256")})
            return {"url": url, "method": method, "body_sha256": message["body_sha256"]}

        started = time.monotonic()
        try:
            value = self._secret_values.get(action.credential_ref) if action.credential_ref else action.value
            if action.credential_ref and value is None:
                raise ValueError("browser secret reference is unavailable")
            result = await runtime.request_browser(engagement_id=str(self.engagement.id), session_id=self.session_id, action_id=action_id, identity=action.identity_ref, action={**action.model_dump(exclude={"credential_ref"}), "value": value}, policy=policy, workspace=workspace_dir(self.engagement.id), authorize=authorize)
            picture = base64.b64decode(result.pop("screenshot_base64", ""), validate=True)
            safe = self._redact_known(json.dumps(result, ensure_ascii=False))
            complete = result.get("complete") is True and not result.get("error")
            artifact = self.blobs.put_bytes(picture) if picture else self.blobs.put_text(safe)
            empty = self.blobs.put_text("")
            evidence = await self.repos.evidence.add(session_id=self.session_id, action_id=action_id, kind="browser_screenshot" if picture else "browser", command=redact(self._action_command(action)), exit_code=0 if complete else None, stdout_hash=artifact.sha256, stdout_path=str(artifact.path), stdout_bytes=artifact.size, stderr_hash=empty.sha256, stderr_path=str(empty.path), stderr_bytes=0, redacted_summary=truncate(safe, 1000), meta={"source": "target", "phase": phase, "identity_ref": action.identity_ref, "completeness": "complete" if complete else "partial", "tls_inspected": True, "request_ids": [item["request_id"] for item in result.get("network", []) if item.get("request_id")]})
            await self._finish_action(action_id, "ok" if complete else "blocked", 0 if complete else None)
            network = result.get("network") if isinstance(result.get("network"), list) else []
            test_entry = _browser_test_entry(
                operation=action.operation, url=str(result.get("url") or action.url),
                status="ok" if complete else "blocked", duration_ms=int((time.monotonic() - started) * 1000),
                requests=len(network), title=str(result.get("title") or ""), error=str(result.get("error") or ""),
            )
            return Observation("browser", "ok" if complete else "blocked", truncate(safe, OBSERVATION_PROMPT_LIMIT), action_id=action_id, evidence_id=evidence.id, output=safe, image_data=picture or None, image_media_type="image/png" if picture else None, test_entry=test_entry)
        except asyncio.CancelledError:
            await self._finish_action(action_id, "canceled", None)
            raise
        except RuntimeSetupError as exc:
            logger.warning("Controlled browser setup is unavailable: %s", exc)
            await self._finish_action(action_id, "blocked", None)
            return Observation("browser", "blocked", str(exc), action_id=action_id, test_entry=_browser_test_entry(operation=action.operation, url=action.url, status="blocked", duration_ms=int((time.monotonic() - started) * 1000), requests=0, title="", error=str(exc)))
        except (OSError, RuntimeError, ValueError, TimeoutError):
            logger.exception("Controlled browser action failed for %s", action_id)
            await self._finish_action(action_id, "blocked", None)
            reason = "The controlled browser action could not complete. Check runtime readiness and the action deadline."
            return Observation("browser", "blocked", reason, action_id=action_id, test_entry=_browser_test_entry(operation=action.operation, url=action.url, status="blocked", duration_ms=int((time.monotonic() - started) * 1000), requests=0, title="", error=reason))

    async def _tcp_connect(self, action: TcpConnectAction, *, phase: str, plan_step_id: int | None) -> Observation:
        """Review scoped port probes and record actual gateway-correlated results."""
        row = await self.repos.actions.create(session_id=self.session_id, plan_step_id=plan_step_id, seq=await self.repos.actions.next_seq(self.session_id), kind="tcp_connect", request=action_to_json(action))
        scope = await self.scope_gate.check_preliminary(action.host)
        await self.repos.scope_decisions.add(session_id=self.session_id, action_id=row.id, target_raw=redact(action.host), target_kind=scope.target_kind, resolved_ips=scope.resolved_ips, decision=scope.decision, reason=scope.reason, rule_matched=scope.rule_matched)
        if not scope.allowed or self.discovery_policy is None or self.execution_runtime is None:
            await self._finish_action(row.id, "blocked", None)
            return Observation("tcp_connect", "blocked", "The target or controlled TCP runtime is unavailable for this engagement.", action_id=row.id)
        command = f"TCP connect {action.host} ports {','.join(str(port) for port in action.ports)}"
        verdict = self.permission_engine.resolve(tool="tcp_connect", command=command, destructive_level="safe", scope_allowed=True)
        if verdict.decision != "allow":
            choice = await self._approve(row.id, action, action.host, "Review the destination and ports for these payload-free TCP connections.", block_type="permission")
            if choice not in {"once", "engagement"}:
                await self._finish_action(row.id, "skipped_by_user", None)
                return Observation("tcp_connect", "skipped", "TCP probes were skipped.", action_id=row.id)
            verdict = PermissionVerdict("allow", "user", "operator approved the scoped TCP probes")
        await self._record_permission(row.id, verdict, destructive_level="safe")
        try:
            results = await self.execution_runtime.probe_tcp(engagement_id=str(self.engagement.id), session_id=self.session_id, host=action.host, ports=action.ports, timeout_seconds=action.timeout_seconds, policy=self.discovery_policy)
        except asyncio.CancelledError:
            await self._finish_action(row.id, "canceled", None)
            raise
        except RuntimeSetupError as exc:
            logger.warning("Controlled TCP setup is unavailable: %s", exc)
            await self._finish_action(row.id, "blocked", None)
            return Observation("tcp_connect", "blocked", str(exc), action_id=row.id)
        except (OSError, RuntimeError, ValueError, TimeoutError):
            logger.exception("Managed TCP probes failed for action %s", row.id)
            await self._finish_action(row.id, "blocked", None)
            return Observation("tcp_connect", "blocked", "The controlled TCP probes could not complete.", action_id=row.id)
        complete = len(results) == len(action.ports) and all(item.get("status") in {"open", "refused"} for item in results)
        output = redact(json.dumps(results, sort_keys=True))
        blob = self.blobs.put_text(output)
        empty = self.blobs.put_text("")
        evidence = await self.repos.evidence.add(session_id=self.session_id, action_id=row.id, kind="tcp_connect", command=redact(command), exit_code=0 if complete else None, stdout_hash=blob.sha256, stdout_path=str(blob.path), stdout_bytes=blob.size, stderr_hash=empty.sha256, stderr_path=str(empty.path), stderr_bytes=0, redacted_summary="Managed TCP connection results", meta={"phase": phase, "source": "target", "completeness": "complete" if complete else "partial", "request_ids": [item["request_id"] for item in results if item.get("request_id")]})
        status = "ok" if complete else "blocked"
        await self._finish_action(row.id, status, 0 if complete else None)
        await self.audit.append(engagement_id=self.engagement.id, event_type="tcp_probes_completed", session_id=self.session_id, payload={"action_id": row.id, "evidence_id": evidence.id, "complete": complete})
        return Observation("tcp_connect", status, output, action_id=row.id, evidence_id=evidence.id, output=output, command=redact(command))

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
        scope = await self.scope_gate.check_preliminary(action.url)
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
                scope = await self.scope_gate.check_preliminary(action.url, approved_once=True)
            elif choice == "engagement":
                policy = self.discovery_policy or policy
                scope = await self.scope_gate.check_preliminary(action.url)
            else:
                await self._finish_action(action_row.id, "skipped_by_user", None)
                return Observation("http", "skipped", f"Skipped: {scope.reason}", action_id=action_row.id, command=redact(command), scope_rule=scope.rule_matched)
            if not scope.allowed:
                if "could not resolve host" in scope.reason:
                    await self._finish_action(action_row.id, "error", None)
                    return Observation("http", "error", "target DNS lookup failed after approval; retry when DNS is available", action_id=action_row.id, command=redact(command), scope_rule=scope.rule_matched)
                await self._finish_action(action_row.id, "error", None)
                return Observation("http", "error", f"Saved scope change did not authorize the exact destination: {scope.reason}", action_id=action_row.id, command=redact(command), scope_rule=scope.rule_matched)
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
            policy = self.discovery_policy or policy

        await self._record_permission(action_row.id, rule_verdict, destructive_level="ask" if action.expected_effect != "inspection" or method not in {"GET", "HEAD"} else "safe")
        if self.approver is not None and self.approver.is_stop_requested():
            await self._finish_action(action_row.id, "canceled", None)
            return Observation("http", "canceled", "HTTP action canceled before execution", action_id=action_row.id, command=redact(command), scope_rule=scope.rule_matched)

        async with self._http_semaphore:
            if self.approver is not None and self.approver.is_stop_requested():
                await self._finish_action(action_row.id, "canceled", None)
                return Observation("http", "canceled", "HTTP action canceled before execution", action_id=action_row.id, command=redact(command), scope_rule=scope.rule_matched)
            if self.execution_runtime is None:
                await self._finish_action(action_row.id, "blocked", None)
                return Observation("http", "blocked", "The controlled HTTP runtime is unavailable.", action_id=action_row.id, command=redact(command), scope_rule=scope.rule_matched)
            started = _now()
            start_mono = time.monotonic()
            body = b""
            current_url = action.url
            current_method = method
            try:
                identity = action.identity_ref or "anonymous"
                cookies = self._identity_cookies.setdefault(identity, httpx.Cookies())
                headers_out = {key: self._resolve_secret_refs(value) for key, value in action.headers.items()}
                if action.body is None:
                    request_body = b""
                elif action.body_format == "json":
                    request_body = json.dumps(body_out, separators=(",", ":"), ensure_ascii=False).encode()
                    headers_out.setdefault("content-type", "application/json")
                elif action.body_format == "form":
                    request_body = str(httpx.QueryParams(body_out if isinstance(body_out, dict) else {})).encode()
                    headers_out.setdefault("content-type", "application/x-www-form-urlencoded")
                else:
                    request_body = body_out if isinstance(body_out, bytes) else str(body_out).encode()
                current_url = str(httpx.URL(action.url, params=action.query_params))
                current_method = method
                current_scope_once = scope_approval_once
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
                    result = await self.execution_runtime.request_http(
                        engagement_id=str(self.engagement.id),
                        session_id=self.session_id,
                        action_id=action_row.id,
                        request={
                            "method": current_method,
                            "url": current_url,
                            "headers": headers_out,
                            "body_base64": base64.b64encode(request_body).decode() if request_body else "",
                            "cookies": dict(cookies.items()),
                            "max_response_bytes": policy.max_response_bytes,
                            "scope_once": current_scope_once,
                            "body_limit_override": body_size if body_approved_once else 0,
                        },
                        policy=policy,
                        workspace=workspace_dir(self.engagement.id),
                        timeout_seconds=600,
                        registered_secrets=list(self._secret_values.values()),
                    )
                    if result.gateway_error:
                        raise RuntimeError(f"gateway:{result.gateway_error}")
                    await self._count_managed_request()
                    status_code = result.status_code
                    headers = {key: self._redact_known(value) for key, value in redact_headers(result.headers).items()}
                    content_type = _header_value(result.headers, "content-type")
                    redirect_location = _header_value(result.headers, "location") or None
                    body = result.body
                    response_truncated = result.truncated
                    cookies = httpx.Cookies(result.cookies)
                    self._identity_cookies[identity] = cookies
                    if response_truncated or not action.follow_redirects or status_code not in {301, 302, 303, 307, 308} or not redirect_location:
                        break
                    if redirect_count >= 5:
                        raise ValueError("redirect limit reached")
                    next_url = urljoin(current_url, redirect_location)
                    next_method = "GET" if status_code == 303 or (status_code in {301, 302} and current_method not in {"GET", "HEAD"}) else current_method
                    next_action = action.model_copy(update={
                        "url": next_url,
                        "method": next_method,
                        "query_params": {},
                        "body": None if next_method in {"GET", "HEAD"} else action.body,
                    })
                    next_host = urlsplit(next_url).hostname
                    if next_host != original_host:
                        headers_out = {
                            key: value for key, value in headers_out.items()
                            if key.lower() not in {"authorization", "proxy-authorization", "cookie", "host"}
                        }
                    current_scope_once = False
                    redirect_scope = await self.scope_gate.check_preliminary(next_url)
                    if not redirect_scope.allowed:
                        redirect_choice = await self._approve(action_row.id, next_action, next_url, redirect_scope.reason, block_type="scope", scope_decision=redirect_scope, scope_target=next_url)
                        if redirect_choice == "once":
                            redirect_scope = await self.scope_gate.check_preliminary(next_url, approved_once=True)
                            current_scope_once = True
                        elif redirect_choice == "engagement":
                            policy = self.discovery_policy or policy
                            redirect_scope = await self.scope_gate.check_preliminary(next_url)
                            current_scope_once = False
                        if not redirect_scope.allowed:
                            raise ValueError("redirect destination remains outside scope")
                    redirect_allowed, redirect_reason = policy.verdict(next_url, next_method)
                    redirect_command = f"{next_method} {next_url} sha256:{self._action_digest(next_action)}"
                    redirect_verdict = self.permission_engine.resolve(
                        tool="http", command=redirect_command,
                        destructive_level="safe" if next_method in {"GET", "HEAD"} else "ask", scope_allowed=True,
                    )
                    redirect_rule_allowed = redirect_verdict.source == "rule" and redirect_verdict.decision == "allow"
                    redirect_automatic_read = self.permission_engine.preset == "auto" and redirect_allowed and next_method in policy.automatic_methods and next_action.expected_effect == "inspection"
                    if not redirect_rule_allowed and not redirect_automatic_read:
                        redirect_choice = await self._approve(action_row.id, next_action, next_url, redirect_reason if not redirect_allowed else redirect_verdict.reason, block_type="http_policy" if not redirect_allowed else "permission")
                        if redirect_choice not in {"once", "engagement"}:
                            redirect_note = "redirect was skipped by the operator"
                            break
                        policy = self.discovery_policy or policy
                    current_url = next_url
                    if next_method != current_method:
                        current_method = next_method
                        request_body = b""
                    redirect_count += 1
            except RuntimeSetupError as exc:
                logger.warning("Controlled HTTP setup is unavailable: %s", exc)
                await self._finish_action(action_row.id, "error", None)
                return Observation("http", "error", str(exc), action_id=action_row.id, command=redact(command), scope_rule=scope.rule_matched)
            except (OSError, RuntimeError, ValueError):
                logger.exception("Controlled HTTP request failed for %s", redact(action.url))
                await self._finish_action(action_row.id, "error", None)
                return Observation("http", "error", "The controlled HTTP request was blocked, interrupted, or failed before a complete target response.", action_id=action_row.id, command=redact(command), scope_rule=scope.rule_matched, test_entry=f"{_one_line(current_method, 12)} {_one_line(current_url, 300)}  ·  failed")

        text_body = body.decode("utf-8", errors="replace")
        links = _ObservedLinks()
        observed: set[str] = set()
        if not response_truncated and status_code == 200 and "text/html" in content_type.lower():
            links.feed(text_body[:100_000])
            source_hosts = {host for host in (urlsplit(action.url).hostname, urlsplit(current_url).hostname) if host}
            for link in list(links.links)[:1000]:
                resolved = urlsplit(urljoin(current_url, link))
                if resolved.hostname in source_hosts and not resolved.query and not resolved.fragment:
                    observed.add(resolved.path or "/")
        duration_ms = int((time.monotonic() - start_mono) * 1000)
        await self.repos.actions.finish(action_row.id, status="skipped_by_user" if response_truncated else "ok", exit_code=0, duration_ms=duration_ms, started_at=started)
        safe_body = self._redact_known(body.decode("utf-8", errors="replace"))
        blob = self.blobs.put_text(safe_body)
        empty = self.blobs.put_text("")
        summary = redact(
            f"{method} {action.url} -> HTTP {status_code}"
            + (" (response truncated at the operator-selected limit)" if response_truncated else "")
            + (f" ({redirect_note})" if redirect_note else "")
        )
        target_tls = result.target_tls if isinstance(result.target_tls, dict) else {}
        tls_block = _target_tls_block(target_tls)
        evidence_meta = {"status_code": status_code, "headers": headers, "phase": phase, "observed_paths": sorted(observed), "response_truncated": response_truncated, "policy_version": policy.fingerprint(), "source": "target", "completeness": "partial" if response_truncated else "complete"}
        if target_tls:
            evidence_meta["target_tls"] = target_tls
        evidence = await self.repos.evidence.add(
            session_id=self.session_id, action_id=action_row.id, kind="http", command=redact(command),
            exit_code=0, stdout_hash=blob.sha256, stdout_path=str(blob.path), stdout_bytes=blob.size,
            stderr_hash=empty.sha256, stderr_path=str(empty.path), stderr_bytes=0, redacted_summary=summary,
            meta=evidence_meta,
        )
        await self.audit.append(
            engagement_id=self.engagement.id, event_type="action_executed", session_id=self.session_id,
            payload={"action_id": action_row.id, "kind": "http", "target": redact(action.url), "status_code": status_code, "response_truncated": response_truncated, "policy_version": policy.fingerprint()},
        )
        header_text = "\n".join(f"{key}: {value}" for key, value in headers.items())
        details_text = f"headers:\n{header_text}\nbody:\n{safe_body}"
        if tls_block:
            details_text = f"{tls_block}\n{details_text}"
        result_text = redact(f"evidence #{evidence.id}: {summary}\n{details_text}")
        test_entry = _http_test_entry(
            method=current_method, url=current_url, status_code=status_code, duration_ms=duration_ms,
            headers=headers, content_type=content_type, body_text=safe_body, body_bytes=len(body),
            truncated=response_truncated, target_tls=target_tls,
        )
        return Observation("http", "skipped" if response_truncated else "ok", truncate(result_text, OBSERVATION_PROMPT_LIMIT), persisted=truncate(result_text, OBSERVATION_SAVE_LIMIT), action_id=action_row.id, evidence_id=evidence.id, exit_code=0, command=redact(command), output=truncate(redact(details_text), OBSERVATION_SAVE_LIMIT), scope_rule=scope.rule_matched, test_entry=test_entry)

    def _auto_discovery_count(self, actions: list[Any], current_action_id: int) -> int:
        """Count prior bounded network actions against the shared engagement budget."""
        excluded = {"scope_denied", "policy_denied", "permission_denied", "denied_by_user", "canceled", "skipped_by_user"}
        return sum(1 for row in actions if row.id != current_action_id and row.status not in excluded and (row.kind in {"http", "browser_network"} or (row.kind == "shell" and bounded_dns_lookup_host(str(row.request_json.get("command") or "")) is not None)))

    async def _wait_for_discovery_slot(self, policy: DiscoveryPolicy) -> None:
        """Apply the same pacing to bounded HTTP reads and DNS lookups."""
        async with self._discovery_rate_lock:
            minimum_interval = policy.effective_rate().interval_nanoseconds / 1_000_000_000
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
        """Start an allowed shell in the controlled Docker PTY runtime."""
        if primary_tool(action.command) in {"nmap", "masscan", "nc", "ncat", "netcat", "ping", "ping6", "traceroute", "tracepath", "ssh", "scp", "sftp", "smbclient", "smbmap"}:
            answer = "Skip"
            if self.approver is not None and not self.approver.is_stop_requested():
                answer = await self.approver.ask("This command needs a transport that cannot preserve the current scope and request controls. Use a reviewed TCP-connect check or managed HTTP/browser action instead, or skip it. A rate exception cannot waive scope enforcement.", suggested_answers=["Use a supported alternative", "Skip"])
            await self.audit.append(engagement_id=self.engagement.id, event_type="unsupported_transport_decision", session_id=self.session_id, payload={"action_id": action_id, "decision": redact(answer)})
            await self._finish_action(action_id, "blocked", None)
            return Observation("shell", "blocked", "The command was not started. Propose an explicit tcp_connect, http, or browser action as the reviewed alternative." if answer != "Skip" else "The unsupported command was skipped before execution.", action_id=action_id, command=self._redact_known(action.command))
        if self.execution_runtime is None:
            await self._finish_action(action_id, "blocked", None)
            return Observation("shell", "blocked", "The controlled command runtime is unavailable.", action_id=action_id)
        try:
            job = await self.execution_runtime.ensure_shared_shell(
                engagement_id=str(self.engagement.id),
                session_id=self.session_id,
                policy=self.discovery_policy or DiscoveryPolicy(),
                workspace=workspace_dir(self.engagement.id),
                registered_secrets=list(self._secret_values.values()),
            )
        except RuntimeSetupError as exc:
            logger.warning("Controlled command setup is unavailable: %s", exc)
            await self._finish_action(action_id, "blocked", None)
            return Observation("shell", "blocked", str(exc), action_id=action_id, command=self._redact_known(action.command))
        except (OSError, RuntimeError, ValueError):
            logger.exception("Controlled command runtime failed to start")
            await self._finish_action(action_id, "blocked", None)
            return Observation("shell", "blocked", "The shared shell could not start. Check Docker or OrbStack and the runtime image.", action_id=action_id)
        if self.on_terminal_event is not None and self.on_terminal_event not in job.listeners:
            job.listeners.append(self.on_terminal_event)
        run_key = f"{job.job_id}:{action_id}" if job.job_id.startswith("shell-") else job.job_id
        self._terminal_context.setdefault(run_key, (action_id, action, phase))
        self._schedule_terminal_finalization(run_key, job.job_id)
        await self.repos.actions.mark_running(action_id, started_at=_now())
        self._transcript("terminal_started", {"job_id": job.job_id, "action_id": action_id, "command": redact(action.command)})
        return await self.wait_terminal(run_key)

    async def wait_terminal(self, run_key: str) -> Observation:
        """Wait for one controlled run and persist its final evidence once."""
        if run_key in self._terminal_results:
            return self._terminal_results[run_key]
        task = self._terminal_finalize_tasks.get(run_key)
        if self.execution_runtime is None or task is None:
            return Observation("terminal", "error", "The terminal job is unavailable.", job_id=run_key.split(":", 1)[0])
        return await task

    def _schedule_terminal_finalization(self, run_key: str, job_id: str) -> None:
        """Create the single owner that finalizes a run whether or not a model waits."""
        if run_key in self._terminal_finalize_tasks:
            return

        async def finalize() -> Observation:
            assert self.execution_runtime is not None
            context = self._terminal_context.pop(run_key, None)
            if context is None:
                return self._terminal_results.get(run_key, Observation("terminal", "error", "The terminal job lost its evidence context.", job_id=job_id))
            action_id, action, phase = context
            job = self.execution_runtime.jobs.get(job_id)
            if job is None:
                return Observation("terminal", "error", "The terminal job is unavailable.", job_id=job_id)

            if job.command == "shared shell":
                cmd_text = action.command if isinstance(action, ShellAction) else ""
                timeout_secs = min(action.timeout_seconds if isinstance(action, ShellAction) else 120, 600)
                try:
                    exit_code, output = await self.execution_runtime.run_in_shared_shell(
                        job,
                        cmd_text,
                        timeout_seconds=timeout_secs,
                    )
                    status = "ok" if exit_code == 0 else "error"
                except TimeoutError:
                    exit_code, output = -1, "Command timed out."
                    status = "timeout"
                except asyncio.CancelledError:
                    exit_code, output = -1, "Command was canceled."
                    status = "canceled"
                except Exception:
                    logger.exception("Shared shell command failed for action %s", action_id)
                    exit_code, output = -1, "Command execution failed."
                    status = "error"

                await self.repos.actions.finish(action_id, status=status, exit_code=exit_code, duration_ms=0, started_at=job.started_at)
                output_redacted = redact(output)
                stdout_blob = self.blobs.put_text(output_redacted)
                empty = self.blobs.put_text("")
                evidence = await self.repos.evidence.add(
                    session_id=self.session_id,
                    action_id=action_id,
                    kind="terminal",
                    command=redact(cmd_text),
                    exit_code=exit_code,
                    stdout_hash=stdout_blob.sha256,
                    stdout_path=str(stdout_blob.path),
                    stdout_bytes=stdout_blob.size,
                    stderr_hash=empty.sha256,
                    stderr_path=str(empty.path),
                    stderr_bytes=0,
                    redacted_summary=f"shared terminal {job.job_id} -> {status}",
                    meta={
                        "phase": phase,
                        "job_id": job.job_id,
                        "generation": job.generation,
                        "stream_mode": "pty_combined",
                        "source": "shared_shell",
                        "completeness": "complete" if status == "ok" else "error",
                        "output_truncated": False,
                    },
                )
                job.evidence_id = evidence.id
                await self.audit.append(
                    engagement_id=self.engagement.id,
                    event_type="terminal_finished",
                    session_id=self.session_id,
                    payload={"action_id": action_id, "job_id": job.job_id, "status": status, "exit_code": exit_code},
                )
                plain = self._plain_terminal(output_redacted)
                header = f"evidence #{evidence.id}\ncommand: {redact(cmd_text)}\nstatus: {status} (exit {exit_code})\noutput:\n"
                observation = Observation(
                    "terminal",
                    status,
                    header + (truncate(plain, OBSERVATION_PROMPT_LIMIT) or "(no output)"),
                    persisted=header + (truncate(plain, OBSERVATION_SAVE_LIMIT) or "(no output)"),
                    action_id=action_id,
                    evidence_id=evidence.id,
                    exit_code=exit_code,
                    command=redact(cmd_text),
                    output=truncate(output_redacted, OBSERVATION_SAVE_LIMIT),
                    job_id=job.job_id,
                    runtime_generation=job.generation,
                    cursor=job.output_cursor,
                )
            else:
                job = await self.execution_runtime.await_job(job_id)
                observation = await self._finalize_terminal(job, action_id, action, phase)

            self._terminal_results[run_key] = observation
            while len(self._terminal_results) > 32:
                self._terminal_results.pop(next(iter(self._terminal_results)))
            if self.on_terminal_event is not None:
                job.seq += 1
                self.on_terminal_event({
                    "event": "finalized",
                    "job_id": job.job_id,
                    "generation": job.generation,
                    "seq": job.seq,
                    "state": job.state,
                    "evidence_id": observation.evidence_id,
                    "action_id": action_id,
                })
            return observation

        task = asyncio.create_task(finalize(), name=f"dylen-terminal-finalize-{run_key}")
        self._terminal_finalize_tasks[run_key] = task
        task.add_done_callback(lambda completed: self._terminal_finalize_tasks.pop(run_key, None) if self._terminal_finalize_tasks.get(run_key) is completed else None)

    async def _finalize_terminal(self, job: TerminalJob, action_id: int, action: ShellAction | RunScriptAction, phase: str) -> Observation:
        """Create one final action/evidence record from sanitized PTY output."""
        status = {
            "completed": "ok",
            "timed_out": "timeout",
            "interrupted": "interrupted",
            "canceled": "canceled",
        }.get(job.state, "error")
        command = action.command if isinstance(action, ShellAction) else f"script {action.name}"
        await self.repos.actions.finish(action_id, status=status, exit_code=job.exit_code, duration_ms=job.duration_ms, started_at=job.started_at)
        output = redact(job.output)
        stdout_blob = self.blobs.put_text(output)
        empty = self.blobs.put_text("")
        evidence = await self.repos.evidence.add(
            session_id=self.session_id,
            action_id=action_id,
            kind="terminal",
            command=redact(command),
            exit_code=job.exit_code,
            stdout_hash=stdout_blob.sha256,
            stdout_path=str(stdout_blob.path),
            stdout_bytes=stdout_blob.size,
            stderr_hash=empty.sha256,
            stderr_path=str(empty.path),
            stderr_bytes=0,
            redacted_summary=f"controlled terminal {job.job_id} -> {status}",
            meta={
                "phase": phase,
                "job_id": job.job_id,
                "generation": job.generation,
                "stream_mode": "pty_combined",
                "source": "local_tool",
                "completeness": "complete" if status == "ok" else "error",
                "output_truncated": job.output_truncated,
            },
        )
        job.evidence_id = evidence.id
        await self.audit.append(
            engagement_id=self.engagement.id,
            event_type="terminal_finished",
            session_id=self.session_id,
            payload={"action_id": action_id, "job_id": job.job_id, "status": status, "exit_code": job.exit_code},
        )
        plain = self._plain_terminal(output)
        header = f"evidence #{evidence.id}\ncommand: {redact(command)}\nstatus: {status} (exit {job.exit_code})\noutput:\n"
        return Observation(
            "terminal",
            status,
            header + (truncate(plain, OBSERVATION_PROMPT_LIMIT) or "(no output)"),
            persisted=header + (truncate(plain, OBSERVATION_SAVE_LIMIT) or "(no output)"),
            action_id=action_id,
            evidence_id=evidence.id,
            exit_code=job.exit_code,
            command=redact(command),
            output=truncate(output, OBSERVATION_SAVE_LIMIT),
            job_id=job.job_id,
            runtime_generation=job.generation,
            cursor=job.output_cursor,
        )

    async def _terminal(self, action: TerminalAction) -> Observation:
        """Observe or request control of one live approved terminal job."""
        runtime = self.execution_runtime
        if runtime is None or action.job_id not in runtime.jobs:
            return Observation("terminal", "error", "The terminal job is unavailable.")
        job = runtime.jobs[action.job_id]
        if action.generation != job.generation or job.session_id != self.session_id or job.engagement_id != str(self.engagement.id):
            return Observation("terminal", "denied", "The terminal job does not belong to this engagement generation.")
        if action.operation == "read":
            if job.done.is_set():
                return await self.wait_terminal(job.job_id)
            output, cursor = job.read_since(action.cursor, limit=4_000)
            plain = self._plain_terminal(output)
            return Observation("terminal", job.state, plain or "No new terminal output.", job_id=job.job_id, runtime_generation=job.generation, cursor=cursor)
        if action.operation == "wait":
            await runtime.wait_terminal_event(job.job_id, action.cursor, minimum_seconds=action.min_seconds, idle_seconds=action.idle_seconds, until=action.until)
            if job.done.is_set():
                return await self.wait_terminal(job.job_id)
            output, cursor = job.read_since(action.cursor, limit=4_000)
            plain = self._plain_terminal(output)
            return Observation("terminal", job.state, plain or f"Terminal job is {job.state}.", job_id=job.job_id, runtime_generation=job.generation, cursor=cursor)
        if action.operation == "input":
            if job.owner != "agent":
                return Observation("terminal", "denied", "The operator currently owns terminal input.", job_id=job.job_id)
            value = action.text if action.text is not None else self._secret_values.get(action.secret_ref or "")
            if value is None:
                return Observation("terminal", "error", "The requested secret reference is unavailable.", job_id=job.job_id)
            destructive = classify(value)
            if destructive.level == "deny":
                return Observation("terminal", "denied", "The requested terminal input exceeds the destructive-action ceiling.", job_id=job.job_id)
            if action.cursor != job.output_cursor:
                return Observation("terminal", "denied", "Terminal output changed before the input was reviewed.", job_id=job.job_id, cursor=job.output_cursor)
            action_row = await self.repos.actions.create(
                session_id=self.session_id,
                plan_step_id=None,
                seq=await self.repos.actions.next_seq(self.session_id),
                kind="terminal_input",
                request={"job_id": job.job_id, "purpose": redact(action.purpose), "secret_ref": action.secret_ref, "input_sha256": hashlib.sha256(value.encode()).hexdigest()},
            )
            choice = await self._approve(
                action_row.id,
                action,
                job.job_id,
                "Terminal input can change the behavior of an already running tool and requires individual review.",
                block_type="terminal_input",
                decision_type="terminal_input",
                subject_digest_override=hashlib.sha256(value.encode()).hexdigest(),
            )
            if choice != "once":
                await self._finish_action(action_row.id, "skipped_by_user", None)
                return Observation("terminal", "skipped", "Terminal input was not sent.", action_id=action_row.id, job_id=job.job_id)
            if action.cursor != job.output_cursor or job.owner != "agent":
                await self._finish_action(action_row.id, "blocked", None)
                return Observation("terminal", "blocked", "Terminal state changed during review; inspect it before requesting input again.", action_id=action_row.id, job_id=job.job_id, cursor=job.output_cursor)
            await runtime.input(job.job_id, value.encode(), owner_revision=action.owner_revision or 0)
            await self._finish_action(action_row.id, "ok", 0)
            return Observation("terminal", "ok", "Reviewed terminal input was sent.", action_id=action_row.id, job_id=job.job_id, runtime_generation=job.generation, cursor=job.output_cursor)
        if action.operation == "interrupt":
            await runtime.interrupt(job.job_id)
            return Observation("terminal", "ok", "Interrupt sent to the controlled terminal.", job_id=job.job_id)
        await runtime.stop(job.job_id)
        return Observation("terminal", "ok", "Stop requested for the controlled terminal.", job_id=job.job_id)

    async def operator_terminal_input(
        self,
        *,
        job_id: str,
        generation: str,
        owner_revision: int,
        expected_cursor: int,
        text: str | None,
        secret_ref: str | None,
        purpose: str,
        trusted_decision: str,
    ) -> Observation:
        """Apply one native-reviewed operator input through the action ledger."""
        runtime = self.execution_runtime
        if runtime is None:
            return Observation("terminal", "error", "The controlled terminal is unavailable.")
        try:
            job = runtime.job_for_context(
                job_id,
                generation=generation,
                engagement_id=str(self.engagement.id),
                session_id=self.session_id,
            )
        except ValueError:
            return Observation("terminal", "denied", "The terminal job is unavailable for this engagement.")
        if job.owner != "operator" or job.owner_revision != owner_revision:
            return Observation("terminal", "denied", "Terminal ownership changed before the input was reviewed.", job_id=job.job_id)
        if job.output_cursor != expected_cursor:
            return Observation("terminal", "denied", "Terminal output changed before the input was reviewed.", job_id=job.job_id, cursor=job.output_cursor)
        if (text is None) == (secret_ref is None) or not purpose.strip():
            return Observation("terminal", "denied", "Terminal input requires one reviewed value and a purpose.", job_id=job.job_id)
        value = text if text is not None else self._secret_values.get(secret_ref or "")
        if value is None:
            return Observation("terminal", "error", "The selected secret reference is unavailable.", job_id=job.job_id)
        destructive = classify(value)
        if destructive.level == "deny":
            return Observation("terminal", "denied", "The requested terminal input exceeds the destructive-action ceiling.", job_id=job.job_id)

        input_digest = hashlib.sha256(value.encode()).hexdigest()
        action_row = await self.repos.actions.create(
            session_id=self.session_id,
            plan_step_id=None,
            seq=await self.repos.actions.next_seq(self.session_id),
            kind="terminal_input",
            request={
                "job_id": job.job_id,
                "purpose": redact(purpose),
                "secret_ref": secret_ref,
                "input_sha256": input_digest,
                "owner_revision": owner_revision,
                "source": "operator",
            },
        )
        decision = "once" if trusted_decision == "once" else "cancel"
        await self.repos.approvals.add(
            session_id=self.session_id,
            subject_kind="action",
            subject_id=str(action_row.id),
            prompt=redact(f"terminal input for {job.job_id}\nsha256:{input_digest}"),
            options=["once", "cancel"],
            decision=decision,
        )
        await self.audit.append(
            engagement_id=self.engagement.id,
            event_type="terminal_input_decision",
            session_id=self.session_id,
            payload={"action_id": action_row.id, "job_id": job.job_id, "decision": decision, "input_sha256": input_digest},
        )
        if decision != "once":
            await self._finish_action(action_row.id, "skipped_by_user", None)
            return Observation("terminal", "skipped", "Terminal input was not sent.", action_id=action_row.id, job_id=job.job_id)
        await runtime.input(job.job_id, value.encode(), owner_revision=owner_revision)
        await self._record_permission(
            action_row.id,
            PermissionVerdict("allow", "native_user", "operator approved exact terminal input in a native dialog"),
            destructive_level=destructive.level,
        )
        await self._finish_action(action_row.id, "ok", 0)
        return Observation(
            "terminal",
            "ok",
            "Reviewed terminal input was sent.",
            action_id=action_row.id,
            job_id=job.job_id,
            runtime_generation=job.generation,
            cursor=job.output_cursor,
        )

    def terminal_secret_refs(self) -> list[str]:
        """Expose reference names only; secret values never cross the UI boundary."""
        return sorted(self._secret_values)

    async def operator_shell_input(
        self,
        *,
        job_id: str,
        generation: str,
        raw_data: str,
        completed_line: str | None = None,
        destructive_approved: bool = False,
    ) -> Observation:
        """Forward operator keystrokes, gating and auditing each completed line once."""
        runtime = self.execution_runtime
        if runtime is None:
            return Observation("terminal", "error", "The controlled terminal is unavailable.")
        try:
            job = runtime.job_for_context(
                job_id,
                generation=generation,
                engagement_id=str(self.engagement.id),
                session_id=self.session_id,
            )
        except ValueError:
            return Observation("terminal", "denied", "The terminal job is unavailable for this engagement.")

        if job.state not in {"preparing", "running"}:
            return Observation("terminal", "denied", "The terminal job is not running.")

        await runtime.update_shell_secrets(job, list(self._secret_values.values()))

        if len(raw_data.encode("utf-8")) > 16_384:
            return Observation("terminal", "denied", "The input was refused because it is too large.")

        line = completed_line
        if line is None and ("\r" in raw_data or "\n" in raw_data):
            line = raw_data
        if line is not None and len(line.encode("utf-8")) > 16_384:
            return Observation("terminal", "denied", "The input was refused because the line is too long.")

        destructive_level = "none"
        action_id: int | None = None
        if line is not None:
            # The operator is the engagement authority: typed lines are not scope-gated or
            # tool-classified. The shell has no direct network, and all managed egress is
            # scope-enforced at the gateway, so out-of-scope targets are unreachable anyway.
            # Delete/remove-style commands still get one native confirmation, and the hard
            # destructive-action ceiling always refuses, regardless of who typed the line.
            destructive = classify(line)
            destructive_level = destructive.level
            if destructive.level == "deny":
                return Observation("terminal", "denied", "The input was refused because it exceeds the destructive-action ceiling.")
            if destructive.level == "ask" and not destructive_approved:
                return Observation("terminal", "review", "This command can delete or modify local state. Confirm it before it runs.")

            action_row = await self.repos.actions.create(
                session_id=self.session_id,
                plan_step_id=None,
                seq=await self.repos.actions.next_seq(self.session_id),
                kind="terminal_input",
                request={
                    "job_id": job.job_id,
                    "purpose": "operator terminal interaction",
                    "input_sha256": hashlib.sha256(line.encode()).hexdigest(),
                    "input_len": len(line),
                    "source": "operator",
                },
            )
            action_id = action_row.id
            await self.audit.append(
                engagement_id=self.engagement.id,
                event_type="terminal_input",
                session_id=self.session_id,
                payload={
                    "action_id": action_row.id,
                    "job_id": job.job_id,
                    "attribution": "operator",
                    "input_len": len(line),
                    "destructive_level": destructive_level,
                    "destructive_approved": destructive_level == "ask",
                },
            )

        try:
            await runtime.shell_input(job.job_id, raw_data.encode("utf-8"))
        except (RuntimeError, ValueError):
            if action_id is not None:
                await self._finish_action(action_id, "error", None)
            raise
        if action_id is not None:
            await self._finish_action(action_id, "ok", 0)
        return Observation(
            "terminal",
            "ok",
            "Operator input sent to terminal.",
            action_id=action_id,
            job_id=job.job_id,
        )

    @staticmethod
    def _plain_terminal(value: str) -> str:
        """Remove terminal controls and collapse carriage-return redraws for models."""
        without_ansi = re.sub(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))", "", value)
        lines = [line.split("\r")[-1] for line in without_ansi.splitlines()]
        return "\n".join(dict.fromkeys(lines))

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
        if action.status == "pass" and evidence is not None:
            provenance = evidence.meta_json or {}
            if provenance.get("source") != "target" or provenance.get("completeness") != "complete":
                return Observation("record_test", "rejected", "a tested-clean outcome requires complete evidence from the target, not a local or partial transport result")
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

    def _redact_known(self, value: str) -> str:
        """Mask registered session values before generic pattern redaction."""
        return redact(value, registered_secrets=self._secret_values.values())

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
        subject_digest_override: str | None = None,
    ) -> str:
        """Request a concrete operator decision and persist any chosen config change."""
        if self.approver is None:
            return "skip"
        command = self._action_command(action)
        config_path = str(engagement_policy_path(self.engagement.id))
        config_version = self.discovery_policy.fingerprint() if self.discovery_policy else "unavailable"
        required_change = required_change_override or self._required_config_change(action, block_type, scope_target, scope_decision)
        action_digest = subject_digest_override or self._action_digest(action)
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
            subject_digest=action_digest,
        )
        if decision_type in {"budget", "response_limit"}:
            options = ["extend", "skip", "stop"]
        elif decision_type == "terminal_input":
            options = ["once", "skip"]
        else:
            options = ["once", "engagement", "skip"]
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
            await self.publish_state(policy_version=updated.fingerprint())
            if self.execution_runtime is not None:
                try:
                    await self.execution_runtime.update_policy(str(self.engagement.id), updated)
                except (OSError, RuntimeError, ValueError):
                    logger.exception("Could not apply the approved engagement policy to the active runtime")
                    await self.execution_runtime.revoke_engagement(str(self.engagement.id))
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
            await self.publish_state(policy_version=updated.fingerprint())
            if self.execution_runtime is not None:
                try:
                    await self.execution_runtime.update_policy(str(self.engagement.id), updated)
                except (OSError, RuntimeError, ValueError):
                    logger.exception("Could not apply the approved budget extension to the active runtime")
                    await self.execution_runtime.revoke_engagement(str(self.engagement.id))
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
        if isinstance(action, TerminalAction) and action.operation == "input":
            value = f"secret_ref:{action.secret_ref}" if action.secret_ref else redact(action.text or "")
            return f"TERMINAL INPUT {action.job_id}: {value[:500]}"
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
