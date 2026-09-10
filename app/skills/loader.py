"""Discovery and loading of Agent Skills packs.

Skills are discovered from one or more root directories by finding ``SKILL.md``
files. Earlier roots take precedence, so user packs (listed first) override
bundled packs of the same name.

The registry exposes progressive disclosure: ``catalog()`` returns only names
and descriptions for the model prompt, while ``load()`` reads the full body and
``read_resource()`` reads a bundled file on demand.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from app.skills.exceptions import SkillNotFoundError, SkillValidationError
from app.skills.models import Skill, SkillMetadata

SKILL_FILENAME = "SKILL.md"
_FRONTMATTER_PATTERN = re.compile(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", re.DOTALL)


def bundled_skills_dir() -> Path:
    """Return the repo/container path to shipped skill packs."""
    return Path(__file__).resolve().parents[2] / "skills"


def user_skills_dir() -> Path:
    """Return the user drop-in skills directory under the dylen-pt home."""
    return Path.home() / ".dylen-pt" / "skills"


def default_skill_roots() -> list[Path]:
    """Return skill roots in precedence order (user packs before bundled packs)."""
    return [user_skills_dir(), bundled_skills_dir()]


def split_frontmatter(text: str, source: Path) -> tuple[dict[str, Any], str]:
    """Split a SKILL.md into its YAML frontmatter mapping and Markdown body."""
    match = _FRONTMATTER_PATTERN.match(text)
    if match is None:
        raise SkillValidationError(f"{source}: missing YAML frontmatter delimited by '---'")
    try:
        data = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError as exc:
        raise SkillValidationError(f"{source}: invalid YAML frontmatter") from exc
    if not isinstance(data, dict):
        raise SkillValidationError(f"{source}: frontmatter must be a YAML mapping")
    return data, match.group(2).strip()


def _metadata_from_frontmatter(frontmatter: dict[str, Any], skill_file: Path) -> SkillMetadata:
    """Build validated metadata, converting pydantic errors to skill errors."""
    payload: dict[str, Any] = {
        "name": frontmatter.get("name"),
        "description": frontmatter.get("description"),
        "license": frontmatter.get("license"),
        "allowed-tools": frontmatter.get("allowed-tools"),
        "metadata": frontmatter.get("metadata") or {},
        "directory": skill_file.parent,
        "skill_file": skill_file,
    }
    try:
        return SkillMetadata.model_validate(payload)
    except ValidationError as exc:
        raise SkillValidationError(f"{skill_file}: {exc.error_count()} validation error(s)") from exc


def load_metadata(skill_file: Path) -> SkillMetadata:
    """Read and validate the frontmatter of a single SKILL.md file."""
    try:
        text = skill_file.read_text(encoding="utf-8")
    except OSError as exc:
        raise SkillValidationError(f"cannot read skill file: {skill_file}") from exc
    frontmatter, _ = split_frontmatter(text, skill_file)
    return _metadata_from_frontmatter(frontmatter, skill_file)


class SkillRegistry:
    """Discovers and loads skills from a set of root directories."""

    def __init__(self, roots: Sequence[Path] | None = None) -> None:
        self._roots: list[Path] = [Path(root) for root in (roots or default_skill_roots())]
        self._skills: dict[str, SkillMetadata] = {}

    def discover(self) -> list[SkillMetadata]:
        """Scan all roots and register skills, first root winning on name clash."""
        self._skills.clear()
        for root in self._roots:
            if not root.is_dir():
                continue
            for skill_file in sorted(root.glob(f"**/{SKILL_FILENAME}")):
                metadata = load_metadata(skill_file)
                self._skills.setdefault(metadata.name, metadata)
        return self.list()

    def list(self) -> list[SkillMetadata]:
        """Return registered skills sorted by name."""
        return [self._skills[name] for name in sorted(self._skills)]

    def catalog(self) -> dict[str, str]:
        """Return name-to-description pairs for prompt-level discovery."""
        return {name: self._skills[name].description for name in sorted(self._skills)}

    def get(self, name: str) -> SkillMetadata:
        """Return metadata for a skill, raising if it is not registered."""
        try:
            return self._skills[name]
        except KeyError as exc:
            raise SkillNotFoundError(f"unknown skill: {name}") from exc

    def load(self, name: str) -> Skill:
        """Load a skill's full body and resource listing for execution."""
        metadata = self.get(name)
        try:
            text = metadata.skill_file.read_text(encoding="utf-8")
        except OSError as exc:
            raise SkillValidationError(f"cannot read skill file: {metadata.skill_file}") from exc
        _, body = split_frontmatter(text, metadata.skill_file)
        return Skill(metadata=metadata, body=body, resources=self.list_resources(name))

    def list_resources(self, name: str) -> list[str]:
        """List bundled files (excluding SKILL.md) as skill-relative POSIX paths."""
        metadata = self.get(name)
        base = metadata.directory
        resources: list[str] = []
        for path in sorted(base.rglob("*")):
            if path.is_file() and path.name != SKILL_FILENAME:
                resources.append(path.relative_to(base).as_posix())
        return resources

    def read_resource(self, name: str, relative_path: str) -> str:
        """Read a bundled skill resource, refusing paths outside the skill directory."""
        metadata = self.get(name)
        base = metadata.directory.resolve()
        target = (base / relative_path).resolve()
        if not target.is_relative_to(base):
            raise SkillValidationError(f"resource escapes skill directory: {relative_path}")
        if not target.is_file():
            raise SkillNotFoundError(f"skill '{name}' has no resource '{relative_path}'")
        return target.read_text(encoding="utf-8")


def discover_skills(roots: Sequence[Path] | None = None) -> SkillRegistry:
    """Build a registry from the given roots (or the default locations)."""
    registry = SkillRegistry(roots)
    registry.discover()
    return registry
