"""Desktop UI bridge conforming to the UI Protocol in app.ui.base.

Emits structured JSON events over stdout and reads user inputs / approvals / direct actions
from stdin. This allows the Electron desktop shell to communicate directly
with the engagement flow without requiring a local HTTP server.
"""

from __future__ import annotations

import asyncio
from base64 import b64encode
import json
import logging
import re
import sys
import uuid
from collections.abc import Coroutine, Sequence
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from app.config import dylen_home
from app.agent.schemas import RunScriptAction
from app.flow import EngagementFlow, ResumeRequest
from app.providers.catalog import MODEL_CATALOG
from app.security.redaction import redact
from app.startup import Runtime
from app.storage.blobs import BlobStore
from app.storage.session_dir import append_transcript, read_transcript
from app.tools.workspace import is_workspace_image, list_workspace_files, read_workspace_file, read_workspace_image, write_workspace_file
from app.ui.base import LiveStreamController, PlanAccordionController, UI

logger = logging.getLogger(__name__)

_TRANSCRIPT_UI_EVENTS = {"write", "observation", "step_result", "user_message", "plan_mount", "plan_collapse", "plan_expand", "script_answer"}
_ACTIVE_SESSION_FILE = "desktop-active-session"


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
    console = Console(file=None, width=120, record=True)
    console.print(content)
    return console.export_text().rstrip()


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
        self._pending_request_types: dict[str, str] = {}
        self._pause_requested = False
        self._stop_requested = False
        self._execution_state = "idle"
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
        self._pending_request_types[request_id] = event_type
        self.emit(event_type, data)
        try:
            return await future
        finally:
            self._pending_requests.pop(request_id, None)
            self._pending_request_types.pop(request_id, None)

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

        if self._requested_session_id is not None and msg_type not in ("resume_session", "new_session", "set_experience"):
            return

        if msg_type == "response" and self._pending_requests:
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
        elif msg_type == "ready":
            instance_id = str(msg.get("instance_id") or "")
            if self._renderer_ready.is_set() and instance_id and instance_id != self._renderer_instance_id:
                asyncio.create_task(self.emit_catalogs())
            self._renderer_instance_id = instance_id
            self._renderer_ready.set()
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
                        fut.set_result("deny" if self._pending_request_types.get(req_id) == "ask_choice" else "/stop")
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
