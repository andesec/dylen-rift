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
import shutil
import time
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
    FindingAction,
    FinishAction,
    HttpAction,
    ReadFileAction,
    RecordTestAction,
    RunScriptAction,
    ShellAction,
    WriteFileAction,
    action_to_json,
)
from app.engagement.models import Engagement
from app.security.destructive import classify
from app.security.permissions import PermissionEngine, PermissionVerdict
from app.security.policy import CANARY_PATH, DiscoveryPolicy
from app.security.redaction import redact, redact_headers
from app.security.scope import ScopeGate
from app.security.targets import analyze_command, bounded_dns_lookup_host, primary_tool
from app.storage.audit import AuditRepository
from app.storage.blobs import BlobStore
from app.storage.repositories import Repositories
from app.storage.session_dir import append_transcript
from app.tools.shell import run_shell
from app.tools.workspace import read_workspace_file, run_workspace_script, workspace_path, write_workspace_file

OBSERVATION_PROMPT_LIMIT = 4000
OBSERVATION_SAVE_LIMIT = 100_000

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Observation:
    """The result of one dispatched action, fed back to the model.

    ``summary`` is the compact, model-facing view. ``persisted`` is the fuller
    record stored with the plan step, so a resumed session can rebuild what a
    step actually returned without paying to put all of it in the prompt.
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

    def to_prompt(self) -> str:
        """Render the observation as the model's next input."""
        return self.summary


