"""Textual terminal UI for dylen-pt.

Layout follows the current agent-CLI pattern (Claude Code, Codex, Gemini CLI):
a title bar, a scrollback transcript, a working indicator, a single-line status
bar, a bordered composer with slash-command suggestions, and a hint line. The
engagement flow runs in a worker and talks only to the :class:`~app.ui.base.UI`
boundary, so the presentation stays responsive while the agent works.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shlex
import subprocess
import tempfile
from pathlib import Path

from rich.panel import Panel
from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.widgets import RichLog, Static

from app import __version__
from app.flow import COMMAND_SUMMARY, COMMANDS, EngagementFlow
from app.startup import Runtime
from app.ui import palette
from app.ui.composer import Composer
from app.ui.screens import ChoiceScreen
from app.ui.theme import DYLEN_THEME

logger = logging.getLogger(__name__)

SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
HINT_IDLE = "enter  send   ·   shift/alt+enter or ctrl+j  newline   ·   ctrl+v  paste   ·   /  commands   ·   ctrl+c  quit"


class DylenApp(App[None]):
    """The dylen-pt console."""

    CSS = """
    Screen { layout: vertical; background: $background; color: $foreground; }

    #topbar { height: 1; background: $panel; color: $foreground; padding: 0 1; }
    #transcript { height: 1fr; padding: 0 1; background: $background; scrollbar-size-vertical: 1; }
    #activity { height: 1; color: $accent; padding: 0 1; }
    #status { height: 1; background: $surface; color: $foreground; padding: 0 1; text-overflow: ellipsis; }
    #suggestions { height: auto; max-height: 8; padding: 0 2; background: $background; }
    #composer { height: 3; margin: 0 1; padding: 0 1; border: tall $accent; background: $surface; color: $foreground; }
    #composer:disabled { border: tall $panel; }
    #hint { height: 1; color: $foreground; padding: 0 1; text-overflow: ellipsis; }

    ChoiceScreen { align: center middle; background: $background; }
    #choice-dialog {
        width: 64;
        height: auto;
        max-height: 80%;
        border: round $accent;
        background: $panel;
        padding: 1 2;
    }
    #choice-question { padding-bottom: 1; }
    #choice-options { height: auto; }
    #choice-options Button { width: 100%; margin-bottom: 1; }
    """

    BINDINGS = [
        Binding("ctrl+c", "request_quit", "Quit", show=False, priority=True),
        Binding("ctrl+q", "request_quit", "Quit", show=False),
    ]

    def __init__(self, runtime: Runtime) -> None:
        super().__init__()
        self.runtime = runtime
        self._pending: asyncio.Future[str] | None = None
        self._prompt: str | None = None
        self._error_count = 0
        self._status: dict[str, str] = {}
        self._activity: str | None = None
        self._spinner_timer = None
        self._frame = 0
        self._topbar: Static | None = None
        self._transcript: RichLog | None = None
        self._activity_widget: Static | None = None
        self._status_widget: Static | None = None
        self._suggestions_widget: Static | None = None
        self._suggestions: list[str] = []
        self._composer: Composer | None = None
        self._hint: Static | None = None

    # -- composition ---------------------------------------------------------

    def compose(self) -> ComposeResult:
        yield Static("", id="topbar")
        yield RichLog(id="transcript", wrap=True, highlight=False, markup=False, auto_scroll=True)
        yield Static("", id="activity")
        yield Static("", id="status")
        yield Static("", id="suggestions")
        yield Composer(placeholder="Type /help for commands", id="composer")
        yield Static("", id="hint")

    def on_mount(self) -> None:
        self._topbar = self.query_one("#topbar", Static)
        self._transcript = self.query_one("#transcript", RichLog)
        self._activity_widget = self.query_one("#activity", Static)
        self._status_widget = self.query_one("#status", Static)
        self._suggestions_widget = self.query_one("#suggestions", Static)
        self._composer = self.query_one("#composer", Composer)
        self._hint = self.query_one("#hint", Static)
        self._suggestions_widget.display = False
        self.register_theme(DYLEN_THEME)
        self.theme = "dylen"
        self._detach_console_handlers()
        self._composer.disabled = True
        self._render_topbar()
        self._render_status()
        self._render_hint()
        self._write_intro()
        self.run_worker(self._run_flow(), exclusive=True, name="flow")

    # -- UI protocol ---------------------------------------------------------

    def write(self, content: object) -> None:
        """Append a Rich renderable or text to the transcript."""
        if self._transcript is not None:
            self._transcript.write(content)

    def activity(self, message: str | None) -> None:
        """Show or clear the spinner with a short message."""
        self._activity = message
        if message is None:
            if self._spinner_timer is not None:
                self._spinner_timer.stop()
                self._spinner_timer = None
            if self._activity_widget is not None:
                self._activity_widget.update("")
            return
        if self._spinner_timer is None:
            self._spinner_timer = self.set_interval(0.12, self._tick_spinner)
        self._tick_spinner()

    def set_status(self, **fields: str) -> None:
        """Update named status fields and re-render the status bars."""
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
        composer.placeholder = placeholder or prompt or "Type a message"
        composer.disabled = False
        composer.focus()
        self._prompt = prompt or None
        self._render_hint()
        try:
            return await self._pending
        finally:
            composer.disabled = True
            self._pending = None
            self._prompt = None
            self._render_hint()

    async def choose(self, question: str, options, *, default: str | None = None) -> str:
        """Show a modal choice and return the selected key (never hangs on error)."""
        try:
            return await self.push_screen_wait(ChoiceScreen(question, options, default=default))
        except Exception:
            logger.exception("Choice dialog failed")
            return default if default is not None else options[0][0]

    async def approve_action(self, *, command: str, purpose: str, target: str | None, reason: str) -> str:
        """Show the action and ask how to proceed."""
        body = Text()
        body.append(f"{purpose}\n")
        if target:
            body.append(f"target  {target}\n", style=palette.DIM)
        body.append(f"$ {command}\n", style="bold")
        body.append(f"reason  {reason}", style=palette.DIM)
        self.write(Panel(body, title="Action needs approval", border_style=palette.ACCENT))
        return await self.choose(
            "Run this action?",
            [("once", "Allow once"), ("engagement", "Allow for this engagement"), ("deny", "Deny")],
            default="deny",
        )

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
        body = Text()
        body.append("Authorized pentest console\n", style="bold")
        body.append(f"model {self.runtime.config.default_model}", style=palette.DIM)
        body.append("  ·  ", style=palette.DIM)
        body.append(f"session {self.runtime.session_id[:12]}", style=palette.DIM)
        body.append("\nM1 · shell actions · scope · permissions · evidence · coverage · audit", style=palette.DIM)
        self.write(Panel(body, title=f"dylen-pt {__version__}", border_style=palette.ACCENT))

    def _render_topbar(self) -> None:
        if self._topbar is None:
            return
        line = Text()
        line.append(f"dylen-pt {__version__}", style="bold")
        line.append(f"  ·  {self._status.get('model', self.runtime.config.default_model)}", style=palette.DIM)
        if "thinking" in self._status:
            line.append(f"  ·  {self._status['thinking']}", style=palette.DIM)
        if "phase" in self._status:
            line.append(f"  ·  {self._status['phase']}", style=palette.DIM)
        self._topbar.update(line)

    def _render_status(self) -> None:
        if self._status_widget is None:
            return
        parts = [self._status[key] for key in ("permissions", "coverage", "usage") if key in self._status]
        self._status_widget.update("   ·   ".join(parts) if parts else "starting…")

    def _render_hint(self) -> None:
        if self._hint is not None:
            self._hint.update(self._prompt or HINT_IDLE)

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
            self._render_hint()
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
            lines.append(command, style=palette.ACCENT if index == 0 else palette.DIM)
            lines.append(f"  {COMMAND_SUMMARY.get(command, '')}", style=palette.DIM)
            lines.append("\n")
        widget.update(lines)
        widget.display = True

    def action_request_quit(self) -> None:
        self.exit()

    async def _run_flow(self) -> None:
        flow = EngagementFlow(self.runtime, self)
        try:
            await flow.run()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Engagement flow failed")
            self.notify("Something went wrong; see the session log.", severity="error")
        finally:
            self.exit()

    def _handle_exception(self, error: Exception) -> None:
        """Last-resort handler: never crash the app on an unhandled exception.

        Textual's default prints a traceback and exits. Instead we log, surface a
        friendly error, and keep the session alive; after repeated failures we
        exit cleanly rather than spin.
        """
        self._error_count += 1
        logger.error("Unhandled exception in UI", exc_info=error)
        try:
            self.write(Text(f"  handled an internal error ({type(error).__name__}); the session is still running.", style=palette.ERROR))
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
