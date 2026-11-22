"""Desktop UI bridge conforming to the UI Protocol in app.ui.base.

Emits structured JSON events over stdout and reads user inputs / approvals / direct actions
from stdin. This allows the Electron desktop shell to communicate directly
with the engagement flow without requiring a local HTTP server.
"""

from __future__ import annotations

import asyncio
from base64 import b64encode
import hashlib
import json
import logging
import re
import sys
import uuid
from collections import deque
from collections.abc import Callable, Coroutine, Sequence
from dataclasses import replace
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from app.config import dylen_home
from app.agent.schemas import RunScriptAction, ShellAction
from app.flow import EngagementFlow, ResumeRequest
from app.providers.catalog import MODEL_CATALOG
from app.security.redaction import redact
from app.security.policy import DiscoveryPolicy, RateLimitPolicy, save_engagement_policy
from app.security.rate_exceptions import RateExceptionGrant
from app.startup import Runtime
from app.storage.blobs import BlobStore
from app.storage.session_dir import append_transcript, read_transcript
from app.tools.workspace import is_workspace_image, list_workspace_files, read_workspace_file, read_workspace_image, workspace_dir, write_workspace_file
from app.ui.base import LiveStreamController, PlanAccordionController, UI

logger = logging.getLogger(__name__)

_TRANSCRIPT_UI_EVENTS = {"write", "observation", "step_result", "user_message", "plan_mount", "plan_collapse", "plan_expand", "script_answer"}
_ACTIVE_SESSION_FILE = "desktop-active-session"
_TESTS_OUTPUT_LIMIT = 100_000
_TERMINAL_ESCAPE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\)|[@-_])")
_TERMINAL_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def _terminal_safe(text: str) -> str:
    """Strip escape sequences and control bytes from text that did not come from a PTY."""
    return _TERMINAL_CONTROL.sub("", _TERMINAL_ESCAPE.sub("", text))


async def _initial_desktop_session(runtime: Runtime) -> str:
    """Reopen the last desktop session, or the latest authorized one on first use."""
    path = dylen_home() / _ACTIVE_SESSION_FILE
    try:
        saved = path.read_text(encoding="utf-8").strip() if path.exists() else ""
    except OSError:
        logger.exception("Could not read the active desktop session")
        saved = ""
    if re.fullmatch(r"ses_[0-9a-f]{32}", saved):
        session = await runtime.repositories.sessions.get(saved)
        if session is not None and session.engagement_id is not None:
            return saved
    for session, _ in await runtime.repositories.sessions.list_recent(limit=100):
        if session.engagement_id is not None:
            return session.id
    return runtime.session_id


def _remember_desktop_session(session_id: str) -> None:
    """Keep the selected session available across desktop restarts."""
    try:
        (dylen_home() / _ACTIVE_SESSION_FILE).write_text(session_id, encoding="utf-8")
    except OSError:
        logger.exception("Could not save the active desktop session")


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
    with StringIO() as output:
        Console(file=output, width=120, color_system=None).print(content)
        return output.getvalue().rstrip()


