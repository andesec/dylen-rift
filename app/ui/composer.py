"""Multi-line composer with submit/newline keys and clipboard paste.

``TextArea`` gives real multi-line editing plus copy/cut/paste (ctrl+c/x/v) and
bracketed paste from the terminal. We override Enter to submit and leave
Shift+Enter / Alt+Enter / Ctrl+J to insert a newline, matching the agent CLIs.
The widget grows with its content up to a cap, then scrolls.
"""

from __future__ import annotations

from textual import events
from textual.message import Message
from textual.widgets import TextArea

NEWLINE_KEYS = {"shift+enter", "alt+enter", "ctrl+j"}
MIN_HEIGHT = 3
MAX_HEIGHT = 10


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

    def __init__(self, **kwargs) -> None:
        super().__init__(soft_wrap=True, show_line_numbers=False, **kwargs)

    async def _on_key(self, event: events.Key) -> None:
        """Enter submits; newline keys insert a line; Tab completes."""
        if event.key == "enter":
            event.stop()
            self.post_message(self.Submitted(self.text.rstrip("\n")))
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
        self.styles.height = max(MIN_HEIGHT, min(lines + 2, MAX_HEIGHT))
