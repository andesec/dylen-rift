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

from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.widgets import Collapsible, Input, Markdown, Static

from app import PRODUCT_NAME, __version__
from app.config import history_path
from app.flow import COMMAND_SUMMARY, COMMANDS, EngagementFlow, ResumeRequest
from app.security.redaction import redact
from app.startup import Runtime
from app.storage.blobs import BlobStore
from app.tools.dispatch import Observation
from app.ui import palette
from app.ui.base import LiveStreamController, PlanAccordionController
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
        pill_style = palette.ACCENT if is_current else palette.DIM
        diag.append(f"[{title}]", style=pill_style)
        if i < len(phases) - 1:
            diag.append(" ──▶ ", style=palette.BORDER_SUBTLE)
    diag.append("\n  ")
    for i, (key, _, subtitle) in enumerate(phases):
        is_current = (key == current_phase.lower())
        sub_style = palette.SUCCESS if is_current else palette.DIM
        dot = "● " if is_current else "○ "
        diag.append(f"{dot}{subtitle:<14}", style=sub_style)
        if i < len(phases) - 1:
            diag.append(" ")
    return diag


class ChoiceBar(Static):
    """Focusable inline choice selector that eliminates visual layout jerks."""

    can_focus = True

    class Selected(Message):
        def __init__(self, key: str, label: str) -> None:
            self.key = key
            self.label = label
            super().__init__()

    class SlashRequested(Message):
        pass

    def __init__(self, **kwargs) -> None:
        super().__init__("", **kwargs)
        self.options: list[tuple[str, str]] = []
        self.question: str = ""
        self.default: str | None = None
        self.index: int = 0

    def set_choice(self, question: str, options: Sequence[tuple[str, str]], default: str | None = None) -> None:
        self.question = question
        self.options = list(options)
        self.default = default
        self.index = 0
        if default:
            for i, (k, _) in enumerate(self.options):
                if k == default:
                    self.index = i
                    break
        self._update_lines()

    def _update_lines(self) -> None:
        if not self.options:
            self.update("")
            return
        lines = Text()
        lines.append(f"? {self.question}\n", style=palette.ACCENT)
        for i, (key, label) in enumerate(self.options, start=1):
            is_active = (i - 1 == self.index)
            prefix = "❯ " if is_active else "  "
            style = palette.ACCENT if is_active else palette.FOREGROUND
            suffix = " (default)" if key == self.default else ""
            lines.append(f"{prefix}[{i}] {label}{suffix}    ", style=style)
        self.update(lines)

    async def on_key(self, event: events.Key) -> None:
        if not self.options:
            return
        if event.key in ("up", "left", "k"):
            event.stop()
            self.index = (self.index - 1) % len(self.options)
            self._update_lines()
            return
        if event.key in ("down", "right", "j", "tab"):
            event.stop()
            self.index = (self.index + 1) % len(self.options)
            self._update_lines()
            return
        if event.key.isdigit() and 1 <= int(event.key) <= len(self.options):
            event.stop()
            key, label = self.options[int(event.key) - 1]
            self.post_message(self.Selected(key, label))
            return
        if event.character:
            char = event.character.lower()
            for k, label in self.options:
                if char == k.lower() or (len(char) == 1 and k.lower().startswith(char)):
                    event.stop()
                    self.post_message(self.Selected(k, label))
                    return
        if event.key == "enter":
            event.stop()
            key, label = self.options[self.index]
            self.post_message(self.Selected(key, label))
            return
        if event.key == "slash":
            event.stop()
            self.post_message(self.SlashRequested())
            return


class PlanProgressTracker(Collapsible):
    """Fixed collapsible plan progress tracker at the top edge of the Discuss panel."""

    def __init__(self, **kwargs) -> None:
        self._content = Static("", markup=False, classes="progress-body")
        self._scroll = VerticalScroll(self._content, id="progress-scroll")
        super().__init__(self._scroll, title="📋 Plan Progress", collapsed=False, **kwargs)

    def update_progress(self, phase: str, total_steps: int, steps_data: Sequence[dict[str, Any]]) -> None:
        if not steps_data or total_steps == 0:
            self.display = False
            return
        self.display = True

        done_count = sum(
            1 for s in steps_data
            if s.get("execution") == "completed" or s.get("status") in ("done", "ok", "recorded", "pass", "na", "fail")
        )
        skipped_count = sum(
            1 for s in steps_data
            if s.get("execution") == "skipped" or s.get("status") == "skipped"
        )
        error_count = sum(
            1 for s in steps_data
            if s.get("execution") == "error" or (s.get("status") in ("error", "denied") and s.get("outcome") != "fail")
        )
        findings_count = sum(
            1 for s in steps_data
            if s.get("outcome") == "fail" or (s.get("status") == "fail" and s.get("execution") != "error")
        )
        running_step = next((s for s in steps_data if s.get("execution") == "running" or s.get("status") == "running"), None)
        pct = int((done_count / total_steps) * 100) if total_steps > 0 else 0

        if running_step:
            running_info = f"▶ Step {running_step.get('ordinal')}: {running_step.get('title')}"
        elif done_count == total_steps:
            running_info = "✔ Complete"
        else:
            remaining = total_steps - done_count - skipped_count - error_count
            running_info = f"{remaining} remaining"

        findings_info = f" · {findings_count} finding{'s' if findings_count != 1 else ''}" if phase == "testing" and findings_count > 0 else ""
        self.title = f"📋 {phase.capitalize()} Progress: {done_count}/{total_steps} ({pct}%){findings_info} · {running_info}"

        table = Table.grid(expand=True, padding=(0, 1))
        table.add_column("icon", no_wrap=True, width=2)
        table.add_column("title", ratio=1, overflow="ellipsis")
        table.add_column("status", no_wrap=True, width=16)
        table.add_column("duration", no_wrap=True, justify="right", width=8)

        for s in steps_data:
            exec_state = s.get("execution")
            st = s.get("status", "pending")
            outcome = s.get("outcome")
            dur = s.get("duration_ms", 0)
            dur_str = f"{dur/1000:.1f}s" if dur > 0 else ""

            # 1. Execution indicator icon
            if exec_state == "completed" or (exec_state is None and st in ("done", "ok", "recorded", "pass", "na", "fail")):
                icon, icon_style = "✔ ", palette.SUCCESS
            elif exec_state == "running" or st == "running":
                icon, icon_style = "▶ ", palette.ACCENT
            elif exec_state == "skipped" or st == "skipped":
                icon, icon_style = "⊘ ", palette.WARNING
            elif exec_state == "error" or st in ("error", "denied"):
                icon, icon_style = "✖ ", palette.ERROR
            else:
                icon, icon_style = "○ ", palette.DIM

            # 2. Step title
            title_text = Text(f"{s.get('ordinal')}. {s.get('title')}", style=icon_style)

            # 3. Status column (security outcome or phase outcome)
            status_text = Text()
            if exec_state == "running" or st == "running":
                status_text.append("[running...]", style=palette.ACCENT)
            elif outcome == "fail" or (outcome is None and st == "fail"):
                status_text.append("[fail]", style=palette.ERROR)
            elif outcome == "pass" or (outcome is None and st == "pass"):
                status_text.append("[pass]", style=palette.SUCCESS)
            elif outcome == "na" or (outcome is None and st == "na"):
                status_text.append("[na]", style=palette.DIM)
            elif exec_state == "skipped" or st == "skipped":
                status_text.append("[skipped]", style=palette.WARNING)
            elif exec_state == "error" or st in ("error", "denied"):
                status_text.append(f"[{st}]", style=palette.ERROR)
            elif exec_state == "completed" or st in ("done", "ok", "recorded"):
                status_text.append("[done]", style=palette.SUCCESS)
            else:
                status_text.append("[pending]", style=palette.DIM)

            # 4. Duration column
            duration_text = Text(dur_str, style=palette.MUTED)

            table.add_row(Text(icon, style=icon_style), title_text, status_text, duration_text)

        self._content.update(table)
        if running_step:
            try:
                idx = steps_data.index(running_step)
                self._scroll.scroll_to(y=max(0, idx - 2), animate=False)
            except Exception:
                pass


