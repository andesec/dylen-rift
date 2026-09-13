"""Engagement domain models and scope documents.

Scope files are YAML. The interactive onboarding path produces the same
:class:`ScopeDocument` shape, so both entry points converge on one validated
representation before anything is persisted.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.security.scope import HardDenyPattern, ScopeEntry

ScopeSource = Literal["file", "interactive"]


class ScopeTarget(BaseModel):
    """One target line in a scope document."""

    kind: Literal["domain", "wildcard", "cidr", "ip", "url"]
    value: str
    criticality: str = "medium"
    note: str | None = None

    @field_validator("value")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("target value must not be empty")
        return value.strip()

    def to_entry(self) -> ScopeEntry:
        """Convert to a gate-facing scope entry."""
        return ScopeEntry(kind=self.kind, value=self.value, criticality=self.criticality, note=self.note)


class ScopeDocument(BaseModel):
    """A complete, validated engagement scope."""

    name: str
    operator: str = "user"
    default_criticality: str = "medium"
    rate_limit_rps: float | None = None
    targets: list[ScopeTarget] = Field(default_factory=list)
    excluded: list[ScopeTarget] = Field(default_factory=list)
    hard_deny: list[HardDenyPattern] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("must not be empty")
        return value.strip()

    def allowed_entries(self) -> list[ScopeEntry]:
        """Return non-excluded entries for the gate."""
        return [target.to_entry() for target in self.targets]

    def excluded_entries(self) -> list[ScopeEntry]:
        """Return excluded entries for the gate."""
        return [target.to_entry().model_copy(update={"excluded": True}) for target in self.excluded]


class Engagement(BaseModel):
    """A persisted authorized engagement, as used by the agent layer."""

    id: uuid.UUID
    name: str
    operator: str = "user"
    authorized_at: datetime
    authorization_statement: str
    scope_source: ScopeSource
    scope_file_path: str | None = None
    default_criticality: str = "medium"
    rate_limit_rps: float | None = None
