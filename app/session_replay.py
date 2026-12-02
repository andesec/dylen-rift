"""Audit extraction and resumed session history reconstruction."""

from __future__ import annotations

import json
import logging
from collections import Counter
from collections.abc import Sequence
from typing import Protocol

from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, TextPart, UserPromptPart

from app.agent.prompts import render_scope
from app.engagement.models import ScopeDocument
from app.presentation import format_test_outcomes

logger = logging.getLogger(__name__)


class StoredPlan(Protocol):
    """Persisted plan fields needed to rebuild session history."""

    status: str
    body_json: dict


class StoredOutcome(Protocol):
    """Persisted framework-outcome fields included in the testing milestone."""

    test_ref: str
    status: str
    notes: str | None


class StoredFinding(Protocol):
    """Persisted finding fields included in the testing milestone."""

    severity: object
    title: str
    target: str


def extract_user_message_from_audit(request_payload: str, *, agent: str) -> str | None:
    """Extract only the operator-authored portion of an audited agent request."""
    if not request_payload:
        return None
    try:
        data = json.loads(request_payload)
    except (json.JSONDecodeError, TypeError):
        logger.info("Skipping malformed audited %s request during legacy replay", agent)
        return None
    messages = data if isinstance(data, list) else [data]
    for message in reversed(messages):
        if not isinstance(message, dict):
            continue
        parts = message.get("parts")
        if not isinstance(parts, list):
            continue
        for part in reversed(parts):
            if not isinstance(part, dict) or part.get("part_kind") != "user-prompt":
                continue
            content = part.get("content")
            if not isinstance(content, str):
                continue
            for marker in ("User message:\n", "Operator message:\n"):
                if marker in content:
                    return content.rsplit(marker, 1)[1].strip() or None
            trimmed = content.strip()
            if agent == "onboarding" and not trimmed.startswith(("# Task:", "# Milestone:")):
                return trimmed or None
            return None
    return None


def say_from_audit_value(value: object) -> str | None:
    """Return a structured ``say`` field without treating free-form reasoning as output."""
    if isinstance(value, dict):
        say = value.get("say")
        return say if isinstance(say, str) and say.strip() else None
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        nested = json.loads(value)
    except json.JSONDecodeError:
        return None
    return say_from_audit_value(nested)


def extract_say_from_audit(response_payload: str | None) -> str | None:
    """Extract structured assistant narrative while excluding thinking parts."""
    if not response_payload:
        return None
    try:
        data = json.loads(response_payload)
    except (json.JSONDecodeError, TypeError):
        logger.info("Skipping malformed audited response during legacy replay")
        return None
    if not isinstance(data, dict):
        return None
    direct = say_from_audit_value(data)
    if direct:
        return direct
    parts = data.get("parts")
    if not isinstance(parts, list):
        return None
    for part in parts:
        if not isinstance(part, dict) or part.get("part_kind") in {"thinking", "reasoning"}:
            continue
        for field in ("args", "arguments", "content"):
            say = say_from_audit_value(part.get(field))
            if say:
                return say
    return None


def reconstruct_session_history(*, scope_document: ScopeDocument | None, research: StoredPlan | None, research_steps: Sequence[object], observations: Sequence[str], testing: StoredPlan | None, outcomes: Sequence[StoredOutcome], findings: Sequence[StoredFinding]) -> list[ModelMessage]:
    """Rebuild model history milestones from persisted session state."""
    messages: list[ModelMessage] = []
    if scope_document is not None:
        messages.append(
            ModelRequest(parts=[UserPromptPart(content=f"# Milestone: Scope Confirmed\n\nAuthorized scope confirmed by operator: {scope_document.name}.\n" + render_scope(scope_document.allowed_entries(), scope_document.default_criticality))])
        )
        messages.append(
            ModelResponse(parts=[TextPart(content="Scope confirmed and authorized. Ready to begin reconnaissance.")])
        )
    if research is not None:
        messages.append(
            ModelRequest(parts=[UserPromptPart(content=f"# Milestone: Research Plan ({research.status})\n\n{research.body_json.get('title', 'Reconnaissance')}\nObjective: {research.body_json.get('objective', '')}")])
        )
        messages.append(
            ModelResponse(parts=[TextPart(content=f"Research plan created with {len(research_steps)} steps.")])
        )
        if observations:
            messages.append(
                ModelRequest(parts=[UserPromptPart(content=f"# Milestone: Reconnaissance Observations ({len(observations)} steps executed)\n\n" + "\n\n".join(observations))])
            )
            messages.append(
                ModelResponse(parts=[TextPart(content="Reconnaissance observations collected and analyzed.")])
            )
    if testing is not None:
        messages.append(
            ModelRequest(parts=[UserPromptPart(content=f"# Milestone: Testing Plan ({testing.status})\n\n{testing.body_json.get('title', 'Testing Plan')}\nObjective: {testing.body_json.get('objective', '')}")])
        )
        messages.append(
            ModelResponse(parts=[TextPart(content="Testing plan committed to WSTG framework matrix.")])
        )
        recorded_outcomes = [row for row in outcomes if row.status != "pending"]
        if recorded_outcomes or findings:
            outcomes_str = "\n".join(f"- {row.test_ref}: {row.status} — {row.notes or ''}" for row in recorded_outcomes)
            findings_str = "\n".join(f"- [{str(finding.severity).upper()}] {finding.title} ({finding.target})" for finding in findings)
            outcome_counts = Counter(row.status for row in outcomes)
            summary_text = f"# Milestone: Testing Progress\n\n{format_test_outcomes(outcome_counts, len(outcomes))}\n\nRecorded outcomes:\n{outcomes_str}\n\nConfirmed Findings ({len(findings)}):\n{findings_str}"
            messages.append(ModelRequest(parts=[UserPromptPart(content=summary_text)]))
            messages.append(ModelResponse(parts=[TextPart(content="Testing progress and confirmed findings registered.")]))
    return messages
