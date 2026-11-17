"""Domain exceptions shared across the app.

Internal logs may carry the original context; user-facing messages built from
these must stay generic and never include secrets or raw provider tracebacks.
"""

from __future__ import annotations


class DylenError(Exception):
    """Base class for expected, user-recoverable application errors."""


class ConfigError(DylenError):
    """Raised when configuration is missing or invalid (fail-closed)."""


class UnknownModelError(DylenError):
    """Raised when a model id or alias is not in the provider catalog."""


class UnsupportedFamilyError(DylenError):
    """Raised when a model family has no thinking-params mapping yet."""


class DatabaseUnavailableError(DylenError):
    """Raised when Postgres cannot be reached or migrated (M1 requires it)."""


class RuntimeSetupError(DylenError):
    """Raised with recovery guidance when the controlled runtime cannot start."""


class ScopeDeniedError(DylenError):
    """Raised when a target or action is denied by ScopeGate."""


class DestructiveActionError(DylenError):
    """Raised when an action is on the non-overridable destructive deny list."""


class PermissionDeniedError(DylenError):
    """Raised when the permission engine denies an action."""


class ManagedRequestError(DylenError):
    """Raised when a script request is blocked, incomplete, or unavailable."""


class EngagementError(DylenError):
    """Raised when an engagement or its scope is missing or invalid."""


class PlanError(DylenError):
    """Raised when a plan cannot be generated, parsed, or approved."""


class PromptError(DylenError):
    """Raised when a prompt Markdown file is missing or empty."""
