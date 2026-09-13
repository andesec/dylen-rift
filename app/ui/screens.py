"""Modal screens for command-driven pickers.

Only commands open a modal (e.g. ``/resume``); ordinary flow choices are inline
in the transcript via :func:`app.ui.choice.select_option`.
"""

from __future__ import annotations

from collections.abc import Sequence

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option


class ListPickerScreen(ModalScreen[str | None]):
    """A sleek, searchable command palette for selecting options."""

    BINDINGS = [
        Binding("escape", "dismiss_none", "Cancel", show=False),
        Binding("up", "nav_up", "Up", show=False),
        Binding("down", "nav_down", "Down", show=False),
    ]

    def __init__(self, title: str, options: Sequence[tuple[str, str]]) -> None:
        super().__init__()
        self._title = title
        self._options = list(options)
        self._filtered = list(options)

    def compose(self) -> ComposeResult:
        with Container(id="list-dialog"):
            yield Static(self._title, id="list-title")
            if len(self._options) > 3:
                yield Input(placeholder="Type to filter…", id="list-filter")
            yield OptionList(*self._build_options(self._options), id="list-options")
            yield Static("↑↓ navigate  ·  ↵ select  ·  esc cancel", id="list-hints")

    def on_mount(self) -> None:
        filter_input = self.query("#list-filter")
        if filter_input:
            filter_input.first().focus()
        else:
            options = self.query_one("#list-options", OptionList)
            options.focus()
        self._highlight_first()

    def _build_options(self, items: Sequence[tuple[str, str]]) -> list[Option]:
        return [Option(Text(label), id=key) for key, label in items]

    def _highlight_first(self) -> None:
        options = self.query_one("#list-options", OptionList)
        if options.option_count:
            options.highlighted = 0

    def on_input_changed(self, event: Input.Changed) -> None:
        query = event.value.strip().lower()
        if not query:
            self._filtered = list(self._options)
        else:
            self._filtered = [item for item in self._options if query in item[0].lower() or query in item[1].lower()]
        options = self.query_one("#list-options", OptionList)
        options.clear_options()
        for key, label in self._filtered:
            options.add_option(Option(Text(label), id=key))
        self._highlight_first()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        options = self.query_one("#list-options", OptionList)
        if options.highlighted is not None and 0 <= options.highlighted < len(self._filtered):
            self.dismiss(self._filtered[options.highlighted][0])
        elif self._filtered:
            self.dismiss(self._filtered[0][0])
        else:
            self.dismiss(None)

    def action_nav_up(self) -> None:
        options = self.query_one("#list-options", OptionList)
        if options.highlighted is not None and options.highlighted > 0:
            options.highlighted -= 1

    def action_nav_down(self) -> None:
        options = self.query_one("#list-options", OptionList)
        if options.highlighted is not None and options.highlighted < options.option_count - 1:
            options.highlighted += 1

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        if event.option_index is not None and 0 <= event.option_index < len(self._filtered):
            self.dismiss(self._filtered[event.option_index][0])
        elif event.option and event.option.id:
            self.dismiss(event.option.id)
        else:
            self.dismiss(None)

    def action_dismiss_none(self) -> None:
        self.dismiss(None)
