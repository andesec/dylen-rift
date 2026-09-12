"""Textual terminal UI for Dylen Pentesting Tool.

Layout follows the current agent-CLI pattern (Claude Code, Codex, Gemini CLI):
a slim title bar, a scrollable transcript, a working indicator, interactive
slash-command suggestions, fluid inline choice selection, and a rich status footer.
Reasoning streams into a collapsible block above each assistant message, and
assistant text is rendered as Markdown.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shlex
import subprocess
import tempfile
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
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


def _process_diagram(current_phase: str = "scope") -> Text:
    """Render a clean, warm ASCII workflow diagram highlighting the current phase."""
    phases = [
        ("scope", "1. Scope", "Target setup"),
        ("research", "2. Research", "Recon & plan"),
        ("testing", "3. Testing", "Security checks"),
        ("report", "4. Report", "Findings"),
    ]
    diag = Text()
    diag.append("  ")
    for i, (key, title, _) in enumerate(phases):
        is_current = (key == current_phase.lower())
        pill_style = f"bold {palette.ACCENT}" if is_current else palette.DIM
        diag.append(f"[{title}]", style=pill_style)
        if i < len(phases) - 1:
            diag.append(" ──▶ ", style=palette.BORDER_SUBTLE)
    diag.append("\n  ")
    for i, (key, _, subtitle) in enumerate(phases):
        is_current = (key == current_phase.lower())
        sub_style = f"bold {palette.SUCCESS}" if is_current else palette.DIM
        dot = "● " if is_current else "○ "
        diag.append(f"{dot}{subtitle:<14}", style=sub_style)
        if i < len(phases) - 1:
            diag.append(" ")
    return diag


class DylenApp(App[None]):
    """The Dylen Pentesting Tool console."""

    CSS = """
    Screen { layout: vertical; background: $background; color: $foreground; }

    #topbar { height: 1; color: $foreground; padding: 0 1; background: $surface; }
    #workspace { height: 1fr; layout: horizontal; background: $background; }
    #agent-panel { width: 50%; height: 100%; padding: 1 1; background: $background; border: round #3b4261; border-title-color: $accent; border-title-style: bold; scrollbar-size-vertical: 1; }
    #agent-panel.hidden { display: none; }
    #panel-divider { width: 1; height: 100%; color: #3b4261; background: $surface; }
    #panel-divider.hidden { display: none; }
    #discuss-panel { width: 50%; height: 100%; padding: 1 1; background: $background; border: round #3b4261; border-title-color: $accent; border-title-style: bold; scrollbar-size-vertical: 1; }
    #discuss-panel.full-width { width: 100%; }

    #activity { height: 1; color: $accent; padding: 0 1; }
    #choice-bar { height: auto; max-height: 8; margin: 0 1 1 1; padding: 0 1; background: $surface; border: round $accent; }
    #suggestions { height: auto; max-height: 8; margin: 0 1 1 1; padding: 0 1; background: $surface; border: round #3b4261; }
    #composer { height: 3; margin: 0 1; padding: 0 1; border: round #3b4261; background: $background; color: $foreground; }
    #composer:focus { border: round $accent; }
    #composer:disabled { border: round #292e42; color: #565f89; }
    #status { height: 1; padding: 0 1; background: $surface; }

    .entry { height: auto; margin: 0 0 1 0; }
    .assistant { height: auto; margin: 0 0 1 0; }
    .thinking { height: auto; margin: 0 0 1 0; background: $panel; border: round #3b4261; }
    .thinking:focus { border: round $accent; }
    .thinking-body { height: auto; color: #787c99; padding: 0 1; }

    ListPickerScreen { align: center middle; background: rgb(26, 27, 38); }
    #list-dialog { width: 74; max-height: 18; border: round $accent; background: $surface; padding: 1 2; }
    #list-title { color: $accent; text-style: bold; padding-bottom: 1; }
    #list-filter { height: 3; margin-bottom: 1; border: round #3b4261; background: $panel; }
    #list-options { height: auto; max-height: 10; background: $surface; }
    #list-hints { color: #565f89; padding-top: 1; text-align: center; }
    """

    BINDINGS = [
        Binding("ctrl+c", "request_quit", "Quit", show=False, priority=True),
        Binding("ctrl+q", "request_quit", "Quit", show=False),
        Binding("pageup", "scroll_transcript_up", "Scroll up", show=False, priority=True),
        Binding("pagedown", "scroll_transcript_down", "Scroll down", show=False, priority=True),
        Binding("ctrl+left_bracket", "shrink_agent", "Shrink Agent", show=False, priority=True),
        Binding("ctrl+right_bracket", "grow_agent", "Grow Agent", show=False, priority=True),
        Binding("ctrl+o", "cycle_split", "Cycle Split", show=False, priority=True),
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
        self._agent_panel: VerticalScroll | None = None
        self._discuss_panel: VerticalScroll | None = None
        self._divider: Static | None = None
        self._split_mode: bool = False
        self._agent_percent: int = 50
        self._split_presets: list[int] = [50, 70, 30]
        self._split_preset_idx: int = 0
        self._activity_widget: Static | None = None
        self._choice_widget: Static | None = None
        self._status_widget: Static | None = None
        self._suggestions_widget: Static | None = None
        self._suggestions: list[str] = []
        self._suggestion_index: int = 0
        self._composer: Composer | None = None
        self._thinking_body: Static | None = None
        self._thinking_buffer: str = ""
        self._scroll_pending: bool = False
        # Interactive inline choice state
        self._choice_future: asyncio.Future[str] | None = None
        self._choice_question: str = ""
        self._choice_options: list[tuple[str, str]] = []
        self._choice_default: str | None = None
        self._choice_index: int = 0
        self._choice_command_handler: Any = None

    # -- composition ---------------------------------------------------------

    def compose(self) -> ComposeResult:
        yield Static("", id="topbar")
        yield Horizontal(
            VerticalScroll(id="agent-panel"),
            Static("│", id="panel-divider"),
            VerticalScroll(id="discuss-panel"),
            id="workspace",
        )
        yield Static("", id="activity")
        yield Static("", id="choice-bar")
        yield Static("", id="suggestions")
        yield Composer(placeholder=PLACEHOLDER, id="composer", history_path=history_path())
        yield Static("", id="status")

    def on_mount(self) -> None:
        self._topbar = self.query_one("#topbar", Static)
        self._agent_panel = self.query_one("#agent-panel", VerticalScroll)
        self._divider = self.query_one("#panel-divider", Static)
        self._discuss_panel = self.query_one("#discuss-panel", VerticalScroll)
        self._activity_widget = self.query_one("#activity", Static)
        self._choice_widget = self.query_one("#choice-bar", Static)
        self._suggestions_widget = self.query_one("#suggestions", Static)
        self._composer = self.query_one("#composer", Composer)
        self._status_widget = self.query_one("#status", Static)
        self._choice_widget.display = False
        self._suggestions_widget.display = False
        self._activity_widget.display = False
        self.register_theme(DYLEN_THEME)
        self.theme = "dylen"
        self._detach_console_handlers()
        self._composer.disabled = True
        self._render_topbar()
        self._render_status()
        self.set_split_mode(False)
        self._write_intro()
        self.run_worker(self._run_flow(), exclusive=True, name="flow")

    # -- UI protocol ---------------------------------------------------------

    def write(self, content: object, *, target: str = "discuss") -> None:
        """Append a Rich renderable or text to the target panel (default: discuss)."""
        panel = self._agent_panel if target == "agent" else self._discuss_panel
        if panel is None:
            return
        panel.mount(Static(content, markup=False, classes="entry"))
        self._scroll_end(panel)

    def write_markdown(self, text: str, *, target: str = "discuss") -> None:
        """Append assistant text rendered as Markdown to target panel (default: discuss)."""
        panel = self._agent_panel if target == "agent" else self._discuss_panel
        if panel is None:
            return
        panel.mount(Markdown(text, classes="assistant"))
        self._scroll_end(panel)

    def write_agent(self, content: object) -> None:
        """Append directly to the agent panel."""
        self.write(content, target="agent")

    def write_discuss(self, content: object) -> None:
        """Append directly to the discuss panel."""
        self.write(content, target="discuss")

    def set_split_mode(self, enabled: bool) -> None:
        """Toggle between single-panel (discuss only) and dual-panel split mode."""
        self._split_mode = enabled
        if self._agent_panel is None or self._discuss_panel is None:
            return
        if enabled:
            self._agent_panel.remove_class("hidden")
            if self._divider:
                self._divider.remove_class("hidden")
            self._discuss_panel.remove_class("full-width")
            self._agent_panel.border_title = "● Activity"
            self._discuss_panel.border_title = "✦ Discuss"
            self._apply_panel_split()
        else:
            self._agent_panel.add_class("hidden")
            if self._divider:
                self._divider.add_class("hidden")
            self._discuss_panel.add_class("full-width")
            self._discuss_panel.border_title = "✦ Discuss"

    def set_composer_enabled(self, enabled: bool) -> None:
        """Enable or disable the composer during pending approvals."""
        if self._composer is not None:
            self._composer.disabled = not enabled
            if enabled:
                self._composer.focus()

    def set_panel_split(self, agent_percent: int) -> None:
        """Set the width percentage of the agent panel."""
        self._agent_percent = max(10, min(90, agent_percent))
        self._apply_panel_split()

    def _apply_panel_split(self) -> None:
        if self._split_mode and self._agent_panel and self._discuss_panel:
            self._agent_panel.styles.width = f"{self._agent_percent}%"
            self._discuss_panel.styles.width = f"{100 - self._agent_percent}%"

    def action_shrink_agent(self) -> None:
        if not self._split_mode:
            return
        self.set_panel_split(self._agent_percent - 5)

    def action_grow_agent(self) -> None:
        if not self._split_mode:
            return
        self.set_panel_split(self._agent_percent + 5)

    def action_cycle_split(self) -> None:
        if not self._split_mode:
            return
        self._split_preset_idx = (self._split_preset_idx + 1) % len(self._split_presets)
        self.set_panel_split(self._split_presets[self._split_preset_idx])

    def begin_thinking(self) -> None:
        """Start a collapsible reasoning block in the discuss panel."""
        if self._discuss_panel is None:
            return
        body = Static("", markup=False, classes="thinking-body")
        self._thinking_body = body
        self._thinking_buffer = ""
        self._discuss_panel.mount(Collapsible(body, title="✻ Thinking…", collapsed=False, classes="thinking"))
        self._scroll_end(self._discuss_panel)

    def append_thinking(self, text: str) -> None:
        """Append a reasoning delta to the active block in the discuss panel."""
        if self._thinking_body is None:
            self.begin_thinking()
        self._thinking_buffer += text
        if self._thinking_body is not None:
            self._thinking_body.update(self._thinking_buffer)
        if self._discuss_panel is not None:
            self._scroll_end(self._discuss_panel)

    def end_thinking(self) -> None:
        """Close the active reasoning block in the discuss panel."""
        self._thinking_body = None
        self._thinking_buffer = ""

    def _scroll_end(self, panel: VerticalScroll | None = None) -> None:
        """Follow the newest entry in the target panel."""
        target = panel or self._discuss_panel
        if self._scroll_pending or target is None:
            return
        if target.scroll_offset.y < target.max_scroll_y - 2:
            return
        self._scroll_pending = True

        def _run() -> None:
            self._scroll_pending = False
            if target is not None:
                target.scroll_end(animate=False)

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

    async def ask_choice(
        self,
        question: str,
        options: Sequence[tuple[str, str]],
        *,
        default: str | None = None,
        command_handler: Any = None,
    ) -> str:
        """Present an interactive inline choice and return the selected key."""
        composer = self._composer
        if composer is None or not options:
            return default or ""
        self._choice_future = asyncio.get_running_loop().create_future()
        self._choice_question = question
        self._choice_options = list(options)
        self._choice_default = default
        self._choice_command_handler = command_handler
        default_index = 0
        if default:
            for idx, (k, _) in enumerate(self._choice_options):
                if k == default:
                    default_index = idx
                    break
        self._choice_index = default_index
        self._render_choice_bar()
        composer.load_text("")
        composer.placeholder = f"Use ↑/↓, 1-{len(options)}, Enter to confirm, or / for commands"
        composer.has_active_choice = True
        composer.disabled = False
        composer.focus()
        try:
            return await self._choice_future
        finally:
            self._clear_choice()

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
        """Welcome the operator with a warm greeting and visual roadmap."""
        self.write(Text.assemble(("✻ ", f"bold {palette.ACCENT}"), (f"Welcome to {PRODUCT_NAME}!", "bold")))
        self.write(Text("  Your interactive companion for guided security testing and learning.\n", style=palette.FOREGROUND))
        self.write(_process_diagram("scope"))
        self.write(Text("\n  I'll guide you step by step through exploring and testing your application.", style=palette.DIM))
        self.write(Text("  Ask questions anytime, or type /help for commands.\n", style=palette.DIM))

    def _render_topbar(self) -> None:
        if self._topbar is None:
            return
        line = Text()
        line.append("✻ ", style=f"bold {palette.ACCENT}")
        line.append(PRODUCT_NAME, style="bold")
        line.append(f"  v{__version__}", style=palette.DIM)
        if hasattr(self.runtime, "session_id") and self.runtime.session_id:
            line.append(f"   session {self.runtime.session_id[:8]}", style=palette.MUTED)
        self._topbar.update(line)

    def _render_status(self) -> None:
        if self._status_widget is None:
            return
        text = Text()
        model = self._status.get("model")
        if model:
            text.append(f"● {model}", style=f"bold {palette.ACCENT}")
            text.append("   ")
        phase = self._status.get("phase")
        if phase:
            text.append(f"[{phase}]", style=palette.SECONDARY)
            text.append("   ")
        perm = self._status.get("permissions")
        if perm:
            perm_style = palette.WARNING if perm == "ask" else (palette.SUCCESS if perm == "configured" else palette.ERROR)
            text.append(f"[{perm}]", style=perm_style)
            text.append("   ")
        cov = self._status.get("coverage")
        if cov and cov != "cov —":
            text.append(f"[{cov}]", style=palette.SUCCESS)
            text.append("   ")
        usage = self._status.get("usage")
        if usage and usage != "no calls":
            text.append(usage, style=palette.MUTED)
        self._status_widget.update(text)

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
            if self._suggestions and text.startswith("/") and token not in COMMANDS and " " not in text:
                self._complete_suggestion()
                return
            if self._choice_future is not None and not self._choice_future.done():
                self._resolve_choice(text)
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
            self._complete_suggestion()
        except Exception:
            logger.exception("Composer completion handler failed")

    def on_composer_suggestion_navigate(self, event: Composer.SuggestionNavigate) -> None:
        if not self._suggestions:
            return
        delta = -1 if event.direction == "up" else 1
        self._suggestion_index = (self._suggestion_index + delta) % len(self._suggestions)
        self._render_suggestions()

    def on_composer_suggestion_dismiss(self, event: Composer.SuggestionDismiss) -> None:
        self._suggestions = []
        self._suggestion_index = 0
        if self._composer:
            self._composer.has_active_suggestions = False
        if self._suggestions_widget:
            self._suggestions_widget.display = False

    def on_composer_choice_navigate(self, event: Composer.ChoiceNavigate) -> None:
        if not self._choice_options:
            return
        delta = -1 if event.direction == "up" else 1
        self._choice_index = (self._choice_index + delta) % len(self._choice_options)
        self._render_choice_bar()

    def _complete_suggestion(self) -> None:
        """Replace the composer text with the top slash-command match."""
        if not self._suggestions or self._composer is None:
            return
        selected = self._suggestions[self._suggestion_index]
        self._composer.load_text(selected + " ")
        self._composer.action_cursor_line_end()
        self._suggestions = []
        self._suggestion_index = 0
        self._composer.has_active_suggestions = False
        if self._suggestions_widget:
            self._suggestions_widget.display = False

    def _update_suggestions(self, text: str) -> None:
        """Show live slash-command completion for a single-word '/' input."""
        widget = self._suggestions_widget
        composer = self._composer
        if widget is None or composer is None:
            return
        if not text.startswith("/") or "\n" in text or " " in text:
            self._suggestions = []
            self._suggestion_index = 0
            composer.has_active_suggestions = False
            widget.display = False
            return
        token = text.strip()
        matches = [cmd for cmd in COMMANDS if cmd.startswith(token)]
        self._suggestions = matches
        self._suggestion_index = 0
        if not matches:
            composer.has_active_suggestions = False
            widget.display = False
            return
        composer.has_active_suggestions = True
        self._render_suggestions()

    def _render_suggestions(self) -> None:
        widget = self._suggestions_widget
        if widget is None or not self._suggestions:
            if widget:
                widget.display = False
            return
        lines = Text()
        for index, command in enumerate(self._suggestions[:8]):
            if index:
                lines.append("\n")
            is_active = (index == self._suggestion_index)
            prefix = "❯ " if is_active else "  "
            cmd_style = f"bold {palette.ACCENT}" if is_active else palette.FOREGROUND
            lines.append(f"{prefix}{command:<16}", style=cmd_style)
            summary = COMMAND_SUMMARY.get(command, "")
            if summary:
                lines.append(f" {summary}", style=palette.DIM if not is_active else palette.MUTED)
        widget.update(lines)
        widget.display = True

    def _render_choice_bar(self) -> None:
        widget = self._choice_widget
        if widget is None or not self._choice_options:
            if widget:
                widget.display = False
            return
        lines = Text()
        lines.append(f"? {self._choice_question}\n", style=f"bold {palette.ACCENT}")
        for index, (key, label) in enumerate(self._choice_options, start=1):
            is_active = (index - 1 == self._choice_index)
            prefix = "❯ " if is_active else "  "
            style = f"bold {palette.ACCENT}" if is_active else palette.FOREGROUND
            suffix = " (default)" if key == self._choice_default else ""
            lines.append(f"{prefix}{index}) {label}{suffix}\n", style=style)
        lines.rstrip()
        widget.update(lines)
        widget.display = True

    def _resolve_choice(self, text: str) -> None:
        if self._choice_future is None or self._choice_future.done():
            return
        if text.startswith("/"):
            if self._choice_command_handler:
                self.run_worker(self._run_choice_command(text), name="choice_cmd")
                return
        chosen_key = None
        chosen_label = ""
        if text.isdigit() and 1 <= int(text) <= len(self._choice_options):
            chosen_key, chosen_label = self._choice_options[int(text) - 1]
        elif not text:
            chosen_key, chosen_label = self._choice_options[self._choice_index]
        else:
            for k, lbl in self._choice_options:
                if text.lower() in (k.lower(), lbl.lower(), k[:1].lower()):
                    chosen_key = k
                    chosen_label = lbl
                    break
            if chosen_key is None:
                chosen_key, chosen_label = self._choice_options[self._choice_index]
        self._clear_choice()
        self.write(Text.assemble(("✔ ", palette.SUCCESS), (chosen_label, "bold")))
        self._choice_future.set_result(chosen_key)

    async def _run_choice_command(self, text: str) -> None:
        try:
            if self._choice_command_handler:
                keep_going = await self._choice_command_handler(text)
                if keep_going is False:
                    self.exit()
                    return
        except Exception:
            logger.exception("Slash command during choice failed")
        finally:
            if self._composer and self._choice_future is not None and not self._choice_future.done():
                self._composer.load_text("")
                self._composer.disabled = False
                self._composer.focus()

    def _clear_choice(self) -> None:
        if self._composer:
            self._composer.has_active_choice = False
            self._composer.disabled = True
        if self._choice_widget:
            self._choice_widget.update("")
            self._choice_widget.display = False
        self._choice_options = []

    def action_request_quit(self) -> None:
        self.exit()

    def action_scroll_transcript_up(self) -> None:
        """Scroll the active panel up one page."""
        panel = self._agent_panel if (self._agent_panel and self._agent_panel.has_focus) else self._discuss_panel
        if panel is not None:
            panel.scroll_page_up(animate=False)

    def action_scroll_transcript_down(self) -> None:
        """Scroll the active panel down one page."""
        panel = self._agent_panel if (self._agent_panel and self._agent_panel.has_focus) else self._discuss_panel
        if panel is not None:
            panel.scroll_page_down(animate=False)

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
        """Last-resort handler: never crash the app on an unhandled exception."""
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
