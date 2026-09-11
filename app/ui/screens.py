"""Modal screens: keyboard-first choice dialogs and a short text prompt.

Choices mirror the approval menus in Claude Code/Codex: a small centred dialog,
arrow/enter navigation, plus digit and first-letter shortcuts.
"""

from __future__ import annotations

from collections.abc import Sequence

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Static


class ChoiceScreen(ModalScreen[str]):
    """A modal list of labelled options; dismisses with the chosen key."""

    BINDINGS = [Binding("escape", "dismiss_default", "Cancel", show=False)]

    def __init__(self, question: str, options: Sequence[tuple[str, str]], default: str | None = None) -> None:
        super().__init__()
        self._question = question
        self._options = list(options)
        self._default = default

    def compose(self) -> ComposeResult:
        with Container(id="choice-dialog"):
            yield Static(self._question, id="choice-question")
            with Vertical(id="choice-options"):
                for index, (_, label) in enumerate(self._options):
                    yield Button(label, id=f"choice-{index}")

    def on_mount(self) -> None:
        first = self.query(Button).first()
        if first is not None:
            first.focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        button_id = event.button.id or ""
        try:
            index = int(button_id.rsplit("-", 1)[1])
        except (IndexError, ValueError):
            return
        if 0 <= index < len(self._options):
            self.dismiss(self._options[index][0])

    def on_key(self, event) -> None:
        """Number keys pick directly; arrows/tab move focus."""
        if event.key.isdigit():
            index = int(event.key) - 1
            if 0 <= index < len(self._options):
                event.stop()
                self.dismiss(self._options[index][0])
                return
        if event.key in {"down", "tab"}:
            event.stop()
            self.focus_next()
        elif event.key in {"up", "shift+tab"}:
            event.stop()
            self.focus_previous()

    def action_dismiss_default(self) -> None:
        self.dismiss(self._default)
