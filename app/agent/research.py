"""Research planner: produces a concrete, non-destructive reconnaissance plan."""

from __future__ import annotations

from collections.abc import Sequence

from pydantic_ai.messages import ModelMessage
from pydantic_ai.settings import ModelSettings

from app.agent.deps import AgentDeps, build_agent
from app.agent.prompts import RESEARCH_PLAN_SYSTEM, load_prompt, render_scope, skill_material
from app.agent.schemas import ResearchPlan
from app.agent.streaming import ThinkingSink, run_agent_streamed
from app.security.scope import ScopeEntry


def build_research_agent(model_id: str, api_key: str) -> Agent:
    """Build the research-planner agent."""
    return build_agent(model_id, api_key, RESEARCH_PLAN_SYSTEM, ResearchPlan)


def research_prompt(entries: Sequence[ScopeEntry], default_criticality: str, guidance: str | None = None) -> str:
    """Build the user prompt asking for a research plan."""
    parts = [
        f"# Task: Reconnaissance & Topography Research Planning\n\n{load_prompt('research_planner')}",
    ]
    material = skill_material("research-planning")
    if material:
        parts.append(f"# Methodology — research-planning\n\n{material}")
    parts.append(render_scope(entries, default_criticality))
    parts.append(
        "Produce a concise research plan. The first typed HTTP step must verify that the authorized URL is reachable. "
        "Keep later steps conditional on what that response actually reveals."
    )
    if guidance:
        parts.append(f"User guidance and requirements:\n{guidance}")
    return "\n\n".join(parts)


async def generate_research_plan(
    *,
    agent: Agent,
    deps: AgentDeps,
    settings: ModelSettings,
    entries: Sequence[ScopeEntry],
    default_criticality: str,
    guidance: str | None = None,
    message_history: list[ModelMessage] | None = None,
    thinking: ThinkingSink | None = None,
) -> tuple[ResearchPlan, object, list[ModelMessage]]:
    """Run the research planner, streaming reasoning, and return the plan, usage, and updated messages."""
    result = await run_agent_streamed(
        agent,
        research_prompt(entries, default_criticality, guidance),
        deps=deps,
        settings=settings,
        message_history=message_history,
        thinking=thinking,
    )
    return result.output, result.usage, result.all_messages()
