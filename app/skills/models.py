"""Pydantic models for skill packs following the Agent Skills standard.

A skill is a directory containing a ``SKILL.md`` file with YAML frontmatter.
Only ``name`` and ``description`` are required; ``license``, ``allowed-tools``,
and ``metadata`` are optional. The directory name must match ``name``.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MAX_NAME_LENGTH = 64
MAX_DESCRIPTION_LENGTH = 1024
_NAME_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class SkillMetadata(BaseModel):
    """Validated frontmatter plus on-disk location for a single skill."""

    model_config = ConfigDict(frozen=True, populate_by_name=True)

    name: str
    description: str
    license: str | None = None
    allowed_tools: list[str] | None = Field(default=None, alias="allowed-tools")
    metadata: dict[str, Any] = Field(default_factory=dict)
    directory: Path
    skill_file: Path

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        """Enforce the standard's lowercase-hyphen name format and length."""
        if len(value) > MAX_NAME_LENGTH:
            raise ValueError(f"name exceeds {MAX_NAME_LENGTH} characters")
        if not _NAME_PATTERN.match(value):
            raise ValueError("name must be lowercase alphanumeric words separated by single hyphens")
        return value

    @field_validator("description")
    @classmethod
    def _validate_description(cls, value: str) -> str:
        """Require a non-empty, bounded description for prompt cataloging."""
        value = value.strip()
        if not value:
            raise ValueError("description must not be empty")
        if len(value) > MAX_DESCRIPTION_LENGTH:
            raise ValueError(f"description exceeds {MAX_DESCRIPTION_LENGTH} characters")
        return value

    @field_validator("allowed_tools", mode="before")
    @classmethod
    def _coerce_allowed_tools(cls, value: Any) -> Any:
        """Accept the standard's space-separated string form for allowed-tools."""
        if isinstance(value, str):
            return value.split()
        return value

    @model_validator(mode="after")
    def _name_matches_directory(self) -> SkillMetadata:
        """Require the skill name to match its containing directory name."""
        if self.directory.name != self.name:
            raise ValueError(f"name '{self.name}' must match directory name '{self.directory.name}'")
        return self


class Skill(BaseModel):
    """A fully loaded skill: validated metadata, body, and bundled resources."""

    model_config = ConfigDict(frozen=True)

    metadata: SkillMetadata
    body: str
    resources: list[str] = Field(default_factory=list)

    @property
    def name(self) -> str:
        """Return the skill name."""
        return self.metadata.name

    @property
    def description(self) -> str:
        """Return the skill description."""
        return self.metadata.description
