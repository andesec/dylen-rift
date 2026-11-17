"""Repository methods for M1 state.

Each method opens its own session/transaction so call sites never hold a
long-lived transaction. Multi-row inserts that belong together (plan + steps,
engagement + scope entries) share one transaction inside a single method.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.storage.models import (
    Action,
    Approval,
    CoverageRecord,
    Engagement,
    EvidenceRecord,
    Finding,
    FrameworkTest,
    HardDenyEntry,
    LlmCallAudit,
    PermissionDecision,
    PermissionRule,
    Plan,
    PlanStep,
    ScopeDecision,
    ScopeEntry,
    Session,
    TestOutcome,
    UsageRecord,
    RuntimeBudgetLease,
)

_FRAMEWORK_TEST_UPDATABLE = (
    "category_code",
    "category",
    "title",
    "objective",
    "tier",
    "url",
    "ordinal",
    "procedure",
)


def _now() -> datetime:
    """Return the current timezone-aware UTC time."""
    return datetime.now(timezone.utc)


class EngagementRepository:
    """Create and read engagements with their scope and hard-deny entries."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def create(
        self,
        *,
        name: str,
        operator: str,
        authorized_at: datetime,
        authorization_statement: str,
        scope_source: str,
        scope_file_path: str | None,
        default_criticality: str,
        rate_limit_rps: float | None,
        scope_entries: list[dict],
        hard_deny_entries: list[dict],
    ) -> Engagement:
        """Insert an engagement plus its scope and hard-deny entries atomically."""
        async with self._session_factory() as session:
            final_name = name
            counter = 2
            while True:
                existing = (
                    await session.execute(select(Engagement.id).where(Engagement.name == final_name))
                ).scalar_one_or_none()
                if existing is None:
                    break
                final_name = f"{name}-{counter}"
                counter += 1

            engagement = (
                await session.execute(
                    insert(Engagement)
                    .values(
                        name=final_name,
                        operator=operator,
                        authorized_at=authorized_at,
                        authorization_statement=authorization_statement,
                        scope_source=scope_source,
                        scope_file_path=scope_file_path,
                        default_criticality=default_criticality,
                        rate_limit_rps=rate_limit_rps,
                    )
                    .returning(Engagement)
                )
            ).scalar_one()
            if scope_entries:
                await session.execute(
                    insert(ScopeEntry),
                    [{"engagement_id": engagement.id, **entry} for entry in scope_entries],
                )
            if hard_deny_entries:
                await session.execute(
                    insert(HardDenyEntry),
                    [{"engagement_id": engagement.id, **entry} for entry in hard_deny_entries],
                )
            await session.commit()
            return engagement

    async def get(self, engagement_id: uuid.UUID) -> Engagement | None:
        """Fetch an engagement by id."""
        async with self._session_factory() as session:
            return await session.get(Engagement, engagement_id)

    async def get_by_name(self, name: str) -> Engagement | None:
        """Fetch an engagement by unique name."""
        async with self._session_factory() as session:
            result = await session.execute(select(Engagement).where(Engagement.name == name))
            return result.scalar_one_or_none()

    async def list_scope_entries(self, engagement_id: uuid.UUID) -> list[ScopeEntry]:
        """Return all scope entries for an engagement."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(ScopeEntry).where(ScopeEntry.engagement_id == engagement_id).order_by(ScopeEntry.id)
            )
            return list(result.scalars().all())

    async def list_hard_deny(self, engagement_id: uuid.UUID) -> list[HardDenyEntry]:
        """Return the hard-deny entries for an engagement."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(HardDenyEntry).where(HardDenyEntry.engagement_id == engagement_id).order_by(HardDenyEntry.id)
            )
            return list(result.scalars().all())


