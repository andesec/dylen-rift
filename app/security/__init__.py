"""Security subsystem: redaction, destructive ceiling, targets, scope, permissions."""

from __future__ import annotations

from app.security.destructive import DestructiveVerdict, classify
from app.security.permissions import PermissionEngine, PermissionRuleSpec, PermissionVerdict
from app.security.redaction import REDACTED, redact, redact_headers
from app.security.scope import HardDenyPattern, ScopeDecision, ScopeEntry, ScopeGate
from app.security.targets import (
    TargetAnalysis,
    analyze_command,
    classify_target,
    primary_tool,
    strip_host_port,
)

__all__ = [
    "HardDenyPattern",
    "PermissionEngine",
    "PermissionRuleSpec",
    "PermissionVerdict",
    "REDACTED",
    "ScopeDecision",
    "ScopeEntry",
    "ScopeGate",
    "TargetAnalysis",
    "DestructiveVerdict",
    "analyze_command",
    "classify",
    "classify_target",
    "primary_tool",
    "redact",
    "redact_headers",
    "strip_host_port",
]
