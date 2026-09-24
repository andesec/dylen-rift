"""Permission engine: ``ask`` / ``auto`` / ``configured`` presets.

ScopeGate always runs first; this engine only decides whether an already
in-scope, non-hard-denied action runs, prompts, or is blocked. Destructive
actions are always gated regardless of preset, and "always allow" writes a
per-engagement rule.
"""

from __future__ import annotations

import fnmatch
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel

from app.security.destructive import DestructiveLevel

Preset = Literal["ask", "auto", "configured"]
Effect = Literal["allow", "deny"]
PermissionDecisionLiteral = Literal["allow", "deny", "ask"]


class PermissionRuleSpec(BaseModel):
    """An allow/deny rule scoped to one engagement."""

    tool: str
    pattern: str
    effect: Effect
    id: int | None = None
    source: str = "user"


@dataclass(frozen=True)
class PermissionVerdict:
    """The engine's verdict for one action."""

    decision: PermissionDecisionLiteral
    source: str
    reason: str
    matched_rule_id: int | None = None


class PermissionEngine:
    """Resolve a permission preset plus per-engagement rules into a verdict."""

    def __init__(self, preset: Preset, rules: Sequence[PermissionRuleSpec] = ()) -> None:
        if preset not in ("ask", "auto", "configured"):
            raise ValueError(f"unknown permission preset: {preset}")
        self._preset = preset
        self._rules = list(rules)

    @property
    def preset(self) -> Preset:
        """Return the active preset."""
        return self._preset

    @property
    def rules(self) -> list[PermissionRuleSpec]:
        """Return a copy of the active rules."""
        return list(self._rules)

    def add_rule(self, rule: PermissionRuleSpec) -> None:
        """Add a rule to the active permission rules in memory."""
        self._rules.append(rule)

    def resolve(
        self,
        *,
        tool: str | None,
        command: str,
        destructive_level: DestructiveLevel,
        scope_allowed: bool,
        automatic_discovery: bool = False,
    ) -> PermissionVerdict:
        """Return allow/deny/ask for one action."""
        if destructive_level == "deny":
            return PermissionVerdict("deny", "destructive", "action is on the non-overridable destructive deny list")

        if destructive_level == "ask":
            if self._preset == "auto":
                return PermissionVerdict("deny", "destructive", "destructive actions are denied under the auto preset")
            return PermissionVerdict("ask", "destructive", "destructive action requires explicit approval")

        if not scope_allowed:
            return PermissionVerdict("deny", "scope", "action target is outside the authorized scope")

        matched = self._match_rule(tool, command)
        if matched is not None:
            if matched.effect == "allow":
                return PermissionVerdict("ask", "rule", f"legacy allow rule requires individual review: {matched.tool} {matched.pattern}", matched.id)
            return PermissionVerdict("deny", "rule", f"deny rule matched: {matched.tool} {matched.pattern}", matched.id)

        if self._preset == "auto":
            if automatic_discovery:
                return PermissionVerdict("allow", "policy", "bounded DNS lookup permitted by the engagement policy")
            return PermissionVerdict("ask", "preset", "general shell commands require individual review; automatic discovery permits bounded HTTP reads and approved-host DNS lookups")

        if self._preset == "ask":
            return PermissionVerdict("ask", "preset", "ask preset requires approval for every action")

        return PermissionVerdict("ask", "preset", "no configured rule matched; approval required")

    def _match_rule(self, tool: str | None, command: str) -> PermissionRuleSpec | None:
        """Return the first rule matching the tool and command, if any."""
        for rule in self._rules:
            tool_ok = rule.tool in {"", "*"} or (tool is not None and fnmatch.fnmatch(tool, rule.tool))
            pattern_ok = (
                rule.pattern in {"", "*"}
                or fnmatch.fnmatch(command, rule.pattern)
                or command.startswith(rule.pattern.rstrip("*").strip())
            )
            if tool_ok and pattern_ok:
                return rule
        return None
