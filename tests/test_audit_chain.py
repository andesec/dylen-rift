"""Audit hash chain verification and tamper detection."""

from __future__ import annotations

import uuid

from app.storage.audit import canonical_json, compute_hash, verify_chain
from app.storage.models import AuditEvent


def make_event(seq: int, prev_hash: str, payload: dict) -> AuditEvent:
    """Build an in-memory audit event with the correct chain hash."""
    return AuditEvent(
        engagement_id=uuid.uuid4(),
        seq=seq,
        event_type="test",
        actor="system",
        session_id=None,
        payload_json=payload,
        prev_hash=prev_hash,
        hash=compute_hash(prev_hash, payload),
    )


def build_chain() -> list[AuditEvent]:
    """Build a valid three-event chain."""
    first = make_event(1, "", {"event": "one"})
    second = make_event(2, first.hash, {"event": "two", "n": 2})
    third = make_event(3, second.hash, {"event": "three"})
    return [first, second, third]


def test_valid_chain_verifies():
    assert verify_chain(build_chain())


def test_tampered_payload_detected():
    chain = build_chain()
    chain[1].payload_json = {"event": "tampered"}
    assert not verify_chain(chain)


def test_tampered_link_detected():
    chain = build_chain()
    chain[2].prev_hash = "0" * 64
    assert not verify_chain(chain)


def test_canonical_json_is_order_independent():
    assert canonical_json({"b": 1, "a": 2}) == canonical_json({"a": 2, "b": 1})
