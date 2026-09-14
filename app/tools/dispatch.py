"""The gated action pipeline.

Every shell action passes, in order: the destructive ceiling (non-overridable),
ScopeGate (deterministic, fail-closed), and the permission engine. Only then
does it execute; the command, output, scope and permission verdicts, evidence,
coverage, and audit record are all written. Coverage and finding actions are
recorded too and must link evidence.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from app.agent.schemas import (
    Action,
    AskUserAction,
    FindingAction,
    FinishAction,
    RecordTestAction,
    ShellAction,
    action_to_json,
)
from app.engagement.models import Engagement
from app.security.destructive import classify
from app.security.permissions import PermissionEngine, PermissionRuleSpec, PermissionVerdict
from app.security.redaction import redact
from app.security.scope import ScopeGate
from app.security.targets import analyze_command, primary_tool
from app.storage.audit import AuditRepository
from app.storage.blobs import BlobStore
from app.storage.repositories import Repositories
from app.storage.session_dir import append_transcript
from app.tools.shell import run_shell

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

    def to_prompt(self) -> str:
        """Render the observation as the model's next input."""
        return self.summary


class Approver(Protocol):
    """Interactive approvals and questions for the dispatcher."""

    async def approve_action(self, *, command: str, purpose: str, target: str | None, reason: str) -> str:
        """Return one of ``once`` / ``engagement`` / ``skip`` / ``deny``."""

    async def ask(self, question: str) -> str:
        """Return the operator's free-text answer."""


DEFAULT_APPROVER: Approver | None = None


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
    ) -> None:
        self.session_id = session_id
        self.engagement = engagement
        self.scope_gate = scope_gate
        self.permission_engine = permission_engine
        self.repos = repositories
        self.blobs = blobs
        self.audit = audit
        self.approver = approver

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
        if isinstance(action, RecordTestAction):
            return await self._record_test(action)
        if isinstance(action, FindingAction):
            return await self._finding(action, plan_step_id=plan_step_id)
        if isinstance(action, AskUserAction):
            return await self._ask(action)
        if isinstance(action, FinishAction):
            return Observation(kind="finish", status="finished", summary=action.summary)
        return Observation(kind=getattr(action, "kind", "unknown"), status="error", summary="unsupported action")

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
                    decision_source="user",
                )
                await self._finish_action(action_row.id, "denied_by_user", None)
                return await self._deny_observation(action_row.id, "User denied the action", "the user declined to run it")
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
                return Observation("shell", "skipped", f"Step skipped by user: {action.command}", action_id=action_row.id)
            if choice == "engagement":
                parts = command.strip().split()
                base_bin = Path(parts[0]).name if parts else "*"
                pattern = f"{base_bin} *" if base_bin != "*" else "*"
                rule_row = await self.repos.permission_rules.add(
                    engagement_id=self.engagement.id,
                    tool=tool or "*",
                    pattern=pattern,
                    effect="allow",
                    source="user",
                )
                self.permission_engine.add_rule(
                    PermissionRuleSpec(
                        tool=tool or "*",
                        pattern=pattern,
                        effect="allow",
                        id=rule_row.id,
                        source="user",
                    )
                )
            await self.repos.permission_decisions.add(
                session_id=self.session_id,
                action_id=action_row.id,
                preset=self.permission_engine.preset,
                matched_rule_id=verdict.matched_rule_id,
                decision="allow",
                decision_source="user" if choice == "once" else "user-rule",
            )
        else:
            await self._record_permission(action_row.id, verdict, destructive_level=destructive.level)

        return await self._execute(
            action_row.id,
            action,
            phase=phase,
            target=resolved_target,
            on_chunk=on_chunk,
            on_start_stream=on_start_stream,
        )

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
        status = "timeout" if result.timed_out else ("ok" if result.exit_code == 0 else "error")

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
            meta={"timed_out": result.timed_out, "target": target, "phase": phase},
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
            f"command: {redact(action.command)}\n"
            f"status: {status} (exit {result.exit_code})\n"
            f"output:\n"
        )
        summary_text = header + (truncate(output, OBSERVATION_PROMPT_LIMIT) or "(no output)")
        saved_text = header + (truncate(output, OBSERVATION_SAVE_LIMIT) or "(no output)")
        return Observation(
            "shell",
            status,
            summary_text,
            persisted=saved_text,
            action_id=action_id,
            evidence_id=evidence.id,
            exit_code=result.exit_code,
        )

    async def _record_test(self, action: RecordTestAction) -> Observation:
        """Record one framework test's outcome against its catalog row.

        A confirmed vulnerability is recorded through ``record_finding`` instead,
        so this covers the pass / not-applicable / skipped / blocked / error
        conclusions. A pass or na conclusion must carry its reasoning.
        """
        if action.status in {"pass", "na"} and not action.notes.strip():
            return Observation("record_test", "rejected", "a pass or na outcome requires a reason in notes")
        evidence = await self.repos.evidence.latest_for_session(self.session_id)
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