class SessionRepository:
    """Track one run/REPL session."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def create(self, *, session_id: str, model: str, thinking_level: str, experience: str = "professional", engagement_id: uuid.UUID | None = None) -> Session:
        """Insert a session row, before or after the engagement exists."""
        async with self._session_factory() as session:
            record = (
                await session.execute(
                    insert(Session)
                    .values(id=session_id, engagement_id=engagement_id, model=model, thinking_level=thinking_level, experience=experience)
                    .returning(Session)
                )
            ).scalar_one()
            await session.commit()
            return record

    async def attach_engagement(
        self, session_id: str, *, engagement_id: uuid.UUID, model: str, thinking_level: str, experience: str = "professional"
    ) -> None:
        """Attach the engagement to a session row, inserting it if absent."""
        async with self._session_factory() as session:
            updated = (
                await session.execute(
                    update(Session)
                    .where(Session.id == session_id)
                    .values(
                        engagement_id=engagement_id,
                        model=model,
                        thinking_level=thinking_level,
                        last_seen_at=_now(),
                    )
                    .returning(Session.id)
                )
            ).scalar_one_or_none()
            if updated is None:
                await session.execute(
                    insert(Session).values(
                        id=session_id, engagement_id=engagement_id, model=model, thinking_level=thinking_level, experience=experience
                    )
                )
            await session.commit()

    async def get(self, session_id: str) -> Session | None:
        """Fetch a session by id."""
        async with self._session_factory() as session:
            return await session.get(Session, session_id)

    async def list_recent(self, *, limit: int = 20) -> list[tuple[Session, str | None]]:
        """Return recent sessions with their engagement name (None if not yet attached)."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(Session, Engagement.name)
                .outerjoin(Engagement, Session.engagement_id == Engagement.id)
                .order_by(Session.last_seen_at.desc())
                .limit(limit)
            )
            return [(row[0], row[1]) for row in result.all()]

    async def touch(self, session_id: str) -> None:
        """Refresh ``last_seen_at`` for a session."""
        async with self._session_factory() as session:
            await session.execute(update(Session).where(Session.id == session_id).values(last_seen_at=_now()))
            await session.commit()

    async def set_status(self, session_id: str, status: str) -> None:
        """Set the session status."""
        async with self._session_factory() as session:
            await session.execute(
                update(Session).where(Session.id == session_id).values(status=status, last_seen_at=_now())
            )
            await session.commit()

    async def set_workspace(self, session_id: str, *, experience: str | None = None, investigation_state: dict | None = None, policy_version: str | None = None) -> None:
        """Persist changed workspace fields without discarding the others."""
        values: dict = {"last_seen_at": _now()}
        if experience is not None:
            values["experience"] = experience
        if investigation_state is not None:
            values["investigation_state"] = investigation_state
        if policy_version is not None:
            values["policy_version"] = policy_version
        async with self._session_factory() as session:
            await session.execute(update(Session).where(Session.id == session_id).values(**values))
            await session.commit()

    async def set_model_preferences(self, session_id: str, *, model: str | None = None, thinking_level: str | None = None) -> None:
        """Persist the model and reasoning effort used when this session resumes."""
        values: dict = {"last_seen_at": _now()}
        if model is not None:
            values["model"] = model
        if thinking_level is not None:
            values["thinking_level"] = thinking_level
        async with self._session_factory() as session:
            await session.execute(update(Session).where(Session.id == session_id).values(**values))
            await session.commit()


