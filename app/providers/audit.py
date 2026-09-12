"""Wrap a model so every LLM request is recorded in the audit table.

The wrapper mirrors the dylen-engine audit lifecycle: serialize the request,
insert a pending row, run the provider call, then finalize the row with usage,
duration, and status in a ``finally``. Auditing is inert until a session installs
an audit sink (see :mod:`app.telemetry.context`).
"""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import Model, ModelRequestParameters, StreamedResponse
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings

from app.telemetry.context import get_audit_sink, get_llm_call_context
from app.telemetry.llm_audit import (
    finalize_llm_call,
    normalize_usage,
    serialize_messages,
    serialize_response,
    start_llm_call,
    utc_now,
)

logger = logging.getLogger(__name__)

PROVIDER_NAME = "opencode-go"


class AuditModel(WrapperModel):
    """A model wrapper that records one audit row per request."""

    def __init__(self, wrapped: Model, provider_name: str = PROVIDER_NAME) -> None:
        super().__init__(wrapped)
        self._audit_provider = provider_name

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        """Run the request, capturing the audit row before and after it."""
        if get_audit_sink() is None:
            return await self.wrapped.request(messages, model_settings, model_request_parameters)

        call_id = await self._start(messages, model_request_parameters)
        start_time = time.monotonic()
        response: ModelResponse | None = None
        error: BaseException | None = None
        try:
            response = await self.wrapped.request(messages, model_settings, model_request_parameters)
            return response
        except BaseException as exc:
            error = exc
            raise
        finally:
            await self._finalize(
                call_id=call_id,
                response_payload=serialize_response(response),
                usage=normalize_usage(response.usage) if response is not None else None,
                duration_ms=int((time.monotonic() - start_time) * 1000),
                error=error,
            )

    @asynccontextmanager
    async def request_stream(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
        run_context: object | None = None,
    ) -> AsyncIterator[StreamedResponse]:
        """Stream a request, finalizing the audit row when the stream closes."""
        if get_audit_sink() is None:
            async with self.wrapped.request_stream(messages, model_settings, model_request_parameters, run_context) as stream:
                yield stream
            return

        call_id = await self._start(messages, model_request_parameters)
        start_time = time.monotonic()
        stream: StreamedResponse | None = None
        error: BaseException | None = None
        try:
            async with self.wrapped.request_stream(messages, model_settings, model_request_parameters, run_context) as stream:
                yield stream
        except BaseException as exc:
            error = exc
            raise
        finally:
            usage = normalize_usage(stream.usage) if stream is not None else None
            await self._finalize(
                call_id=call_id,
                response_payload=_stream_response_payload(stream),
                usage=usage,
                duration_ms=int((time.monotonic() - start_time) * 1000),
                error=error,
            )

    async def _start(self, messages: list[ModelMessage], model_request_parameters: ModelRequestParameters) -> int | None:
        """Insert the pending audit row for one request."""
        context = get_llm_call_context()
        return await start_llm_call(
            provider=self._audit_provider,
            model=self.wrapped.model_name,
            agent=context.agent if context else "unknown",
            purpose=context.purpose if context else None,
            request_type=getattr(model_request_parameters, "output_mode", "request"),
            request_payload=serialize_messages(messages),
            started_at=utc_now(),
        )

    async def _finalize(
        self, *, call_id: int | None, response_payload: str | None, usage: dict | None, duration_ms: int, error: BaseException | None
    ) -> None:
        """Finalize the audit row for one request."""
        await finalize_llm_call(
            call_id=call_id,
            response_payload=response_payload,
            usage=usage,
            duration_ms=duration_ms,
            error=error,
        )


def _stream_response_payload(stream: StreamedResponse | None) -> str | None:
    """Serialize a completed streamed response, tolerating an incomplete stream."""
    if stream is None:
        return None
    try:
        return serialize_response(stream.get())
    except Exception:
        logger.exception("Failed to read streamed response for audit")
        return None


def instrument_model(model: Model, provider_name: str = PROVIDER_NAME) -> AuditModel:
    """Wrap a model so every request is audited."""
    return AuditModel(model, provider_name)
