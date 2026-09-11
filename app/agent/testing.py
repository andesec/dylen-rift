"""Test planner: turns research observations into concrete testing steps."""

from __future__ import annotations

from collections.abc import Sequence

from pydantic_ai import Agent
from pydantic_ai.settings import ModelSettings

from app.agent.deps import AgentDeps, build_agent
from app.agent.prompts import TEST_PLAN_SYSTEM, render_research_observations, render_scope
from app.agent.schemas import TestingPlan
from app.security.scope import ScopeEntry


def build_test_agent(model_id: str, api_key: str) -> Agent:
    """Build the test-planner agent."""
    return build_agent(model_id, api_key, TEST_PLAN_SYSTEM, TestingPlan)


def testing_prompt(entries: Sequence[ScopeEntry], default_criticality: str, observations: Sequence[str]) -> str:
    """Build the user prompt asking for a testing plan grounded in research."""
    return (
        f"{render_scope(entries, default_criticality)}\n\n"
        f"{render_research_observations(observations)}\n\n"
        "Produce a testing plan of concrete shell steps that confirm likely web weaknesses and produce evidence. "
        "Prefer authentication and injection checks; keep steps non-destructive."
    )


async def generate_testing_plan(
    *,
    agent: Agent,
    deps: AgentDeps,
    settings: ModelSettings,
    entries: Sequence[ScopeEntry],
    default_criticality: str,
    observations: Sequence[str],
) -> tuple[TestingPlan, object]:
    """Run the test planner and return the plan plus usage."""
    result = await agent.run(
        testing_prompt(entries, default_criticality, observations), deps=deps, model_settings=settings
    )
    return result.output, result.usage