class PlanRepository:
    """Persist plan versions and their structured steps."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def next_version(self, session_id: str, kind: str) -> int:
        """Return the next version number for a session/kind pair."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(func.max(Plan.version)).where(Plan.session_id == session_id, Plan.kind == kind)
            )
            current = result.scalar_one_or_none()
            return (current or 0) + 1

    async def create(self, *, session_id: str, kind: str, version: int, body: dict, source: str, status: str = "draft") -> Plan:
        """Insert a plan version with a specified status (default: draft)."""
        async with self._session_factory() as session:
            plan = (
                await session.execute(
                    insert(Plan)
                    .values(session_id=session_id, kind=kind, version=version, body_json=body, source=source, status=status)
                    .returning(Plan)
                )
            ).scalar_one()
            await session.commit()
            return plan

    async def update_body_and_steps(self, plan_id: int, body: dict, steps: list[dict] | None = None) -> None:
        """Update a plan's body_json and optionally replace its structured steps."""
        async with self._session_factory() as session:
            await session.execute(update(Plan).where(Plan.id == plan_id).values(body_json=body))
            if steps is not None:
                await session.execute(delete(PlanStep).where(PlanStep.plan_id == plan_id))
                if steps:
                    await session.execute(
                        insert(PlanStep).values([{"plan_id": plan_id, **step} for step in steps])
                    )
            await session.commit()

    async def add_steps(self, plan_id: int, steps: list[dict]) -> list[PlanStep]:
        """Insert the structured steps for a plan."""
        if not steps:
            return []
        async with self._session_factory() as session:
            result = await session.execute(
                insert(PlanStep).values([{"plan_id": plan_id, **step} for step in steps]).returning(PlanStep)
            )
            await session.commit()
            return list(result.scalars().all())

    async def set_status(self, plan_id: int, status: str, *, approved_at: datetime | None = None) -> None:
        """Update a plan's status and optional approval time."""
        async with self._session_factory() as session:
            await session.execute(
                update(Plan).where(Plan.id == plan_id).values(status=status, approved_at=approved_at)
            )
            await session.commit()

    async def get(self, plan_id: int) -> Plan | None:
        """Fetch a plan by id."""
        async with self._session_factory() as session:
            return await session.get(Plan, plan_id)

    async def get_version(self, session_id: str, kind: str, version: int) -> Plan | None:
        """Fetch one plan version owned by a session."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(Plan).where(
                    Plan.session_id == session_id,
                    Plan.kind == kind,
                    Plan.version == version,
                )
            )
            return result.scalar_one_or_none()

    async def steps(self, plan_id: int) -> list[PlanStep]:
        """Return a plan's steps ordered by ordinal."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(PlanStep).where(PlanStep.plan_id == plan_id).order_by(PlanStep.ordinal)
            )
            return list(result.scalars().all())

    async def latest(self, session_id: str, kind: str, *, status: str | None = None) -> Plan | None:
        """Return the newest plan of one kind (optionally filtered by status), or None."""
        async with self._session_factory() as session:
            query = select(Plan).where(Plan.session_id == session_id, Plan.kind == kind)
            if status is not None:
                query = query.where(Plan.status == status)
            query = query.order_by(Plan.version.desc()).limit(1)
            result = await session.execute(query)
            return result.scalar_one_or_none()

    async def set_step_status(self, step_id: int, status: str, result_summary: str | None = None) -> None:
        """Update one step's execution status and result summary."""
        async with self._session_factory() as session:
            await session.execute(
                update(PlanStep)
                .where(PlanStep.id == step_id)
                .values(status=status, result_summary=result_summary)
            )
            await session.commit()


class ActionRepository:
    """Record every action the executor attempts."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def next_seq(self, session_id: str) -> int:
        """Return the next action sequence number for a session."""
        async with self._session_factory() as session:
            result = await session.execute(select(func.max(Action.seq)).where(Action.session_id == session_id))
            current = result.scalar_one_or_none()
            return (current or 0) + 1

    async def create(
        self, *, session_id: str, plan_step_id: int | None, seq: int, kind: str, request: dict, status: str = "pending"
    ) -> Action:
        """Insert an action row."""
        async with self._session_factory() as session:
            action = (
                await session.execute(
                    insert(Action)
                    .values(
                        session_id=session_id,
                        plan_step_id=plan_step_id,
                        seq=seq,
                        kind=kind,
                        request_json=request,
                        status=status,
                    )
                    .returning(Action)
                )
            ).scalar_one()
            await session.commit()
            return action

    async def mark_running(self, action_id: int, *, started_at: datetime) -> None:
        """Record asynchronous work starting without prematurely setting its end time."""
        async with self._session_factory() as session:
            await session.execute(update(Action).where(Action.id == action_id).values(status="running", started_at=started_at))
            await session.commit()

    async def finish(
        self, action_id: int, *, status: str, exit_code: int | None, duration_ms: int | None, started_at: datetime
    ) -> None:
        """Mark an action finished with its exit code and duration."""
        async with self._session_factory() as session:
            await session.execute(
                update(Action)
                .where(Action.id == action_id)
                .values(status=status, exit_code=exit_code, duration_ms=duration_ms, started_at=started_at, ended_at=_now())
            )
            await session.commit()

    async def summary_for_session(self, session_id: str) -> dict[str, int]:
        """Return counts of actions by status for a session."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(Action.status, func.count()).where(Action.session_id == session_id).group_by(Action.status)
            )
            return {status: int(count) for status, count in result.all()}

    async def list_for_session(self, session_id: str) -> list[Action]:
        """Return all actions for a session in sequence order."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(Action).where(Action.session_id == session_id).order_by(Action.seq)
            )
            return list(result.scalars().all())

    async def list_for_engagement(self, engagement_id: uuid.UUID) -> list[Action]:
        """Return engagement actions for shared discovery budget decisions."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(Action).join(Session, Action.session_id == Session.id)
                .where(Session.engagement_id == engagement_id).order_by(Action.id)
            )
            return list(result.scalars().all())


