"""Discuss agent: conversational guidance, strategic Q&A, and instruction routing."""

from __future__ import annotations

from collections.abc import Sequence

from pydantic_ai import Agent

from app.agent.deps import build_agent
from app.agent.prompts import DISCUSS_SYSTEM, load_prompt, render_research_observations, render_scope
from app.agent.schemas import DiscussTurnOutput, UnifiedTurn
from app.security.scope import ScopeEntry


def build_discuss_agent(model_id: str, api_key: str) -> Agent:
    """Build the conversational security lead agent."""
    return build_agent(model_id, api_key, DISCUSS_SYSTEM, DiscussTurnOutput, deps_type=type(None))


def build_workspace_file_review_agent(model_id: str, api_key: str) -> Agent:
    """Build a discussion agent that only explains saved engagement files."""
    return build_agent(model_id, api_key, DISCUSS_SYSTEM + "\n\n" + load_prompt("script_review"), DiscussTurnOutput, deps_type=type(None))


def build_unified_agent(model_id: str, api_key: str) -> Agent:
    """Build the unified turn agent covering both discuss and agent outputs."""
    return build_agent(model_id, api_key, DISCUSS_SYSTEM, UnifiedTurn, deps_type=type(None))


def render_discuss_context(
    *,
    entries: Sequence[ScopeEntry],
    default_criticality: str,
    phase: str,
    observations: Sequence[str] | None = None,
    findings_count: int = 0,
    tests_summary: str | None = None,
    investigation_state: dict | None = None,
    experience: str = "professional",
) -> str:
    """Render full running engagement context for the discussion agent."""
    parts = [
        render_scope(entries, default_criticality),
        f"Active engagement phase: {phase}",
        f"Experience: {experience}",
    ]
    if investigation_state:
        parts.append(f"Current investigation state: {investigation_state}")
    if findings_count:
        parts.append(f"Confirmed findings so far: {findings_count}")
    if tests_summary:
        parts.append(f"Framework test status: {tests_summary}")
    if observations:
        parts.append(render_research_observations(observations))
    return "\n\n".join(parts)
