"""UI boundary between the engagement flow and the terminal presentation.

The flow (``app/flow.py``) knows nothing about Textual; it only calls this
protocol. ``write`` is synchronous so agent and executor code can emit output
immediately; interactive methods are async.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class UI(Protocol):
    """Presentation surface used by the engagement flow."""

    def write(self, content: Any) -> None:
        """Append a Rich renderable or plain text to the transcript."""

    def write_markdown(self, text: str) -> None:
        """Append assistant text rendered as Markdown."""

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

    async def ask(self, prompt: str, *, default: str | None = None, placeholder: str | None = None) -> str:
        """Read one line of text from the composer."""

    async def select_list(self, title: str, options: Sequence[tuple[str, str]]) -> str | None:
        """Show a scrollable modal list and return the chosen key, or None."""

    async def edit_text(self, initial: str, suffix: str) -> str:
        """Open ``initial`` in ``$EDITOR`` and return the edited text."""
