"""History compaction utility for long-running pentest sessions.

Monitors token growth across turns. Provides manual compaction via ``/compact``,
notifies the operator when context reaches 500k tokens, and performs hard
auto-compaction at 750k tokens to prevent context overflow while preserving
high prefix-cache reuse.
"""

from __future__ import annotations

import logging
from typing import Any

from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    SystemPromptPart,
    TextPart,
    UserPromptPart,
)

logger = logging.getLogger(__name__)

SOFT_COMPACT_THRESHOLD_TOKENS = 500_000
HARD_COMPACT_THRESHOLD_TOKENS = 750_000


def estimate_message_tokens(message: ModelMessage | Any) -> int:
    """Estimate token count of a ModelMessage using character heuristic (~3.8 chars/tok)."""
    text_len = 0
    parts = getattr(message, "parts", None) or []
    for part in parts:
        content = getattr(part, "content", "")
        if isinstance(content, str):
            text_len += len(content)
        elif isinstance(content, (dict, list)):
            text_len += len(str(content))
    return max(1, int(text_len / 3.8))


def estimate_history_tokens(history: list[ModelMessage]) -> int:
    """Estimate total tokens across a list of model messages."""
    return sum(estimate_message_tokens(msg) for msg in history)


def is_soft_limit_reached(history: list[ModelMessage]) -> bool:
    """Return True if session context has reached the 500k soft compaction threshold."""
    return estimate_history_tokens(history) >= SOFT_COMPACT_THRESHOLD_TOKENS


def is_hard_limit_reached(history: list[ModelMessage]) -> bool:
    """Return True if session context has reached the 750k hard compaction threshold."""
    return estimate_history_tokens(history) >= HARD_COMPACT_THRESHOLD_TOKENS


def compact_history(
    history: list[ModelMessage],
    *,
    scope_summary: str | None = None,
    research_summary: str | None = None,
    testing_summary: str | None = None,
    keep_recent_count: int = 8,
) -> tuple[list[ModelMessage], int, int]:
    """Compact history into a concise summary plus recent turns.

    Returns (compacted_history, original_tokens, compacted_tokens).
    Preserves the initial scope context and latest milestone summaries while
    compressing intermediate verbose tool execution records.
    """
    original_tokens = estimate_history_tokens(history)
    if len(history) <= keep_recent_count:
        return history, original_tokens, original_tokens

    recent = history[-keep_recent_count:]
    older = history[:-keep_recent_count]

    # Collect milestones and key outcomes from older turns
    older_excerpts: list[str] = []
    for msg in older:
        for part in getattr(msg, "parts", []):
            content = getattr(part, "content", "")
            if isinstance(content, str) and len(content) > 0:
                for line in content.splitlines():
                    line_strip = line.strip()
                    if (
                        "Finding" in line_strip
                        or "record_finding" in line_strip
                        or "record_test" in line_strip
                        or "Authorized scope" in line_strip
                        or "Step Complete" in line_strip
                        or "Concluded" in line_strip
                    ):
                        older_excerpts.append(line_strip)

    summary_lines = ["# Session History Compacted Summary\n"]
    if scope_summary:
        summary_lines.append(f"**Authorized Scope**: {scope_summary}\n")
    if research_summary:
        summary_lines.append(f"**Reconnaissance & Topography**: {research_summary}\n")
    if testing_summary:
        summary_lines.append(f"**Testing Plan & Progress**: {testing_summary}\n")

    if older_excerpts:
        summary_lines.append("### Key Historical Milestones & Outcomes:\n")
        deduped = list(dict.fromkeys(older_excerpts))[:40]
        for item in deduped:
            summary_lines.append(f"- {item}")
    else:
        summary_lines.append("Prior phase steps and observations resolved.")

    compacted_text = "\n".join(summary_lines)

    summary_request = ModelRequest(parts=[UserPromptPart(content=compacted_text)])
    summary_response = ModelResponse(
        parts=[TextPart(content="Acknowledged. Historical context summarized. Continuing active engagement.")]
    )

    compacted_history = [summary_request, summary_response] + recent
    compacted_tokens = estimate_history_tokens(compacted_history)

    logger.info(
        "History compacted: %d -> %d messages (%d -> %d tokens)",
        len(history),
        len(compacted_history),
        original_tokens,
        compacted_tokens,
    )
    return compacted_history, original_tokens, compacted_tokens
