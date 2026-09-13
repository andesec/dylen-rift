"""Onboarding concierge: an LLM conversation that gathers the engagement scope.

The model talks the operator through name, operator, authorized targets,
exclusions, and optional rate limit, and returns its running understanding as a
:class:`ScopeDraft` each turn. The harness validates the draft into a real
:class:`ScopeDocument`; nothing is invented and the typed authorization gate
still applies before anything is persisted.
"""

from __future__ import annotations

import re

from pydantic_ai import Agent

from app.agent.deps import build_agent
from app.agent.prompts import ONBOARDING_SYSTEM
from app.agent.schemas import OnboardingTurn, ScopeDraft
from app.engagement.models import ScopeDocument, ScopeTarget
from app.engagement.onboarding import system_user
from app.exceptions import EngagementError


def build_onboarding_agent(model_id: str, api_key: str) -> Agent:
    """Build the onboarding concierge agent (no dependencies needed)."""
    return build_agent(model_id, api_key, ONBOARDING_SYSTEM, OnboardingTurn, deps_type=type(None))


def draft_to_document(draft: ScopeDraft) -> ScopeDocument:
    """Validate a captured draft into a scope document, or explain what's missing."""
    if not draft.targets:
        raise EngagementError("I still need at least one in-scope target.")
    name = (draft.name or "").strip()
    if not name:
        target_val = draft.targets[0].value
        clean = re.sub(r"[^a-zA-Z0-9_-]", "-", target_val).strip("-") or "engagement"
        name = clean[:32]
    operator = (draft.operator or "").strip() or system_user()
    try:
        targets = [_to_target(target) for target in draft.targets]
        excluded = [_to_target(target) for target in draft.excluded]
    except ValueError as exc:
        raise EngagementError(f"That scope entry is not valid: {exc}") from exc
    return ScopeDocument(
        name=name,
        operator=operator,
        default_criticality=draft.default_criticality or "medium",
        rate_limit_rps=draft.rate_limit_rps,
        targets=targets,
        excluded=excluded,
    )


def _to_target(target) -> ScopeTarget:
    return ScopeTarget(kind=target.kind, value=target.value, criticality=target.criticality, note=target.note)
