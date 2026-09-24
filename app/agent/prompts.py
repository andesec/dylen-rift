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


def _build_executor_system() -> str:
    """Compose a stable executor prefix; expose skill bodies only on request."""
    return f"{SYSTEM_PROMPT}\n\n{load_prompt('executor')}"


@lru_cache(maxsize=None)
def matching_skill_material(test_ref: str) -> str:
    """Find and return material for any registered domain skill targeting this test.

    Matches by exact test reference (e.g. 'WSTG-INPV-05') or category (e.g. 'WSTG-INPV').
    Excludes planning meta-skills so only domain testing packs are matched.
    """
    registry = _skill_registry()
    matched_parts: list[str] = []
    category = test_ref.rsplit("-", 1)[0] if "-" in test_ref else ""
    for skill in registry.list():
        if skill.name in ("research-planning", "test-planning"):
            continue
        meta = skill.metadata or {}
        refs = meta.get("refs") or meta.get("wstg_refs") or []
        if isinstance(refs, str):
            refs = [refs]
        if test_ref in refs or (category and category in refs):
            material = skill_material(skill.name)
            if material:
                matched_parts.append(f"# Domain Skill Guidance — {skill.name}\n\n{material}")
    return "\n\n".join(matched_parts)


def skill_catalog_material() -> str:
    """Expose skill names and descriptions; the executor loads bodies on demand."""
    catalog = _skill_registry().catalog()
    if not catalog:
        return "Available methodology skills: none."
    return "Available methodology skills (load one with read_skill when useful):\n" + "\n".join(
        f"- {name}: {description}" for name, description in catalog.items()
    )


def _build_unified_system() -> str:
    """Compose base system prompt + universal pentester craft as the single stable prefix."""
    parts = [SYSTEM_PROMPT]
    try:
        craft = _skill_registry().read_resource("test-planning", "references/pentester-craft.md")
        if craft:
            parts.append(f"# Universal Pentesting Craft & Discipline\n\n{craft}")
    except Exception:
        logger.warning("Pentester craft reference unavailable; prompt will omit it")
    return "\n\n".join(parts)


SYSTEM_PROMPT = load_prompt("system")
UNIFIED_SYSTEM_PROMPT = _build_unified_system()
RESEARCH_PLAN_SYSTEM = UNIFIED_SYSTEM_PROMPT
TEST_PLAN_SYSTEM = UNIFIED_SYSTEM_PROMPT
EXECUTOR_SYSTEM = _build_executor_system()
ONBOARDING_SYSTEM = UNIFIED_SYSTEM_PROMPT
DISCUSS_SYSTEM = SYSTEM_PROMPT + "\n\n" + load_prompt("discuss")



def render_scope(entries: Sequence[ScopeEntry], default_criticality: str) -> str:
    """Render authorized targets for a prompt."""
    lines = [f"- {entry.kind}: {entry.value} (criticality {entry.criticality})" for entry in entries if not entry.excluded]
    body = "\n".join(lines) or "(none)"
    return f"Authorized scope (default criticality {default_criticality}):\n{body}"


def render_research_observations(observations: Sequence[str]) -> str:
    """Render research observations for the test planner and executor."""
    if not observations:
        return "No research observations were collected."
    return "Research observations:\n" + "\n\n".join(observations)
