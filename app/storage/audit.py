"""Hash-chained audit log.

Each event row carries ``hash = sha256(prev_hash + canonical_json(payload))``
with ``prev_hash`` chained per engagement and a monotonic ``seq``. The chain is
append-only; :func:`verify_chain` recomputes every link and detects tampering.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Sequence

from sqlalchemy import func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.storage.models import AuditEvent

GENESIS_HASH = ""


def canonical_json(payload: dict) -> str:
    """Serialize a payload deterministically so hashes are reproducible."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def compute_hash(prev_hash: str, payload: dict) -> str:
    """Compute the chain hash for one event payload."""
    material = prev_hash + canonical_json(payload)
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def verify_chain(events: Sequence[AuditEvent]) -> bool:
    """Return True when every event's hash and prev_hash link are intact."""
    expected_prev = GENESIS_HASH
    for event in sorted(events, key=lambda row: row.seq):
        if event.prev_hash != expected_prev:
            return False
        if event.hash != compute_hash(event.prev_hash, event.payload_json):
            return False
        expected_prev = event.hash
    return True


class AuditRepository:
    """Appends and verifies the per-engagement audit chain."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def append(
        self,
        *,
        engagement_id: uuid.UUID,
        event_type: str,
        payload: dict,
        actor: str = "system",
        session_id: str | None = None,
    ) -> AuditEvent:
        """Append one event, chaining from the current tail for the engagement."""
        async with self._session_factory() as session:
            tail = await session.execute(
                select(AuditEvent.seq, AuditEvent.hash)
                .where(AuditEvent.engagement_id == engagement_id)
                .order_by(AuditEvent.seq.desc())
                .limit(1)
            )
            row = tail.first()
            seq = (row[0] + 1) if row is not None else 1
            prev_hash = row[1] if row is not None else GENESIS_HASH
            event_hash = compute_hash(prev_hash, payload)
            stmt = (
                insert(AuditEvent)
                .values(
                    engagement_id=engagement_id,
                    seq=seq,
                    event_type=event_type,
                    actor=actor,
                    session_id=session_id,
                    payload_json=payload,
                    prev_hash=prev_hash,
                    hash=event_hash,
                )
                .returning(AuditEvent)
            )
            result = await session.execute(stmt)
            await session.commit()
            return result.scalar_one()

    async def list_for_engagement(self, engagement_id: uuid.UUID) -> list[AuditEvent]:
        """Return the engagement's audit events ordered by sequence."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(AuditEvent).where(AuditEvent.engagement_id == engagement_id).order_by(AuditEvent.seq)
            )
            return list(result.scalars().all())

    async def verify(self, engagement_id: uuid.UUID) -> bool:
        """Verify the full audit chain for an engagement."""
        return verify_chain(await self.list_for_engagement(engagement_id))

    async def count_for_engagement(self, engagement_id: uuid.UUID) -> int:
        """Count audit events for an engagement."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(func.count()).select_from(AuditEvent).where(AuditEvent.engagement_id == engagement_id)
            )
            return int(result.scalar_one())
