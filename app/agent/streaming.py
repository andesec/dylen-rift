"""Run agents with streaming so reasoning can be shown while it is produced.

All agents use structured output, so the model's *message* only exists once the
response is parsed. Reasoning parts, however, stream token-by-token, so we consume
``run_stream_events`` and forward thinking deltas to a sink (the UI) before the
parsed output is rendered.
"""

from __future__ import annotations

from typing import Protocol, Sequence

from pydantic_ai import Agent, AgentRunResult, AgentRunResultEvent, BinaryContent
from pydantic_ai.messages import (
    AgentStreamEvent,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    PartDeltaEvent,
    PartEndEvent,
    PartStartEvent,
    SystemPromptPart,
    ThinkingPart,
    ThinkingPartDelta,
    UserPromptPart,
)
from pydantic_ai.settings import ModelSettings


def sanitize_history(messages: list[ModelMessage] | None) -> list[ModelMessage] | None:
    """Remove shared system prompts and binary images from retained conversation history."""
    if not messages:
        return None
    cleaned: list[ModelMessage] = []
    for msg in messages:
        if isinstance(msg, ModelRequest):
            user_parts = []
            for part in msg.parts:
                if isinstance(part, SystemPromptPart):
                    continue
                if isinstance(part, UserPromptPart) and not isinstance(part.content, str):
                    content = [item for item in part.content if not isinstance(item, BinaryContent)]
                    if not content:
                        continue
                    part = part.model_copy(update={"content": content})
                user_parts.append(part)
            if user_parts:
                cleaned.append(ModelRequest(parts=user_parts))
        elif isinstance(msg, ModelResponse):
            cleaned.append(msg)
    return cleaned or None


class ThinkingSink(Protocol):
    """Receives streamed reasoning for one model request."""

    def begin_thinking(self) -> None:
        """Start a new reasoning block."""

    def append_thinking(self, text: str) -> None:
        """Append a reasoning delta to the active block."""

    def end_thinking(self) -> None:
        """Close the active reasoning block."""

    def is_stop_requested(self) -> bool:
        """Return whether the operator requested stopping the current run."""


async def run_agent_streamed(
    agent: Agent,
    prompt: str,
    *,
    deps: object = None,
    settings: ModelSettings | None = None,
    message_history: list[ModelMessage] | None = None,
    thinking: ThinkingSink | None = None,
    image_inputs: Sequence[tuple[bytes, str]] = (),
) -> AgentRunResult:
    """Run an agent with streaming reasoning and optional one-turn image inputs."""
    clean_history = sanitize_history(message_history)
    user_prompt: str | list[str | BinaryContent] = prompt
    if image_inputs:
        user_prompt = [prompt, *(BinaryContent(data=data, media_type=media_type) for data, media_type in image_inputs)]
    result: AgentRunResult | None = None
    async with agent.run_stream_events(user_prompt, deps=deps, model_settings=settings, message_history=clean_history) as events:
        async for event in events:
            if isinstance(event, AgentRunResultEvent):
                result = event.result
            elif thinking is not None:
                _dispatch_thinking(event, thinking)
            if thinking is not None and thinking.is_stop_requested():
                # Stop as soon as the operator asks: close the stream so the
                # in-flight request is aborted instead of completing the turn.
                break
    if result is None:
        raise RuntimeError("Agent run finished without a result.")
    return result


def _dispatch_thinking(event: AgentStreamEvent, sink: ThinkingSink) -> None:
    """Forward reasoning part lifecycle events to the sink."""
    if isinstance(event, PartStartEvent) and isinstance(event.part, ThinkingPart):
        sink.begin_thinking()
    elif isinstance(event, PartDeltaEvent) and isinstance(event.delta, ThinkingPartDelta):
        delta = event.delta.content_delta
        if delta:
            sink.append_thinking(delta)
    elif isinstance(event, PartEndEvent) and isinstance(event.part, ThinkingPart):
        sink.end_thinking()
