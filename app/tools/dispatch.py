"""The gated action pipeline.

Every shell action passes, in order: the destructive ceiling (non-overridable),
ScopeGate (deterministic, fail-closed), and the permission engine. Only then
does it execute; the command, output, scope and permission verdicts, evidence,
coverage, and audit record are all written. Coverage and finding actions are
recorded too and must link evidence.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Protocol

from app.agent.schemas import (
    Action,
    AskUserAction,
    CoverageAction,
    FindingAction,
    FinishAction,
    ShellAction,
    action_to_json,
)
from app.engagement.models import Engagement
from app.security.destructive import classify
from app.security.permissions import PermissionEngine, PermissionVerdict
from app.security.redaction import redact
from app.security.scope import ScopeGate
from app.security.targets import analyze_command, primary_tool
from app.storage.audit import AuditRepository
from app.storage.blobs import BlobStore
from app.storage.repositories import Repositories
from app.storage.session_dir import append_transcript
from app.tools.shell import run_shell

OBSERVATION_OUTPUT_LIMIT = 4000
COVERAGE_EVIDENCE_STATUSES = {"tested_clean", "tested_finding", "error"}

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Observation:
    """The result of one dispatched action, fed back to the model."""

    kind: str
    status: str
    summary: str
    action_id: int | None = None
    evidence_id: int | None = None
    exit_code: int | None = None

    def to_prompt(self) -> str:
        """Render the observation as the model's next input."""
        return self.summary


class Approver(Protocol):
    """Interactive approvals and questions for the dispatcher."""

    async def approve_action(self, *, command: str, purpose: str, target: str | None, reason: str) -> str:
        """Return one of ``once`` / ``engagement`` / ``deny``."""

    async def ask(self, question: str) -> str:
        """Return the operator's free-text answer."""


DEFAULT_APPROVER: Approver | None = None


def _now() -> datetime:
    """Return the current timezone-aware UTC time."""
    return datetime.now(timezone.utc)


