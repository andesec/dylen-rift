"""Skill pack errors.

These carry diagnostic context for logs. Callers in the UI layer must translate
them into generic, user-facing messages and never surface raw exception text.
"""

from __future__ import annotations


class SkillError(Exception):
    """Base class for all skill subsystem errors."""


class SkillValidationError(SkillError):
    """A skill file is malformed or violates the Agent Skills standard."""


class SkillNotFoundError(SkillError):
    """A requested skill or skill resource does not exist."""
