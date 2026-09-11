"""Agent dependency object and structured-output agent construction.

Three agents (research planner, test planner, executor) share one
:class:`AgentDeps`. Structured output is requested explicitly with
``NativeOutput`` when the model profile supports a JSON schema, otherwise with
``PromptedOutput``; ``ToolOutput`` is never used, so the model is never asked to
call functions.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic_ai import Agent
from pydantic_ai.output import NativeOutput, PromptedOutput

from app.config import AppConfig
from app.engagement.models import Engagement
from app.providers.factory import create_model
from app.security.permissions import PermissionEngine
from app.security.scope import ScopeGate
from app.storage.repositories import Repositories


@dataclass
class AgentDeps:
    """Everything the agent layer needs for one engagement session."""

    engagement: Engagement
    session_id: str
    scope_gate: ScopeGate
    permission_engine: PermissionEngine
    repositories: Repositories
    config: AppConfig


def output_spec(model: Any, output_cls: type) -> NativeOutput | PromptedOutput:
    """Choose native or prompted structured output from the model profile."""
    profile = getattr(model, "profile", None) or {}
    if isinstance(profile, dict) and profile.get("supports_json_schema_output"):
        return NativeOutput(output_cls)
    return PromptedOutput(output_cls)


def build_agent(model_id: str, api_key: str, system_prompt: str, output_cls: type, deps_type: type = AgentDeps) -> Agent:
    """Build a structured-output-only agent for a given output model."""
    model = create_model(model_id, api_key=api_key)
    return Agent(model, output_type=output_spec(model, output_cls), system_prompt=system_prompt, deps_type=deps_type)


async def record_usage(repositories: Repositories, session_id: str, usage: object) -> None:
    """Persist one run's token/cache usage totals."""
    await repositories.usage.add(
        session_id=session_id,
        requests=int(getattr(usage, "requests", 0)),
        input_tokens=int(getattr(usage, "input_tokens", 0)),
        output_tokens=int(getattr(usage, "output_tokens", 0)),
        cache_read_tokens=int(getattr(usage, "cache_read_tokens", 0)),
        cache_write_tokens=int(getattr(usage, "cache_write_tokens", 0)),
    )
