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


def testing_prompt(entries: Sequence[ScopeEntry], default_criticality: str, observations: Sequence[str], guidance: str | None = None, test_catalog: Sequence[tuple[str, str, str]] = ()) -> str:
    """Build the user prompt asking for a testing plan grounded in research."""
    parts = [
        f"# Task: Comprehensive Framework Testing Planning\n\n{load_prompt('test_planner')}",
    ]
    material = skill_material("test-planning")
    if material:
        parts.append(f"# Methodology — test-planning\n\n{material}")
    parts.append(render_scope(entries, default_criticality))
    parts.append(render_research_observations(observations))
    if test_catalog:
        catalog_text = "\n".join(f"- {ref}: {title} — {objective}" for ref, title, objective in test_catalog)
        parts.append("Available framework tests (priority_refs may use only these exact references):\n" + catalog_text[:40_000])
    parts.append(
        "Write the testing plan document that commits this engagement to resolving every applicable test "
        "in the selected framework tiers. Do not treat framework order as the investigation order and do "
        "not omit tests. Use the observed application map and operator direction to choose a short list "
        "of priority_refs from the supplied catalog; these refs only order work and never reduce coverage. "
        "State a few application-specific open questions as application_hypotheses, clearly separating "
        "observed facts from unverified hypotheses. Describe how the executor will map normal workflows "
        "and then follow evidence, while retaining honest per-surface and per-identity coverage."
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
    test_catalog: Sequence[tuple[str, str, str]] = (),
) -> tuple[TestingPlan, object, list[ModelMessage]]:
    """Run the test planner, streaming reasoning, and return the plan, usage, and updated messages."""
    result = await run_agent_streamed(
        agent,
        testing_prompt(entries, default_criticality, observations, guidance, test_catalog),
        deps=deps,
        settings=settings,
        message_history=message_history,
        thinking=thinking,
    )
    return result.output, result.usage, result.all_messages()