class ScopeDecisionRepository:
    """Record every ScopeGate verdict."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def add(
        self,
        *,
        session_id: str,
        action_id: int | None,
        target_raw: str,
        target_kind: str,
        resolved_ips: list[str],
        decision: str,
        reason: str,
        rule_matched: str | None,
    ) -> ScopeDecision:
        """Insert a scope decision row."""
        async with self._session_factory() as session:
            record = (
                await session.execute(
                    insert(ScopeDecision)
                    .values(
                        session_id=session_id,
                        action_id=action_id,
                        target_raw=target_raw,
                        target_kind=target_kind,
                        resolved_ips=resolved_ips,
                        decision=decision,
                        reason=reason,
                        rule_matched=rule_matched,
                    )
                    .returning(ScopeDecision)
                )
            ).scalar_one()
            await session.commit()
            return record

    async def summary_for_session(self, session_id: str) -> dict[str, int]:
        """Return counts of scope decisions by verdict for a session."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(ScopeDecision.decision, func.count())
                .where(ScopeDecision.session_id == session_id)
                .group_by(ScopeDecision.decision)
            )
            return {decision: int(count) for decision, count in result.all()}


class PermissionRuleRepository:
    """Persist per-engagement permission rules."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def list_for_engagement(self, engagement_id: uuid.UUID) -> list[PermissionRule]:
        """Return the engagement's permission rules."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(PermissionRule).where(PermissionRule.engagement_id == engagement_id).order_by(PermissionRule.id)
            )
            return list(result.scalars().all())

    async def add(self, *, engagement_id: uuid.UUID, tool: str, pattern: str, effect: str, source: str = "user") -> PermissionRule:
        """Insert a permission rule."""
        async with self._session_factory() as session:
            rule = (
                await session.execute(
                    insert(PermissionRule)
                    .values(engagement_id=engagement_id, tool=tool, pattern=pattern, effect=effect, source=source)
                    .returning(PermissionRule)
                )
            ).scalar_one()
            await session.commit()
            return rule


class PermissionDecisionRepository:
    """Record every permission-engine verdict."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def add(
        self,
        *,
        session_id: str,
        action_id: int | None,
        preset: str,
        matched_rule_id: int | None,
        decision: str,
        decision_source: str,
    ) -> PermissionDecision:
        """Insert a permission decision row."""
        async with self._session_factory() as session:
            record = (
                await session.execute(
                    insert(PermissionDecision)
                    .values(
                        session_id=session_id,
                        action_id=action_id,
                        preset=preset,
                        matched_rule_id=matched_rule_id,
                        decision=decision,
                        decision_source=decision_source,
                    )
                    .returning(PermissionDecision)
                )
            ).scalar_one()
            await session.commit()
            return record


class ApprovalRepository:
    """Record plan/action/step approvals and their decisions."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def add(
        self,
        *,
        session_id: str,
        subject_kind: str,
        subject_id: str | None,
        prompt: str,
        options: list[str],
        decision: str,
        decided_by: str = "operator",
    ) -> Approval:
        """Insert an approval row."""
        async with self._session_factory() as session:
            record = (
                await session.execute(
                    insert(Approval)
                    .values(
                        session_id=session_id,
                        subject_kind=subject_kind,
                        subject_id=subject_id,
                        prompt=prompt,
                        options=options,
                        decision=decision,
                        decided_by=decided_by,
                    )
                    .returning(Approval)
                )
            ).scalar_one()
            await session.commit()
            return record


