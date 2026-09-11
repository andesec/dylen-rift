"""Prompt loading and context rendering.

Prompt text lives in Markdown files under ``app/prompts/`` (a repo rule — see
AGENTS.md); this module only loads and composes it. The shared base prompt
(``system.md``) is kept identical across roles so the provider can cache the
prefix, and each role prompt is appended to it.

Do not inline prompt prose in Python. Add or edit a ``.md`` file instead.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path

from app.agent.schemas import ResearchPlan, TestingPlan
from app.exceptions import PromptError
from app.security.scope import ScopeEntry
from app.skills import discover_skills

logger = logging.getLogger(__name__)

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"


@lru_cache(maxsize=None)
def load_prompt(name: str) -> str:
    """Read a prompt Markdown file by stem, failing loudly if missing/empty."""
    path = PROMPTS_DIR / f"{name}.md"
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise PromptError(f"Prompt file is missing: {path.name}") from exc
    if not text:
        raise PromptError(f"Prompt file is empty: {path.name}")
    return text


@lru_cache(maxsize=1)
def _skill_registry():
    """Discover skill packs once (user packs take precedence over bundled)."""
    return discover_skills()


@lru_cache(maxsize=None)
def skill_body(name: str) -> str:
    """Return a bundled/user skill's body, or "" if it is unavailable."""
    try:
        return _skill_registry().load(name).body
    except Exception:
        logger.warning("Methodology skill '%s' unavailable; prompt will omit it", name)
        return ""


@lru_cache(maxsize=None)
def skill_material(name: str) -> str:
    """Return a skill's body plus its bundled reference files.

    The harness selects the methodology skill each role needs and loads its
    material on demand (progressive disclosure): the body is the method, and the
    references are the checklists/cookbooks the model has no tool to read.
    """
    try:
        registry = _skill_registry()
        skill = registry.load(name)
    except Exception:
        logger.warning("Methodology skill '%s' unavailable; prompt will omit it", name)
        return ""
    parts = [skill.body]
    for resource in skill.resources:
        try:
            parts.append(registry.read_resource(name, resource))
        except Exception:
            logger.warning("Skill '%s' resource '%s' unreadable", name, resource)
    return "\n\n".join(part for part in parts if part.strip())


def _compose(role: str, skill: str) -> str:
    """Compose base + role prompt + optional methodology skill material."""
    parts = [SYSTEM_PROMPT, load_prompt(role)]
    material = skill_material(skill)
    if material:
        parts.append(f"# Methodology — {skill}\n\n{material}")
    return "\n\n".join(parts)


SYSTEM_PROMPT = load_prompt("system")
RESEARCH_PLAN_SYSTEM = _compose("research_planner", "research-planning")
TEST_PLAN_SYSTEM = _compose("test_planner", "test-planning")
EXECUTOR_SYSTEM = f"{SYSTEM_PROMPT}\n\n{load_prompt('executor')}"
ONBOARDING_SYSTEM = f"{SYSTEM_PROMPT}\n\n{load_prompt('onboarding')}"


def render_scope(entries: Sequence[ScopeEntry], default_criticality: str) -> str:
    """Render authorized targets for a prompt."""
    lines = [f"- {entry.kind}: {entry.value} (criticality {entry.criticality})" for entry in entries if not entry.excluded]
    body = "\n".join(lines) or "(none)"
    return f"Authorized scope (default criticality {default_criticality}):\n{body}"


def render_research_plan(plan: ResearchPlan) -> str:
    """Render a research plan as readable text."""
    lines = [f"Summary: {plan.summary}", ""]
    for step in sorted(plan.steps, key=lambda item: item.ordinal):
        target = f" [{step.target}]" if step.target else ""
        lines.append(f"{step.ordinal}. {step.title}{target} — {step.purpose}")
        lines.append(f"   $ {step.command}")
    return "\n".join(lines)


def render_testing_plan(plan: TestingPlan) -> str:
    """Render a testing plan as readable text."""
    lines = [f"Summary: {plan.summary}", ""]
    for step in sorted(plan.steps, key=lambda item: item.ordinal):
        target = f" [{step.target}]" if step.target else ""
        lines.append(f"{step.ordinal}. {step.title}{target} — {step.purpose}")
        lines.append(f"   $ {step.command}")
    return "\n".join(lines)


def render_research_observations(observations: Sequence[str]) -> str:
    """Render research observations for the test planner and executor."""
    if not observations:
        return "No research observations were collected."
    return "Research observations:\n" + "\n\n".join(observations)
