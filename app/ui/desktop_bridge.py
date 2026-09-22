"""Desktop UI bridge conforming to the UI Protocol in app.ui.base.

Emits structured JSON events over stdout and reads user inputs / approvals / direct actions
from stdin. This allows the Electron desktop shell to communicate directly
with the engagement flow without requiring a local HTTP server.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import uuid
from collections.abc import Coroutine, Sequence
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from app.config import dylen_home
from app.flow import EngagementFlow, ResumeRequest
from app.providers.catalog import MODEL_CATALOG
from app.security.redaction import redact
from app.startup import Runtime
from app.storage.blobs import BlobStore
from app.storage.session_dir import append_transcript, read_transcript
from app.ui.base import LiveStreamController, PlanAccordionController, UI

logger = logging.getLogger(__name__)

_TRANSCRIPT_UI_EVENTS = {"write", "user_message", "plan_mount", "plan_collapse", "plan_expand"}


def _serialize_renderable(content: Any) -> str:
    """Convert a Rich renderable or string to plain text / markdown string."""
    if isinstance(content, str):
        return content
    if isinstance(content, Text):
        return content.plain
    if isinstance(content, Panel):
        title = _serialize_renderable(content.title).strip() if content.title is not None else ""
        body = _serialize_renderable(content.renderable).strip()
        if title:
            return f"**{title}**\n\n{body}"
        return body
    console = Console(file=None, width=120, record=True)
    console.print(content)
    return console.export_text().rstrip()


class DesktopLiveStreamController(LiveStreamController):
    """Controls a live streaming command output box for the desktop client."""

    def __init__(self, stream_id: str, bridge: DesktopUI) -> None:
        self._stream_id = stream_id
        self._bridge = bridge

    def append_chunk(self, text: str) -> None:
        """Stream a chunk of stdout/stderr to the frontend."""
        self._bridge.emit("command_chunk", {"id": self._stream_id, "text": text})

    def finish(self, status: str, exit_code: int | None = None, duration_ms: int | None = None) -> None:
        """Finalize the command stream."""
        self._bridge.emit(
            "command_finish",
            {
                "id": self._stream_id,
                "status": status,
                "exit_code": exit_code,
                "duration_ms": duration_ms,
            },
        )


class DesktopPlanAccordionController(PlanAccordionController):
    """Controls a collapsible plan accordion in the desktop UI."""

    def __init__(self, plan_id: str, bridge: DesktopUI) -> None:
        self._plan_id = plan_id
        self._bridge = bridge

    def collapse(self, title: str | None = None) -> None:
        """Notify the frontend to collapse the plan accordion."""
        self._bridge.emit("plan_collapse", {"id": self._plan_id, "title": title})

    def expand(self, title: str | None = None) -> None:
        """Notify the frontend to expand the plan accordion."""
        self._bridge.emit("plan_expand", {"id": self._plan_id, "title": title})


class DesktopUI(UI):
    """Desktop presentation surface communicating with Electron over stdio JSON events."""

    def __init__(self, runtime: Runtime) -> None:
        self.runtime = runtime
        self._pending_requests: dict[str, asyncio.Future[Any]] = {}
        self._pending_request_types: dict[str, str] = {}
        self._pause_requested = False
        self._stop_requested = False
        self._execution_state = "idle"
        self.flow: EngagementFlow | None = None
        self._flow_task: asyncio.Task[None] | None = None
        self._session_tasks: set[asyncio.Task[Any]] = set()
        self._requested_session_id: str | None = None
        self._replaying_transcript = False
        self._active_thinking: list[str] | None = None
        self._completed_thinking: str | None = None

    def emit(self, event_type: str, data: dict[str, Any]) -> None:
        """Emit a structured event line to stdout."""
        event_data = dict(data)
        if event_type in _TRANSCRIPT_UI_EVENTS and "timestamp" not in event_data:
            event_data["timestamp"] = datetime.now(timezone.utc).isoformat()
        if not self._replaying_transcript:
            self._persist_ui_event(event_type, event_data)
        payload = {"event": event_type, "data": event_data}
        line = json.dumps(payload)
        sys.stdout.write(line + "\n")
        sys.stdout.flush()

    def _persist_ui_event(self, event_type: str, data: dict[str, Any]) -> None:
        """Append one redacted user-facing event to the ordered session transcript."""
        if event_type not in _TRANSCRIPT_UI_EVENTS:
            return
        if event_type == "write" and data.get("target", "discuss") != "discuss":
            return
        persisted_data = dict(data)
        has_thinking = event_type in {"write", "plan_mount"} and bool(self._completed_thinking)
        if has_thinking:
            persisted_data["thinking"] = self._completed_thinking
        try:
            serialized = redact(json.dumps({"event": event_type, "data": persisted_data}, default=str))
            append_transcript(self.runtime.session_id, {"type": "ui_event", "payload": json.loads(serialized)})
        except (OSError, TypeError, ValueError):
            logger.exception("Could not persist desktop transcript event %s", event_type)
        finally:
            if has_thinking:
                self._completed_thinking = None

    def _persist_user_message(self, content: str) -> None:
        """Persist a locally rendered operator message without emitting it twice."""
        self._persist_ui_event(
            "user_message",
            {"content": content, "timestamp": datetime.now(timezone.utc).isoformat()},
        )

    def replay_transcript(self, session_id: str) -> set[str]:
        """Replay ordered desktop conversation events and attached reasoning blocks."""
        event_types: set[str] = set()
        self._replaying_transcript = True
        try:
            for item in read_transcript(session_id):
                if item.get("type") != "ui_event":
                    continue
                payload = item.get("payload")
                if not isinstance(payload, dict):
                    continue
                event_type = payload.get("event")
                data = payload.get("data")
                if event_type not in _TRANSCRIPT_UI_EVENTS or not isinstance(data, dict):
                    continue
                self.emit(event_type, data)
                event_types.add(event_type)
                if event_type == "plan_mount" and isinstance(data.get("markdown"), str):
                    event_types.add(f"plan_document:{data['markdown']}")
        finally:
            self._replaying_transcript = False
        return event_types

    async def emit_catalogs(self) -> None:
        """Send recent sessions list and available models catalog to desktop client."""
        # 1. Models catalog
        models_list = [
            {
                "id": "deepseek-v4.1-flash",
                "name": "DeepSeek V4.1 Flash",
                "family": "deepseek",
                "reasoning_levels": ["minimal", "low", "medium", "high", "xhigh"],
                "default_reasoning": "medium",
                "description": "Fast DeepSeek chat model (Default). High reasoning capability.",
            },
            {
                "id": "glm-5.3",
                "name": "GLM 5.3",
                "family": "glm",
                "reasoning_levels": ["off", "on"],
                "default_reasoning": "on",
                "description": "General Language Model v5.3 for reasoning & complex tool use.",
            },
            {
                "id": "glm-5.2",
                "name": "GLM 5.2",
                "family": "glm",
                "reasoning_levels": ["off", "on"],
                "default_reasoning": "on",
                "description": "Stable GLM 5.2 chat model.",
            },
            {
                "id": "kimi-k2.7-code",
                "name": "Kimi K2.7 Code",
                "family": "kimi",
                "reasoning_levels": ["off", "on"],
                "default_reasoning": "on",
                "description": "Specialized coding and payload analysis model.",
            },
            {
                "id": "mimo-v2.5-pro",
                "name": "MiMo V2.5 Pro",
                "family": "mimo",
                "reasoning_levels": ["low", "medium", "high"],
                "default_reasoning": "medium",
                "description": "Pro-tier multi-modal reasoning engine.",
            },
            {
                "id": "qwen3.8-max",
                "name": "Qwen 3.8 Max",
                "family": "qwen",
                "reasoning_levels": ["low", "medium", "high"],
                "default_reasoning": "medium",
                "description": "Anthropic-wire compatible Qwen 3.8 high-capacity model.",
            },
            {
                "id": "muse-spark-1.3-contributor",
                "name": "Muse Spark 1.3",
                "family": "muse-spark",
                "reasoning_levels": ["low", "medium", "high"],
                "default_reasoning": "medium",
                "description": "OpenAI Responses wire model with structured outputs.",
            },
        ]
        self.emit(
            "models_catalog",
            {
                "models": models_list,
                "current": self.runtime.config.default_model,
            },
        )

        # 2. Sessions catalog
        sessions_data: list[dict[str, Any]] = []
        seen_ids: set[str] = set()

        # Database sessions
        try:
            recent_rows = await self.runtime.repositories.sessions.list_recent(limit=100)
            for s, eng_name in recent_rows:
                seen_ids.add(s.id)
                title = eng_name or f"Engagement {s.id[:8]}"
                sessions_data.append({
                    "id": s.id,
                    "title": title,
                    "model": s.model or self.runtime.config.default_model,
                    "started_at": s.started_at.isoformat() if s.started_at else None,
                    "last_seen_at": s.last_seen_at.isoformat() if s.last_seen_at else None,
                })
        except Exception as exc:
            logger.debug("Database session lookup: %s", exc)

        # Filesystem session directories (~/.dylen-pt/sessions/ and ~/.dylen/sessions/)
        candidate_dirs = [
            dylen_home() / "sessions",
            Path.home() / ".dylen" / "sessions",
        ]
        for s_dir in candidate_dirs:
            try:
                if s_dir.exists() and s_dir.is_dir():
                    for p in sorted(s_dir.iterdir(), key=lambda x: x.stat().st_mtime if x.exists() else 0, reverse=True):
                        if not p.is_dir() or p.name in seen_ids:
                            continue
                        seen_ids.add(p.name)
                        name_str = f"Engagement {p.name[:8]}"
                        started_iso = None
                        last_seen_iso = None

                        try:
                            stat = p.stat()
                            from datetime import datetime, timezone
                            last_seen_iso = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat()
                            started_iso = datetime.fromtimestamp(stat.st_ctime, tz=timezone.utc).isoformat()
                        except Exception:
                            pass

                        # 1. Try reading state.md
                        state_file = p / "state.md"
                        if state_file.exists():
                            try:
                                lines = state_file.read_text(encoding="utf-8").splitlines()
                                for line in lines:
                                    stripped = line.strip()
                                    if stripped.startswith("# ") and len(stripped) > 2:
                                        name_str = stripped.replace("# ", "").strip()
                                        break
                                    if stripped.lower().startswith("target:") or stripped.lower().startswith("engagement:"):
                                        name_str = stripped.split(":", 1)[1].strip()
                                        break
                            except Exception:
                                pass

                        # 2. If title still default, try reading transcript.jsonl
                        if name_str == f"Engagement {p.name[:8]}":
                            t_file = p / "transcript.jsonl"
                            if t_file.exists():
                                try:
                                    with open(t_file, encoding="utf-8") as tf:
                                        for line in tf:
                                            if not line.strip():
                                                continue
                                            ev = json.loads(line.strip())
                                            if isinstance(ev, dict):
                                                if ev.get("target"):
                                                    name_str = f"Target: {ev['target']}"
                                                    break
                                                if ev.get("engagement_name"):
                                                    name_str = str(ev["engagement_name"])
                                                    break
                                except Exception:
                                    pass

                        sessions_data.append({
                            "id": p.name,
                            "title": name_str,
                            "model": self.runtime.config.default_model,
                            "started_at": started_iso,
                            "last_seen_at": last_seen_iso,
                        })
            except Exception as exc:
                logger.debug("Filesystem session scan for %s: %s", s_dir, exc)

        # Also inspect ~/.dylen-pt/scopes and ~/.dylen/scopes
        for sc_dir in [dylen_home() / "scopes", Path.home() / ".dylen" / "scopes"]:
            try:
                if sc_dir.exists() and sc_dir.is_dir():
                    for sc in sorted(sc_dir.iterdir(), key=lambda x: x.stat().st_mtime if x.exists() else 0, reverse=True):
                        if sc.is_file() and sc.suffix in (".yaml", ".yml"):
                            base_stem = sc.stem
                            if base_stem not in seen_ids:
                                seen_ids.add(base_stem)
                                sessions_data.append({
                                    "id": f"scope:{base_stem}",
                                    "title": f"Scope: {base_stem}",
                                    "model": self.runtime.config.default_model,
                                    "started_at": None,
                                    "last_seen_at": None,
                                })
            except Exception:
                pass

        # Also parse REPL history for recent targets if any
        for h_file in [dylen_home() / "history", Path.home() / ".dylen" / "history"]:
            try:
                if h_file.exists() and h_file.is_file():
                    h_lines = h_file.read_text(encoding="utf-8").splitlines()
                    for h_line in reversed(h_lines):
                        item = h_line.strip()
                        if item and not item.startswith("/") and len(item) > 3:
                            h_id = f"hist:{abs(hash(item)) % 100000000}"
                            if h_id not in seen_ids and item not in [s["title"] for s in sessions_data]:
                                seen_ids.add(h_id)
                                sessions_data.append({
                                    "id": h_id,
                                    "title": item if len(item) <= 40 else item[:37] + "...",
                                    "model": self.runtime.config.default_model,
                                    "started_at": None,
                                    "last_seen_at": None,
                                })
                                if len(sessions_data) >= 30:
                                    break
            except Exception:
                pass

        self.emit("sessions_catalog", {"sessions": sessions_data, "current_id": self.runtime.session_id})

    def write(self, content: Any, *, target: str = "discuss") -> Any:
        """Append text or renderable to a target panel."""
        text = _serialize_renderable(content)
        is_md = target == "discuss" or isinstance(content, (str, Panel))
        self.emit("write", {"target": target, "content": text, "is_markdown": is_md})

    def write_markdown(self, text: str, *, target: str = "discuss") -> None:
        """Append markdown text to a target panel."""
        self.emit("write", {"target": target, "content": text, "is_markdown": True})

    def write_user_message(self, text: str) -> None:
        """Append an operator message with user directionality."""
        self.emit("user_message", {"content": text})

    def write_agent(self, content: Any) -> None:
        """Append content directly to the agent panel."""
        self.write(content, target="agent")

    def write_discuss(self, content: Any) -> None:
        """Append content directly to the discuss panel."""
        self.write(content, target="discuss")

    def clear(self, target: str = "all") -> None:
        """Clear specified target panel."""
        self.emit("clear", {"target": target})

    def set_split_mode(self, enabled: bool) -> None:
        """Toggle split mode view."""
        self.emit("split_mode", {"enabled": enabled})

    def set_composer_enabled(self, enabled: bool) -> None:
        """Enable or disable user input composer."""
        self.emit("composer_state", {"enabled": enabled})

    def set_panel_split(self, agent_percent: int) -> None:
        """Set split percentage."""
        self.emit("panel_split", {"agent_percent": agent_percent})

    def begin_thinking(self) -> None:
        """Start reasoning block."""
        self._active_thinking = []
        self._completed_thinking = None
        self.emit("thinking_start", {})

    def append_thinking(self, text: str) -> None:
        """Append reasoning chunk."""
        if self._active_thinking is not None:
            self._active_thinking.append(text)
        self.emit("thinking_chunk", {"text": text})

    def end_thinking(self) -> None:
        """Close reasoning block."""
        if self._active_thinking is not None:
            completed = "".join(self._active_thinking)
            self._completed_thinking = completed if completed.strip() else None
        self._active_thinking = None
        self.emit("thinking_end", {})

    def activity(self, message: str | None) -> None:
        """Update working indicator."""
        self.emit("activity", {"message": message})

    def set_status(self, **fields: str) -> None:
        """Update status bar metadata."""
        session_id = fields.get("session_id")
        if session_id and session_id != self.runtime.session_id:
            self.runtime = replace(self.runtime, session_id=session_id, blobs=BlobStore(session_id))
        self.emit("status", fields)

    def start_live_command(self, command: str) -> LiveStreamController:
        """Mount a live command stream."""
        stream_id = str(uuid.uuid4())
        self.emit("command_start", {"id": stream_id, "command": command})
        return DesktopLiveStreamController(stream_id, self)

    def mount_collapsible_plan(self, title: str, markdown_text: str) -> PlanAccordionController:
        """Mount an expandable plan."""
        plan_id = str(uuid.uuid4())
        self.emit("plan_mount", {"id": plan_id, "title": title, "markdown": markdown_text})
        return DesktopPlanAccordionController(plan_id, self)

    def update_plan_progress(self, *, phase: str, total_steps: int, steps_data: Sequence[dict[str, Any]]) -> None:
        """Update plan execution tracker."""
        self.emit(
            "plan_progress",
            {"phase": phase, "total_steps": total_steps, "steps": list(steps_data)},
        )

    async def _request_response(self, event_type: str, data: dict[str, Any]) -> Any:
        """Helper to send a request to the desktop client and await its answer."""
        request_id = str(uuid.uuid4())
        data["request_id"] = request_id
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending_requests[request_id] = future
        self._pending_request_types[request_id] = event_type
        self.emit(event_type, data)
        try:
            return await future
        finally:
            self._pending_requests.pop(request_id, None)
            self._pending_request_types.pop(request_id, None)

    async def ask(self, prompt: str, *, default: str | None = None, placeholder: str | None = None) -> str:
        """Prompt the user for a text response."""
        res = await self._request_response(
            "ask_prompt",
            {"prompt": prompt, "default": default, "placeholder": placeholder},
        )
        return str(res or "")

    async def ask_choice(
        self,
        question: str,
        options: Sequence[tuple[str, str]],
        *,
        default: str | None = None,
        command_handler: Any = None,
    ) -> str:
        """Present a choice to the user (e.g. ScopeGate approval, mode select)."""
        options_list = [{"key": k, "label": label} for k, label in options]
        res = await self._request_response(
            "ask_choice",
            {"question": question, "options": options_list, "default": default},
        )
        return str(res or (options[0][0] if options else ""))

    async def select_list(self, title: str, options: Sequence[tuple[str, str]]) -> str | None:
        """Present a modal list selector."""
        options_list = [{"key": k, "label": label} for k, label in options]
        res = await self._request_response(
            "select_list",
            {"title": title, "options": options_list},
        )
        return str(res) if res is not None else None

    async def edit_text(self, initial: str, suffix: str) -> str:
        """Request the desktop client to edit text in-place."""
        res = await self._request_response(
            "edit_text",
            {"initial": initial, "suffix": suffix},
        )
        return str(res or initial)

    def is_pause_requested(self) -> bool:
        return self._pause_requested

    def request_pause(self) -> None:
        self._pause_requested = True
        self.emit("pause_requested", {})

    def clear_pause_request(self) -> None:
        self._pause_requested = False

    def is_stop_requested(self) -> bool:
        return self._stop_requested

    def request_stop(self) -> None:
        self._stop_requested = True
        self.emit("stop_requested", {})

    def clear_stop_request(self) -> None:
        self._stop_requested = False

    def set_execution_state(self, state: str) -> None:
        self._execution_state = state
        self.emit("execution_state", {"state": state})

    def request_resume(self, session_id: str) -> None:
        """Interrupt current prompt or execution and switch/start a session."""
        switching = self._requested_session_id is not None
        self._requested_session_id = session_id
        if switching:
            return
        if self._flow_task and not self._flow_task.done():
            self._flow_task.cancel()
        for task in self._session_tasks:
            task.cancel()

    def _start_session_task(self, operation: Coroutine[Any, Any, Any]) -> None:
        """Track side conversations and commands so switching cannot leave them running."""
        def finished(task: asyncio.Task[Any]) -> None:
            """Route session switches and report operation failures without raw errors."""
            self._session_tasks.discard(task)
            if task.cancelled():
                return
            error = task.exception()
            if isinstance(error, ResumeRequest):
                self.request_resume(error.session_id)
            elif error is not None:
                logger.error("Desktop session action failed", exc_info=(type(error), error, error.__traceback__))
                self.emit("error", {"message": "I couldn't complete that action. Please try again."})

        task = asyncio.create_task(operation)
        self._session_tasks.add(task)
        task.add_done_callback(finished)

    def handle_incoming_message(self, message_str: str) -> None:
        """Parse incoming JSON from stdin."""
        try:
            msg = json.loads(message_str.strip())
        except Exception:
            logger.warning("Invalid JSON from stdin: %s", message_str)
            return

        msg_type = msg.get("type")
        request_id = msg.get("request_id")
        val = msg.get("value")

        if self._requested_session_id is not None and msg_type not in ("resume_session", "new_session"):
            return

        if (msg_type == "response" or msg_type == "action") and self._pending_requests:
            if request_id:
                fut = self._pending_requests.get(request_id)
                if fut is not None and not fut.done():
                    if self._pending_request_types.get(request_id) == "ask_prompt" and val is not None:
                        self._persist_user_message(str(val))
                    fut.set_result(val)
            else:
                for req_id, fut in list(self._pending_requests.items()):
                    if not fut.done():
                        if self._pending_request_types.get(req_id) == "ask_prompt" and val is not None:
                            self._persist_user_message(str(val))
                        fut.set_result(val)
                        break
        elif msg_type == "action":
            val_str = str(val or "").strip()
            if not val_str:
                return
            self._persist_user_message(val_str)
            if val_str.startswith("/resume"):
                parts = val_str.split(maxsplit=1)
                arg = parts[1] if len(parts) > 1 else ""
                if self.flow:
                    self._start_session_task(self.flow._handle_resume(arg))
            elif val_str.startswith("/model"):
                parts = val_str.split(maxsplit=1)
                arg = parts[1] if len(parts) > 1 else ""
                if self.flow:
                    self._start_session_task(self.flow._handle_model(arg))
            elif val_str.startswith("/scope"):
                parts = val_str.split(maxsplit=1)
                arg = parts[1] if len(parts) > 1 else ""
                if self.flow:
                    self._start_session_task(self.flow._handle_scope(arg))
            elif val_str.startswith("/") and self.flow:
                self._start_session_task(self.flow.handle_command(val_str))
            elif self.flow:
                self._start_session_task(self.flow.handle_live_message(val_str))
        elif msg_type in ("get_catalogs", "ready", "get_sessions", "refresh_sessions"):
            asyncio.create_task(self.emit_catalogs())
        elif msg_type == "resume_session":
            session_id = msg.get("session_id")
            if session_id:
                self.request_resume(session_id)
        elif msg_type == "new_session":
            from app.startup import new_session_id
            new_id = new_session_id()
            self.request_resume(new_id)
        elif msg_type == "set_thinking_level":
            level = msg.get("level")
            if level:
                self.runtime.config.thinking_level = str(level)
                if self.flow:
                    self.flow.config.thinking_level = str(level)
                self.emit("status", {"thinking_level": str(level)})
        elif msg_type == "set_model":
            model_id = msg.get("model")
            if model_id:
                self.runtime.config.default_model = str(model_id)
                if self.flow:
                    self.flow.config.default_model = str(model_id)
                    self._start_session_task(self.flow._handle_model(model_id))
                self.emit("status", {"model": str(model_id)})
        elif msg_type == "set_permission":
            preset = msg.get("preset")
            if preset and self.flow:
                self._start_session_task(self.flow.set_permissions_preset(preset))
        elif msg_type == "set_mode":
            mode = msg.get("mode")
            if mode and self.flow:
                self.flow.set_mode(mode)
        elif msg_type == "pause":
            self.request_pause()
            if self._pending_requests:
                for req_id, fut in list(self._pending_requests.items()):
                    if not fut.done():
                        fut.set_result("/pause")
                        break
        elif msg_type == "stop":
            self.request_stop()
            if self._pending_requests:
                for req_id, fut in list(self._pending_requests.items()):
                    if not fut.done():
                        fut.set_result("/stop")
                        break
        elif msg_type == "resume_state":
            self.clear_pause_request()
            self.clear_stop_request()

    async def start_stdin_reader(self) -> None:
        """Async loop reading stdin lines in executor."""
        loop = asyncio.get_running_loop()
        while True:
            try:
                line = await loop.run_in_executor(None, sys.stdin.readline)
                if not line:
                    break
                self.handle_incoming_message(line)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.debug("Error in stdin reader: %s", exc)
                break


async def run_desktop_flow(runtime: Runtime) -> None:
    """Run the engagement flow in desktop headless bridge mode."""
    ui = DesktopUI(runtime)
    reader_task = asyncio.create_task(ui.start_stdin_reader())
    try:
        await ui.emit_catalogs()
        while True:
            session_id = ui._requested_session_id
            if session_id is not None:
                ui._requested_session_id = None
                ui.runtime = replace(ui.runtime, session_id=session_id, blobs=BlobStore(session_id))
                ui.clear_pause_request()
                ui.clear_stop_request()
                ui.set_execution_state("idle")
                ui.emit("session_resumed", {"session_id": session_id})
                await ui.emit_catalogs()
                if ui._requested_session_id is not None:
                    continue
            flow = EngagementFlow(ui.runtime, ui)
            ui.flow = flow
            ui._flow_task = asyncio.create_task(flow.run())
            try:
                await ui._flow_task
            except asyncio.CancelledError:
                if ui._requested_session_id is None:
                    raise
            finally:
                pending_tasks = list(ui._session_tasks)
                for task in pending_tasks:
                    task.cancel()
                await asyncio.gather(*pending_tasks, return_exceptions=True)
                ui.flow = None
            if ui._requested_session_id is None:
                break
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.exception("Desktop flow error: %s", exc)
        ui.emit("error", {"message": "An error occurred in the pentesting engine."})
    finally:
        reader_task.cancel()