class EvidenceRepository:
    """Persist evidence metadata (blobs already written to disk)."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def add(
        self,
        *,
        session_id: str,
        action_id: int | None,
        kind: str,
        command: str,
        exit_code: int | None,
        stdout_hash: str,
        stdout_path: str,
        stdout_bytes: int,
        stderr_hash: str,
        stderr_path: str,
        stderr_bytes: int,
        redacted_summary: str,
        meta: dict,
    ) -> EvidenceRecord:
        """Insert an evidence metadata row."""
        async with self._session_factory() as session:
            record = (
                await session.execute(
                    insert(EvidenceRecord)
                    .values(
                        session_id=session_id,
                        action_id=action_id,
                        kind=kind,
                        command=command,
                        exit_code=exit_code,
                        stdout_hash=stdout_hash,
                        stdout_path=stdout_path,
                        stdout_bytes=stdout_bytes,
                        stderr_hash=stderr_hash,
                        stderr_path=stderr_path,
                        stderr_bytes=stderr_bytes,
                        redacted_summary=redacted_summary,
                        meta_json=meta,
                    )
                    .returning(EvidenceRecord)
                )
            ).scalar_one()
            await session.commit()
            return record

    async def latest_for_session(self, session_id: str) -> EvidenceRecord | None:
        """Return the most recent evidence row for a session."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(EvidenceRecord)
                .where(EvidenceRecord.session_id == session_id)
                .order_by(EvidenceRecord.id.desc())
                .limit(1)
            )
            return result.scalar_one_or_none()

    async def get_for_session(self, session_id: str, evidence_id: int) -> EvidenceRecord | None:
        """Resolve an explicit evidence reference within the current session."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(EvidenceRecord).where(EvidenceRecord.session_id == session_id, EvidenceRecord.id == evidence_id)
            )
            return result.scalar_one_or_none()

    async def list_for_session(self, session_id: str) -> list[EvidenceRecord]:
        """Return evidence in creation order for provenance and discovery decisions."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(EvidenceRecord).where(EvidenceRecord.session_id == session_id).order_by(EvidenceRecord.id)
            )
            return list(result.scalars().all())


class CoverageRepository:
    """Persist coverage outcomes and summarise them for ``/status``."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def add(
        self,
        *,
        engagement_id: uuid.UUID,
        session_id: str,
        target: str,
        phase: str,
        test_ref: str,
        status: str,
        reason: str,
        evidence_id: int | None,
    ) -> CoverageRecord:
        """Insert a coverage record."""
        async with self._session_factory() as session:
            record = (
                await session.execute(
                    insert(CoverageRecord)
                    .values(
                        engagement_id=engagement_id,
                        session_id=session_id,
                        target=target,
                        phase=phase,
                        test_ref=test_ref,
                        status=status,
                        reason=reason,
                        evidence_id=evidence_id,
                    )
                    .returning(CoverageRecord)
                )
            ).scalar_one()
            await session.commit()
            return record

    async def list_for_session(self, session_id: str) -> list[CoverageRecord]:
        """Return coverage rows for a session ordered by creation."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(CoverageRecord).where(CoverageRecord.session_id == session_id).order_by(CoverageRecord.id)
            )
            return list(result.scalars().all())


class FindingRepository:
    """Persist minimal M1 findings."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def add(
        self,
        *,
        engagement_id: uuid.UUID,
        session_id: str,
        title: str,
        severity: str,
        target: str,
        description: str,
        impact: str,
        remediation: str | None,
        evidence_ids: list[int],
    ) -> Finding:
        """Insert a finding."""
        async with self._session_factory() as session:
            record = (
                await session.execute(
                    insert(Finding)
                    .values(
                        engagement_id=engagement_id,
                        session_id=session_id,
                        title=title,
                        severity=severity,
                        target=target,
                        description=description,
                        impact=impact,
                        remediation=remediation,
                        evidence_ids=evidence_ids,
                        confirmed_at=_now(),
                    )
                    .returning(Finding)
                )
            ).scalar_one()
            await session.commit()
            return record

    async def list_for_session(self, session_id: str) -> list[Finding]:
        """Return findings for a session."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(Finding).where(Finding.session_id == session_id).order_by(Finding.id)
            )
            return list(result.scalars().all())


