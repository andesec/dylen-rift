"""Context variables that correlate LLM calls with a session and agent.

The audit sink is set once per run and carries the session id plus the audit
repository. Per-call metadata (agent, purpose) is layered on top at each call
site, so the model wrapper can record both without threading them through every
agent signature.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.storage.repositories import LlmCallAuditRepository


@dataclass(frozen=True)
class AuditSink:
    """Session-scoped destination for LLM call audit rows."""

    repository: "LlmCallAuditRepository"
    session_id: str


@dataclass(frozen=True)
class LlmCallContext:
    """Per-call metadata recorded alongside one LLM request."""

    agent: str
    purpose: str | None = None


_SINK: ContextVar[AuditSink | None] = ContextVar("llm_audit_sink", default=None)
_CALL: ContextVar[LlmCallContext | None] = ContextVar("llm_call_context", default=None)


def get_audit_sink() -> AuditSink | None:
    """Return the active audit sink, or None when nothing is being recorded."""
    return _SINK.get()


@contextmanager
def audit_session(repository: "LlmCallAuditRepository", session_id: str) -> Iterator[AuditSink]:
    """Install the audit sink for the duration of one run."""
    sink = AuditSink(repository=repository, session_id=session_id)
    token = _SINK.set(sink)
    try:
        yield sink
    finally:
        _SINK.reset(token)


def get_llm_call_context() -> LlmCallContext | None:
    """Return the active per-call metadata, or None when unset."""
    return _CALL.get()


@contextmanager
def llm_call_context(*, agent: str, purpose: str | None = None) -> Iterator[LlmCallContext]:
    """Set the agent/purpose recorded for LLM calls made inside the block."""
    context = LlmCallContext(agent=agent, purpose=purpose)
    token = _CALL.set(context)
    try:
        yield context
    finally:
        _CALL.reset(token)