def _truncate(text: str, limit: int = OBSERVATION_OUTPUT_LIMIT) -> str:
    """Bound text length for model observations."""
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
        ask_user: Callable[[str], Awaitable[str]] | None = None,
    ) -> None:
        self.session_id = session_id
        self.engagement = engagement
        self.scope_gate = scope_gate
        self.permission_engine = permission_engine
        self.repos = repositories
        self.blobs = blobs
        self.audit = audit
        self.approver = approver
        self.ask_user = ask_user

    async def dispatch(self, action: Action, *, plan_step_id: int | None = None, phase: str = "research", target: str | None = None) -> Observation:
        """Dispatch one action and return its observation."""
        if isinstance(action, ShellAction):
            return await self._shell(action, plan_step_id=plan_step_id, phase=phase, target=target)
        if isinstance(action, CoverageAction):
            return await self._coverage(action, plan_step_id=plan_step_id)
        if isinstance(action, FindingAction):
            return await self._finding(action, plan_step_id=plan_step_id, phase=phase)
        if isinstance(action, AskUserAction):
            return await self._ask(action)
        if isinstance(action, FinishAction):
            return Observation(kind="finish", status="finished", summary=action.summary)
        return Observation(kind=getattr(action, "kind", "unknown"), status="error", summary="unsupported action")

    async def _shell(self, action: ShellAction, *, plan_step_id: int | None, phase: str, target: str | None) -> Observation:
        """Run a shell action through the full gate pipeline."""
        command = action.command
        destructive = classify(command)
        tool = primary_tool(command)
        scope = await self.scope_gate.check_command(command)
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
            return await self._deny_observation(action_row.id, "ScopeGate denied the action", scope.reason)

        verdict = self.permission_engine.resolve(
            tool=tool,
            command=command,
            destructive_level=destructive.level,
            scope_allowed=True,
        )
        if verdict.decision == "deny":
            await self._record_permission(action_row.id, verdict, destructive_level=destructive.level)
            await self._finish_action(action_row.id, "permission_denied", None)
            return await self._deny_observation(action_row.id, "Permission denied the action", verdict.reason)

        if verdict.decision == "ask":
            choice = await self._approve(action_row.id, action, resolved_target, verdict.reason)
            if choice == "deny":
                await self.repos.permission_decisions.add(
                    session_id=self.session_id,
                    action_id=action_row.id,
                    preset=self.permission_engine.preset,
                    matched_rule_id=verdict.matched_rule_id,
                    decision="deny",
                    decision_source="operator",
                )
                await self._finish_action(action_row.id, "denied_by_operator", None)
                return await self._deny_observation(action_row.id, "Operator denied the action", "the operator declined to run it")
            if choice == "engagement":
                await self.repos.permission_rules.add(
                    engagement_id=self.engagement.id,
                    tool=tool or "*",
                    pattern=command,
                    effect="allow",
                    source="user",
                )
            await self.repos.permission_decisions.add(
                session_id=self.session_id,
                action_id=action_row.id,
                preset=self.permission_engine.preset,
                matched_rule_id=verdict.matched_rule_id,
                decision="allow",
                decision_source="operator" if choice == "once" else "user-rule",
            )
        else:
            await self._record_permission(action_row.id, verdict, destructive_level=destructive.level)

        return await self._execute(action_row.id, action, phase=phase, target=resolved_target)

    async def _execute(self, action_id: int, action: ShellAction, *, phase: str, target: str | None) -> Observation:
        """Execute an allowed shell action, capture evidence, and record coverage."""
        started = _now()
        result = await run_shell(action.command, timeout_seconds=action.timeout_seconds)
        status = "timeout" if result.timed_out else ("ok" if result.exit_code == 0 else "error")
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
            meta={"timed_out": result.timed_out, "target": target, "phase": phase},
        )

        coverage_status = "tested_clean" if result.exit_code == 0 and not result.timed_out else "error"
        await self.repos.coverage.add(
            engagement_id=self.engagement.id,
            session_id=self.session_id,
            target=target or self.engagement.name,
            phase=phase,
            test_ref="",
            status=coverage_status,
            reason=summary,
            evidence_id=evidence.id,
        )
        await self.audit.append(
            engagement_id=self.engagement.id,
            event_type="action_executed",
            session_id=self.session_id,
            payload={"command": redact(action.command), "exit_code": result.exit_code, "status": status},
        )
        self._transcript("action_executed", {"command": action.command, "exit_code": result.exit_code, "status": status})

        body = _truncate(redact(result.stdout + ("\n" + result.stderr if result.stderr else "")))
        summary_text = (
            f"command: {redact(action.command)}\n"
            f"status: {status} (exit {result.exit_code})\n"
            f"output:\n{body or '(no output)'}"
        )
        return Observation("shell", status, summary_text, action_id=action_id, evidence_id=evidence.id, exit_code=result.exit_code)

    async def _coverage(self, action: CoverageAction, *, plan_step_id: int | None) -> Observation:
        """Record a coverage outcome, requiring evidence for tested/error states."""
        if action.status == "tested_finding":
            return Observation("record_coverage", "rejected", "use record_finding to mark a confirmed vulnerability")
        evidence = await self.repos.evidence.latest_for_session(self.session_id)
        if action.status in COVERAGE_EVIDENCE_STATUSES and evidence is None:
            return Observation("record_coverage", "rejected", "coverage for a tested status requires a linked evidence record")

        action_row = await self.repos.actions.create(
            session_id=self.session_id,
            plan_step_id=plan_step_id,
            seq=await self.repos.actions.next_seq(self.session_id),
            kind="record_coverage",
            request=action_to_json(action),
        )
        evidence_id = evidence.id if action.status in COVERAGE_EVIDENCE_STATUSES and evidence is not None else None
        await self.repos.coverage.add(
            engagement_id=self.engagement.id,
            session_id=self.session_id,
            target=action.target,
            phase=action.phase,
            test_ref="",
            status=action.status,
            reason=redact(action.reason),
            evidence_id=evidence_id,
        )
        await self._finish_action(action_row.id, "recorded", None)
        await self.audit.append(
            engagement_id=self.engagement.id,
            event_type="coverage_recorded",
            session_id=self.session_id,
            payload={"target": action.target, "phase": action.phase, "status": action.status, "reason": redact(action.reason)},
        )
        return Observation("record_coverage", "recorded", f"coverage recorded: {action.target} {action.status} — {action.reason}", action_id=action_row.id)

    async def _finding(self, action: FindingAction, *, plan_step_id: int | None, phase: str) -> Observation:
        """Record a finding and mark its coverage tested_finding, requiring evidence."""
        evidence = await self.repos.evidence.latest_for_session(self.session_id)
        if evidence is None:
            return Observation("record_finding", "rejected", "a finding requires a linked evidence record")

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
        await self.repos.coverage.add(
            engagement_id=self.engagement.id,
            session_id=self.session_id,
            target=action.target,
            phase=phase,
            test_ref="",
            status="tested_finding",
            reason=f"confirmed: {action.title}",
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

        ``ask_user`` (when provided) is the flow's command-aware reader, so slash
        commands stay commands instead of being sent back to the model.
        """
        if self.ask_user is not None:
            answer = await self.ask_user(action.question)
        elif self.approver is not None:
            answer = await self.approver.ask(action.question)
        else:
            return Observation("ask_user", "unanswered", "no interactive approver is available")
        await self.repos.approvals.add(
            session_id=self.session_id,
            subject_kind="question",
            subject_id=None,
            prompt=action.question,
            options=[],
            decision=answer[:200],
        )
        return Observation("ask_user", "answered", f"operator answered: {answer}")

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
            options=["once", "engagement", "deny"],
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

    async def _deny_observation(self, action_id: int, headline: str, reason: str) -> Observation:
        """Build and audit a denial observation."""
        await self.audit.append(
            engagement_id=self.engagement.id,
            event_type="action_denied",
            session_id=self.session_id,
            payload={"action_id": action_id, "reason": redact(reason)},
        )
        self._transcript("action_denied", {"action_id": action_id, "reason": reason})
        return Observation("shell", "denied", f"{headline}: {reason}", action_id=action_id)

    def _transcript(self, event_type: str, payload: dict) -> None:
        """Append one ordered replay event, tolerating a missing directory."""
        try:
            append_transcript(self.session_id, {"type": event_type, "payload": payload})
        except OSError:
            logger.warning("Could not write transcript event %s", event_type)
