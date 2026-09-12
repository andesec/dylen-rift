"""Modal screens for command-driven pickers.

Only commands open a modal (e.g. ``/resume``); ordinary flow choices are inline
in the transcript via :func:`app.ui.choice.select_option`.
"""

from __future__ import annotations

from collections.abc import Sequence

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container
from textual.screen import ModalScreen
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option


class ListPickerScreen(ModalScreen[str | None]):
    """A scrollable list of labelled options; dismisses with the chosen key."""

    BINDINGS = [Binding("escape", "dismiss_none", "Cancel", show=False)]

    def __init__(self, title: str, options: Sequence[tuple[str, str]]) -> None:
        super().__init__()
        self._title = title
        self._options = list(options)

    def compose(self) -> ComposeResult:
        with Container(id="list-dialog"):
            yield Static(self._title, id="list-title")
            yield OptionList(*[Option(label, id=key) for key, label in self._options], id="list-options")

    def on_mount(self) -> None:
        options = self.query_one("#list-options", OptionList)
        options.focus()
        if options.option_count:
            options.highlighted = 0

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.dismiss(event.option.id)

    def action_dismiss_none(self) -> None:
        self.dismiss(None)
