"""Test planner: turns research observations into concrete testing steps."""

from __future__ import annotations

from collections.abc import Sequence

from pydantic_ai.messages import ModelMessage
from pydantic_ai.settings import ModelSettings

from app.agent.deps import AgentDeps, build_agent
from app.agent.prompts import (
    TEST_PLAN_SYSTEM,
    load_prompt,
    render_research_observations,
    render_scope,
    skill_material,
)
from app.agent.schemas import TestingPlan
from app.agent.streaming import ThinkingSink, run_agent_streamed
from app.security.scope import ScopeEntry


def build_test_agent(model_id: str, api_key: str) -> Agent:
    """Build the test-planner agent."""
    return build_agent(model_id, api_key, TEST_PLAN_SYSTEM, TestingPlan)


def testing_prompt(entries: Sequence[ScopeEntry], default_criticality: str, observations: Sequence[str], guidance: str | None = None) -> str:
    """Build the user prompt asking for a testing plan grounded in research."""
    parts = [
        f"# Task: Comprehensive Framework Testing Planning\n\n{load_prompt('test_planner')}",
    ]
    material = skill_material("test-planning")
    if material:
        parts.append(f"# Methodology — test-planning\n\n{material}")
    parts.append(render_scope(entries, default_criticality))
    parts.append(render_research_observations(observations))
    parts.append(
        "Write the testing plan document that commits this engagement to executing the OWASP WSTG v4.2 "
        "document in full, tier by tier (critical, high, medium, low). Do not enumerate tests, "
        "vulnerabilities, or commands: the framework document is the work list. Frame the objective, "
        "background, method, assumptions, exclusions, and references."
    )
    if guidance:
        parts.append(f"User guidance and requirements:\n{guidance}")
    return "\n\n".join(parts)


async def generate_testing_plan(
    *,
    agent: Agent,
    deps: AgentDeps,
    settings: ModelSettings,
    entries: Sequence[ScopeEntry],
    default_criticality: str,
    observations: Sequence[str],
    guidance: str | None = None,
    message_history: list[ModelMessage] | None = None,
    thinking: ThinkingSink | None = None,
) -> tuple[TestingPlan, object, list[ModelMessage]]:
    """Run the test planner, streaming reasoning, and return the plan, usage, and updated messages."""
    result = await run_agent_streamed(
        agent,
        testing_prompt(entries, default_criticality, observations, guidance),
        deps=deps,
        settings=settings,
        message_history=message_history,
        thinking=thinking,
    )
    return result.output, result.usage, result.all_messages()

