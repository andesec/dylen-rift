"""Multi-line composer with submit/newline keys, history, and clipboard paste.

``TextArea`` gives real multi-line editing plus copy/cut/paste (ctrl+c/x/v) and
bracketed paste from the terminal. We override Enter to submit and leave
Shift+Enter / Alt+Enter / Ctrl+J to insert a newline, matching the agent CLIs.
Up/Down recall previous submissions while the input is a single line. The widget
grows with its content up to a cap, then scrolls.
"""

from __future__ import annotations

from pathlib import Path

from textual import events
from textual.message import Message
from textual.widgets import TextArea

NEWLINE_KEYS = {"shift+enter", "alt+enter", "ctrl+j"}
MIN_HEIGHT = 1
MAX_HEIGHT = 8
HISTORY_LIMIT = 500


class Composer(TextArea):
    """Multi-line prompt composer."""

    class Submitted(Message):
        """Emitted when the operator submits the composed text."""

        def __init__(self, value: str) -> None:
            self.value = value
            super().__init__()

    class Edited(Message):
        """Emitted as the text changes, for live hints/completion."""

        def __init__(self, value: str) -> None:
            self.value = value
            super().__init__()

    class Complete(Message):
        """Emitted on Tab to accept the current completion."""

    class SuggestionNavigate(Message):
        """Emitted when navigating suggestions with up/down."""

        def __init__(self, direction: str) -> None:
            self.direction = direction
            super().__init__()

    class SuggestionDismiss(Message):
        """Emitted on Esc when suggestions are visible."""

    class ChoiceNavigate(Message):
        """Emitted when navigating inline choices with up/down."""

        def __init__(self, direction: str) -> None:
            self.direction = direction
            super().__init__()

    def __init__(self, *, history_path: Path | None = None, **kwargs) -> None:
        super().__init__(soft_wrap=True, show_line_numbers=False, **kwargs)
        self._history_path = history_path
        self._history = self._load_history()
        self._history_index: int | None = None
        self._draft = ""
        self.has_active_suggestions = False
        self.has_active_choice = False
        self._resize()

    async def _on_key(self, event: events.Key) -> None:
        """Enter submits; Up/Down recall, navigate choices, or navigate suggestions; Tab completes."""
        if self.has_active_suggestions:
            if event.key == "up":
                event.stop()
                self.post_message(self.SuggestionNavigate("up"))
                return
            if event.key == "down":
                event.stop()
                self.post_message(self.SuggestionNavigate("down"))
                return
            if event.key == "escape":
                event.stop()
                self.has_active_suggestions = False
                self.post_message(self.SuggestionDismiss())
                return
            if event.key == "tab":
                event.stop()
                self.post_message(self.Complete())
                return
        if self.has_active_choice:
            if event.key == "up":
                event.stop()
                self.post_message(self.ChoiceNavigate("up"))
                return
            if event.key == "down":
                event.stop()
                self.post_message(self.ChoiceNavigate("down"))
                return
        single_line = "\n" not in self.text
        if event.key == "up" and single_line:
            event.stop()
            self._history_prev()
            return
        if event.key == "down" and single_line and self._history_index is not None:
            event.stop()
            self._history_next()
            return
        if event.key == "enter":
            event.stop()
            value = self.text.rstrip("\n")
            self._remember(value)
            self._history_index = None
            self.post_message(self.Submitted(value))
            return
        if event.key in NEWLINE_KEYS:
            event.stop()
            self.insert("\n")
            self._resize()
            return
        if event.key == "tab":
            event.stop()
            self.post_message(self.Complete())
            return
        await super()._on_key(event)

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        self._resize()
        self.post_message(self.Edited(self.text))

    def _resize(self) -> None:
        """Grow the composer with its content, up to the cap."""
        lines = self.text.count("\n") + 1
        self.styles.height = max(MIN_HEIGHT, min(lines, MAX_HEIGHT))

    # -- history -------------------------------------------------------------

    def _load_history(self) -> list[str]:
        """Load prior submissions from disk, ignoring read errors."""
        if self._history_path is None or not self._history_path.is_file():
            return []
        try:
            lines = self._history_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        return [line for line in lines if line.strip()][-HISTORY_LIMIT:]

    def _remember(self, value: str) -> None:
        """Record a submission in memory and on disk."""
        if not value.strip() or (self._history and self._history[-1] == value):
            return
        self._history.append(value)
        del self._history[:-HISTORY_LIMIT]
        if self._history_path is None:
            return
        try:
            self._history_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self._history_path, "a", encoding="utf-8") as handle:
                handle.write(value + "\n")
        except OSError:
            pass

    def _history_prev(self) -> None:
        """Move to the previous submission, stashing the current draft."""
        if not self._history:
            return
        if self._history_index is None:
            self._draft = self.text
            self._history_index = len(self._history) - 1
        elif self._history_index > 0:
            self._history_index -= 1
        self._show_history(self._history[self._history_index])

    def _history_next(self) -> None:
        """Move forward through history, restoring the draft at the end."""
        if self._history_index is None:
            return
        if self._history_index < len(self._history) - 1:
            self._history_index += 1
            self._show_history(self._history[self._history_index])
            return
        self._history_index = None
        self._show_history(self._draft)

    def _show_history(self, value: str) -> None:
        """Replace the composer text with a history entry and move to the end."""
        self.load_text(value)
        self.action_cursor_line_end()
        self._resize()