class PlanAccordion(Collapsible):
    """An accordion for viewing a full plan, collapsible down to a 1-line badge."""

    def __init__(self, content: Markdown, *, title: str, collapsed: bool = False, **kwargs) -> None:
        super().__init__(content, title=title, collapsed=collapsed, **kwargs)


class PlanAccordionControllerImpl:
    """Controls a collapsible plan accordion in the Discuss panel."""

    def __init__(self, accordion: PlanAccordion) -> None:
        self._accordion = accordion

    def collapse(self, title: str | None = None) -> None:
        if title:
            self._accordion.title = title
        self._accordion.collapsed = True

    def expand(self, title: str | None = None) -> None:
        if title:
            self._accordion.title = title
        self._accordion.collapsed = False


class LiveStreamBox(Vertical):
    """Bounded, dim, scrollable live output stream beneath a shell command."""

    def __init__(self, command: str, **kwargs) -> None:
        super().__init__(**kwargs)
        self.command = redact(command)
        self._header = Static(f"$ {self.command} [running...]", classes="stream-header")
        self._text_widget = Static("", markup=False, classes="stream-text")
        self._scroll = VerticalScroll(self._text_widget, classes="stream-box")
        self._buffer = ""

    def compose(self) -> ComposeResult:
        yield self._header
        yield self._scroll

    def append_chunk(self, text: str) -> None:
        clean = text.replace("\r\n", "\n").replace("\r", "\n")
        self._buffer += clean
        self._text_widget.update(redact(self._buffer))
        self._scroll.scroll_end(animate=False)
        if self.app is not None and hasattr(self.app, "_scroll_end_agent"):
            self.app._scroll_end_agent()

    def finish(self, status: str, exit_code: int | None = None, duration_ms: int | None = None) -> None:
        dur_str = f" · {duration_ms/1000:.1f}s" if duration_ms is not None else ""
        text = Text()
        if status in ("ok", "done", "recorded"):
            text.append(f"$ {self.command} ", style=palette.FOREGROUND)
            text.append(f"[exit {exit_code or 0}{dur_str}]", style=palette.SUCCESS)
        elif status == "skipped":
            text.append(f"$ {self.command} ", style=palette.MUTED)
            text.append(f"[skipped{dur_str}]", style=palette.WARNING)
        elif status in ("denied", "permission_denied", "scope_denied"):
            text.append(f"$ {self.command} ", style=palette.MUTED)
            text.append(f"[denied{dur_str}]", style=palette.ERROR)
        elif status == "timeout":
            text.append(f"$ {self.command} ", style=palette.FOREGROUND)
            text.append(f"[timeout exit {exit_code or 28}{dur_str}]", style=palette.ERROR)
        else:
            text.append(f"$ {self.command} ", style=palette.FOREGROUND)
            text.append(f"[{status} exit {exit_code}{dur_str}]", style=palette.ERROR)
        self._header.update(text)
        if not self._buffer.strip():
            self._text_widget.update("(no output)")
        if self.app is not None and hasattr(self.app, "_scroll_end_agent"):
            self.app._scroll_end_agent()


class LiveStreamControllerImpl:
    """Controls a live streaming command output widget."""

    def __init__(self, box: LiveStreamBox) -> None:
        self._box = box

    def append_chunk(self, text: str) -> None:
        self._box.append_chunk(text)

    def finish(self, status: str, exit_code: int | None = None, duration_ms: int | None = None) -> None:
        self._box.finish(status, exit_code, duration_ms)


class PanelDivider(Static):
    """Draggable vertical separator between Activity and Discuss panels."""

    def __init__(self, **kwargs) -> None:
        super().__init__("│", **kwargs)
        self._dragging = False

    def on_mouse_down(self, event: events.MouseDown) -> None:
        if event.button == 1:
            self._dragging = True
            self.capture_mouse()
            self.add_class("dragging")
            event.stop()

    def on_mouse_move(self, event: events.MouseMove) -> None:
        if self._dragging and self.app is not None:
            try:
                workspace = self.app.query_one("#workspace", Horizontal)
                if workspace and workspace.region.width > 0:
                    rel_x = event.screen_x - workspace.region.x
                    total_w = workspace.region.width
                    pct = int((rel_x / max(1, total_w)) * 100)
                    if hasattr(self.app, "set_dragged_split"):
                        self.app.set_dragged_split(pct)
            except Exception:
                pass
            event.stop()

    def on_mouse_up(self, event: events.MouseUp) -> None:
        if self._dragging:
            self._dragging = False
            self.release_mouse()
            self.remove_class("dragging")
            event.stop()