class UsageRepository:
    """Persist token/cache usage per agent turn."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def add(
        self,
        *,
        session_id: str,
        requests: int,
        input_tokens: int,
        output_tokens: int,
        cache_read_tokens: int,
        cache_write_tokens: int,
    ) -> UsageRecord:
        """Insert a usage record."""
        async with self._session_factory() as session:
            record = (
                await session.execute(
                    insert(UsageRecord)
                    .values(
                        session_id=session_id,
                        requests=requests,
                        input_tokens=input_tokens,
                        output_tokens=output_tokens,
                        cache_read_tokens=cache_read_tokens,
                        cache_write_tokens=cache_write_tokens,
                    )
                    .returning(UsageRecord)
                )
            ).scalar_one()
            await session.commit()
            return record

    async def totals_for_session(self, session_id: str) -> dict[str, int]:
        """Return summed usage for a session."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(
                    func.coalesce(func.sum(UsageRecord.requests), 0),
                    func.coalesce(func.sum(UsageRecord.input_tokens), 0),
                    func.coalesce(func.sum(UsageRecord.output_tokens), 0),
                    func.coalesce(func.sum(UsageRecord.cache_read_tokens), 0),
                    func.coalesce(func.sum(UsageRecord.cache_write_tokens), 0),
                ).where(UsageRecord.session_id == session_id)
            )
            requests, input_tokens, output_tokens, cache_read, cache_write = result.one()
            return {
                "requests": int(requests),
                "input_tokens": int(input_tokens),
                "output_tokens": int(output_tokens),
                "cache_read_tokens": int(cache_read),
                "cache_write_tokens": int(cache_write),
            }


class LlmCallAuditRepository:
    """Persist one audit row per LLM API request."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def add_pending(
        self,
        *,
        session_id: str,
        agent: str,
        purpose: str | None,
        provider: str,
        model: str,
        request_type: str,
        request_payload: str,
        started_at: datetime,
    ) -> int:
        """Insert a pending audit row and return its id."""
        async with self._session_factory() as session:
            record_id = (
                await session.execute(
                    insert(LlmCallAudit)
                    .values(
                        session_id=session_id,
                        agent=agent,
                        purpose=purpose,
                        provider=provider,
                        model=model,
                        request_type=request_type,
                        request_payload=request_payload,
                        status="pending",
                        started_at=started_at,
                    )
                    .returning(LlmCallAudit.id)
                )
            ).scalar_one()
            await session.commit()
            return record_id

    async def finalize(
        self,
        *,
        call_id: int,
        finished_at: datetime,
        duration_ms: int,
        status: str,
        error_message: str | None,
        response_payload: str | None,
        input_tokens: int,
        output_tokens: int,
        total_tokens: int,
        thinking_tokens: int,
        cache_read_tokens: int,
        cache_write_tokens: int,
        usage_json: dict | None,
    ) -> None:
        """Update a pending audit row with its response, usage, and status."""
        async with self._session_factory() as session:
            await session.execute(
                update(LlmCallAudit)
                .where(LlmCallAudit.id == call_id)
                .values(
                    finished_at=finished_at,
                    duration_ms=duration_ms,
                    status=status,
                    error_message=error_message,
                    response_payload=response_payload,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    total_tokens=total_tokens,
                    thinking_tokens=thinking_tokens,
                    cache_read_tokens=cache_read_tokens,
                    cache_write_tokens=cache_write_tokens,
                    usage_json=usage_json,
                )
            )
            await session.commit()

    async def list_for_session(self, session_id: str, *, limit: int = 20, ascending: bool = False) -> list[LlmCallAudit]:
        """Return audit rows for one session."""
        async with self._session_factory() as session:
            order = (LlmCallAudit.started_at.asc(), LlmCallAudit.id.asc()) if ascending else (LlmCallAudit.started_at.desc(), LlmCallAudit.id.desc())
            rows = (
                await session.execute(
                    select(LlmCallAudit)
                    .where(LlmCallAudit.session_id == session_id)
                    .order_by(*order)
                    .limit(limit)
                )
            ).scalars().all()
            return list(rows)


class FrameworkTestRepository:
    """Read and seed the versioned framework test catalog (reference data)."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def count(self, framework: str, version: str) -> int:
        """Return how many tests are stored for one framework version."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(func.count())
                .select_from(FrameworkTest)
                .where(FrameworkTest.framework == framework, FrameworkTest.version == version)
            )
            return int(result.scalar_one())

    async def upsert(self, tests: list[dict]) -> None:
        """Insert or update catalog rows, keyed by framework/version/test_ref."""
        if not tests:
            return
        async with self._session_factory() as session:
            statement = pg_insert(FrameworkTest).values(tests)
            statement = statement.on_conflict_do_update(
                index_elements=["framework", "version", "test_ref"],
                set_={column: statement.excluded[column] for column in _FRAMEWORK_TEST_UPDATABLE},
            )
            await session.execute(statement)
            await session.commit()

    async def list_for_version(self, framework: str, version: str) -> list[FrameworkTest]:
        """Return every test in one framework version, in document order."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(FrameworkTest)
                .where(FrameworkTest.framework == framework, FrameworkTest.version == version)
                .order_by(FrameworkTest.ordinal)
            )
            return list(result.scalars().all())

    async def list_for_tier(self, framework: str, version: str, tier: str) -> list[FrameworkTest]:
        """Return the tests in one prioritisation tier, in document order."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(FrameworkTest)
                .where(
                    FrameworkTest.framework == framework,
                    FrameworkTest.version == version,
                    FrameworkTest.tier == tier,
                )
                .order_by(FrameworkTest.ordinal)
            )
            return list(result.scalars().all())

    async def get(self, framework: str, version: str, test_ref: str) -> FrameworkTest | None:
        """Fetch one catalog test by reference."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(FrameworkTest).where(
                    FrameworkTest.framework == framework,
                    FrameworkTest.version == version,
                    FrameworkTest.test_ref == test_ref,
                )
            )
            return result.scalar_one_or_none()


