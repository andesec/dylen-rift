"""Textual terminal UI for Dylen Pentesting Tool.

Layout follows the current agent-CLI pattern (Claude Code, Codex, Gemini CLI):
a slim title bar, a scrollable transcript, a working indicator, slash-command
suggestions above a bordered composer, and one dim status footer. Reasoning
streams into a dim, collapsible block above each assistant message, and assistant
text is rendered as Markdown. The engagement flow runs in a worker and talks only
to the :class:`~app.ui.base.UI` boundary, so the presentation stays responsive
while the agent works.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shlex
import subprocess
import tempfile
from dataclasses import replace
from pathlib import Path

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.widgets import Collapsible, Markdown, Static

from app import PRODUCT_NAME, __version__
from app.config import history_path
from app.flow import COMMAND_SUMMARY, COMMANDS, EngagementFlow, ResumeRequest
from app.startup import Runtime
from app.storage.blobs import BlobStore
from app.ui import palette
from app.ui.composer import Composer
from app.ui.screens import ListPickerScreen
from app.ui.theme import DYLEN_THEME

logger = logging.getLogger(__name__)

SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
PLACEHOLDER = "Type a message, or / for commands"
STATUS_FIELDS = ("model", "phase", "permissions", "coverage", "usage")


class DylenApp(App[None]):
    """The Dylen Pentesting Tool console."""

    CSS = """
    Screen { layout: vertical; background: $background; color: $foreground; }

    #topbar { height: 1; color: $foreground; padding: 0 1; text-overflow: ellipsis; }
    #transcript { height: 1fr; padding: 0 1; background: $background; scrollbar-size-vertical: 1; }
    #activity { height: 1; color: $accent; padding: 0 1; }
    #suggestions { height: auto; max-height: 8; margin: 0 1; padding: 0 2; background: $surface; }
    #composer { height: 3; margin: 0 1; padding: 0 1; border: round $accent; background: $background; color: $foreground; }
    #composer:disabled { border: round $panel; }
    #status { height: 1; color: #565f89; padding: 0 1; text-overflow: ellipsis; }

    .entry { height: auto; }
    .assistant { height: auto; margin: 0 0 1 0; }
    .thinking { height: auto; margin: 0 0 1 0; }
    .thinking-body { height: auto; color: #565f89; padding: 0 0 0 1; }

    ListPickerScreen { align: center middle; background: $background; }
    #list-dialog { width: 90%; height: 80%; border: round $accent; background: $panel; padding: 1 2; }
    #list-title { padding-bottom: 1; }
    #list-options { height: 1fr; background: $panel; }
    """

    BINDINGS = [
        Binding("ctrl+c", "request_quit", "Quit", show=False, priority=True),
        Binding("ctrl+q", "request_quit", "Quit", show=False),
        Binding("pageup", "scroll_transcript_up", "Scroll up", show=False, priority=True),
        Binding("pagedown", "scroll_transcript_down", "Scroll down", show=False, priority=True),
    ]

    def __init__(self, runtime: Runtime) -> None:
        super().__init__()
        self.runtime = runtime
        self._pending: asyncio.Future[str] | None = None
        self._error_count = 0
        self._status: dict[str, str] = {}
        self._activity: str | None = None
        self._spinner_timer = None
        self._frame = 0
        self._topbar: Static | None = None
        self._transcript: VerticalScroll | None = None
        self._activity_widget: Static | None = None
        self._status_widget: Static | None = None
        self._suggestions_widget: Static | None = None
        self._suggestions: list[str] = []
        self._composer: Composer | None = None
        self._thinking_body: Static | None = None
        self._thinking_buffer = ""
        self._scroll_pending = False

    # -- composition ---------------------------------------------------------

    def compose(self) -> ComposeResult:
        yield Static("", id="topbar")
        yield VerticalScroll(id="transcript")
        yield Static("", id="activity")
        yield Static("", id="suggestions")
        yield Composer(placeholder=PLACEHOLDER, id="composer", history_path=history_path())
        yield Static("", id="status")

    def on_mount(self) -> None:
        self._topbar = self.query_one("#topbar", Static)
        self._transcript = self.query_one("#transcript", VerticalScroll)
        self._activity_widget = self.query_one("#activity", Static)
        self._suggestions_widget = self.query_one("#suggestions", Static)
        self._composer = self.query_one("#composer", Composer)
        self._status_widget = self.query_one("#status", Static)
        self._suggestions_widget.display = False
        self._activity_widget.display = False
        self.register_theme(DYLEN_THEME)
        self.theme = "dylen"
        self._detach_console_handlers()
        self._composer.disabled = True
        self._render_topbar()
        self._render_status()
        self._write_intro()
        self.run_worker(self._run_flow(), exclusive=True, name="flow")

    # -- UI protocol ---------------------------------------------------------

    def write(self, content: object) -> None:
        """Append a Rich renderable or text to the transcript."""
        if self._transcript is None:
            return
        self._transcript.mount(Static(content, markup=False, classes="entry"))
        self._scroll_end()

    def write_markdown(self, text: str) -> None:
        """Append assistant text rendered as Markdown."""
        if self._transcript is None:
            return
        self._transcript.mount(Markdown(text, classes="assistant"))
        self._scroll_end()

    def begin_thinking(self) -> None:
        """Start a collapsible reasoning block above the next output."""
        if self._transcript is None:
            return
        body = Static("", markup=False, classes="thinking-body")
        self._thinking_body = body
        self._thinking_buffer = ""
        self._transcript.mount(Collapsible(body, title="Thinking", collapsed=False, classes="thinking"))
        self._scroll_end()

    def append_thinking(self, text: str) -> None:
        """Append a reasoning delta to the active block."""
        if self._thinking_body is None:
            self.begin_thinking()
        self._thinking_buffer += text
        if self._thinking_body is not None:
            self._thinking_body.update(self._thinking_buffer)
        self._scroll_end()

    def end_thinking(self) -> None:
        """Close the active reasoning block."""
        self._thinking_body = None
        self._thinking_buffer = ""

    def _scroll_end(self) -> None:
        """Follow the newest entry unless the operator has scrolled up."""
        if self._scroll_pending or self._transcript is None:
            return
        # Capture intent before the new entry grows the scroll range, otherwise
        # the offset can never equal the larger max and we would never follow.
        if self._transcript.scroll_offset.y < self._transcript.max_scroll_y - 2:
            return
        self._scroll_pending = True

        def _run() -> None:
            self._scroll_pending = False
            if self._transcript is not None:
                self._transcript.scroll_end(animate=False)

        self.call_after_refresh(_run)

    def activity(self, message: str | None) -> None:
        """Show or clear the spinner with a short message."""
        self._activity = message
        if message is None:
            if self._spinner_timer is not None:
                self._spinner_timer.stop()
                self._spinner_timer = None
            if self._activity_widget is not None:
                self._activity_widget.update("")
                self._activity_widget.display = False
            return
        if self._activity_widget is not None:
            self._activity_widget.display = True
        if self._spinner_timer is None:
            self._spinner_timer = self.set_interval(0.12, self._tick_spinner)
        self._tick_spinner()

    def set_status(self, **fields: str) -> None:
        """Update named status fields and re-render the footer."""
        self._status.update({key: value for key, value in fields.items() if value is not None})
        self._render_topbar()
        self._render_status()

    async def ask(self, prompt: str, *, default: str | None = None, placeholder: str | None = None) -> str:
        """Read composed text from the composer (multi-line allowed)."""
        composer = self._composer
        if composer is None:
            return default or ""
        self._pending = asyncio.get_running_loop().create_future()
        composer.load_text(default or "")
        composer.action_cursor_line_end()
        composer.placeholder = placeholder or prompt or PLACEHOLDER
        composer.disabled = False
        composer.focus()
        try:
            value = await self._pending
        finally:
            composer.disabled = True
            self._pending = None
        if value.strip():
            self.write(Text.assemble(("❯ ", palette.ACCENT), (value, palette.FOREGROUND)))
        return value

    async def select_list(self, title: str, options) -> str | None:
        """Show a scrollable modal list and return the chosen key, or None."""
        try:
            return await self.push_screen_wait(ListPickerScreen(title, options))
        except Exception:
            logger.exception("List picker failed")
            return None

    async def edit_text(self, initial: str, suffix: str) -> str:
        """Open text in ``$EDITOR`` with the app suspended, then return it."""
        editor = os.environ.get("EDITOR") or os.environ.get("VISUAL") or "vi"
        with tempfile.NamedTemporaryFile("w", suffix=suffix, delete=False, encoding="utf-8") as handle:
            handle.write(initial)
            path = Path(handle.name)
        try:
            with self.suspend():
                subprocess.run([*shlex.split(editor), str(path)], check=False)
            return path.read_text(encoding="utf-8")
        finally:
            path.unlink(missing_ok=True)

    # -- rendering -----------------------------------------------------------

    def _write_intro(self) -> None:
        """Welcome the operator and say what happens next."""
        self.write(Text.assemble(("✻ ", palette.ACCENT), (f"Welcome to {PRODUCT_NAME}", "bold")))
        self.write(Text("  Authorized, plan-first security testing in your terminal.", style=palette.DIM))
        self.write(Text("  Next: a short conversation sets up the engagement scope — the target", style=palette.DIM))
        self.write(Text("  and the operator. You then approve a research plan and a testing plan", style=palette.DIM))
        self.write(Text("  before anything runs.", style=palette.DIM))
        self.write(Text("  Type /help for commands; any other reply goes to me.", style=palette.DIM))

    def _render_topbar(self) -> None:
        if self._topbar is None:
            return
        line = Text()
        line.append(PRODUCT_NAME, style="bold")
        line.append(f"  v{__version__}", style=palette.DIM)
        self._topbar.update(line)

    def _render_status(self) -> None:
        if self._status_widget is None:
            return
        parts = [self._status[key] for key in STATUS_FIELDS if key in self._status]
        self._status_widget.update("  ·  ".join(parts))

    def _tick_spinner(self) -> None:
        if self._activity_widget is None:
            return
        self._frame = (self._frame + 1) % len(SPINNER)
        self._activity_widget.update(f"{SPINNER[self._frame]} {self._activity or ''}")

    # -- behaviour -----------------------------------------------------------

    def on_composer_submitted(self, event: Composer.Submitted) -> None:
        try:
            text = event.value.strip()
            token = text.split()[0] if text else ""
            # Enter accepts a completion when the text is only a command prefix.
            if self._suggestions and text.startswith("/") and token not in COMMANDS and " " not in text:
                self._complete_first()
                return
            if self._pending is not None and not self._pending.done():
                self._pending.set_result(text)
        except Exception:
            logger.exception("Composer submit handler failed")

    def on_composer_edited(self, event: Composer.Edited) -> None:
        try:
            self._update_suggestions(event.value)
        except Exception:
            logger.exception("Composer edit handler failed")

    def on_composer_complete(self, event: Composer.Complete) -> None:
        try:
            self._complete_first()
        except Exception:
            logger.exception("Composer completion handler failed")

    def _complete_first(self) -> None:
        """Replace the composer text with the top slash-command match."""
        if not self._suggestions or self._composer is None:
            return
        self._composer.load_text(self._suggestions[0] + " ")
        self._composer.action_cursor_line_end()

    def _update_suggestions(self, text: str) -> None:
        """Show live slash-command completion for a single-word '/' input."""
        widget = self._suggestions_widget
        if widget is None:
            return
        if not text.startswith("/") or "\n" in text or " " in text:
            self._suggestions = []
            widget.display = False
            return
        token = text.strip()
        matches = [command for command in COMMANDS if command.startswith(token)]
        self._suggestions = matches
        if not matches:
            widget.display = False
            return
        lines = Text()
        for index, command in enumerate(matches[:8]):
            if index:
                lines.append("\n")
            lines.append(command, style=f"bold {palette.ACCENT}" if index == 0 else palette.FOREGROUND)
            summary = COMMAND_SUMMARY.get(command, "")
            if summary:
                lines.append(f"  {summary}", style=palette.DIM)
        widget.update(lines)
        widget.display = True

    def action_request_quit(self) -> None:
        self.exit()

    def action_scroll_transcript_up(self) -> None:
        """Scroll the transcript up one page."""
        if self._transcript is not None:
            self._transcript.scroll_page_up(animate=False)

    def action_scroll_transcript_down(self) -> None:
        """Scroll the transcript down one page."""
        if self._transcript is not None:
            self._transcript.scroll_page_down(animate=False)

    async def _run_flow(self) -> None:
        """Run the flow, rebinding the runtime whenever a resume is requested."""
        try:
            while True:
                flow = EngagementFlow(self.runtime, self)
                try:
                    await flow.run()
                    break
                except ResumeRequest as request:
                    self._switch_session(request.session_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Engagement flow failed")
            self.notify("Something went wrong; see the session log.", severity="error")
        finally:
            self.exit()

    def _switch_session(self, session_id: str) -> None:
        """Rebind the runtime to a resumed session and clear stale status."""
        self.runtime = replace(self.runtime, session_id=session_id, blobs=BlobStore(session_id))
        self._status = {}
        self._render_status()
        self.write(Text(f"Resuming session {session_id}…", style=palette.ACCENT))

    def _handle_exception(self, error: Exception) -> None:
        """Last-resort handler: never crash the app on an unhandled exception.

        Textual's default prints a traceback and exits. Instead we log, surface a
        friendly error, and keep the session alive; after repeated failures we
        exit cleanly rather than spin.
        """
        self._error_count += 1
        logger.error("Unhandled exception in UI", exc_info=error)
        try:
            self.write(Text("  An internal error occurred; the session is still running.", style=palette.ERROR))
        except Exception:
            pass
        try:
            self.notify("Something went wrong, but the session is still running.", severity="error", timeout=8)
        except Exception:
            pass
        if self._error_count >= 5:
            logger.error("Too many unhandled exceptions; exiting cleanly")
            self.exit(return_code=1)

    def _detach_console_handlers(self) -> None:
        """Send logs to the session file only, so nothing corrupts the TUI."""
        root = logging.getLogger()
        for handler in list(root.handlers):
            if isinstance(handler, logging.StreamHandler) and not isinstance(handler, logging.FileHandler):
                root.removeHandler(handler)
