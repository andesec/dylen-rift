"""UI boundary between the engagement flow and the Desktop presentation.

The flow (``app/flow.py``) talks only to this protocol. ``write`` is synchronous
so agent and executor code can emit output immediately; interactive methods are async.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class LiveStreamController(Protocol):
    """Controls a live streaming command output widget."""

    def append_chunk(self, text: str) -> None:
        """Append streamed stdout/stderr text chunks to the live box."""

    def finish(self, status: str, exit_code: int | None = None, duration_ms: int | None = None) -> None:
        """Finalize the command execution box with its final status."""


@runtime_checkable
class PlanAccordionController(Protocol):
    """Controls a collapsible plan accordion in the Discuss panel."""

    def collapse(self, title: str | None = None) -> None:
        """Collapse the plan accordion with an optional updated title."""

    def expand(self, title: str | None = None) -> None:
        """Expand the plan accordion with an optional updated title."""


@runtime_checkable
class UI(Protocol):
    """Desktop presentation surface used by the engagement flow."""

    def write(self, content: str, *, target: str = "discuss") -> None:
        """Append plain text or Markdown to a panel (default: discuss)."""

    def emit(self, event_type: str, data: dict[str, Any], *, persist: bool = True) -> None:
        """Emit one structured Desktop event."""

    def write_markdown(self, text: str, *, target: str = "discuss") -> None:
        """Append assistant text rendered as Markdown to a panel (default: discuss)."""

    def write_user_message(self, text: str) -> None:
        """Append an operator message with user directionality."""

    def write_agent(self, content: str) -> None:
        """Append plain text directly to the agent panel."""

    def write_observation(self, observation: Any, *, replayed: bool = False) -> None:
        """Present one action result with its status and saved output."""

    def write_step_result(self, *, ordinal: int, title: str, status: str, summary: str, action_id: int | None) -> None:
        """Present a concise plan step result linked to its action when supported."""

    def show_approval_context(
        self, *, purpose: str, target: str | None, command: str, verdict: str,
        config_path: str | None = None, config_version: str | None = None,
        required_change: str | None = None, expected_effect: str | None = None,
    ) -> Any:
        """Present the same approval decision data on this UI surface."""

    def clear_approval_context(self, card: Any) -> None:
        """Remove a completed approval decision from this UI surface."""

    def write_discuss(self, content: str) -> None:
        """Append plain text directly to the discuss panel."""

    def clear(self, target: str = "all") -> None:
        """Clear messages from agent, discuss, or all panels."""

    def set_split_mode(self, enabled: bool) -> None:
        """Toggle between single-panel (discuss only) and dual-panel split mode."""

    def set_composer_enabled(self, enabled: bool) -> None:
        """Enable or disable the bottom composer during pending approvals."""

    def set_panel_split(self, agent_percent: int) -> None:
        """Set the width percentage of the agent panel (10 to 90)."""

    def begin_thinking(self) -> None:
        """Start a new reasoning block above the next output."""

    def append_thinking(self, text: str) -> None:
        """Append a reasoning delta to the active block."""

    def end_thinking(self) -> None:
        """Close the active reasoning block."""

    def activity(self, message: str | None) -> None:
        """Show (or clear) the working indicator with a short message."""

    def set_status(self, **fields: str) -> None:
        """Update named status fields (phase, model, permissions, coverage...)."""

    def start_live_command(self, command: str) -> LiveStreamController:
        """Mount a live streaming output box in the agent panel and return its controller."""

    def mount_collapsible_plan(self, title: str, markdown_text: str) -> PlanAccordionController:
        """Mount an expandable plan accordion in the discuss panel and return its controller."""

    def update_plan_progress(self, *, phase: str, total_steps: int, steps_data: Sequence[dict[str, Any]]) -> None:
        """Update the fixed collapsible progress tracker in the discuss panel."""

    def replay_transcript(self, session_id: str, action_commands: dict[int, str] | None = None) -> set[str]:
        """Replay ordered user-facing events and return the emitted event types."""

    async def ask(
        self, prompt: str, *, default: str | None = None, placeholder: str | None = None,
        secret: bool = False,
    ) -> str:
        """Read one line of text from the composer."""

    async def ask_choice(
        self,
        question: str,
        options: Sequence[tuple[str, str]],
        *,
        default: str | None = None,
        command_handler: Any = None,
    ) -> str:
        """Present an interactive inline choice and return the selected key."""

    async def request_trusted_action_decision(self, *, command: str, purpose: str, target: str | None, reason: str, subject_digest: str, decision_type: str, required_change: str | None = None) -> str:
        """Request one native decision for an exact action or configuration change."""

    async def request_trusted_policy_decision(self, *, title: str, message: str, current_fingerprint: str, proposed: dict[str, Any]) -> str:
        """Request one native decision for an exact engagement policy write."""

    async def select_list(self, title: str, options: Sequence[tuple[str, str]]) -> str | None:
        """Show a scrollable modal list and return the chosen key, or None."""

    async def edit_text(self, initial: str, suffix: str) -> str:
        """Open ``initial`` in ``$EDITOR`` and return the edited text."""

    def is_pause_requested(self) -> bool:
        """Return True if a user requested pausing the running execution pass."""

    def request_pause(self) -> None:
        """Signal that the running execution pass should pause gracefully."""

    def clear_pause_request(self) -> None:
        """Clear any pending pause signal."""

    def is_stop_requested(self) -> bool:
        """Return True if a user requested stopping and aborting the running execution pass."""

    def request_stop(self) -> None:
        """Signal that the running execution pass should stop and abort."""

    def clear_stop_request(self) -> None:
        """Clear any pending stop signal."""

    def set_execution_state(self, state: str) -> None:
        """Update the execution state: 'idle' (hidden), 'running' (pause/stop), or 'paused' (resume/stop)."""
