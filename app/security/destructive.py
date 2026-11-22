"""Non-overridable destructive-action classifier.

Two tiers: ``deny`` (never run, regardless of permission preset) and ``ask``
(always gated, never silently allowed). Everything else is ``safe``.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from typing import Literal

DestructiveLevel = Literal["safe", "ask", "deny"]

_SAFE = "safe"
_ASK = "ask"
_DENY = "deny"

# Patterns that must never run, whatever the permission preset.
_DENY_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\brm\s+.*\s/(\s|$|[;&|]|\*)"), "recursive delete of the filesystem root"),
    (re.compile(r"\bmkfs(\.[a-z0-9]+)?\b"), "filesystem format"),
    (re.compile(r"\bdd\b[^\n]*\bof=/dev/"), "raw write to a block device"),
    (re.compile(r":\(\)\s*\{.*\|.*&\s*\}\s*;\s*:"), "fork bomb"),
    (re.compile(r"\b(shutdown|reboot|poweroff|halt)\b"), "host power control"),
    (re.compile(r"\binit\s+[06]\b"), "host runlevel change"),
    (re.compile(r">\s*/dev/[sh]d[a-z]"), "raw write to a block device"),
    (re.compile(r"\bchmod\s+(-[a-zA-Z]+\s+)*777\s+/\s*($|[;&|])"), "world-writable root"),
]

# Patterns that are legitimate tools but need explicit human confirmation.
_ASK_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"\b(rm|rmdir|unlink|shred|srm|wipe|truncate)\b"),
    re.compile(r"\bfind\b.*\s-delete\b"),
    re.compile(r"\brsync\b.*\s--delete\b"),
    re.compile(r"\b(mv|chmod|chown|chgrp)\b"),
    re.compile(r"\bdd\b"),
    re.compile(r"\b(kill|pkill|killall)\b"),
    re.compile(r"\b(iptables|nft|ufw|firewall-cmd)\b"),
    re.compile(r"\b(systemctl|service|launchctl)\b"),
    re.compile(r"\b(apt|apt-get|yum|dnf|pacman|brew|pip|pip3|npm)\s+(install|remove|uninstall|purge|upgrade)\b"),
    re.compile(r"\b(mount|umount|fdisk|parted)\b"),
    re.compile(r"\|\s*(sh|bash|zsh)\b"),
]


@dataclass(frozen=True)
class DestructiveVerdict:
    """Result of classifying one command string."""

    level: DestructiveLevel
    reason: str

    @property
    def is_denied(self) -> bool:
        """Return True when the action may never run."""
        return self.level == "deny"


def _tokens(command: str) -> list[str]:
    """Best-effort tokenization; fall back to the raw string on a parse error."""
    try:
        return shlex.split(command, posix=True)
    except ValueError:
        return command.split()


def classify(command: str) -> DestructiveVerdict:
    """Classify a shell command into safe/ask/deny.

    Deny wins over ask, and both are evaluated against the raw command so
    chained and piped forms are still caught.
    """
    if not command or not command.strip():
        return DestructiveVerdict(level=_SAFE, reason="empty command")

    for pattern, reason in _DENY_PATTERNS:
        if pattern.search(command):
            return DestructiveVerdict(level=_DENY, reason=reason)

    for pattern in _ASK_PATTERNS:
        if pattern.search(command):
            return DestructiveVerdict(level=_ASK, reason="command can modify local state")

    tokens = _tokens(command)
    tool = tokens[0] if tokens else ""
    return DestructiveVerdict(level=_SAFE, reason=f"local tool '{tool}' is non-destructive")