class DesktopLiveStreamController(LiveStreamController):
    """Controls a live streaming command output box for the desktop client."""

    def __init__(self, stream_id: str, bridge: DesktopUI) -> None:
        self._stream_id = stream_id
        self._bridge = bridge
        self._output = ""

    def append_chunk(self, text: str) -> None:
        """Stream redacted snapshots so secrets split across chunks stay hidden."""
        self._output = (self._output + text)[:100_000]
        self._bridge.emit("command_chunk", {"id": self._stream_id, "text": redact(self._output), "replace": True})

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
        self._pending_request_details: dict[str, tuple[str, bool]] = {}
        self._pending_trusted_decisions: dict[str, tuple[str, set[str], asyncio.Future[str]]] = {}
        self._pause_requested = False
        self._stop_requested = False
        self._execution_state = "idle"
        self._workspace_policy_context: tuple[str, str | None] | None = None
        self.flow: EngagementFlow | None = None
        self._pending_experience: str | None = None
        self._renderer_ready = asyncio.Event()
        self._renderer_instance_id: str | None = None
        self._flow_task: asyncio.Task[None] | None = None
        self._session_tasks: set[asyncio.Task[Any]] = set()
        self._requested_session_id: str | None = None
        self._replaying_transcript = False
        self._active_thinking: list[str] | None = None
        self._completed_thinking: str | None = None
        self._runtime_suspended = False
        self._command_ids: deque[str] = deque(maxlen=512)
        self._command_id_set: set[str] = set()
        self._shell_input_buffers: dict[str, tuple[Any, str, bool]] = {}
        self._shell_input_locks: dict[str, asyncio.Lock] = {}
        self._shell_prewarm: dict[str, str] = {}
        self._terminal_streams: dict[tuple[str, str], Callable[[dict[str, Any]], None]] = {}
        self._tests_context: tuple[str, str] | None = None
        self._tests_log = ""
        self._tests_seq = 0
        self._tests_cursor = 0
        self._tests_truncated = False
        self._tests_action_ids: set[int] = set()

    def emit(self, event_type: str, data: dict[str, Any], *, persist: bool = True) -> None:
        """Emit a structured event line to stdout."""
        event_data = dict(data)
        if event_type in _TRANSCRIPT_UI_EVENTS and "timestamp" not in event_data:
            event_data["timestamp"] = datetime.now(timezone.utc).isoformat()
        if persist and not self._replaying_transcript:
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

    def replay_transcript(self, session_id: str, action_commands: dict[int, str] | None = None) -> set[str]:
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
                if event_type == "observation" and not data.get("command") and data.get("action_id") is not None:
                    command = (action_commands or {}).get(data["action_id"])
                    if command:
                        data = {**data, "command": redact(command)}
                self.emit(event_type, data)
                event_types.add(event_type)
                if event_type == "observation" and data.get("action_id") is not None:
                    event_types.add(f"observation_action:{data['action_id']}")
                if event_type == "plan_mount" and isinstance(data.get("markdown"), str):
                    event_types.add(f"plan_document:{data['markdown']}")
        finally:
            self._replaying_transcript = False
        return event_types

    async def emit_catalogs(self) -> None:
        """Send recent sessions list and available models catalog to desktop client."""
        active_session = await self.runtime.repositories.sessions.get(self.runtime.session_id)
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
                "reasoning_levels": ["low", "high", "max"],
                "default_reasoning": "max",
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
                "id": "mimo-v2.6-pro",
                "name": "MiMo V2.6 Pro",
                "family": "mimo",
                "reasoning_levels": ["low", "medium", "high"],
                "default_reasoning": "medium",
                "description": "Pro-tier multi-modal reasoning engine.",
            },
            {
                "id": "qwen4-max",
                "name": "Qwen 4 Max",
                "family": "qwen",
                "reasoning_levels": ["low", "medium", "high"],
                "default_reasoning": "medium",
                "description": "Anthropic-wire compatible Qwen 4 Max high-capacity model.",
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
                "current": active_session.model if active_session is not None else self.runtime.config.default_model,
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

        database_count = len(sessions_data)
        if sessions_data:
            self.emit("sessions_catalog", {"sessions": sessions_data, "current_id": self.runtime.session_id})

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

        if not database_count or len(sessions_data) != database_count:
            self.emit("sessions_catalog", {"sessions": sessions_data, "current_id": self.runtime.session_id})

    def write(self, content: Any, *, target: str = "discuss") -> Any:
        """Append text or renderable to a target panel."""
        text = redact(_serialize_renderable(content))
        is_md = target == "discuss" or isinstance(content, (str, Panel))
        self.emit("write", {"target": target, "content": text, "is_markdown": is_md})

    def write_markdown(self, text: str, *, target: str = "discuss") -> None:
        """Append markdown text to a target panel."""
        self.emit("write", {"target": target, "content": redact(text), "is_markdown": True})

    def write_user_message(self, text: str) -> None:
        """Append an operator message with user directionality."""
        self.emit("user_message", {"content": redact(text)})

    def write_agent(self, content: Any) -> None:
        """Append content directly to the agent panel."""
        self.write(content, target="agent")

    def write_observation(self, observation: Any, *, replayed: bool = False) -> None:
        """Send one structured action result to the activity feed and transcript."""
        self.emit("observation", {
            "kind": observation.kind,
            "status": observation.status,
            "command": redact(observation.command) if observation.command else None,
            "output": redact(observation.output or observation.persisted or observation.summary),
            "action_id": observation.action_id,
            "evidence_id": observation.evidence_id,
            "exit_code": observation.exit_code,
            "scope_rule": redact(observation.scope_rule) if observation.scope_rule else None,
        }, persist=not replayed)
        self._append_test_entry(observation, replayed=replayed)

    def _tests_job_id(self) -> str:
        """Return the synthetic read-only job id for this session's Tests tab."""
        return f"tests-{self.runtime.session_id}"

    def _append_test_entry(self, observation: Any, *, replayed: bool) -> None:
        """Append one managed action result to the session's Tests tab."""
        text = getattr(observation, "test_entry", None)
        flow = self.flow
        if replayed or not text or flow is None or flow.engagement is None:
            return
        engagement_id = str(flow.engagement.id)
        session_id = self.runtime.session_id
        if self._tests_context != (engagement_id, session_id):
            self._tests_context = (engagement_id, session_id)
            self._tests_log = ""
            self._tests_seq = 0
            self._tests_cursor = 0
            self._tests_truncated = False
            self._tests_action_ids = set()
        action_id = getattr(observation, "action_id", None)
        if isinstance(action_id, int):
            if action_id in self._tests_action_ids:
                return
            self._tests_action_ids.add(action_id)
        safe = _terminal_safe(redact(str(text))).strip()
        if not safe:
            return
        entry = f"[{datetime.now().strftime('%H:%M:%S')}] {safe}\n\n"
        combined = self._tests_log + entry
        if len(combined) > _TESTS_OUTPUT_LIMIT:
            self._tests_truncated = True
        self._tests_log = combined[-_TESTS_OUTPUT_LIMIT:]
        self._tests_cursor += len(entry)
        self._tests_seq += 1
        self.emit("terminal_frame", {
            "job_id": self._tests_job_id(),
            "generation": self.runtime.execution.generation,
            "seq": self._tests_seq,
            "cursor": self._tests_cursor,
            "text": entry,
            "plain_text": entry,
        }, persist=False)

    def _tests_job_snapshot(self, engagement_id: str) -> dict[str, Any] | None:
        """Return the read-only Tests job for the current engagement session."""
        if not self._tests_log or self._tests_context != (engagement_id, self.runtime.session_id):
            return None
        return {
            "job_id": self._tests_job_id(),
            "engagement_id": engagement_id,
            "session_id": self.runtime.session_id,
            "action_id": 0,
            "command": "Tests",
            "generation": self.runtime.execution.generation,
            "state": "running",
            "owner": "agent",
            "owner_revision": 0,
            "manual_handoff": False,
            "terminal_snapshot": self._tests_log,
            "terminal_snapshot_truncated": self._tests_truncated,
            "terminal_screen_state_available": True,
            "terminal_plain_text": "",
            "cursor": self._tests_cursor,
            "seq": self._tests_seq,
            "exit_code": None,
            "duration_ms": None,
            "output_truncated": False,
            "evidence_id": None,
        }

    def write_step_result(self, *, ordinal: int, title: str, status: str, summary: str, action_id: int | None) -> None:
        """Keep the conversation concise and link its result to Activity."""
        self.emit("step_result", {"ordinal": ordinal, "title": redact(title), "status": status, "summary": redact(summary), "action_id": action_id})

    def show_approval_context(
        self, *, purpose: str, target: str | None, command: str, verdict: str,
        config_path: str | None = None, config_version: str | None = None,
        required_change: str | None = None, expected_effect: str | None = None,
    ) -> None:
        """Send approval facts for the desktop decision area."""
        self.emit("approval_context", {
            "purpose": redact(purpose), "target": redact(target or ""), "command": redact(command),
            "verdict": redact(verdict), "config_path": redact(config_path or ""),
            "config_version": redact(config_version or ""), "required_change": redact(required_change or ""),
            "expected_effect": redact(expected_effect or ""),
        })

    def clear_approval_context(self, card: Any) -> None:
        """Clear the desktop decision area after a choice or Stop."""
        self.emit("approval_context", {})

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
        """Stream a redacted reasoning snapshot so split secrets cannot leak."""
        if self._active_thinking is not None:
            self._active_thinking.append(text)
            self.emit("thinking_chunk", {"text": redact("".join(self._active_thinking)), "replace": True})

    def end_thinking(self) -> None:
        """Close reasoning block."""
        if self._active_thinking is not None:
            completed = "".join(self._active_thinking)
            self._completed_thinking = redact(completed) if completed.strip() else None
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
        if "policy_version" in fields:
            context = (self.runtime.session_id, fields["policy_version"])
            if context != self._workspace_policy_context:
                self._workspace_policy_context = context
                self._start_session_task(self._emit_terminal_workspace())

    def start_live_command(self, command: str) -> LiveStreamController:
        """Mount a live command stream."""
        stream_id = str(uuid.uuid4())
        self.emit("command_start", {"id": stream_id, "command": redact(command)})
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
        self._pending_request_details[request_id] = (event_type, data.get("secret") is True)
        self.emit(event_type, data)
        try:
            return await future
        finally:
            self._pending_requests.pop(request_id, None)
            self._pending_request_details.pop(request_id, None)

    async def ask(
        self, prompt: str, *, default: str | None = None, placeholder: str | None = None,
        secret: bool = False,
    ) -> str:
        """Prompt the user for a text response."""
        res = await self._request_response(
            "ask_prompt",
            {"prompt": prompt, "default": default, "placeholder": placeholder, "secret": secret},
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
        return str(res or default or "")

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

    async def _workspace_message(self, message: dict[str, Any]) -> None:
        """Serve the engagement file viewer and its script discussion panel."""
        flow = self.flow
        engagement = flow.engagement if flow else None
        if engagement is None:
            self.emit("workspace_files", {"files": [], "error": "Open an authorized engagement to use files."})
            return
        kind = message.get("type")
        name = str(message.get("name") or "")
        try:
            if kind == "workspace_files":
                self.emit("workspace_files", {"files": list_workspace_files(engagement.id)})
            elif kind == "workspace_read":
                if is_workspace_image(name):
                    encoded = b64encode(read_workspace_image(engagement.id, name)).decode("ascii")
                    self.emit("workspace_file", {"name": name, "content": "", "image_data_url": f"data:image/png;base64,{encoded}"})
                else:
                    self.emit("workspace_file", {"name": name, "content": read_workspace_file(engagement.id, name)})
            elif kind == "workspace_save":
                content = str(message.get("content") or "")
                if re.fullmatch(r"(research|testing)-plan-v[1-9][0-9]*-[A-Za-z0-9_-]{8}\.yaml", name):
                    saved_name = await flow.save_plan_from_files(name, content)
                else:
                    write_workspace_file(engagement.id, name, content)
                    saved_name = name
                await flow.audit.append(engagement_id=engagement.id, event_type="workspace_file_saved_by_operator", session_id=flow.session_id, payload={"name": name})
                self.emit("workspace_saved", {"name": saved_name, "source_name": name})
                self.emit("workspace_files", {"files": list_workspace_files(engagement.id)})
            elif kind == "script_question":
                question = str(message.get("question") or "").strip()
                if question:
                    answer = await flow.answer_workspace_file_question(name, question)
                    self.emit("script_answer", {"name": name, "question": redact(question), "answer": redact(answer)})
            elif kind == "workspace_run":
                if flow.dispatcher is None:
                    self.emit("workspace_error", {"message": "Start an authorized engagement before running a script."})
                    return
                observation = await flow.dispatcher.dispatch(RunScriptAction(name=name, purpose="Analyze engagement workspace files"), phase="analysis")
                self.write_observation(observation)
        except (OSError, UnicodeError, ValueError):
            logger.exception("Engagement workspace operation failed")
            self.emit("workspace_error", {"message": "The engagement file could not be opened or saved."})

    async def _policy_proposal_message(self, message: dict[str, Any]) -> None:
        """Return a reviewable policy draft suggestion to the active editor."""
        request_id = str(message.get("request_id") or "")
        flow = self.flow
        if not request_id or flow is None:
            return
        if not flow.config.opencode_api_key:
            self.emit("policy_proposal_error", {"request_id": request_id, "message": "Configure a model to use policy chat. You can still edit the policy directly."})
            return
        try:
            proposed, reason, diff = await flow.propose_policy_edit(str(message.get("source") or ""), str(message.get("request") or ""))
        except (ValidationError, ValueError, yaml.YAMLError):
            self.emit("policy_proposal_error", {"request_id": request_id, "message": "The policy draft or requested change is invalid. Review the YAML and try again."})
            return
        except Exception:
            logger.exception("Policy proposal failed")
            self.emit("policy_proposal_error", {"request_id": request_id, "message": "The policy suggestion could not be prepared. Try again."})
            return
        self.emit("policy_proposal", {"request_id": request_id, "reason": redact(reason), "diff": redact(diff), "proposed": redact(proposed)})

    async def _trusted_decision(
        self,
        *,
        payload: dict[str, Any],
        title: str,
        message: str,
        detail: str,
        choices: list[tuple[str, str]],
        cancel_key: str,
    ) -> str:
        """Request one digest-bound decision that only Electron main can answer."""
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()
        digest = hashlib.sha256(encoded).hexdigest()
        challenge_id = uuid.uuid4().hex
        future: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        allowed = {key for key, _ in choices}
        if cancel_key not in allowed:
            raise ValueError("trusted decision cancel key is not an available choice")
        self._pending_trusted_decisions[challenge_id] = (digest, allowed, future)
        self.emit(
            "trusted_decision_request",
            {
                "challenge_id": challenge_id,
                "digest": digest,
                "title": title,
                "message": message,
                "detail": detail,
                "choices": [{"key": key, "label": label} for key, label in choices],
                "cancel_key": cancel_key,
            },
            persist=False,
        )
        try:
            return await asyncio.wait_for(future, timeout=120)
        except TimeoutError:
            return cancel_key
        finally:
            self._pending_trusted_decisions.pop(challenge_id, None)

    async def request_trusted_action_decision(
        self,
        *,
        command: str,
        purpose: str,
        target: str | None,
        reason: str,
        subject_digest: str,
        decision_type: str,
        required_change: str | None = None,
    ) -> str:
        """Natively confirm one backend-digested action or configuration change."""
        if not re.fullmatch(r"[a-f0-9]{64}", subject_digest):
            return "skip"
        if decision_type == "budget":
            title = "Review request budget extension"
            prompt = "Extend the managed request budget for this exact action?"
            choices = [("extend", "Extend budget"), ("skip", "Skip"), ("stop", "Stop")]
        elif decision_type == "response_limit":
            title = "Review response limit extension"
            prompt = "Extend the response capture limit for this exact action?"
            choices = [("extend", "Extend limit"), ("skip", "Skip"), ("stop", "Stop")]
        elif decision_type == "terminal_input":
            title = "Review terminal input"
            prompt = "Send this exact input to the running command?"
            choices = [("once", "Send once"), ("skip", "Skip")]
        else:
            title = "Review blocked action"
            prompt = "Allow this exact action or save its matching engagement change?"
            choices = [("once", "Allow once"), ("engagement", "Apply to engagement"), ("skip", "Skip")]
        if decision_type == "action" and reason == "target is not in the authorized scope" and target:
            title = "Review scope addition"
            prompt = f"This action includes {redact(target)}, which is outside the authorized scope. Allow it once or add it to this engagement?"
            choices = [("once", "Allow once"), ("engagement", "Add to engagement"), ("skip", "Skip")]
            change = f"Add {redact(target)} to the authorized targets and save permission for this action."
        else:
            change = redact(required_change) if required_change else "No saved engagement change was proposed."
        change_detail = f"\n\nIf applied to the engagement: {change}\nAllow once applies only to this action. Skip leaves the action unexecuted." if decision_type == "action" else ""
        decision = await self._trusted_decision(
            payload={
                "kind": "trusted_action",
                "session_id": self.runtime.session_id,
                "target": target,
                "purpose": purpose,
                "subject_digest": subject_digest,
                "decision_type": decision_type,
                "required_change": required_change,
            },
            title=title,
            message=prompt,
            detail=f"Purpose: {redact(purpose)}\nTarget: {redact(target or '')}\nReason: {redact(reason)}{change_detail}\n\nInput: {redact(command)}\nSHA-256: {subject_digest}",
            choices=choices,
            cancel_key="skip",
        )
        allowed = {key for key, _ in choices}
        return decision if decision in allowed else "skip"

    async def request_trusted_policy_decision(
        self,
        *,
        title: str,
        message: str,
        current_fingerprint: str,
        proposed: dict[str, Any],
    ) -> str:
        """Natively confirm one exact backend-validated engagement policy write."""
        proposed_digest = hashlib.sha256(json.dumps(proposed, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        decision = await self._trusted_decision(
            payload={
                "kind": "policy_write",
                "session_id": self.runtime.session_id,
                "current_fingerprint": current_fingerprint,
                "proposed_digest": proposed_digest,
            },
            title=title,
            message=message,
            detail=f"Current policy: {current_fingerprint}\nProposed SHA-256: {proposed_digest}",
            choices=[("apply", "Apply change"), ("cancel", "Cancel")],
            cancel_key="cancel",
        )
        return decision if decision == "apply" else "cancel"

    async def _restored_terminal_snapshots(self, engagement_id: str, session_id: str, live_job_ids: set[str], *, limit: int) -> list[dict[str, Any]]:
        """Restore read-only completed snapshots from persisted evidence after a restart."""
        if limit <= 0:
            return []
        try:
            records = await self.runtime.repositories.evidence.list_for_session(session_id)
        except Exception:
            logger.exception("Could not read persisted terminal evidence")
            return []
        terminal = [record for record in records if record.kind == "terminal" and str((record.meta_json or {}).get("job_id", "")) not in live_job_ids]
        if not terminal:
            return []
        try:
            actions = await self.runtime.repositories.actions.list_for_session(session_id)
        except Exception:
            logger.exception("Could not read persisted terminal actions")
            actions = []
        status_by_action = {action.id: action.status for action in actions}
        state_by_status = {"ok": "completed", "timeout": "timed_out", "interrupted": "interrupted", "canceled": "canceled"}
        restored: list[dict[str, Any]] = []
        for record in terminal[-limit:]:
            meta = record.meta_json or {}
            try:
                output = await asyncio.to_thread(Path(record.stdout_path).read_text, encoding="utf-8", errors="replace")
            except OSError:
                output = ""
            output = output[-100_000:]
            cursor = len(output)
            action_status = status_by_action.get(record.action_id or -1, "")
            state = state_by_status.get(action_status, "completed" if meta.get("completeness") == "complete" else "failed")
            restored.append({"job_id": str(meta.get("job_id", f"evidence-{record.id}")), "engagement_id": engagement_id, "session_id": session_id, "action_id": record.action_id or 0, "generation": str(meta.get("generation", "")), "command": str(record.command or "")[:500], "state": state, "owner": "agent", "owner_revision": 0, "terminal_snapshot": output, "terminal_snapshot_truncated": bool(meta.get("output_truncated", False)), "terminal_screen_state_available": True, "terminal_plain_text": "", "cursor": cursor, "seq": 0, "exit_code": record.exit_code, "duration_ms": None, "output_truncated": bool(meta.get("output_truncated", False)), "evidence_id": record.id})
        return restored

    async def _prewarm_shared_shell(self, engagement_id: str, policy: DiscoveryPolicy) -> None:
        """Start the shared shell once per engagement without churning on every snapshot."""
        shell = self.runtime.execution.shared_shells.get(engagement_id)
        if shell is not None and shell.state in {"preparing", "running"} and shell.process is not None and shell.process.returncode is None:
            self._shell_prewarm[engagement_id] = "live"
            return
        if self._shell_prewarm.get(engagement_id) in {"attempted", "live", "failed"}:
            return
        self._shell_prewarm[engagement_id] = "attempted"
        try:
            await self.runtime.execution.ensure_shared_shell(
                engagement_id=engagement_id,
                session_id=self.runtime.session_id,
                policy=policy,
                workspace=workspace_dir(engagement_id),
            )
            self._shell_prewarm[engagement_id] = "live"
        except Exception:
            self._shell_prewarm[engagement_id] = "failed"
            logger.warning("Could not pre-warm the shared shell for engagement %s", engagement_id, exc_info=True)

    def _ensure_terminal_stream(self, job: Any) -> None:
        """Forward one visible job's live output and lifecycle events to the renderer."""

        key = (job.job_id, job.generation)
        if key in self._terminal_streams:
            return

        def listener(event: dict[str, Any]) -> None:
            self._forward_terminal_event(job, event)

        job.listeners.append(listener)
        self._terminal_streams[key] = listener

    def _forward_terminal_event(self, job: Any, event: dict[str, Any]) -> None:
        """Emit the renderer frame or lifecycle event for one runtime job event."""
        kind = str(event.get("event") or "")
        base = {"job_id": job.job_id, "generation": job.generation, "seq": int(event.get("seq") or 0)}
        if kind == "output":
            text = str(event.get("text") or "")
            if text:
                self.emit("terminal_frame", {**base, "cursor": int(event.get("cursor") or 0), "text": text, "plain_text": text}, persist=False)
            return
        if kind == "started":
            self.emit("terminal_started", base, persist=False)
        elif kind == "finished":
            self.emit("terminal_finished", {**base, "state": job.state, "exit_code": job.exit_code, "duration_ms": job.duration_ms, "output_truncated": job.output_truncated}, persist=False)
            self._terminal_streams.pop((job.job_id, job.generation), None)
        elif kind == "error":
            self.emit("terminal_error", {**base, "message": str(event.get("message") or "")}, persist=False)
        elif kind == "state":
            self.emit("terminal_state", {**base, "state": job.state}, persist=False)
        elif kind == "ownership":
            self.emit("terminal_ownership", {**base, "owner": job.owner, "owner_revision": job.owner_revision}, persist=False)
        elif kind == "manual_handoff":
            self.emit("terminal_manual_handoff", base, persist=False)
        else:
            # File/export events still advance the job sequence; keep the
            # renderer's frame counter aligned without adding text.
            self.emit("terminal_frame", {**base, "cursor": job.output_cursor, "text": "", "plain_text": ""}, persist=False)

    async def _emit_terminal_workspace(self) -> None:
        """Emit one bounded, display-ready terminal/rate workspace snapshot."""
        flow = self.flow
        session_id = self.runtime.session_id
        engagement = flow.engagement if flow else None
        policy = flow.discovery_policy if flow else None
        readiness = await self.runtime.execution.readiness()
        jobs: list[dict[str, Any]] = []
        secrets: list[str] = []
        budget: dict[str, Any] = {
            "state": "unavailable",
            "limit": policy.max_auto_requests if policy else 0,
            "used": 0,
            "sent": 0,
            "confirmed": 0,
            "reserved": 0,
            "uncertain": 0,
            "remaining": policy.max_auto_requests if policy else 0,
            "label": "Request budget is unavailable until an engagement is open.",
        }
        if engagement is not None:
            if flow and flow.discovery_policy:
                await self._prewarm_shared_shell(str(engagement.id), flow.discovery_policy)
            jobs = self.runtime.execution.snapshots(engagement_id=str(engagement.id), session_id=self.runtime.session_id)
            jobs.extend(await self._restored_terminal_snapshots(str(engagement.id), self.runtime.session_id, {str(job.get("job_id", "")) for job in jobs}, limit=max(0, 32 - len(jobs))))
            tests_job = self._tests_job_snapshot(str(engagement.id))
            if tests_job is not None:
                # Keep the shared shell and live jobs inside the renderer's
                # 32-job window; the restored tail is the least valuable.
                jobs = jobs[:31]
                jobs.append(tests_job)
            for job in self.runtime.execution.jobs.values():
                if job.engagement_id == str(engagement.id) and job.session_id == self.runtime.session_id and job.visible:
                    self._ensure_terminal_stream(job)
            if flow and flow.dispatcher:
                secrets = flow.dispatcher.terminal_secret_refs()
            try:
                leases = await self.runtime.repositories.runtime_budget_leases.list_for_session(self.runtime.session_id)
                used = sum(lease.granted - lease.settled_unused for lease in leases)
                sent = sum(lease.settled_sent for lease in leases)
                confirmed = sum(lease.settled_sent for lease in leases if lease.state == "sealed")
                reserved = sum(lease.granted for lease in leases if lease.state == "open")
                uncertain = sum(lease.granted - lease.settled_unused for lease in leases if lease.state == "uncertain")
                limit = policy.max_auto_requests if policy else 0
                remaining = max(0, limit - used)
                budget = {
                    "state": "ready",
                    "limit": limit,
                    "used": used,
                    "sent": sent,
                    "confirmed": confirmed,
                    "reserved": reserved,
                    "uncertain": uncertain,
                    "remaining": remaining,
                    "label": f"{remaining} of {limit} managed requests remain",
                }
            except Exception:
                logger.exception("Could not read the managed request budget")
                budget = {
                    "state": "error",
                    "limit": policy.max_auto_requests if policy else 0,
                    "used": 0,
                    "sent": 0,
                    "confirmed": 0,
                    "reserved": 0,
                    "uncertain": 0,
                    "remaining": 0,
                    "label": "The managed request budget could not be verified.",
                }
        rate = policy.effective_rate() if policy else None
        queue: dict[str, Any] = {"queued": 0, "active": 0}
        pending_exception: dict[str, Any] | None = None
        if engagement is not None:
            gateway = self.runtime.execution.gateways.get(str(engagement.id))
            if gateway is not None:
                try:
                    stats = await self.runtime.execution._gateway_message(gateway, {"type": "queue_status", "auth": gateway.auth}, expected="queue_status", timeout=5)
                    queue = {"queued": int(stats.get("queued", 0)), "active": int(stats.get("active", 0))}
                except (OSError, RuntimeError, TimeoutError, ValueError):
                    queue = {"queued": 0, "active": 0}
                for capability in gateway.config.get("capabilities", {}).values():
                    if isinstance(capability, dict) and isinstance(capability.get("exception"), dict):
                        exception = capability["exception"]
                        pending_exception = {"destinations": list(exception.get("destinations", [])), "protocols": list(exception.get("protocols", [])), "ports": list(exception.get("ports", [])), "expires_unix": exception.get("expires_unix"), "waived_controls": list(exception.get("waived_controls", [])), "job_id": str(capability.get("job_id", ""))}
                        break
        # A session or policy may change while the snapshot's I/O is pending.
        if flow is not self.flow or session_id != self.runtime.session_id or (flow is not None and policy is not flow.discovery_policy):
            return
        self.emit(
            "terminal_workspace",
            {
                "protocol_version": 1,
                "generation": self.runtime.execution.generation,
                "readiness": readiness.to_dict(),
                "suspended": self._runtime_suspended,
                "rate": None if rate is None else {
                    **rate.to_dict(),
                    "label": f"{rate.count} request{'s' if rate.count != '1' else ''} per {rate.per}",
                },
                "budget": budget,
                "jobs": jobs,
                "secret_refs": secrets,
                "queue": queue,
                "pending_exception": pending_exception,
            },
            persist=False,
        )

    async def _terminal_message(self, message: dict[str, Any]) -> None:
        """Validate and route one renderer terminal request without granting authority."""
        if message.get("type") == "terminal_control" and message.get("operation") == "snapshot":
            await self._emit_terminal_workspace()
            return
        flow = self.flow
        dispatcher = flow.dispatcher if flow else None
        engagement = flow.engagement if flow else None
        if dispatcher is None or engagement is None:
            self.emit("terminal_request_error", {"message": "Open an authorized engagement before using the terminal."}, persist=False)
            return
        kind = str(message.get("type") or "")
        try:
            if kind == "terminal_submit":
                command = str(message.get("command") or "").strip()
                purpose = str(message.get("purpose") or "").strip()
                timeout = int(message.get("timeout_seconds") or 120)
                if not command or len(command.encode()) > 8192 or not purpose or len(purpose) > 500 or timeout < 1 or timeout > 600:
                    raise ValueError("terminal command request is invalid")
                observation = await dispatcher.dispatch(
                    ShellAction(command=command, purpose=purpose, timeout_seconds=timeout),
                    phase="operator",
                )
                self.write_observation(observation)
            elif kind == "terminal_input_request":
                job_id = str(message.get("job_id") or "")
                generation = str(message.get("generation") or "")
                owner_revision = int(message.get("owner_revision"))
                expected_cursor = int(message.get("cursor"))
                purpose = str(message.get("purpose") or "").strip()
                text = message.get("text")
                secret_ref = message.get("secret_ref")
                text_value = str(text) if isinstance(text, str) else None
                secret_value = str(secret_ref) if isinstance(secret_ref, str) else None
                if (text_value is None) == (secret_value is None) or not purpose or len(purpose) > 500:
                    raise ValueError("terminal input request is invalid")
                if text_value is not None and len(text_value.encode()) > 16_384:
                    raise ValueError("terminal input request is too large")
                review_payload = {
                    "kind": "terminal_input",
                    "job_id": job_id,
                    "generation": generation,
                    "owner_revision": owner_revision,
                    "cursor": expected_cursor,
                    "purpose": purpose,
                    "secret_ref": secret_value,
                    "input_sha256": hashlib.sha256((text_value or "").encode()).hexdigest() if text_value is not None else None,
                }
                shown_value = f"Secret reference: {secret_value}" if secret_value is not None else f"Input: {redact(text_value or '')}"
                decision = await self._trusted_decision(
                    payload=review_payload,
                    title="Review terminal input",
                    message="Send this exact input to the running command?",
                    detail=f"Purpose: {redact(purpose)}\nJob: {job_id}\n{shown_value}",
                    choices=[("once", "Send once"), ("cancel", "Cancel")],
                    cancel_key="cancel",
                )
                observation = await dispatcher.operator_terminal_input(
                    job_id=job_id,
                    generation=generation,
                    owner_revision=owner_revision,
                    expected_cursor=expected_cursor,
                    text=text_value,
                    secret_ref=secret_value,
                    purpose=purpose,
                    trusted_decision=decision,
                )
                self.emit(
                    "terminal_input_result",
                    {"job_id": job_id, "status": observation.status, "message": observation.summary},
                    persist=False,
                )
            elif kind == "terminal_resize":
                try:
                    job = self.runtime.execution.job_for_context(
                        str(message.get("job_id") or ""),
                        generation=str(message.get("generation") or ""),
                        engagement_id=str(engagement.id),
                        session_id=self.runtime.session_id,
                    )
                    await self.runtime.execution.resize(job.job_id, rows=int(message.get("rows")), cols=int(message.get("cols")))
                except (TypeError, ValueError, RuntimeError):
                    logger.debug("Ignored terminal resize for a job that is no longer live", exc_info=True)
                return
            elif kind == "terminal_control":
                operation = str(message.get("operation") or "")
                if operation == "start_shell":
                    try:
                        if flow.discovery_policy is None:
                            raise ValueError("the engagement policy is unavailable")
                        await self.runtime.execution.ensure_shared_shell(
                            engagement_id=str(engagement.id),
                            session_id=self.runtime.session_id,
                            policy=flow.discovery_policy,
                            workspace=workspace_dir(engagement.id),
                        )
                    except Exception:
                        logger.exception("Could not start the shared shell")
                        self.emit("terminal_request_error", {"message": "The shared shell could not start. Check Docker and try again."}, persist=False)
                        return
                    self._shell_prewarm[str(engagement.id)] = "live"
                    self.emit("terminal_control_result", {"operation": operation, "status": "accepted"}, persist=False)
                    await self._emit_terminal_workspace()
                    return
                job = self.runtime.execution.job_for_context(
                    str(message.get("job_id") or ""),
                    generation=str(message.get("generation") or ""),
                    engagement_id=str(engagement.id),
                    session_id=self.runtime.session_id,
                )
                if operation == "take_control":
                    await self.runtime.execution.take_control(job.job_id, "operator")
                elif operation == "return_to_agent":
                    await self.runtime.execution.take_control(job.job_id, "agent")
                elif operation == "interrupt":
                    await self.runtime.execution.interrupt(job.job_id)
                elif operation == "stop":
                    await self.runtime.execution.stop(job.job_id)
                else:
                    raise ValueError("terminal control operation is invalid")
                self.emit("terminal_control_result", {"job_id": job.job_id, "operation": operation, "status": "accepted"}, persist=False)
            elif kind == "terminal_shell_input":
                raw_data = str(message.get("data") or "")
                if not raw_data or len(raw_data.encode()) > 16_384:
                    return
                job = self.runtime.execution.job_for_context(
                    str(message.get("job_id") or ""),
                    generation=str(message.get("generation") or ""),
                    engagement_id=str(engagement.id),
                    session_id=self.runtime.session_id,
                )
                if not job.job_id.startswith("shell-"):
                    raise ValueError("direct terminal input is only available for the shared shell")
                lock = self._shell_input_locks.setdefault(job.job_id, asyncio.Lock())
                async with lock:
                    await self._forward_operator_shell_input(dispatcher, job, raw_data)
                return
            else:
                raise ValueError("terminal message type is invalid")
            await self._emit_terminal_workspace()
        except (TypeError, ValueError, RuntimeError):
            logger.exception("Terminal request was rejected")
            self.emit("terminal_request_error", {"message": "The terminal request was rejected because its state changed or it was invalid."}, persist=False)

    async def _clear_shell_line(self, job_id: str) -> None:
        """Best-effort Ctrl+U so a refused line does not stay at the prompt."""
        try:
            await self.runtime.execution.shell_input(job_id, b"\x15")
        except (RuntimeError, ValueError):
            logger.debug("Could not clear the refused terminal line", exc_info=True)

    async def _forward_operator_shell_input(self, dispatcher: Any, job: Any, raw_data: str) -> None:
        """Buffer keystrokes, gate each completed line, and forward accepted input."""
        entry = self._shell_input_buffers.get(job.job_id)
        if entry is None or entry[0] is not job:
            entry = (job, "", False)
        _, buffer, overflow = entry
        remaining = raw_data
        while remaining:
            newline = next((index for index, character in enumerate(remaining) if character in "\r\n"), -1)
            if newline < 0:
                overflow = overflow or len(buffer) + len(remaining) > 16_384
                buffer = (buffer + remaining)[-16_384:]
                self._shell_input_buffers[job.job_id] = (job, buffer, overflow)
                observation = await dispatcher.operator_shell_input(
                    job_id=job.job_id,
                    generation=job.generation,
                    raw_data=remaining,
                )
                if observation.status == "denied":
                    self._shell_input_buffers[job.job_id] = (job, "", False)
                    self.emit("terminal_request_error", {"message": observation.summary}, persist=False)
                return

            segment = remaining[: newline + 1]
            remaining = remaining[newline + 1:]
            if segment.endswith("\r") and remaining.startswith("\n"):
                segment += "\n"
                remaining = remaining[1:]
            line = buffer + segment
            buffer = ""
            self._shell_input_buffers[job.job_id] = (job, "", False)
            if overflow:
                overflow = False
                await self._clear_shell_line(job.job_id)
                self.emit("terminal_request_error", {"message": "The input was refused because the line is longer than the terminal limit."}, persist=False)
                continue
            observation = await dispatcher.operator_shell_input(
                job_id=job.job_id,
                generation=job.generation,
                raw_data=segment,
                completed_line=line,
            )
            if observation.status == "review":
                decision = await self._trusted_decision(
                    payload={
                        "kind": "shell_destructive",
                        "job_id": job.job_id,
                        "engagement_id": str(job.engagement_id),
                        "input_sha256": hashlib.sha256(line.encode()).hexdigest(),
                        "destructive_level": "ask",
                    },
                    title="Run this command?",
                    message="It can delete or modify local state in the engagement workspace.",
                    detail=redact(line),
                    choices=[("run", "Run it"), ("cancel", "Cancel")],
                    cancel_key="cancel",
                )
                if decision == "run":
                    observation = await dispatcher.operator_shell_input(
                        job_id=job.job_id,
                        generation=job.generation,
                        raw_data=segment,
                        completed_line=line,
                        destructive_approved=True,
                    )
                if observation.status != "ok":
                    await self._clear_shell_line(job.job_id)
                    message = observation.summary if observation.status == "denied" else "The command was not confirmed, so it was not run."
                    self.emit("terminal_request_error", {"message": message}, persist=False)
                    continue
            if observation.status == "denied":
                await self._clear_shell_line(job.job_id)
                self.emit("terminal_request_error", {"message": observation.summary}, persist=False)

    async def _rate_policy_message(self, message: dict[str, Any]) -> None:
        """Validate and natively confirm one exact engagement rate-policy change."""
        flow = self.flow
        if flow is None or flow.engagement is None or flow.discovery_policy is None:
            self.emit("rate_policy_result", {"status": "error", "message": "Open an authorized engagement before changing its rate."}, persist=False)
            return
        try:
            pair = RateLimitPolicy.model_validate({"count": message.get("count"), "per": message.get("per")})
        except ValidationError:
            self.emit("rate_policy_result", {"status": "invalid", "message": "Enter an exact rate between 1 request per minute and 100 requests per second."}, persist=False)
            return
        current = flow.discovery_policy.effective_rate()
        payload = {
            "kind": "rate_policy",
            "engagement_id": str(flow.engagement.id),
            "session_id": self.runtime.session_id,
            "policy_fingerprint": flow.discovery_policy.fingerprint(),
            "from": current.to_dict(),
            "to": pair.runtime().to_dict(),
        }
        decision = await self._trusted_decision(
            payload=payload,
            title="Review engagement rate",
            message="Apply this request rate to every managed target tool?",
            detail=f"Current: {current.count} per {current.per}\nNew: {pair.count} per {pair.per}\nEngagement: {flow.engagement.name}",
            choices=[("apply", "Apply rate"), ("cancel", "Cancel")],
            cancel_key="cancel",
        )
        if decision != "apply":
            self.emit("rate_policy_result", {"status": "canceled", "message": "The engagement rate was not changed."}, persist=False)
            return
        updated = flow.discovery_policy.model_copy(deep=True)
        updated.version = 2
        updated.rate_limit = pair
        save_engagement_policy(flow.engagement.id, updated)
        flow.discovery_policy = updated
        if flow.dispatcher is not None:
            flow.dispatcher.set_discovery_policy(updated)
        try:
            await self.runtime.execution.update_policy(str(flow.engagement.id), updated)
        except (OSError, RuntimeError, ValueError):
            logger.exception("Could not apply the reviewed rate to the active gateway")
            await self.runtime.execution.revoke_engagement(str(flow.engagement.id))
            self.emit("rate_policy_result", {"status": "error", "message": "The policy was saved, but the active gateway could not apply it. Running jobs were stopped; retry after the runtime recovers."}, persist=False)
            return
        await flow.audit.append(
            engagement_id=flow.engagement.id,
            event_type="rate_policy_changed",
            session_id=self.runtime.session_id,
            payload={"from": current.to_dict(), "to": pair.runtime().to_dict(), "policy_fingerprint": updated.fingerprint()},
        )
        self.emit("rate_policy_result", {"status": "applied", "message": f"Rate set to {pair.count} per {pair.per}."}, persist=False)
        await self._emit_terminal_workspace()

    async def _rate_exception_message(self, message: dict[str, Any]) -> None:
        """Issue one native-reviewed, expiring exception for an exact live job."""
        flow = self.flow
        if flow is None or flow.engagement is None or flow.discovery_policy is None:
            self.emit("rate_exception_result", {"status": "error", "message": "Open an authorized engagement before reviewing an exception."}, persist=False)
            return
        try:
            job_id = str(message.get("jobId") or "")
            generation = str(message.get("generation") or "")
            job = self.runtime.execution.job_for_context(
                job_id,
                generation=generation,
                engagement_id=str(flow.engagement.id),
                session_id=self.runtime.session_id,
            )
            if int(message.get("actionId")) != job.action_id:
                raise ValueError("rate exception action changed")
            destinations = [str(value).lower().rstrip(".") for value in message.get("destinations", [])]
            protocols = [str(value).lower() for value in message.get("protocols", [])]
            ports = [int(value) for value in message.get("ports", [])]
            timeout = int(message.get("timeoutSeconds"))
            if (
                not destinations
                or len(destinations) > 32
                or any(not value or len(value) > 253 or any(character.isspace() for character in value) for value in destinations)
                or not protocols
                or not set(protocols).issubset({"http", "https"})
                or not ports
                or len(ports) > 32
                or any(port < 1 or port > 65_535 for port in ports)
                or timeout < 1
                or timeout > 120
            ):
                raise ValueError("rate exception constraints are invalid")
        except (TypeError, ValueError):
            self.emit("rate_exception_result", {"status": "invalid", "message": "The rate exception request is incomplete or outside its allowed bounds."}, persist=False)
            return
        waived = ["rate"]
        if message.get("waiveRequestCount") is True:
            waived.append("request_count")
        action_payload = self.runtime.execution.rate_exception_payload(job)
        review_payload = {
            "kind": "rate_exception",
            "engagement_id": str(flow.engagement.id),
            "session_id": self.runtime.session_id,
            "generation": generation,
            "action": action_payload,
            "policy_fingerprint": flow.discovery_policy.fingerprint(),
            "destinations": destinations,
            "protocols": protocols,
            "ports": ports,
            "timeout_seconds": timeout,
            "waived_controls": waived,
        }
        decision = await self._trusted_decision(
            payload=review_payload,
            title="Review one-run rate exception",
            message="Temporarily waive the managed rate for this exact running action?",
            detail=(
                f"Job: {job.job_id}\nDestinations: {', '.join(destinations)}\n"
                f"Protocols/ports: {', '.join(protocols)} / {', '.join(str(port) for port in ports)}\n"
                f"Expires in: {timeout} seconds\nWaives: {', '.join(waived)}"
            ),
            choices=[("approve", "Approve once"), ("cancel", "Cancel")],
            cancel_key="cancel",
        )
        if decision != "approve":
            self.emit("rate_exception_result", {"status": "canceled", "message": "The rate exception was not granted."}, persist=False)
            return
        grant = RateExceptionGrant.issue(
            engagement_id=flow.engagement.id,
            session_id=self.runtime.session_id,
            action_id=job.action_id,
            runtime_generation=generation,
            action_payload=action_payload,
            policy_fingerprint=flow.discovery_policy.fingerprint(),
            destinations=destinations,
            protocols=protocols,
            ports=ports,
            timeout_seconds=timeout,
            waived_controls=waived,  # type: ignore[arg-type]
        )
        try:
            await self.runtime.execution.apply_rate_exception(job, grant, flow.discovery_policy)
        except (OSError, RuntimeError, ValueError):
            logger.exception("Could not apply the reviewed rate exception")
            self.emit("rate_exception_result", {"status": "error", "message": "The rate exception could not be applied to the current runtime."}, persist=False)
            return
        await flow.audit.append(
            engagement_id=flow.engagement.id,
            event_type="rate_exception_granted",
            session_id=self.runtime.session_id,
            payload=grant.to_audit_dict(),
        )
        self.emit(
            "rate_exception_result",
            {"status": "applied", "message": "The one-run exception is active.", "exception_id": str(grant.exception_id), "expires_at": grant.expires_at.isoformat()},
            persist=False,
        )

    def handle_incoming_message(self, message_str: str) -> None:
        """Parse incoming JSON from stdin."""
        try:
            msg = json.loads(message_str.strip())
        except Exception:
            logger.warning("Invalid JSON from stdin: %s", message_str)
            return
        if not isinstance(msg, dict):
            logger.warning("Invalid non-object message from stdin")
            return

        msg_type = msg.get("type")
        request_id = msg.get("request_id")
        val = msg.get("value")

        command_types = {"terminal_submit", "terminal_input_request", "terminal_resize", "terminal_control", "rate_policy_review", "rate_exception_review", "terminal_shell_input"}
        if msg_type in command_types:
            command_id = str(msg.get("command_id") or "")
            if not re.fullmatch(r"[A-Za-z0-9_-]{16,80}", command_id):
                self.emit("command_ack", {"command_id": command_id, "status": "rejected", "message": "The command identifier is invalid."}, persist=False)
                return
            if command_id in self._command_id_set:
                self.emit("command_ack", {"command_id": command_id, "status": "rejected", "message": "This command was already received."}, persist=False)
                return
            if len(self._command_ids) == self._command_ids.maxlen:
                expired = self._command_ids.popleft()
                self._command_id_set.discard(expired)
            self._command_ids.append(command_id)
            self._command_id_set.add(command_id)
            self.emit("command_ack", {"command_id": command_id, "status": "applied", "message": "The command was accepted by the backend."}, persist=False)

        if msg_type == "trusted_decision_result":
            challenge_id = str(msg.get("challenge_id") or "")
            pending = self._pending_trusted_decisions.get(challenge_id)
            if pending is None:
                return
            digest, allowed, future = pending
            decision = str(msg.get("decision") or "")
            if str(msg.get("digest") or "") != digest or decision not in allowed:
                return
            if not future.done():
                future.set_result(decision)
            return

        if self._requested_session_id is not None and msg_type not in ("resume_session", "new_session", "set_experience", "runtime_suspend", "runtime_resume"):
            return

        if msg_type == "response" and self._pending_requests:
            if request_id:
                fut = self._pending_requests.get(request_id)
                if fut is not None and not fut.done():
                    if self._pending_request_details.get(request_id) == ("ask_prompt", False) and val is not None:
                        self._persist_user_message(str(val))
                    fut.set_result(val)
            else:
                for req_id, fut in list(self._pending_requests.items()):
                    if not fut.done():
                        if self._pending_request_details.get(req_id) == ("ask_prompt", False) and val is not None:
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
        elif msg_type == "ready":
            instance_id = str(msg.get("instance_id") or "")
            if self._renderer_ready.is_set() and instance_id and instance_id != self._renderer_instance_id:
                asyncio.create_task(self.emit_catalogs())
            self._renderer_instance_id = instance_id
            self._renderer_ready.set()
            asyncio.create_task(self._emit_terminal_workspace())
        elif msg_type in ("get_catalogs", "get_sessions", "refresh_sessions"):
            asyncio.create_task(self.emit_catalogs())
        elif msg_type in {"policy_edit", "help", "status"}:
            if self.flow is None:
                self.emit("error", {"message": "The session is still opening. Try again in a moment."})
            elif msg_type == "policy_edit":
                self._start_session_task(self.flow._handle_policy("edit"))
            else:
                self._start_session_task(self.flow.handle_command("/help" if msg_type == "help" else "/status"))
        elif msg_type in {"workspace_files", "workspace_read", "workspace_save", "script_question", "workspace_run"}:
            self._start_session_task(self._workspace_message(msg))
        elif msg_type == "policy_propose":
            self._start_session_task(self._policy_proposal_message(msg))
        elif msg_type in {"terminal_submit", "terminal_input_request", "terminal_resize", "terminal_control", "terminal_shell_input"}:
            self._start_session_task(self._terminal_message(msg))
        elif msg_type == "rate_policy_review":
            self._start_session_task(self._rate_policy_message(msg))
        elif msg_type == "rate_exception_review":
            self._start_session_task(self._rate_exception_message(msg))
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
            if level and self.flow:
                self._start_session_task(self.flow._apply_thinking(str(level)))
        elif msg_type == "set_model":
            model_id = msg.get("model")
            if model_id and self.flow:
                self._start_session_task(self.flow._handle_model(str(model_id)))
        elif msg_type == "set_permission":
            preset = msg.get("preset")
            if preset and self.flow:
                self._start_session_task(self.flow.set_permissions_preset(preset))
        elif msg_type == "set_mode":
            mode = msg.get("mode")
            if mode and self.flow:
                self.flow.set_mode(mode)
        elif msg_type == "set_experience":
            experience = msg.get("experience")
            if experience in {"professional", "learning"}:
                if self._requested_session_id is not None:
                    self._pending_experience = experience
                elif self.flow:
                    self.flow.select_experience(experience)
                    self._start_session_task(self.flow.set_experience(experience))
                else:
                    self._pending_experience = experience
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
                        fut.set_result("deny" if self._pending_request_details.get(req_id) == ("ask_choice", False) else "/stop")
                        break
        elif msg_type == "resume_state":
            self.clear_pause_request()
            self.clear_stop_request()
        elif msg_type == "runtime_suspend":
            self._runtime_suspended = True
            self._start_session_task(self.runtime.execution.suspend())
            asyncio.create_task(self._emit_terminal_workspace())
        elif msg_type == "runtime_resume":
            self._runtime_suspended = False
            asyncio.create_task(self._emit_terminal_workspace())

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
    initial_id = await _initial_desktop_session(runtime)
    if initial_id != runtime.session_id:
        ui.runtime = replace(runtime, session_id=initial_id, blobs=BlobStore(initial_id))
    _remember_desktop_session(initial_id)
    reader_task = asyncio.create_task(ui.start_stdin_reader())
    try:
        await ui._renderer_ready.wait()
        if runtime.environment is not None:
            ui.emit("environment_status", runtime.environment.to_dict())
        ui.emit("session_resumed", {"session_id": initial_id})
        await ui.emit_catalogs()
        while True:
            session_id = ui._requested_session_id
            if session_id is not None:
                ui._requested_session_id = None
                ui.runtime = replace(ui.runtime, session_id=session_id, blobs=BlobStore(session_id))
                _remember_desktop_session(session_id)
                ui.clear_pause_request()
                ui.clear_stop_request()
                ui.set_execution_state("idle")
                ui.emit("session_resumed", {"session_id": session_id})
                await ui.emit_catalogs()
                if ui._requested_session_id is not None:
                    continue
            flow = EngagementFlow(ui.runtime, ui)
            ui.flow = flow
            if ui._pending_experience is not None:
                flow.select_experience(ui._pending_experience)
                ui._pending_experience = None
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
