"""Tool layer: raw shell execution and the gated action dispatcher."""

from __future__ import annotations

from app.tools.dispatch import ActionDispatcher, Approver, Observation
from app.tools.shell import CommandResult, run_shell

__all__ = ["ActionDispatcher", "Approver", "CommandResult", "Observation", "run_shell"]