class TestOutcomeRepository:
    """Record one session's outcome against one framework test."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def set(
        self,
        *,
        session_id: str,
        test_ref: str,
        status: str,
        notes: str = "",
        evidence_id: int | None = None,
    ) -> None:
        """Insert or update the outcome for one test, keyed by session/test."""
        async with self._session_factory() as session:
            statement = pg_insert(TestOutcome).values(
                session_id=session_id, test_ref=test_ref, status=status, notes=notes, evidence_id=evidence_id
            )
            statement = statement.on_conflict_do_update(
                index_elements=["session_id", "test_ref"],
                set_={
                    "status": statement.excluded.status,
                    "notes": statement.excluded.notes,
                    "evidence_id": statement.excluded.evidence_id,
                    "updated_at": func.now(),
                },
            )
            await session.execute(statement)
            await session.commit()

    async def get(self, session_id: str, test_ref: str) -> TestOutcome | None:
        """Fetch one outcome."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(TestOutcome).where(TestOutcome.session_id == session_id, TestOutcome.test_ref == test_ref)
            )
            return result.scalar_one_or_none()

    async def list_for_session(self, session_id: str) -> list[TestOutcome]:
        """Return every outcome recorded for a session."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(TestOutcome).where(TestOutcome.session_id == session_id).order_by(TestOutcome.id)
            )
            return list(result.scalars().all())

    async def status_counts(self, session_id: str) -> dict[str, int]:
        """Return counts of outcomes by status for a session."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(TestOutcome.status, func.count())
                .where(TestOutcome.session_id == session_id)
                .group_by(TestOutcome.status)
            )
            return {status: int(count) for status, count in result.all()}


