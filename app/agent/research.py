"""Research planner: produces a concrete, non-destructive reconnaissance plan."""

from __future__ import annotations

from collections.abc import Sequence

from pydantic_ai import Agent
from pydantic_ai.settings import ModelSettings

from app.agent.deps import AgentDeps, build_agent
from app.agent.prompts import RESEARCH_PLAN_SYSTEM, render_scope
from app.agent.schemas import ResearchPlan
from app.agent.streaming import ThinkingSink, run_agent_streamed
from app.security.scope import ScopeEntry


def build_research_agent(model_id: str, api_key: str) -> Agent:
    """Build the research-planner agent."""
    return build_agent(model_id, api_key, RESEARCH_PLAN_SYSTEM, ResearchPlan)


def research_prompt(entries: Sequence[ScopeEntry], default_criticality: str, guidance: str | None = None) -> str:
    """Build the user prompt asking for a research plan."""
    prompt = (
        f"{render_scope(entries, default_criticality)}\n\n"
        "Produce a research plan of concrete shell steps. The first step must verify the primary target is "
        "reachable. Keep steps short and non-destructive."
    )
    if guidance:
        prompt += f"\n\nOperator guidance and requirements:\n{guidance}"
    return prompt


async def generate_research_plan(*, agent: Agent, deps: AgentDeps, settings: ModelSettings, entries: Sequence[ScopeEntry], default_criticality: str, guidance: str | None = None, thinking: ThinkingSink | None = None) -> tuple[ResearchPlan, object]:
    """Run the research planner, streaming reasoning, and return the plan plus usage."""
    result = await run_agent_streamed(
        agent,
        research_prompt(entries, default_criticality, guidance),
        deps=deps,
        settings=settings,
        thinking=thinking,
    )
    return result.output, result.usage
