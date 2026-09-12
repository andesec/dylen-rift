"""Test planner: turns research observations into concrete testing steps."""

from __future__ import annotations

from collections.abc import Sequence

from pydantic_ai import Agent
from pydantic_ai.settings import ModelSettings

from app.agent.deps import AgentDeps, build_agent
from app.agent.prompts import TEST_PLAN_SYSTEM, render_research_observations, render_scope
from app.agent.schemas import TestingPlan
from app.agent.streaming import ThinkingSink, run_agent_streamed
from app.security.scope import ScopeEntry


def build_test_agent(model_id: str, api_key: str) -> Agent:
    """Build the test-planner agent."""
    return build_agent(model_id, api_key, TEST_PLAN_SYSTEM, TestingPlan)


def testing_prompt(entries: Sequence[ScopeEntry], default_criticality: str, observations: Sequence[str], guidance: str | None = None) -> str:
    """Build the user prompt asking for a testing plan grounded in research."""
    prompt = (
        f"{render_scope(entries, default_criticality)}\n\n"
        f"{render_research_observations(observations)}\n\n"
        "Write the testing plan document that commits this engagement to executing the OWASP WSTG v4.2 "
        "document in full, tier by tier (critical, high, medium, low). Do not enumerate tests, "
        "vulnerabilities, or commands: the framework document is the work list. Frame the objective, "
        "background, method, assumptions, exclusions, and references."
    )
    if guidance:
        prompt += f"\n\nOperator guidance and requirements:\n{guidance}"
    return prompt


async def generate_testing_plan(*, agent: Agent, deps: AgentDeps, settings: ModelSettings, entries: Sequence[ScopeEntry], default_criticality: str, observations: Sequence[str], guidance: str | None = None, thinking: ThinkingSink | None = None) -> tuple[TestingPlan, object]:
    """Run the test planner, streaming reasoning, and return the plan plus usage."""
    result = await run_agent_streamed(
        agent,
        testing_prompt(entries, default_criticality, observations, guidance),
        deps=deps,
        settings=settings,
        thinking=thinking,
    )
    return result.output, result.usage