class RuntimeBudgetLeaseRepository:
    """Reserve and conservatively settle gateway request-budget blocks."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def grant(
        self,
        *,
        engagement_id: uuid.UUID,
        session_id: str,
        generation: str,
        policy_fingerprint: str,
        requested: int,
        total_limit: int,
    ) -> RuntimeBudgetLease | None:
        """Atomically grant at most eight credits within the session budget."""
        if requested < 1 or total_limit < 0:
            raise ValueError("budget lease request is invalid")
        async with self._session_factory() as session:
            await session.execute(select(Engagement.id).where(Engagement.id == engagement_id).with_for_update())
            used_result = await session.execute(
                select(func.coalesce(func.sum(RuntimeBudgetLease.granted - RuntimeBudgetLease.settled_unused), 0)).where(
                    RuntimeBudgetLease.engagement_id == engagement_id,
                    RuntimeBudgetLease.session_id == session_id,
                )
            )
            remaining = max(0, total_limit - int(used_result.scalar_one()))
            granted = min(8, requested, remaining)
            if granted == 0:
                await session.rollback()
                return None
            lease = (
                await session.execute(
                    insert(RuntimeBudgetLease)
                    .values(
                        lease_id=uuid.uuid4(),
                        engagement_id=engagement_id,
                        session_id=session_id,
                        generation=generation,
                        policy_fingerprint=policy_fingerprint,
                        granted=granted,
                    )
                    .returning(RuntimeBudgetLease)
                )
            ).scalar_one()
            await session.commit()
            return lease

    async def settle(self, lease_id: uuid.UUID, *, sent: int, unused: int, uncertain: bool = False) -> RuntimeBudgetLease:
        """Idempotently seal one lease without refunding uncertain credits."""
        if sent < 0 or unused < 0:
            raise ValueError("settled budget counts cannot be negative")
        async with self._session_factory() as session:
            lease = (
                await session.execute(select(RuntimeBudgetLease).where(RuntimeBudgetLease.lease_id == lease_id).with_for_update())
            ).scalar_one()
            if sent + unused > lease.granted:
                raise ValueError("settlement exceeds the granted request budget")
            target_state = "uncertain" if uncertain else "sealed"
            if lease.state != "open":
                if (lease.settled_sent, lease.settled_unused, lease.state) != (sent, unused, target_state):
                    raise ValueError("budget lease was already settled differently")
                return lease
            lease.settled_sent = sent
            lease.settled_unused = 0 if uncertain else unused
            lease.state = target_state
            lease.settled_at = _now()
            await session.commit()
            return lease

    async def list_for_session(self, session_id: str) -> list[RuntimeBudgetLease]:
        """Return request-budget leases in creation order."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(RuntimeBudgetLease).where(RuntimeBudgetLease.session_id == session_id).order_by(RuntimeBudgetLease.created_at)
            )
            return list(result.scalars().all())


@dataclass
class Repositories:
    """Bundle of all M1 repositories sharing one session factory."""

    engagements: EngagementRepository
    sessions: SessionRepository
    plans: PlanRepository
    actions: ActionRepository
    scope_decisions: ScopeDecisionRepository
    permission_rules: PermissionRuleRepository
    permission_decisions: PermissionDecisionRepository
    approvals: ApprovalRepository
    evidence: EvidenceRepository
    coverage: CoverageRepository
    findings: FindingRepository
    usage: UsageRepository
    llm_calls: LlmCallAuditRepository
    framework_tests: FrameworkTestRepository
    test_outcomes: TestOutcomeRepository
    runtime_budget_leases: RuntimeBudgetLeaseRepository

    @classmethod
    def from_session_factory(cls, session_factory: async_sessionmaker[AsyncSession]) -> Repositories:
        """Build every repository from one session factory."""
        return cls(
            engagements=EngagementRepository(session_factory),
            sessions=SessionRepository(session_factory),
            plans=PlanRepository(session_factory),
            actions=ActionRepository(session_factory),
            scope_decisions=ScopeDecisionRepository(session_factory),
            permission_rules=PermissionRuleRepository(session_factory),
            permission_decisions=PermissionDecisionRepository(session_factory),
            approvals=ApprovalRepository(session_factory),
            evidence=EvidenceRepository(session_factory),
            coverage=CoverageRepository(session_factory),
            findings=FindingRepository(session_factory),
            usage=UsageRepository(session_factory),
            llm_calls=LlmCallAuditRepository(session_factory),
            framework_tests=FrameworkTestRepository(session_factory),
            test_outcomes=TestOutcomeRepository(session_factory),
            runtime_budget_leases=RuntimeBudgetLeaseRepository(session_factory),
        )
