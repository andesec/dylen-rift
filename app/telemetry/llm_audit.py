"""Per-call audit logging for every LLM request, persisted to Postgres.

A pending row is inserted before the provider call and finalized with the
response, usage, duration, and status afterward. Request and response bodies are
redacted through :func:`app.security.redaction.redact` before storage, and audit
failures never interrupt the run — they are logged and swallowed.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

import pydantic_core

from app.security.redaction import redact
from app.telemetry.context import get_audit_sink

logger = logging.getLogger(__name__)

PENDING = "pending"
SUCCESS = "success"
ERROR = "error"


def utc_now() -> datetime:
    """Return the current timezone-aware UTC time."""
    return datetime.now(timezone.utc)


def serialize_messages(messages: object) -> str:
    """Serialize PydanticAI model messages into a redacted JSON string."""
    from pydantic_ai.messages import ModelMessagesTypeAdapter

    try:
        payload = ModelMessagesTypeAdapter.dump_json(messages)
    except Exception:
        logger.exception("Failed to serialize LLM request messages")
        return "[]"
    return redact(payload.decode("utf-8")) or "[]"


def serialize_response(response: object | None) -> str | None:
    """Serialize a model response, excluding usage (which has its own columns)."""
    if response is None:
        return None
    try:
        payload = pydantic_core.to_jsonable_python(response)
    except Exception:
        logger.exception("Failed to serialize LLM response")
        return None
    if isinstance(payload, dict):
        payload.pop("usage", None)
    return redact(json.dumps(payload, ensure_ascii=True, default=str))


def normalize_usage(usage: object | None) -> dict[str, Any]:
    """Normalize PydanticAI usage into audit columns plus the raw provider usage."""
    raw: dict[str, Any] = {}
    if usage is not None:
        try:
            dumped = pydantic_core.to_jsonable_python(usage)
            if isinstance(dumped, dict):
                raw = dumped
        except Exception:
            logger.exception("Failed to serialize LLM usage")
            raw = {}
    input_tokens = int(raw.get("input_tokens") or 0)
    output_tokens = int(raw.get("output_tokens") or 0)
    details = raw.get("details") or {}
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
        "cache_read_tokens": int(raw.get("cache_read_tokens") or 0),
        "cache_write_tokens": int(raw.get("cache_write_tokens") or 0),
        "thinking_tokens": int(details.get("reasoning_tokens") or details.get("thinking_tokens") or 0),
        "raw": raw or None,
    }


def empty_usage() -> dict[str, Any]:
    """Return zeroed usage columns for a call that never completed."""
    return {
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "thinking_tokens": 0,
        "raw": None,
    }


async def start_llm_call(
    *,
    provider: str,
    model: str,
    agent: str,
    purpose: str | None,
    request_type: str,
    request_payload: str,
    started_at: datetime,
) -> int | None:
    """Insert a pending audit row before the network call.

    Returns the row id, or None when auditing is disabled or the insert fails.
    """
    sink = get_audit_sink()
    if sink is None:
        return None
    try:
        return await sink.repository.add_pending(
            session_id=sink.session_id,
            agent=agent,
            purpose=purpose,
            provider=provider,
            model=model,
            request_type=request_type,
            request_payload=redact(request_payload) or "",
            started_at=started_at,
        )
    except Exception:
        logger.exception("Failed to insert LLM call audit row")
        return None


async def finalize_llm_call(
    *,
    call_id: int | None,
    response_payload: str | None,
    usage: dict[str, Any] | None,
    duration_ms: int,
    error: BaseException | None,
) -> None:
    """Update a pending audit row with the response, usage, and final status."""
    if call_id is None:
        return
    sink = get_audit_sink()
    if sink is None:
        return
    resolved = usage or empty_usage()
    error_message = None
    if error is not None:
        error_message = redact(f"{type(error).__name__}: {error}")
    try:
        await sink.repository.finalize(
            call_id=call_id,
            finished_at=utc_now(),
            duration_ms=duration_ms,
            status=ERROR if error else SUCCESS,
            error_message=error_message,
            response_payload=response_payload,
            input_tokens=resolved["input_tokens"],
            output_tokens=resolved["output_tokens"],
            total_tokens=resolved["total_tokens"],
            thinking_tokens=resolved["thinking_tokens"],
            cache_read_tokens=resolved["cache_read_tokens"],
            cache_write_tokens=resolved["cache_write_tokens"],
            usage_json=resolved["raw"],
        )
    except Exception:
        logger.exception("Failed to finalize LLM call audit row")