class Approver(Protocol):
    """Interactive approvals and questions for the dispatcher."""

    async def approve_action(self, *, command: str, purpose: str, target: str | None, reason: str) -> str:
        """Return one of ``once`` / ``engagement`` / ``skip`` / ``deny``."""

    async def ask(self, question: str) -> str:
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

    def set_discovery_policy(self, policy: DiscoveryPolicy) -> None:
        """Apply a confirmed policy and its new concurrency limit."""
        self.discovery_policy = policy
        self._http_semaphore = asyncio.Semaphore(policy.max_concurrency)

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
        try:
            path = workspace_path(self.engagement.id, action.name)
            if isinstance(action, RunScriptAction):
                source = read_workspace_file(self.engagement.id, action.name)
                if shutil.which("bwrap") is None:
                    raise RuntimeError("Offline script sandbox is unavailable.")
                if self.approver is None:
                    raise RuntimeError("Script execution requires operator approval.")
            elif isinstance(action, ReadFileAction):
                source = read_workspace_file(self.engagement.id, action.name)
            else:
                source = action.content
                if len(source.encode("utf-8")) > 65_536:
                    raise ValueError("Engagement file exceeds the size limit.")
        except (OSError, UnicodeError, ValueError, RuntimeError):
            logger.exception("Engagement file action rejected")
            await self.audit.append(engagement_id=self.engagement.id, event_type="workspace_file_denied", session_id=self.session_id, payload={"kind": action.kind, "name": redact(action.name)})
            return Observation(action.kind, "denied", "The engagement file is unavailable, unsupported, or outside the workspace.")

        action_row = await self.repos.actions.create(
            session_id=self.session_id, plan_step_id=plan_step_id,
            seq=await self.repos.actions.next_seq(self.session_id), kind=action.kind,
            request={"kind": action.kind, "name": action.name, "sha256": hashlib.sha256(source.encode("utf-8")).hexdigest()},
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
            command = f"Run offline script {action.name}\n\n{source}"
            choice = await self._approve(action_row.id, ShellAction(command=command, purpose=action.purpose), str(path), "script runs without network access and cannot write outside its temporary sandbox")
            if choice != "once" or self.approver is None or self.approver.is_stop_requested():
                verdict = PermissionVerdict("deny", "user", "operator did not approve this script run")
                await self._record_permission(action_row.id, verdict, destructive_level="none")
                await self._finish_action(action_row.id, "denied_by_user", None)
                return Observation(action.kind, "denied", "Script did not run.", action_id=action_row.id)
            await self._record_permission(action_row.id, PermissionVerdict("allow", "user", "approved once"), destructive_level="none")
            try:
                result = await run_workspace_script(self.engagement.id, action.name, source, action.timeout_seconds)
            except (OSError, RuntimeError, ValueError):
                logger.exception("Offline script runner failed for %s", action.name)
                await self._finish_action(action_row.id, "error", None)
                return Observation(action.kind, "error", "Offline script could not run.", action_id=action_row.id)
            await self.repos.actions.finish(action_row.id, status="timeout" if result.timed_out else ("ok" if result.exit_code == 0 else "error"), exit_code=result.exit_code, duration_ms=result.duration_ms, started_at=_now())
            output = redact(result.stdout + ("\n" + result.stderr if result.stderr else ""))
            blob = self.blobs.put_text(output)
            empty = self.blobs.put_text("")
            evidence = await self.repos.evidence.add(
                session_id=self.session_id, action_id=action_row.id, kind="script", command=f"offline {action.name}",
                exit_code=result.exit_code, stdout_hash=blob.sha256, stdout_path=str(blob.path), stdout_bytes=blob.size,
                stderr_hash=empty.sha256, stderr_path=str(empty.path), stderr_bytes=0,
                redacted_summary=f"offline {action.name} -> exit {result.exit_code}", meta={"phase": phase, "source_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest()},
            )
            await self.audit.append(engagement_id=self.engagement.id, event_type="script_executed", session_id=self.session_id, payload={"action_id": action_row.id, "name": action.name, "exit_code": result.exit_code})
            return Observation(action.kind, "ok" if result.exit_code == 0 else "error", truncate(f"evidence #{evidence.id}: offline {action.name} -> exit {result.exit_code}\n{output}", OBSERVATION_PROMPT_LIMIT), action_id=action_row.id, evidence_id=evidence.id, exit_code=result.exit_code, command=f"offline {action.name}", output=truncate(output, OBSERVATION_SAVE_LIMIT))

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
            return Observation(action.kind, "ok", truncate(f"Engagement file {action.name}:\n{redact(source)}", OBSERVATION_PROMPT_LIMIT), action_id=action_row.id)
        return Observation(action.kind, "ok", f"Saved {action.name} in this engagement's workspace.", action_id=action_row.id)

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
        scope = await self.scope_gate.check_command(command)
        url_dns_lookup = dns_host is not None and bool(scope.rule_matched and scope.rule_matched.startswith("url:"))
        analysis = analyze_command(command)
        resolved_target = target or (analysis.targets[0] if analysis.targets else None)

        seq = await self.repos.actions.next_seq(self.session_id)
        action_row = await self.repos.actions.create(
            session_id=self.session_id,
            plan_step_id=plan_step_id,
            seq=seq,
            kind="shell",
            request=action_to_json(action),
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
        if not scope.allowed:
            scope_verdict = self.permission_engine.resolve(
                tool=tool,
                command=command,
                destructive_level=destructive.level,
                scope_allowed=False,
            )
            await self._record_permission(action_row.id, scope_verdict, destructive_level=destructive.level)
            await self._finish_action(action_row.id, "scope_denied", None)
            return await self._deny_observation(action_row.id, "Action blocked by scope", scope.reason, command=command, scope_rule=scope.rule_matched)

        if url_dns_lookup and (self.discovery_policy is None or not self.discovery_policy.automatic_dns_lookup):
            reason = "DNS lookup is disabled in this engagement's policy"
            await self._record_permission(action_row.id, PermissionVerdict("deny", "policy", reason), destructive_level=destructive.level)
            await self._finish_action(action_row.id, "policy_denied", None)
            return await self._deny_observation(action_row.id, "Action blocked by policy", reason, command=command, scope_rule=scope.rule_matched)

        verdict = self.permission_engine.resolve(
            tool=tool,
            command=command,
            destructive_level=destructive.level,
            scope_allowed=True,
            automatic_discovery=url_dns_lookup,
        )
        if verdict.decision == "deny":
            await self._record_permission(action_row.id, verdict, destructive_level=destructive.level)
            await self._finish_action(action_row.id, "permission_denied", None)
            return await self._deny_observation(action_row.id, "Action blocked by permissions", verdict.reason, command=command, scope_rule=scope.rule_matched)

        if verdict.source == "policy" and self.discovery_policy is not None:
            prior_actions = await self.repos.actions.list_for_engagement(self.engagement.id)
            if self._auto_discovery_count(prior_actions, action_row.id) >= self.discovery_policy.max_auto_requests:
                reason = "automatic discovery request budget is exhausted"
                await self._record_permission(action_row.id, PermissionVerdict("deny", "policy", reason), destructive_level=destructive.level)
                await self._finish_action(action_row.id, "policy_denied", None)
                return await self._deny_observation(action_row.id, "Action blocked by policy", reason, command=command, scope_rule=scope.rule_matched)

        if verdict.decision == "ask":
            choice = await self._approve(action_row.id, action, resolved_target, verdict.reason)
            if choice not in {"once", "skip"}:
                await self.repos.permission_decisions.add(
                    session_id=self.session_id,
                    action_id=action_row.id,
                    preset=self.permission_engine.preset,
                    matched_rule_id=verdict.matched_rule_id,
                    decision="deny",
                    decision_source="user",
                )
                await self._finish_action(action_row.id, "denied_by_user", None)
                return await self._deny_observation(action_row.id, "Action declined", "the operator declined to run it", command=command, scope_rule=scope.rule_matched)
            if choice == "skip":
                await self.repos.permission_decisions.add(
                    session_id=self.session_id,
                    action_id=action_row.id,
                    preset=self.permission_engine.preset,
                    matched_rule_id=verdict.matched_rule_id,
                    decision="skip",
                    decision_source="user",
                )
                await self._finish_action(action_row.id, "skipped_by_user", None)
                await self.audit.append(
                    engagement_id=self.engagement.id,
                    event_type="action_skipped",
                    session_id=self.session_id,
                    payload={"action_id": action_row.id, "reason": "user skipped"},
                )
                self._transcript("action_skipped", {"action_id": action_row.id, "reason": "user skipped"})
                return Observation("shell", "skipped", "Step skipped by user", action_id=action_row.id, command=redact(command), output="Step skipped by user")
            await self.repos.permission_decisions.add(
                session_id=self.session_id,
                action_id=action_row.id,
                preset=self.permission_engine.preset,
                matched_rule_id=verdict.matched_rule_id,
                decision="allow",
                decision_source="user",
            )
        else:
            await self._record_permission(action_row.id, verdict, destructive_level=destructive.level)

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
                    observation = await self._execute(action_row.id, action, phase=phase, target=resolved_target, on_chunk=on_chunk, on_start_stream=on_start_stream)
        else:
            observation = await self._execute(action_row.id, action, phase=phase, target=resolved_target, on_chunk=on_chunk, on_start_stream=on_start_stream)
        return replace(observation, scope_rule=scope.rule_matched)

    async def _http(self, action: HttpAction, *, phase: str, plan_step_id: int | None) -> Observation:
        """Run one policy-bounded HTTP read, with scope checked before any request."""
        scope = await self.scope_gate.check(action.url)
        action_row = await self.repos.actions.create(
            session_id=self.session_id,
            plan_step_id=plan_step_id,
            seq=await self.repos.actions.next_seq(self.session_id),
            kind="http",
            request=action_to_json(action),
        )
        await self.repos.scope_decisions.add(
            session_id=self.session_id, action_id=action_row.id, target_raw=action.url,
            target_kind=scope.target_kind, resolved_ips=scope.resolved_ips,
            decision=scope.decision, reason=scope.reason, rule_matched=scope.rule_matched,
        )
        await self.audit.append(
            engagement_id=self.engagement.id, event_type="scope_decision", session_id=self.session_id,
            payload={"target": action.url, "decision": scope.decision, "reason": scope.reason},
        )
        if not scope.allowed:
            await self._finish_action(action_row.id, "scope_denied", None)
            return await self._deny_observation(action_row.id, "HTTP action blocked by scope", scope.reason, kind="http", command=f"{action.method} {action.url}", scope_rule=scope.rule_matched)
        if not scope.resolved_ips:
            await self._finish_action(action_row.id, "scope_denied", None)
            return await self._deny_observation(action_row.id, "HTTP action blocked by scope", "no vetted destination IP is available", kind="http", command=f"{action.method} {action.url}", scope_rule=scope.rule_matched)

        policy = self.discovery_policy
        if policy is None:
            await self._finish_action(action_row.id, "policy_denied", None)
            return await self._deny_observation(action_row.id, "HTTP action blocked by policy", "no validated policy is loaded", kind="http", command=f"{action.method} {action.url}", scope_rule=scope.rule_matched)

        previous = await self.repos.actions.list_for_engagement(self.engagement.id)
        prior_http = [row for row in previous if row.kind == "http" and row.id != action_row.id and row.status not in {"scope_denied", "policy_denied", "denied_by_user", "canceled"}]
        prior_evidence = await self.repos.evidence.list_for_session(self.session_id)
        observed_paths = {
            path for row in prior_evidence if row.kind == "http"
            for path in row.meta_json.get("observed_paths", [])
        }
        canary_used = any(urlsplit(row.request_json.get("url", "")).path == CANARY_PATH for row in prior_http)
        baseline_paths = {urlsplit(scope.rule_matched[4:]).path or "/"} if scope.rule_matched and scope.rule_matched.startswith("url:") else set()
        allowed, reason = policy.verdict(action.url, action.method, observed_paths, canary_used, baseline_paths)
        if not allowed or (self.permission_engine.preset != "ask" and self._auto_discovery_count(previous, action_row.id) >= policy.max_auto_requests):
            reason = reason if not allowed else "automatic discovery request budget is exhausted"
            verdict = PermissionVerdict("deny", "policy", reason)
            await self._record_permission(action_row.id, verdict, destructive_level="none")
            await self._finish_action(action_row.id, "policy_denied", None)
            return await self._deny_observation(action_row.id, "HTTP action blocked by policy", reason, kind="http", command=f"{action.method} {action.url}", scope_rule=scope.rule_matched)

        if self.permission_engine.preset == "ask":
            choice = await self._approve(action_row.id, ShellAction(command=f"{action.method} {action.url}", purpose=action.purpose), action.url, f"policy permits: {reason}; Always ask requires approval")
            if choice != "once":
                await self.repos.permission_decisions.add(
                    session_id=self.session_id, action_id=action_row.id, preset="ask",
                    matched_rule_id=None, decision="skip" if choice == "skip" else "deny", decision_source="user",
                )
                await self._finish_action(action_row.id, "skipped_by_user" if choice == "skip" else "denied_by_user", None)
                return Observation("http", "skipped" if choice == "skip" else "denied", "HTTP action canceled before execution", action_id=action_row.id, command=redact(f"{action.method} {action.url}"), output="HTTP action canceled before execution", scope_rule=scope.rule_matched)
            verdict = PermissionVerdict("allow", "user", "approved once")
        else:
            verdict = PermissionVerdict("allow", "policy", reason)
        await self._record_permission(action_row.id, verdict, destructive_level="none")
        if self.approver is not None and self.approver.is_stop_requested():
            await self._finish_action(action_row.id, "canceled", None)
            return Observation("http", "denied", "HTTP action canceled before execution", action_id=action_row.id, command=redact(f"{action.method} {action.url}"), output="HTTP action canceled before execution", scope_rule=scope.rule_matched)

        async with self._http_semaphore:
            await self._wait_for_discovery_slot(policy)
            if self.approver is not None and self.approver.is_stop_requested():
                await self._finish_action(action_row.id, "canceled", None)
                return Observation("http", "denied", "HTTP action canceled before execution", action_id=action_row.id, command=redact(f"{action.method} {action.url}"), output="HTTP action canceled before execution", scope_rule=scope.rule_matched)
            started = _now()
            start_mono = time.monotonic()
            body = bytearray()
            try:
                limits = httpx.Limits(max_connections=policy.max_concurrency)
                async with httpx.AsyncClient(follow_redirects=False, trust_env=False, timeout=action.timeout_seconds, transport=_PinnedScopeTransport(scope.resolved_ips[0], limits=limits)) as client:
                    async with client.stream(action.method, action.url) as response:
                        if int(response.headers.get("content-length", "0")) > policy.max_response_bytes:
                            raise ValueError("response exceeds the policy size cap")
                        async for chunk in response.aiter_bytes():
                            body.extend(chunk)
                            if len(body) > policy.max_response_bytes:
                                raise ValueError("response exceeds the policy size cap")
                        status_code = response.status_code
                        headers = redact_headers(dict(response.headers))
                        content_type = response.headers.get("content-type", "")
            except (httpx.HTTPError, ValueError):
                logger.exception("Bounded HTTP discovery failed for %s", action.url)
                await self._finish_action(action_row.id, "error", None)
                return Observation("http", "error", "HTTP discovery failed or exceeded the configured response cap", action_id=action_row.id, command=redact(f"{action.method} {action.url}"), output="HTTP discovery failed or exceeded the configured response cap", scope_rule=scope.rule_matched)

        text_body = body.decode("utf-8", errors="replace")
        links = _ObservedLinks()
        observed: set[str] = set()
        if status_code == 200 and "text/html" in content_type.lower():
            links.feed(text_body[:100_000])
            source = urlsplit(action.url)
            for link in list(links.links)[:1000]:
                resolved = urlsplit(urljoin(action.url, link))
                if (resolved.scheme, resolved.netloc) == (source.scheme, source.netloc) and not resolved.query and not resolved.fragment:
                    observed.add(resolved.path or "/")
        duration_ms = int((time.monotonic() - start_mono) * 1000)
        await self.repos.actions.finish(action_row.id, status="ok", exit_code=0, duration_ms=duration_ms, started_at=started)
        blob = self.blobs.put_bytes(bytes(body))
        empty = self.blobs.put_text("")
        summary = redact(f"{action.method} {action.url} -> HTTP {status_code}")
        evidence = await self.repos.evidence.add(
            session_id=self.session_id, action_id=action_row.id, kind="http", command=redact(f"{action.method} {action.url}"),
            exit_code=0, stdout_hash=blob.sha256, stdout_path=str(blob.path), stdout_bytes=blob.size,
            stderr_hash=empty.sha256, stderr_path=str(empty.path), stderr_bytes=0, redacted_summary=summary,
            meta={"status_code": status_code, "headers": headers, "phase": phase, "observed_paths": sorted(observed), "policy_version": policy.fingerprint()},
        )
        await self.audit.append(
            engagement_id=self.engagement.id, event_type="action_executed", session_id=self.session_id,
            payload={"action_id": action_row.id, "kind": "http", "target": action.url, "status_code": status_code, "policy_version": policy.fingerprint()},
        )
        header_text = "\n".join(f"{key}: {value}" for key, value in headers.items())
        result_text = redact(f"evidence #{evidence.id}: {summary}\nheaders:\n{header_text}\nbody:\n{text_body}")
        return Observation("http", "ok", truncate(result_text, OBSERVATION_PROMPT_LIMIT), persisted=truncate(result_text, OBSERVATION_SAVE_LIMIT), action_id=action_row.id, evidence_id=evidence.id, exit_code=0, command=redact(f"{action.method} {action.url}"), output=truncate(redact(f"headers:\n{header_text}\nbody:\n{text_body}"), OBSERVATION_SAVE_LIMIT), scope_rule=scope.rule_matched)

    def _auto_discovery_count(self, actions: list[Any], current_action_id: int) -> int:
        """Count prior bounded network actions against the shared engagement budget."""
        excluded = {"scope_denied", "policy_denied", "permission_denied", "denied_by_user", "canceled", "skipped_by_user"}
        return sum(1 for row in actions if row.id != current_action_id and row.status not in excluded and (row.kind == "http" or (row.kind == "shell" and bounded_dns_lookup_host(str(row.request_json.get("command") or "")) is not None)))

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
        answer = await self.approver.ask(action.question)
        await self.repos.approvals.add(
            session_id=self.session_id,
            subject_kind="question",
            subject_id=None,
            prompt=action.question,
            options=[],
            decision=answer[:200],
        )
        return Observation("ask_user", "answered", f"user answered: {answer}")

    async def _approve(self, action_id: int, action: ShellAction, target: str | None, reason: str) -> str:
        """Prompt for an action approval and record it."""
        if self.approver is None:
            return "deny"
        choice = await self.approver.approve_action(
            command=action.command,
            purpose=action.purpose,
            target=target,
            reason=reason,
        )
        await self.repos.approvals.add(
            session_id=self.session_id,
            subject_kind="action",
            subject_id=str(action_id),
            prompt=redact(action.command),
            options=["once", "engagement", "skip", "deny"],
            decision=choice,
        )
        await self.audit.append(
            engagement_id=self.engagement.id,
            event_type="action_approval",
            session_id=self.session_id,
            payload={"action_id": action_id, "decision": choice},
        )
        return choice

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