class DylenApp(App[None]):
    """The Dylen Pentesting Tool console."""

    CSS = """
    Screen { layout: vertical; background: $background; color: $foreground; }

    #topbar { height: 1; color: $foreground; padding: 0 1; background: #161724; border-bottom: solid #23283b; }
    #workspace { height: 1fr; layout: horizontal; background: #13141c; }

    #agent-panel { width: 50%; height: 100%; layout: vertical; background: #141520; border: none; }
    #agent-panel.hidden { display: none; }
    #agent-header { height: 1; padding: 0 1; layout: horizontal; background: #181926; color: $accent; border-bottom: solid #23283b; }
    #agent-header-title { width: 1fr; color: $accent; }
    #agent-scroll { height: 1fr; padding: 1 1; scrollbar-size-vertical: 1; }

    #panel-divider { width: 1; height: 100%; color: #3b4261; background: #181926; text-align: center; }
    #panel-divider:hover { color: $accent; background: #23283b; }
    #panel-divider.dragging { color: $accent; background: #23283b; }
    #panel-divider.hidden { display: none; }

    #discuss-panel { width: 50%; height: 100%; layout: vertical; background: #161724; border: none; }
    #discuss-panel.full-width { width: 100%; }
    #discuss-header { height: 1; padding: 0 1; layout: horizontal; background: #1a1b2a; color: $accent; border-bottom: solid #23283b; }
    #discuss-header-title { width: 1fr; color: $accent; }
    #discuss-header.hidden { display: none; }
    #discuss-scroll { height: 1fr; padding: 1 1; scrollbar-size-vertical: 1; }
    .header-btn { width: auto; color: #798299; padding: 0 1; }
    .header-btn:hover { color: $accent; background: #23283b; }

    #plan-progress { height: auto; max-height: 16; margin: 0; padding: 0; background: #13141e; border: none; border-bottom: solid #23283b; }
    #plan-progress:focus { border: none; border-bottom: solid $accent; }
    #plan-progress CollapsibleTitle { background: #181928; color: $accent; padding: 0 1; }
    #plan-progress CollapsibleTitle:hover { color: $foreground; }
    #progress-scroll { height: auto; max-height: 14; padding: 0 1 1 1; background: #13141e; scrollbar-size-vertical: 1; }
    .progress-body { height: auto; }

    #control-dock { height: auto; background: #141520; border-top: solid #23283b; }
    #choice-bar { height: auto; max-height: 4; margin: 0; padding: 0 1; background: #181928; border: none; border-left: solid $accent; }
    #choice-bar:focus { background: #1d1e30; }
    #suggestions { height: auto; max-height: 8; margin: 0; padding: 0 1; background: #181928; border: none; border-left: solid #3b4261; }
    #execution-toolbar { height: 1; min-height: 1; max-height: 1; margin: 0 0 1 0; padding: 0 1; layout: horizontal; background: #141520; }
    .toolbar-btn { width: auto; height: 1; margin: 0 1 0 0; padding: 0 1; background: rgb(26, 28, 43); border-left: solid #3b4261; }
    .toolbar-btn:hover { background: rgb(37, 40, 61); color: rgb(240, 240, 245); }
    #pause-btn { color: rgb(224, 175, 104); }
    #stop-btn { color: rgb(247, 118, 142); }
    #resume-btn { color: rgb(158, 206, 106); }
    #composer { width: 100%; height: 1; min-height: 1; max-height: 8; margin: 0 0 1 0; padding: 0 1; border: none; border-left: solid #3b4261; background: #141520; color: $foreground; }
    #composer:focus { border: none; border-left: solid $accent; background: #161724; margin: 0 0 1 0; }
    #composer:disabled { border: none; border-left: solid #23283b; color: #565f89; background: #13141d; margin: 0 0 1 0; }
    #status { height: 1; min-height: 1; max-height: 1; padding: 0 1; background: #141520; }

    VerticalScroll { scrollbar-size-vertical: 1; scrollbar-color: #3b4261; scrollbar-color-hover: $accent; scrollbar-color-active: $accent; scrollbar-background: #141520; }

    .entry { height: auto; margin: 0 0 1 0; }
    .thinking { height: auto; margin: 0 0 1 0; padding: 0; background: #161724; border: none; }
    .thinking:focus { border: none; background: #161724; }
    .thinking CollapsibleTitle { background: #161724; color: #565f89; padding: 0; border: none; }
    .thinking CollapsibleTitle:hover { color: #787c99; background: #161724; }
    .thinking CollapsibleTitle:focus { color: #787c99; background: #161724; text-style: none; }
    .thinking Contents { padding: 0 0 0 2; background: #161724; border: none; }
    .thinking-body { height: auto; color: #565f89; padding: 0; background: #161724; border: none; }

    Markdown MarkdownFence { height: auto; margin: 1 0; padding: 0 1; background: rgb(18, 19, 28); border-left: solid #7aa2f7; }
    Markdown MarkdownFence > Label { padding: 0 1; }
    Markdown MarkdownBlock > .code_inline { background: rgb(28, 30, 44); color: #bb9af7; }

    PlanAccordion { height: auto; margin: 0 0 1 0; padding: 0; background: #141522; border: none; border-left: solid $accent; }
    PlanAccordion:focus { border: none; border-left: solid #7aa2f7; }
    PlanAccordion CollapsibleTitle { background: #191a2b; color: $accent; padding: 0 1; }
    PlanAccordion CollapsibleTitle:hover { color: $foreground; }
    .plan-markdown { height: auto; padding: 1 1; background: #141522; }

    LiveStreamBox { height: auto; margin: 0 0 1 0; }
    .stream-header { height: 1; color: $foreground; padding: 0 1; }
    .stream-box { height: auto; max-height: 20; min-height: 3; margin: 1 0 0 0; background: #10111a; padding: 0 1; border: none; border-left: solid #2b3045; scrollbar-size-vertical: 1; }
    .stream-text { color: #8a93a8; height: auto; }

    ListPickerScreen { align: center middle; background: rgb(19, 20, 28); }
    #list-dialog { width: 85%; max-width: 120; height: auto; max-height: 80%; border: solid #3b4261; background: #181928; padding: 1 2; }
    #list-title { color: $accent; padding-bottom: 1; }
    #list-filter { height: 3; margin-bottom: 1; border: solid #3b4261; background: #141520; }
    #list-options { height: auto; max-height: 22; background: #181928; }
    #list-hints { color: #565f89; padding-top: 1; text-align: center; }
    """

    BINDINGS = [
        Binding("escape", "pause_testing", "Pause", show=True, priority=True),
        Binding("ctrl+x", "pause_testing", "Pause", show=False, priority=True),
        Binding("ctrl+c", "request_quit", "Quit", show=False, priority=True),
        Binding("ctrl+q", "request_quit", "Quit", show=False),
        Binding("ctrl+m", "toggle_mode", "Toggle Mode", show=False, priority=True),
        Binding("ctrl+p", "cycle_permissions", "Cycle Permissions", show=False, priority=True),
        Binding("ctrl+s", "swap_panels", "Swap Panels", show=False, priority=True),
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
        self._pause_requested: bool = False
        self._error_count = 0
        self._status: dict[str, str] = {}
        self._activity: str | None = None
        self._spinner_timer = None
        self._frame = 0
        self._topbar: Static | None = None
        self._agent_panel: Vertical | None = None
        self._agent_header: Horizontal | None = None
        self._agent_scroll: VerticalScroll | None = None
        self._discuss_panel: Vertical | None = None
        self._discuss_header: Horizontal | None = None
        self._discuss_scroll: VerticalScroll | None = None
        self._plan_progress: PlanProgressTracker | None = None
        self._divider: PanelDivider | None = None
        self._split_mode: bool = False
        self._agent_percent: int = 50
        self._panels_swapped: bool = False
        self._split_presets: list[int] = [50, 70, 30]
        self._split_preset_idx: int = 0
        self._choice_widget: ChoiceBar | None = None
        self._status_widget: Static | None = None
        self._suggestions_widget: Static | None = None
        self._suggestions: list[str] = []
        self._suggestion_index: int = 0
        self._composer: Composer | None = None
        self._execution_toolbar: Horizontal | None = None
        self._pause_btn: Static | None = None
        self._stop_btn: Static | None = None
        self._resume_btn: Static | None = None
        self._execution_state: str = "idle"
        self._thinking_body: Static | None = None
        self._thinking_buffer: str = ""
        self._current_thinking_collapsible: Collapsible | None = None
        self._scroll_pending_panels: set[int] = set()
        self._flow: Any = None
        self._pause_requested: bool = False
        self._stop_requested: bool = False
        # Interactive inline choice state
        self._choice_future: asyncio.Future[str] | None = None
        self._choice_command_handler: Any = None

    # -- composition ---------------------------------------------------------

    def compose(self) -> ComposeResult:
        yield Static("", id="topbar")
        yield Horizontal(
            Vertical(
                Horizontal(
                    Static("Activity", id="agent-header-title"),
                    Static("⇄ Swap", id="swap-btn-agent", classes="header-btn"),
                    id="agent-header",
                ),
                VerticalScroll(id="agent-scroll"),
                id="agent-panel",
            ),
            PanelDivider(id="panel-divider"),
            Vertical(
                Horizontal(
                    Static("✦ Discuss", id="discuss-header-title"),
                    Static("⇄ Swap", id="swap-btn-discuss", classes="header-btn"),
                    id="discuss-header",
                ),
                PlanProgressTracker(id="plan-progress"),
                VerticalScroll(id="discuss-scroll"),
                id="discuss-panel",
            ),
            id="workspace",
        )
        yield Vertical(
            ChoiceBar(id="choice-bar"),
            Static("", id="suggestions"),
            Horizontal(
                Static("⏸ Pause [Esc]", id="pause-btn", classes="toolbar-btn"),
                Static("⏹ Stop", id="stop-btn", classes="toolbar-btn"),
                Static("⏵ Resume", id="resume-btn", classes="toolbar-btn"),
                id="execution-toolbar",
            ),
            Input(placeholder="Enter secret", password=True, id="secret-input"),
            Composer(placeholder=PLACEHOLDER, id="composer", history_path=history_path()),
            id="control-dock",
        )
        yield Static("", id="status")

    def on_mount(self) -> None:
        self._topbar = self.query_one("#topbar", Static)
        self._agent_panel = self.query_one("#agent-panel", Vertical)
        self._agent_header = self.query_one("#agent-header", Horizontal)
        self._agent_scroll = self.query_one("#agent-scroll", VerticalScroll)
        self._divider = self.query_one("#panel-divider", PanelDivider)
        self._discuss_panel = self.query_one("#discuss-panel", Vertical)
        self._discuss_header = self.query_one("#discuss-header", Horizontal)
        self._discuss_scroll = self.query_one("#discuss-scroll", VerticalScroll)
        self._plan_progress = self.query_one("#plan-progress", PlanProgressTracker)
        self._choice_widget = self.query_one("#choice-bar", ChoiceBar)
        self._suggestions_widget = self.query_one("#suggestions", Static)
        self._execution_toolbar = self.query_one("#execution-toolbar", Horizontal)
        self._pause_btn = self.query_one("#pause-btn", Static)
        self._stop_btn = self.query_one("#stop-btn", Static)
        self._resume_btn = self.query_one("#resume-btn", Static)
        self._composer = self.query_one("#composer", Composer)
        self._secret_input = self.query_one("#secret-input", Input)
        self._secret_input.display = False
        self._status_widget = self.query_one("#status", Static)
        self._choice_widget.display = False
        self._plan_progress.display = False
        self._suggestions_widget.display = False
        self.set_execution_state("idle")
        self.register_theme(DYLEN_THEME)
        self.theme = "dylen"
        self._detach_console_handlers()
        self._composer.disabled = False
        self.set_focus(self._composer)
        self.call_after_refresh(self._composer.focus)
        self._render_topbar()
        self._render_status()
        self.set_split_mode(False)
        self._write_intro()
        self.run_worker(self._run_flow(), exclusive=True, name="flow")

    # -- UI protocol ---------------------------------------------------------

    def write(self, content: object, *, target: str = "discuss") -> Any:
        """Append a Rich renderable or text to the target panel (default: discuss)."""
        panel = self._agent_scroll if target == "agent" else self._discuss_scroll
        if panel is None:
            return None
        if target == "discuss":
            self._collapse_pending_thinking()
        widget = Static(content, markup=False, classes="entry")
        panel.mount(widget)
        self._scroll_end(panel)
        return widget

    def write_markdown(self, text: str, *, target: str = "discuss") -> None:
        """Append assistant text rendered as Markdown to target panel (default: discuss)."""
        panel = self._agent_scroll if target == "agent" else self._discuss_scroll
        if panel is None:
            return
        if target == "discuss":
            self._collapse_pending_thinking()
            self.activity(None)
        panel.mount(Markdown(text, classes="assistant"))
        self._scroll_end(panel)

    def write_user_message(self, text: str) -> None:
        """Append an operator message to the terminal transcript."""
        self.write(Text.assemble(("You: ", palette.ACCENT), (text, palette.FOREGROUND)), target="discuss")

    def replay_transcript(self, session_id: str, action_commands: dict[int, str] | None = None) -> set[str]:
        """Use the database-backed legacy reconstruction in the terminal UI."""
        return set()

    def write_agent(self, content: object) -> None:
        """Append directly to the agent panel."""
        self.write(content, target="agent")

    def write_observation(self, observation: Observation, *, replayed: bool = False) -> None:
        """Style an action result for the terminal activity panel."""
        status_style = palette.SUCCESS if observation.status in {"ok", "recorded", "answered", "finished"} else palette.ERROR if observation.status in {"error", "timeout", "denied", "scope_denied", "permission_denied"} else palette.DIM
        entry = Text()
        entry.append(redact(observation.command or observation.kind), style=palette.FOREGROUND)
        entry.append(f"  [{observation.status}]", style=status_style)
        entry.append("\n")
        entry.append(redact(observation.output or observation.persisted or observation.summary), style=palette.MUTED)
        self.write(entry, target="agent")

    def write_step_result(self, *, ordinal: int, title: str, status: str, summary: str, action_id: int | None) -> None:
        """Show one compact step result in the terminal conversation."""
        self.write_markdown(f"**Step {ordinal}: {title}** — {summary}", target="discuss")

    def show_approval_context(
        self, *, purpose: str, target: str | None, command: str, verdict: str,
        config_path: str | None = None, config_version: str | None = None,
        required_change: str | None = None, expected_effect: str | None = None,
    ) -> Any:
        """Render approval facts in the terminal and return the removable card."""
        body = Text()
        body.append(f"{redact(purpose)}\n\n", style=palette.FOREGROUND)
        if target:
            body.append(f"Target: {redact(target)}\n\n", style=palette.MUTED)
        body.append(f"Policy verdict: {redact(verdict)}\n\n", style=palette.MUTED)
        if expected_effect:
            body.append(f"Expected effect: {redact(expected_effect)}\n\n", style=palette.MUTED)
        if config_path:
            body.append(f"Configuration: {redact(config_path)} ({redact(config_version or 'current')})\n\n", style=palette.MUTED)
        if required_change:
            body.append(f"Save option: {redact(required_change)}\n\n", style=palette.MUTED)
        body.append(redact(command), style=palette.ACCENT)
        return self.write(Panel(body, title="Action Needs Approval", border_style=palette.WARNING), target="discuss")

    def clear_approval_context(self, card: Any) -> None:
        """Remove the terminal approval card after the decision."""
        if card is not None and card.is_mounted:
            card.remove()

    def write_discuss(self, content: object) -> None:
        """Append directly to the discuss panel."""
        self.write(content, target="discuss")

    def clear(self, target: str = "all") -> None:
        """Clear messages from agent, discuss, or all panels."""
        if target in ("discuss", "all") and self._discuss_scroll is not None:
            self._discuss_scroll.remove_children()
        if target in ("agent", "all") and self._agent_scroll is not None:
            self._agent_scroll.remove_children()

    def set_split_mode(self, enabled: bool) -> None:
        """Toggle between single-panel (discuss only) and dual-panel split mode."""
        self._split_mode = enabled
        if self._agent_panel is None or self._discuss_panel is None:
            return
        if enabled:
            self._agent_panel.remove_class("hidden")
            if self._divider:
                self._divider.remove_class("hidden")
            if self._discuss_header:
                self._discuss_header.remove_class("hidden")
            self._discuss_panel.remove_class("full-width")
            self._apply_panel_split()
        else:
            self._agent_panel.add_class("hidden")
            if self._divider:
                self._divider.add_class("hidden")
            if self._discuss_header:
                self._discuss_header.add_class("hidden")
            self._discuss_panel.add_class("full-width")
            self._discuss_panel.styles.width = "100%"

    def set_composer_enabled(self, enabled: bool) -> None:
        """Enable or disable the composer during pending approvals."""
        if self._composer is not None:
            self._composer.disabled = not enabled
            if enabled:
                self.set_focus(self._composer)
                self.call_after_refresh(self._composer.focus)
                self._composer.action_cursor_line_end()

    def set_panel_split(self, agent_percent: int) -> None:
        """Set the width percentage of the agent panel."""
        self._agent_percent = max(10, min(90, agent_percent))
        self._apply_panel_split()

    def set_dragged_split(self, pct: int) -> None:
        """Update split from mouse dragging on the panel divider."""
        if not self._split_mode:
            return
        clamped = max(15, min(85, pct))
        if self._panels_swapped:
            self.set_panel_split(100 - clamped)
        else:
            self.set_panel_split(clamped)

    def _apply_panel_split(self) -> None:
        if self._split_mode and self._agent_panel and self._discuss_panel:
            if self._panels_swapped:
                self._discuss_panel.styles.width = f"{100 - self._agent_percent}%"
                self._agent_panel.styles.width = f"{self._agent_percent}%"
            else:
                self._agent_panel.styles.width = f"{self._agent_percent}%"
                self._discuss_panel.styles.width = f"{100 - self._agent_percent}%"

    def action_swap_panels(self) -> None:
        """Swap positions of Activity and Discuss panels."""
        if not self._split_mode or self._agent_panel is None or self._discuss_panel is None or self._divider is None:
            return
        try:
            workspace = self.query_one("#workspace", Horizontal)
            self._panels_swapped = not self._panels_swapped
            if self._panels_swapped:
                workspace.move_child(self._discuss_panel, before=self._agent_panel)
                workspace.move_child(self._divider, before=self._agent_panel)
                self.notify("Panels swapped: Discuss (left) | Activity (right)", timeout=2)
            else:
                workspace.move_child(self._agent_panel, before=self._discuss_panel)
                workspace.move_child(self._divider, before=self._discuss_panel)
                self.notify("Panels swapped: Activity (left) | Discuss (right)", timeout=2)
            self._apply_panel_split()
        except Exception:
            logger.exception("Failed to swap panels")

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

    def start_live_command(self, command: str) -> LiveStreamController:
        """Mount a live streaming output box in the agent panel and return its controller."""
        if self._agent_scroll is None:
            raise RuntimeError("Agent scroll panel not mounted")
        box = LiveStreamBox(command)
        self._agent_scroll.mount(box)
        self._scroll_end(self._agent_scroll)
        return LiveStreamControllerImpl(box)

    def mount_collapsible_plan(self, title: str, markdown_text: str) -> PlanAccordionController:
        """Mount an expandable plan accordion in the discuss panel and return its controller."""
        if self._discuss_scroll is None:
            raise RuntimeError("Discuss scroll panel not mounted")
        self._collapse_pending_thinking()
        self.activity(None)
        body = Markdown(markdown_text, classes="plan-markdown")
        accordion = PlanAccordion(body, title=title, collapsed=False)
        self._discuss_scroll.mount(accordion)
        self._scroll_end(self._discuss_scroll)
        return PlanAccordionControllerImpl(accordion)

    def update_plan_progress(self, *, phase: str, total_steps: int, steps_data: Sequence[dict[str, Any]]) -> None:
        """Update the fixed collapsible progress tracker in the discuss panel."""
        if self._plan_progress is not None:
            self._plan_progress.update_progress(phase, total_steps, steps_data)

    @staticmethod
    def _split_thinking(raw: str) -> tuple[str, str]:
        """Split raw reasoning into the first line (title) and the rest (body)."""
        stripped = raw.strip()
        if not stripped:
            return "thinking…", ""
        if "\n" in stripped:
            first_line, rest = stripped.split("\n", 1)
            first_line = first_line.strip()
            rest = rest.strip()
            return first_line or "thinking…", rest
        return stripped, ""

    def begin_thinking(self) -> None:
        """Start a collapsible reasoning block in the discuss panel."""
        if self._discuss_scroll is None:
            return
        self._collapse_pending_thinking()
        self.activity("thinking…")
        body = Static("", markup=False, classes="thinking-body")
        body.display = False
        self._thinking_body = body
        self._thinking_buffer = ""
        collapsible = Collapsible(body, title="thinking…", collapsed=False, classes="thinking")
        self._current_thinking_collapsible = collapsible
        self._discuss_scroll.mount(collapsible)
        self._scroll_end(self._discuss_scroll)

    def append_thinking(self, text: str) -> None:
        """Append a reasoning delta to the active block in the discuss panel."""
        if self._thinking_body is None:
            self.begin_thinking()
        self._thinking_buffer += text
        title, body_text = self._split_thinking(self._thinking_buffer)
        if self._current_thinking_collapsible is not None:
            self._current_thinking_collapsible.title = title
        if self._thinking_body is not None:
            if body_text:
                self._thinking_body.update(body_text)
                self._thinking_body.display = True
            else:
                self._thinking_body.display = False
        if self._discuss_scroll is not None:
            self._scroll_end(self._discuss_scroll)

    def end_thinking(self) -> None:
        """Finish streaming reasoning deltas; keep accordion open while response generates, and update activity."""
        if self._current_thinking_collapsible is not None:
            raw = self._thinking_buffer.strip()
            if raw:
                title, body_text = self._split_thinking(raw)
                self._current_thinking_collapsible.title = title
                if self._thinking_body is not None and body_text:
                    self._thinking_body.update(body_text)
                    self._thinking_body.display = True
        self.activity("generating response…")

    def _collapse_pending_thinking(self) -> None:
        """Collapse and finalize the reasoning block now that output or next stage is starting."""
        if self._current_thinking_collapsible is not None:
            raw = self._thinking_buffer.strip()
            if not raw:
                try:
                    self._current_thinking_collapsible.remove()
                except Exception:
                    pass
            else:
                title, body_text = self._split_thinking(raw)
                self._current_thinking_collapsible.title = title
                self._current_thinking_collapsible.collapsed = True
                if self._thinking_body is not None:
                    if body_text:
                        self._thinking_body.update(body_text)
                        self._thinking_body.display = True
                    else:
                        self._thinking_body.display = False
            self._current_thinking_collapsible = None
            self._thinking_body = None
            self._thinking_buffer = ""

    def _scroll_end(self, panel: VerticalScroll | None = None) -> None:
        """Follow the newest entry in the target panel."""
        target = panel or self._discuss_scroll
        if target is None:
            return
        panel_id = id(target)
        if panel_id in self._scroll_pending_panels:
            return
        self._scroll_pending_panels.add(panel_id)

        def _run() -> None:
            self._scroll_pending_panels.discard(panel_id)
            if target is not None:
                target.scroll_end(animate=False)

        self.call_after_refresh(_run)

    def _scroll_end_agent(self) -> None:
        """Specifically scroll the activity/agent panel to the bottom."""
        if self._agent_scroll is not None:
            self._scroll_end(self._agent_scroll)

    def activity(self, message: str | None) -> None:
        """Show or clear the activity indicator in the status bar."""
        self._activity = message
        if message is None:
            if self._spinner_timer is not None:
                self._spinner_timer.stop()
                self._spinner_timer = None
            self._render_status()
            return
        if self._spinner_timer is None:
            self._spinner_timer = self.set_interval(0.12, self._tick_spinner)
        self._tick_spinner()

    def set_status(self, **fields: str) -> None:
        """Update named status fields and re-render the footer and mode controls."""
        self._status.update({key: value for key, value in fields.items() if value is not None})
        self._render_topbar()
        self._render_status()

    async def ask(
        self, prompt: str, *, default: str | None = None, placeholder: str | None = None,
        secret: bool = False,
    ) -> str:
        """Read composed text from the composer (multi-line allowed)."""
        composer = self._composer
        if composer is None:
            return default or ""
        self._pending = asyncio.get_running_loop().create_future()
        if secret:
            secret_input = self.query_one("#secret-input", Input)
            secret_input.value = default or ""
            secret_input.placeholder = placeholder or prompt
            secret_input.display = True
            composer.display = False
            self.set_focus(secret_input)
            self.call_after_refresh(secret_input.focus)
            try:
                return await self._pending
            finally:
                secret_input.value = ""
                secret_input.display = False
                composer.display = True
                self._pending = None
                self.set_focus(composer)
                self.call_after_refresh(composer.focus)
        composer.load_text(default or "")
        composer.placeholder = placeholder or prompt or PLACEHOLDER
        composer.disabled = False
        self.set_focus(composer)
        self.call_after_refresh(composer.focus)
        composer.action_cursor_line_end()
        try:
            value = await self._pending
        finally:
            composer.load_text("")
            composer.placeholder = ""
            self._pending = None
        if value.strip():
            self.write(Text.assemble(("❯ ", palette.ACCENT), (value, palette.FOREGROUND)))
        return value

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Resolve a secret prompt without adding the value to transcript or history."""
        if event.input.id == "secret-input" and self._pending is not None and not self._pending.done():
            self._pending.set_result(event.value)

    async def ask_choice(
        self,
        question: str,
        options: Sequence[tuple[str, str]],
        *,
        default: str | None = None,
        command_handler: Any = None,
    ) -> str:
        """Present an interactive inline choice with active focus, substituting for composer."""
        choice_bar = self._choice_widget
        composer = self._composer
        if choice_bar is None or not options:
            return default or ""
        self._choice_future = asyncio.get_running_loop().create_future()
        self._choice_command_handler = command_handler
        choice_bar.set_choice(question, options, default)
        if composer:
            composer.display = False
        choice_bar.display = True
        choice_bar.focus()
        self.set_focus(choice_bar)
        self.call_after_refresh(choice_bar.focus)
        try:
            return await self._choice_future
        finally:
            self._clear_choice()

    def on_choice_bar_selected(self, event: ChoiceBar.Selected) -> None:
        if self._choice_future is not None and not self._choice_future.done():
            self._choice_future.set_result(event.key)

    def on_choice_bar_slash_requested(self, event: ChoiceBar.SlashRequested) -> None:
        if self._composer:
            self._composer.display = True
            self._composer.disabled = False
            self._composer.load_text("/")
            self.set_focus(self._composer)
            self.call_after_refresh(self._composer.focus)
            self._composer.action_cursor_line_end()

    def _clear_choice(self) -> None:
        if self._choice_widget:
            self._choice_widget.set_choice("", [])
            self._choice_widget.display = False
        if self._composer:
            self._composer.disabled = False
            self._composer.display = True
            self.set_focus(self._composer)
            self.call_after_refresh(self._composer.focus)
            self._composer.action_cursor_line_end()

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
        """Welcome the user with a warm greeting and visual roadmap."""
        self.write(Text.assemble(("✻ ", palette.ACCENT), (f"Welcome to {PRODUCT_NAME}!", palette.FOREGROUND)))
        self.write(Text("  Your interactive companion for guided security testing and learning.\n", style=palette.FOREGROUND))
        self.write(_process_diagram("scope"))
        self.write(Text("\n  I'll guide you step by step through exploring and testing your application.", style=palette.DIM))
        self.write(Text("  Ask questions anytime, or type /help for commands.\n", style=palette.DIM))

    def _render_topbar(self) -> None:
        if self._topbar is None:
            return
        line = Text()
        line.append("✻ ", style=palette.ACCENT)
        line.append(PRODUCT_NAME, style=palette.FOREGROUND)
        line.append(f"  v{__version__}", style=palette.DIM)
        if hasattr(self.runtime, "session_id") and self.runtime.session_id:
            line.append(f"   session {self.runtime.session_id[:8]}", style=palette.MUTED)
        self._topbar.update(line)

    def _render_status(self) -> None:
        if self._status_widget is None:
            return
        text = Text()
        if self._activity:
            text.append(f"{SPINNER[self._frame]} {self._activity}", style=palette.ACCENT)
            text.append("   ")
        model = self._status.get("model")
        if model:
            text.append(f"● {model}", style=palette.ACCENT)
            text.append("   ")
        mode = self._status.get("mode", "interactive")
        mode_style = palette.ACCENT if mode == "interactive" else palette.SECONDARY
        text.append("mode: ", style=palette.MUTED)
        text.append(f"[{mode}]", style=mode_style)
        text.append("   ")
        phase = self._status.get("phase")
        if phase:
            text.append("phase: ", style=palette.MUTED)
            text.append(f"[{phase}]", style=palette.SECONDARY)
            text.append("   ")
        perm = self._status.get("permissions")
        if perm:
            perm_style = palette.WARNING if perm == "ask" else (palette.SUCCESS if perm == "configured" else palette.ERROR)
            text.append("permissions: ", style=palette.MUTED)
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
        if not self._activity:
            return
        self._frame = (self._frame + 1) % len(SPINNER)
        self._render_status()

    def action_toggle_mode(self) -> None:
        """Toggle mode between interactive and auto."""
        current = self._status.get("mode", "interactive")
        nxt = "auto" if current == "interactive" else "interactive"
        self._status["mode"] = nxt
        if self._flow is not None and hasattr(self._flow, "set_mode"):
            self._flow.set_mode(nxt)
        self._render_status()
        self.notify(f"Mode switched to {nxt}", timeout=2)

    def action_cycle_permissions(self) -> None:
        """Cycle permissions between ask, auto, and configured."""
        current = self._status.get("permissions", "ask")
        order = ["ask", "auto", "configured"]
        idx = (order.index(current) + 1) % len(order) if current in order else 0
        nxt = order[idx]
        self._status["permissions"] = nxt
        if self._flow is not None and hasattr(self._flow, "set_permissions_preset"):
            self.run_worker(self._flow.set_permissions_preset(nxt), name="set_perm")
        self._render_status()
        self.notify(f"Permissions preset switched to {nxt}", timeout=2)

    # -- behaviour -----------------------------------------------------------

    def on_composer_submitted(self, event: Composer.Submitted) -> None:
        try:
            text = event.value.strip()
            token = text.split()[0] if text else ""
            if self._suggestions and text.startswith("/") and token not in COMMANDS and " " not in text:
                self._complete_suggestion()
                return
            if text.startswith("/") and self._choice_future is not None and not self._choice_future.done():
                if self._choice_command_handler:
                    self.run_worker(self._run_choice_command(text), name="choice_cmd")
                    return
            if self._composer is not None:
                self._composer.load_text("")
                self._composer.placeholder = ""
            if self._pending is not None and not self._pending.done():
                self._pending.set_result(text)
                return

            if not text:
                return

            if text.lower() in ("/pause", "pause"):
                self.action_pause_testing()
                return
            if text.lower() in ("/stop", "stop"):
                self.action_stop_testing()
                return
            if text.lower() in ("/resume", "resume", "/continue", "continue"):
                self.action_resume_testing()
                return

            if self._flow is not None:
                self.write(Text.assemble(("❯ ", palette.ACCENT), (text, palette.FOREGROUND)), target="discuss")
                if text.startswith("/"):
                    self.run_worker(self._flow.handle_command(text), name="live_cmd")
                else:
                    self.run_worker(self._flow.handle_live_message(text), name="live_discuss")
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
        total = len(self._suggestions)
        max_visible = 8
        if total <= max_visible:
            start_idx = 0
            visible = self._suggestions
        else:
            start_idx = max(0, min(self._suggestion_index - max_visible // 2, total - max_visible))
            visible = self._suggestions[start_idx : start_idx + max_visible]

        lines = Text()
        for idx, command in enumerate(visible):
            actual_idx = start_idx + idx
            if idx:
                lines.append("\n")
            is_active = (actual_idx == self._suggestion_index)
            prefix = "❯ " if is_active else "  "
            cmd_style = palette.ACCENT if is_active else palette.FOREGROUND
            lines.append(f"{prefix}{command:<16}", style=cmd_style)
            summary = COMMAND_SUMMARY.get(command, "")
            if summary:
                lines.append(f" {summary}", style=palette.DIM if not is_active else palette.MUTED)
        widget.update(lines)
        widget.display = True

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
            if self._choice_future is not None and not self._choice_future.done():
                if self._composer:
                    self._composer.load_text("")
                    self._composer.disabled = True
                if self._choice_widget:
                    self._choice_widget.focus()

    def set_execution_state(self, state: str) -> None:
        """Update the execution state: 'idle' (hidden), 'running' (pause/stop), or 'paused' (resume/stop)."""
        self._execution_state = state
        self._update_execution_toolbar()

    def _update_execution_toolbar(self) -> None:
        """Render the toolbar buttons to match the current execution lifecycle state."""
        if self._execution_toolbar is None:
            return
        if self._execution_state == "running":
            self._execution_toolbar.display = True
            if self._pause_btn:
                self._pause_btn.display = True
                self._pause_btn.update("⏸ Pause [Esc]")
            if self._stop_btn:
                self._stop_btn.display = True
                self._stop_btn.update("⏹ Stop")
            if self._resume_btn:
                self._resume_btn.display = False
        elif self._execution_state == "paused":
            self._execution_toolbar.display = True
            if self._pause_btn:
                self._pause_btn.display = False
            if self._resume_btn:
                self._resume_btn.display = True
                self._resume_btn.update("⏵ Resume")
            if self._stop_btn:
                self._stop_btn.display = True
                self._stop_btn.update("⏹ Stop")
        else:
            self._execution_toolbar.display = False
            if self._pause_btn:
                self._pause_btn.display = False
            if self._stop_btn:
                self._stop_btn.display = False
            if self._resume_btn:
                self._resume_btn.display = False

    def is_pause_requested(self) -> bool:
        return self._pause_requested

    def request_pause(self) -> None:
        self._pause_requested = True
        self.notify("Pausing execution after current step…", severity="warning", timeout=3)
        self.write(Text("⏸ Pause requested; stopping after current step…", style=palette.WARNING), target="discuss")

    def clear_pause_request(self) -> None:
        self._pause_requested = False

    def is_stop_requested(self) -> bool:
        return self._stop_requested

    def request_stop(self) -> None:
        self._stop_requested = True
        self.notify("Stopping execution…", severity="error", timeout=3)
        self.write(Text("⏹ Stop requested; canceling active pass…", style=palette.ERROR), target="discuss")

    def clear_stop_request(self) -> None:
        self._stop_requested = False

    def action_pause_testing(self) -> None:
        if self._execution_state == "running":
            self.request_pause()
            if self._pause_btn:
                self._pause_btn.update("⏸ Pausing…")

    def action_stop_testing(self) -> None:
        if self._execution_state == "running":
            self.request_stop()
            if self._stop_btn:
                self._stop_btn.update("⏹ Stopping…")
        elif self._execution_state == "paused":
            self.clear_pause_request()
            self.clear_stop_request()
            if self._flow is not None and hasattr(self._flow, "_paused_test_queue"):
                self._flow._paused_test_queue = None
            self.set_execution_state("idle")
            self.notify("Paused execution canceled.", severity="information", timeout=3)
            self.write(Text("⏹ Paused execution canceled.", style=palette.ERROR), target="discuss")

    def action_resume_testing(self) -> None:
        if self._execution_state == "paused":
            if self._resume_btn:
                self._resume_btn.update("⏵ Resuming…")
            if self._flow is not None:
                self.run_worker(self._flow.handle_command("/resume"), name="resume_cmd")
        elif self._flow is not None:
            self.run_worker(self._flow.handle_command("/resume"), name="resume_cmd")

    def on_click(self, event: events.Click) -> None:
        widget_id = getattr(event.widget, "id", None)
        if widget_id in ("swap-btn-agent", "swap-btn-discuss"):
            self.action_swap_panels()
        elif widget_id == "pause-btn":
            self.action_pause_testing()
        elif widget_id == "stop-btn":
            self.action_stop_testing()
        elif widget_id == "resume-btn":
            self.action_resume_testing()

    async def on_key(self, event: events.Key) -> None:
        """Capture keystrokes to ensure immediate typing and choice navigation without clicking."""
        if len(self.screen_stack) > 1:
            return

        if self._choice_widget is not None and self._choice_widget.display:
            if self.focused != self._choice_widget:
                self.set_focus(self._choice_widget)
                await self._choice_widget.on_key(event)
                event.stop()
            return

        if self._composer is not None and self._composer.display and not self._composer.disabled:
            if self.focused != self._composer:
                if event.is_printable or event.key in ("backspace", "delete", "enter", "tab", "left", "right", "up", "down", "home", "end"):
                    self.set_focus(self._composer)
                    await self._composer._on_key(event)
                    event.stop()

    def action_request_quit(self) -> None:
        self.exit()

    def action_scroll_transcript_up(self) -> None:
        """Scroll the active panel up one page."""
        panel = self._agent_scroll if (self._agent_scroll and self._agent_scroll.has_focus) else self._discuss_scroll
        if panel is not None:
            panel.scroll_page_up(animate=False)

    def action_scroll_transcript_down(self) -> None:
        """Scroll the active panel down one page."""
        panel = self._agent_scroll if (self._agent_scroll and self._agent_scroll.has_focus) else self._discuss_scroll
        if panel is not None:
            panel.scroll_page_down(animate=False)

    async def _run_flow(self) -> None:
        """Run the flow, rebinding the runtime whenever a resume is requested."""
        try:
            while True:
                flow = EngagementFlow(self.runtime, self)
                self._flow = flow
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
