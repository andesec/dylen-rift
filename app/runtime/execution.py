"""Host-side ownership and lifecycle for controlled Docker command jobs."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import re
import secrets
import shutil
import tempfile
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import InitVar, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from app.exceptions import RuntimeSetupError
from app.runtime.control_stdio import decode_message, encode_message
from app.runtime.protocol import PROTOCOL_VERSION, RuntimeStatus, source_manifest_hash
from app.runtime.watchdog import RuntimeWatchdog
from app.security.policy import DiscoveryPolicy
from app.security.rate_exceptions import RateExceptionGrant
from app.security.redaction import redact
from app.tools.workspace import MAX_FILE_BYTES, MAX_IMAGE_BYTES, is_workspace_image, read_workspace_path_for_staging, save_worker_output, workspace_path

logger = logging.getLogger(__name__)
JobState = Literal["preparing", "running", "stopping", "completed", "failed", "timed_out", "interrupted", "blocked", "error", "canceled"]
WORKER_IMAGE = "dylen-rift:latest"
GATEWAY_IMAGE = "dylen-rift-gateway:latest"
SYSTEM_DNS_UNAVAILABLE = "The system's DNS settings could not be read for target actions. Check the network connection and restart Dylen."


@dataclass
class EngagementGatewayRuntime:
    """Controller-owned gateway process and its authenticated management pipe."""

    engagement_id: str
    container_name: str
    network_name: str
    socket_volume: str
    auth: str
    bridge_secret: str
    config: dict[str, Any]
    process: asyncio.subprocess.Process
    ca_certificate: bytes
    leases: list[Any] = field(default_factory=list, repr=False)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)


@dataclass(frozen=True)
class ManagedHttpResult:
    """One gateway-correlated response returned by the isolated HTTP helper."""

    status_code: int
    headers: dict[str, str]
    body: bytes
    truncated: bool
    cookies: dict[str, str]
    gateway_error: str | None
    gateway_request_id: str | None
    target_tls: dict[str, Any] | None = None


@dataclass
class TerminalJob:
    """One approved command's bounded runtime state."""

    job_id: str
    engagement_id: str
    session_id: str
    action_id: int
    generation: str
    command: str
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    state: JobState = "preparing"
    owner: Literal["agent", "operator"] = "agent"
    owner_revision: int = 0
    manual_handoff: bool = False
    output: str = ""
    output_start_cursor: int = 0
    output_cursor: int = 0
    seq: int = 0
    exit_code: int | None = None
    duration_ms: int | None = None
    output_truncated: bool = False
    evidence_id: int | None = None
    visible: bool = True
    process: asyncio.subprocess.Process | None = field(default=None, repr=False)
    container_name: str = ""
    volume_name: str = ""
    auth_directory: Path | None = field(default=None, repr=False)
    gateway_engagement_id: str = ""
    gateway_capability: str = field(default="", repr=False)
    listeners: list[Callable[[dict[str, Any]], None]] = field(default_factory=list, repr=False)
    secret_values: list[str] = field(default_factory=list, repr=False)
    done: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    changed: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    cleanup_task: asyncio.Task[None] | None = field(default=None, repr=False)
    output_files: list[str] = field(default_factory=list)
    export_versions: dict[str, str | None] = field(default_factory=dict, repr=False)
    registered_secrets: InitVar[list[str] | None] = None
    _display_command: str = field(init=False, repr=False)

    def __post_init__(self, registered_secrets: list[str] | None) -> None:
        """Redact the full command before creating its bounded display label."""
        self._display_command = redact(self.command, registered_secrets=registered_secrets or ())[:500]

    def snapshot(self) -> dict[str, Any]:
        """Return a display-safe complete job snapshot."""
        retained = self.output[-100_000:]
        retained_start = self.output_cursor - len(retained)
        return {
            "job_id": self.job_id,
            "engagement_id": self.engagement_id,
            "session_id": self.session_id,
            "action_id": self.action_id,
            "generation": self.generation,
            "command": self._display_command,
            "state": self.state,
            "owner": self.owner,
            "owner_revision": self.owner_revision,
            "manual_handoff": self.manual_handoff,
            "terminal_snapshot": retained,
            "terminal_snapshot_truncated": retained_start > 0 or self.output_truncated,
            "terminal_screen_state_available": True,
            "terminal_plain_text": "",
            "cursor": self.output_cursor,
            "seq": self.seq,
            "exit_code": self.exit_code,
            "duration_ms": self.duration_ms,
            "output_truncated": self.output_truncated,
            "evidence_id": self.evidence_id,
        }

    def read_since(self, cursor: int, *, limit: int) -> tuple[str, int]:
        """Read retained output from an absolute cursor without replay ambiguity."""
        start = max(cursor, self.output_start_cursor)
        offset = start - self.output_start_cursor
        chunk = self.output[offset : offset + limit]
        return chunk, start + len(chunk)


class ExecutionRuntime:
    """Run approved commands only in bounded, network-none Docker workers."""

    def __init__(
        self,
        *,
        repository_root: Path,
        image: str = WORKER_IMAGE,
        gateway_image: str = GATEWAY_IMAGE,
        dns_resolvers: list[str] | None = None,
        budget_repository: Any | None = None,
        database_engine: Any | None = None,
        compose_project: str = "dylen-rift",
    ) -> None:
        self.repository_root = repository_root
        self.browser_seccomp_profile = str(repository_root / "runtime" / "seccomp-browser.json")
        self.image = image
        self.gateway_image = gateway_image
        self.dns_resolvers = list(dns_resolvers or [])
        self.budget_repository = budget_repository
        self.database_engine = database_engine
        self.compose_project = compose_project
        self.generation = uuid.uuid4().hex
        self.jobs: dict[str, TerminalJob] = {}
        self.gateways: dict[str, EngagementGatewayRuntime] = {}
        self._policies: dict[str, DiscoveryPolicy] = {}
        self.watchdogs: dict[str, RuntimeWatchdog] = {}
        self.browsers: dict[tuple[str, str, str], TerminalJob] = {}
        self._browser_locks: dict[tuple[str, str, str], asyncio.Lock] = {}
        self.shared_shells: dict[str, TerminalJob] = {}
        self._shared_shell_locks: dict[str, asyncio.Lock] = {}
        self._shared_shell_launch_locks: dict[str, asyncio.Lock] = {}
        self._export_lock = asyncio.Lock()
        self._heartbeat_task: asyncio.Task[None] | None = None
        self._docker = shutil.which("docker")

    async def _admit(self) -> None:
        """Check Docker, controlled images and DNS setup before target work."""
        status = await self.readiness()
        if status.state != "ready":
            raise RuntimeSetupError(status.message)

    async def readiness(self) -> RuntimeStatus:
        """Report missing Docker, controlled images or system DNS settings."""
        if self._docker is None:
            return RuntimeStatus("docker_missing", "Install Docker or OrbStack to run target actions.", True)
        process = await asyncio.create_subprocess_exec(
            self._docker,
            "version",
            "--format",
            "{{.Server.Version}}",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await process.communicate()
        if process.returncode != 0 or not stdout.strip():
            return RuntimeStatus("docker_stopped", "Start Docker or OrbStack to run target actions.", True)
        for image in (self.image, self.gateway_image):
            inspect = await asyncio.create_subprocess_exec(
                self._docker,
                "image",
                "inspect",
                image,
                "--format",
                "{{.Id}}",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await inspect.communicate()
            if inspect.returncode != 0:
                return RuntimeStatus("image_stale", "Build the current Dylen controlled-runtime images before running target actions.", True)
        if not self.dns_resolvers:
            return RuntimeStatus("error", SYSTEM_DNS_UNAVAILABLE, True)
        return RuntimeStatus("ready", "The controlled runtime is ready.", False)

    def implementation_manifest(self) -> str:
        """Bind acceptance to all runtime and action safety sources, not image tags alone."""
        sources = [*self.repository_root.glob("app/runtime/*.py"), *self.repository_root.glob("app/security/*.py")]
        sources.extend(self.repository_root / path for path in ("app/tools/dispatch.py", "app/tools/workspace.py", "app/agent/executor.py", "app/agent/schemas.py", "app/exceptions.py", "app/storage/repositories.py", "app/storage/models.py", "runtime/seccomp-browser.json", "Dockerfile", "tests/fixtures/runtime_acceptance.py", "tests/fixtures/runtime_probe.py", "tests/test_runtime_isolation.py", "runtime/gateway-requirements.lock", "desktop/src/main/index.ts", "desktop/src/main/pythonBridge.ts", "desktop/src/main/terminalState.ts", "desktop/src/preload/index.ts"))
        digest = hashlib.sha256()
        for path in sorted(set(sources)):
            digest.update(str(path.relative_to(self.repository_root)).encode())
            digest.update(b"\0")
            digest.update(path.read_bytes())
        return digest.hexdigest()

    async def start_job(
        self,
        *,
        engagement_id: str,
        session_id: str,
        action_id: int,
        command: str,
        workspace: Path,
        wall_timeout_seconds: int,
        rows: int = 24,
        cols: int = 80,
        owner: Literal["agent", "operator"] = "agent",
        registered_secrets: list[str] | None = None,
        immutable_files: dict[str, bytes] | None = None,
        policy: DiscoveryPolicy | None = None,
        exact_requests: list[dict[str, Any]] | None = None,
        visible: bool = True,
        output_files: list[str] | None = None,
    ) -> TerminalJob:
        """Stage regular files and start one isolated PTY supervisor."""
        if wall_timeout_seconds < 1 or wall_timeout_seconds > 600:
            raise ValueError("job wall timeout must be between 1 and 600 seconds")
        await self._admit()
        if policy is None:
            raise ValueError("controlled jobs require an engagement policy snapshot")
        job_id = uuid.uuid4().hex
        suffix = job_id[:12]
        job = TerminalJob(job_id, engagement_id, session_id, action_id, self.generation, command, owner=owner, visible=visible, registered_secrets=registered_secrets)
        job.output_files = list(output_files or [])
        if len(job.output_files) > 32 or len(set(job.output_files)) != len(job.output_files):
            raise ValueError("reviewed output names must be bounded and unique")
        for name in job.output_files:
            path = workspace_path(engagement_id, name)
            try:
                job.export_versions[name] = hashlib.sha256(read_workspace_path_for_staging(path, MAX_IMAGE_BYTES)).hexdigest()
            except FileNotFoundError:
                job.export_versions[name] = None
        job.container_name = f"dylen-worker-{suffix}"
        job.gateway_engagement_id = engagement_id
        return await self._activate_job(job, policy=policy, workspace=workspace, wall_timeout_seconds=wall_timeout_seconds, rows=rows, cols=cols, registered_secrets=registered_secrets, immutable_files=immutable_files, exact_requests=exact_requests)

    async def _activate_job(self, job: TerminalJob, *, policy: DiscoveryPolicy, workspace: Path, wall_timeout_seconds: int, rows: int = 24, cols: int = 80, registered_secrets: list[str] | None = None, immutable_files: dict[str, bytes] | None = None, exact_requests: list[dict[str, Any]] | None = None) -> TerminalJob:
        """Activate a prepared job; public callers must first pass readiness and review."""
        engagement_id = job.engagement_id
        job_id = job.job_id
        self.jobs[job_id] = job
        try:
            gateway = await self._ensure_gateway(engagement_id, policy)
            await self._ensure_budget_capacity(gateway, policy)
            capability = secrets.token_urlsafe(32)
            job.gateway_capability = capability
            gateway.config["capabilities"][capability] = {
                "job_id": job_id,
                "expires_unix": time.time() + wall_timeout_seconds + 30,
                "requests": list(exact_requests or []),
            }
            await self._update_gateway(gateway, policy, force=True)
            job.auth_directory = self._job_auth_directory(gateway, capability)
            await self._launch_worker(
                job,
                gateway=gateway,
                workspace=workspace,
                immutable_files=immutable_files or {},
                command=job.command,
                wall_timeout_seconds=wall_timeout_seconds,
                rows=rows,
                cols=cols,
                registered_secrets=registered_secrets or [],
            )
        except (OSError, RuntimeError, ValueError, asyncio.CancelledError):
            job.state = "blocked"
            try:
                await self.cleanup(job)
            finally:
                job.done.set()
            raise
        return job

    async def ensure_shared_shell(
        self,
        *,
        engagement_id: str,
        session_id: str,
        policy: DiscoveryPolicy,
        workspace: Path,
        registered_secrets: list[str] | None = None,
        rows: int = 24,
        cols: int = 80,
    ) -> TerminalJob:
        """Create or reuse the persistent shared shell PTY container for an engagement."""
        await self._admit()
        launch_lock = self._shared_shell_launch_locks.setdefault(engagement_id, asyncio.Lock())
        async with launch_lock:
            job = self.shared_shells.get(engagement_id)
            if job is not None and job.state in {"preparing", "running"} and job.process is not None and job.process.returncode is None:
                await self.update_shell_secrets(job, list(registered_secrets or []))
                return job
            if job is not None:
                try:
                    await self.cleanup(job)
                except (OSError, RuntimeError, ValueError):
                    logger.warning("Previous shared shell cleanup failed before restart", exc_info=True)

            job_id = f"shell-{engagement_id[:12]}"
            job = TerminalJob(
                job_id=job_id,
                engagement_id=engagement_id,
                session_id=session_id,
                action_id=0,
                generation=self.generation,
                command="shared shell",
                owner="operator",
                visible=True,
                registered_secrets=registered_secrets,
            )
            job.secret_values = [value for value in (registered_secrets or []) if value]
            job.container_name = f"dylen-shell-{engagement_id[:12]}"
            job.gateway_engagement_id = engagement_id
            self.jobs[job_id] = job
            self.shared_shells[engagement_id] = job

            try:
                gateway = await self._ensure_gateway(engagement_id, policy)
                capability = secrets.token_urlsafe(32)
                job.gateway_capability = capability
                gateway.config["capabilities"][capability] = {
                    "job_id": job_id,
                    "expires_unix": time.time() + 86400,
                    "requests": [],
                }
                await self._update_gateway(gateway, policy, force=True)
                job.auth_directory = self._job_auth_directory(gateway, capability)

                await self._launch_worker(
                    job,
                    gateway=gateway,
                    workspace=workspace,
                    immutable_files={},
                    command="",
                    wall_timeout_seconds=86400,
                    rows=rows,
                    cols=cols,
                    registered_secrets=registered_secrets or [],
                    browser_mode=False,
                    interactive=True,
                )
            except (OSError, RuntimeError, ValueError, asyncio.CancelledError):
                job.state = "blocked"
                try:
                    await self.cleanup(job)
                finally:
                    job.done.set()
                    self.jobs.pop(job_id, None)
                    if self.shared_shells.get(engagement_id) is job:
                        self.shared_shells.pop(engagement_id, None)
                raise
            return job

    async def update_shell_secrets(self, job: TerminalJob, values: list[str]) -> None:
        """Refresh the live shared shell's registered-value redaction set."""
        bounded = [value for value in values if value]
        if bounded == job.secret_values:
            return
        job.secret_values = bounded
        await self._send(job, {"type": "secrets", "values": bounded})

    async def run_in_shared_shell(
        self,
        job: TerminalJob,
        command: str,
        *,
        timeout_seconds: int = 120,
    ) -> tuple[int, str]:
        """Execute one command in the shared shell and wait for its completion sentinel."""
        if job.state not in {"preparing", "running"} or job.process is None:
            raise RuntimeError("shared shell is not live")

        lock = self._shared_shell_locks.setdefault(job.job_id, asyncio.Lock())
        async with lock:
            if job.state not in {"preparing", "running"} or job.process is None:
                raise RuntimeError("shared shell is not live")

            token = uuid.uuid4().hex[:8]
            start_cursor = job.output_cursor
            marker_prefix = f"__DYLEN_EXIT_{token}:"
            marker_pattern = re.compile(rf"{re.escape(marker_prefix)}(\d+)__")

            done_event = asyncio.Event()
            exit_code = 0
            captured_output = ""
            captured_parts: deque[str] = deque()
            captured_length = 0
            scan_cursor = start_cursor
            pending = ""
            holdback = len(marker_prefix) + 64

            def append_captured(text: str) -> None:
                nonlocal captured_length
                if not text:
                    return
                captured_parts.append(text)
                captured_length += len(text)
                while captured_length > 1_000_000 and len(captured_parts) > 1:
                    captured_length -= len(captured_parts.popleft())

            def check_output(msg: dict[str, Any]) -> None:
                nonlocal exit_code, captured_output, scan_cursor, pending
                if msg.get("event") != "output":
                    return
                chunk, scan_cursor = job.read_since(scan_cursor, limit=1_000_000)
                if not chunk:
                    return
                combined = pending + chunk
                match = marker_pattern.search(combined)
                if match is None:
                    if len(combined) > holdback:
                        append_captured(combined[:-holdback])
                        pending = combined[-holdback:]
                    else:
                        pending = combined
                    return
                append_captured(combined[:match.start()])
                pending = ""
                exit_code = int(match.group(1))
                before = "".join(captured_parts)
                lines = before.splitlines()
                if lines and command.strip() in lines[0]:
                    lines = lines[1:]
                captured_output = "\n".join(lines).strip()
                done_event.set()

            job.listeners.append(check_output)
            try:
                # Keep the sentinel in the same parsed command so a foreground
                # program's stdin never receives it. A brace group preserves cd/exports.
                payload = f"{{ {command}\n}} ; echo {marker_prefix}$?__\n".encode("utf-8")
                await self._send(job, {"type": "input", "data": base64.b64encode(payload).decode("ascii")})
                await asyncio.wait_for(done_event.wait(), timeout=timeout_seconds)
                return exit_code, captured_output
            except TimeoutError:
                await self.interrupt(job.job_id)
                raise
            finally:
                if check_output in job.listeners:
                    job.listeners.remove(check_output)

    def _compose_container_labels(self, service: str) -> list[str]:
        """Return labels that place a runtime container in the Compose project group."""
        return [
            "--label",
            f"com.docker.compose.project={self.compose_project}",
            "--label",
            f"com.docker.compose.service={service}",
            "--label",
            "com.docker.compose.oneoff=False",
            "--label",
            "com.docker.compose.container-number=1",
        ]

    def _compose_resource_labels(self, kind: str, name: str) -> list[str]:
        """Return labels that group one gateway network or socket volume with the project."""
        return [
            "--label",
            f"com.docker.compose.project={self.compose_project}",
            "--label",
            f"com.docker.compose.{kind}={name}",
        ]

    async def _ensure_workspace_volume(self, engagement_id: str) -> str:
        """Create or reuse the Docker volume owned by this engagement."""
        name = f"dylen-workspace-{engagement_id[:12]}"
        await self._docker_command(
            "volume",
            "create",
            "--label",
            "app.dylen.runtime=true",
            "--label",
            "app.dylen.role=workspace",
            "--label",
            f"app.dylen.engagement={engagement_id}",
            name,
            check=False,
        )
        return name

    async def _launch_worker(
        self,
        job: TerminalJob,
        *,
        gateway: EngagementGatewayRuntime,
        workspace: Path,
        immutable_files: dict[str, bytes],
        command: str,
        wall_timeout_seconds: int,
        rows: int,
        cols: int,
        registered_secrets: list[str],
        browser_mode: bool = False,
        interactive: bool = False,
    ) -> None:
        """Create, stage, and attach one bounded worker after authority exists."""
        workspace_volume = await self._ensure_workspace_volume(job.engagement_id)
        service = "shell" if interactive else "browser-worker" if browser_mode else "worker"
        await self._docker_command(
            "create",
            "--name",
            job.container_name,
            *self._compose_container_labels(service),
            "--label",
            "app.dylen.runtime=true",
            "--label",
            "app.dylen.role=worker",
            "--label",
            f"app.dylen.generation={self.generation}",
            "--label",
            f"app.dylen.engagement={job.engagement_id}",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--cap-add",
            "SETUID",
            "--cap-add",
            "SETGID",
            "--cap-add",
            "CHOWN",
            "--cap-add",
            "KILL",
            "--security-opt",
            "no-new-privileges:true",
            *(
                [
                    "--security-opt",
                    f"seccomp={self.browser_seccomp_profile}",
                    "--cap-add",
                    "SYS_CHROOT",
                    "--shm-size",
                    "256m",
                ]
                if browser_mode
                else []
            ),
            "--pids-limit",
            "256" if browser_mode else "64",
            "--memory",
            "2g" if browser_mode else "512m",
            "--memory-swap",
            "2g" if browser_mode else "512m",
            "--cpus",
            "2" if browser_mode else "1",
            "--tmpfs",
            "/tmp:size=256m,mode=1777" if browser_mode else "/tmp:size=32m,mode=1777",
            "--mount",
            f"type=volume,source={workspace_volume},target=/workspace",
            "--mount",
            f"type=volume,source={gateway.socket_volume},target=/run/dylen",
            "--mount",
            f"type=bind,source={job.auth_directory},target=/run/dylen-auth,readonly",
            "--mount",
            f"type=bind,source={job.auth_directory}/resolv.conf,target=/etc/resolv.conf,readonly",
            "--entrypoint",
            "sleep",
            self.image,
            "infinity",
        )
        await self._docker_command("start", job.container_name)
        await self._stage_workspace(job, workspace, immutable_files)
        process = await asyncio.create_subprocess_exec(
            self._docker,
            "exec",
            "-i",
            job.container_name,
            "python",
            "-m",
            "app.runtime.worker_entrypoint",
            "--mode",
            "browser" if browser_mode else "terminal",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        job.process = process
        asyncio.create_task(self._drain_worker_errors(job))
        if browser_mode:
            return
        assert process.stdin is not None
        process.stdin.write(
            encode_message(
                {
                    "type": "start",
                    "mode": "interactive" if interactive else "command",
                    "command": command,
                    "wall_timeout_seconds": wall_timeout_seconds,
                    "rows": rows,
                    "cols": cols,
                    "registered_secrets": registered_secrets,
                    "output_files": job.output_files,
                }
            )
        )
        await process.stdin.drain()
        asyncio.create_task(self._read_job(job))

    async def input(self, job_id: str, data: bytes, *, owner_revision: int) -> None:
        """Forward already-approved input once to the current owner revision."""
        job = self._live_job(job_id)
        if owner_revision != job.owner_revision or len(data) > 16_384:
            raise ValueError("terminal input is stale or too large")
        await self._send(job, {"type": "input", "data": base64.b64encode(data).decode("ascii")})

    async def shell_input(self, job_id: str, data: bytes) -> None:
        """Forward direct interactive operator input to the live PTY without ceremony."""
        job = self._live_job(job_id)
        if len(data) > 16_384:
            raise ValueError("terminal input is too large")
        await self._send(job, {"type": "input", "data": base64.b64encode(data).decode("ascii")})

    async def resize(self, job_id: str, *, rows: int, cols: int) -> None:
        """Resize one live controlling terminal."""
        if rows < 5 or rows > 200 or cols < 20 or cols > 400:
            raise ValueError("terminal dimensions are outside the supported range")
        await self._send(self._live_job(job_id), {"type": "resize", "rows": rows, "cols": cols})

    def job_for_context(self, job_id: str, *, generation: str, engagement_id: str, session_id: str) -> TerminalJob:
        """Return a job only when all renderer-visible ownership fences match."""
        job = self.jobs.get(job_id)
        if job is None:
            raise ValueError("terminal job is unavailable")
        if job.generation != generation or job.engagement_id != engagement_id or job.session_id != session_id:
            raise ValueError("terminal job does not belong to this runtime context")
        return job

    def snapshots(self, *, engagement_id: str, session_id: str) -> list[dict[str, Any]]:
        """Return bounded display snapshots for the current engagement session."""
        return [
            job.snapshot()
            for job in sorted(self.jobs.values(), key=lambda item: item.action_id)
            if job.engagement_id == engagement_id and job.session_id == session_id
            and job.visible
        ][-32:]

    async def request_browser(self, *, engagement_id: str, session_id: str, action_id: int, identity: str, action: dict[str, Any], policy: DiscoveryPolicy, workspace: Path, authorize: Callable[[dict[str, Any]], Awaitable[dict[str, Any] | None]]) -> dict[str, Any]:
        """Execute a persistent browser action with reviewed requests and bounded clocks."""
        await self._admit()
        return await self._request_browser(engagement_id=engagement_id, session_id=session_id, action_id=action_id, identity=identity, action=action, policy=policy, workspace=workspace, authorize=authorize)

    async def _request_browser(self, *, engagement_id: str, session_id: str, action_id: int, identity: str, action: dict[str, Any], policy: DiscoveryPolicy, workspace: Path, authorize: Callable[[dict[str, Any]], Awaitable[dict[str, Any] | None]]) -> dict[str, Any]:
        """Own the production browser lifecycle after public admission checks."""
        key = (engagement_id, session_id, identity)
        lock = self._browser_locks.setdefault(key, asyncio.Lock())
        async with lock:
            gateway = await self._ensure_gateway(engagement_id, policy)
            job = self.browsers.get(key)
            if job is None or job.process is None or job.process.returncode is not None:
                job = TerminalJob(uuid.uuid4().hex, engagement_id, session_id, action_id, self.generation, "Managed Chromium", visible=False)
                job.container_name = f"dylen-browser-{job.job_id[:12]}"
                job.gateway_engagement_id = engagement_id
                job.gateway_capability = secrets.token_urlsafe(32)
                job.auth_directory = self._job_auth_directory(gateway, job.gateway_capability)
                self.jobs[job.job_id] = job
                try:
                    await self._launch_worker(job, gateway=gateway, workspace=workspace, immutable_files={}, command="", wall_timeout_seconds=600, rows=24, cols=80, registered_secrets=[], browser_mode=True)
                    assert job.process is not None and job.process.stdout is not None
                    ready = decode_message(await asyncio.wait_for(job.process.stdout.readline(), timeout=30))
                    if ready.get("event") != "ready":
                        raise RuntimeError("controlled browser failed startup")
                    job.state = "running"
                    self.browsers[key] = job
                except (OSError, RuntimeError, ValueError, TimeoutError, asyncio.CancelledError):
                    await self.cleanup(job)
                    job.state = "error"
                    job.done.set()
                    raise
            assert job.process is not None and job.process.stdout is not None
            token = job.gateway_capability
            operation_id = uuid.uuid4().hex
            gateway.config["capabilities"][token] = {"job_id": job.job_id, "expires_unix": time.time() + 600, "requests": []}
            payload: list[str] = []
            active_seconds = 0.0
            started = last_tick = time.monotonic()
            receive: asyncio.Task[bytes] | None = None
            try:
                await self._ensure_budget_capacity(gateway, policy, session_id=session_id)
                await self._update_gateway(gateway, policy, force=True)
                await self._send(job, {"type": "action", "operation_id": operation_id, **action})
                while True:
                    if receive is None:
                        receive = asyncio.create_task(job.process.stdout.readline())
                    done, _ = await asyncio.wait({receive}, timeout=1)
                    now = time.monotonic()
                    if now - started >= 600:
                        raise TimeoutError("browser wall deadline expired")
                    if not done:
                        stats = await self._gateway_message(gateway, {"type": "queue_status", "auth": gateway.auth}, expected="queue_status", timeout=5)
                        if not (int(stats.get("queued", 0)) > 0 and int(stats.get("active", 0)) == 0):
                            active_seconds += now - last_tick
                        last_tick = time.monotonic()
                        if active_seconds > min(int(action.get("timeout_seconds", 30)), policy.browser_timeout_seconds):
                            raise TimeoutError("browser active deadline expired")
                        await self._ensure_budget_capacity(gateway, policy, session_id=session_id)
                        await self._update_gateway(gateway, policy, force=True)
                        continue
                    line = receive.result()
                    receive = None
                    if not line:
                        raise RuntimeError("controlled browser disconnected")
                    message = decode_message(line)
                    if message.get("operation_id") != operation_id:
                        raise ValueError("browser operation reply is stale")
                    if message.get("event") == "authorize":
                        grant = await asyncio.wait_for(authorize(message), timeout=120)
                        if grant is not None:
                            requests = gateway.config["capabilities"][token]["requests"]
                            if len(requests) >= 256:
                                grant = None
                            else:
                                requests.append(grant)
                                await self._update_gateway(gateway, policy, force=True)
                        await self._send(job, {"type": "decision", "request_id": message["request_id"], "allowed": grant is not None})
                        last_tick = time.monotonic()
                    elif message.get("event") == "result_chunk":
                        chunk = message.get("data")
                        if not isinstance(chunk, str) or sum(map(len, payload)) + len(chunk) > 16_777_216:
                            raise ValueError("browser result exceeds capture limit")
                        payload.append(chunk)
                    elif message.get("event") == "result":
                        result = json.loads(base64.b64decode("".join(payload), validate=True))
                        if not isinstance(result, dict):
                            raise ValueError("browser returned invalid data")
                        return result
            except (OSError, RuntimeError, ValueError, TimeoutError, asyncio.CancelledError):
                self.browsers.pop(key, None)
                await self.cleanup(job)
                job.state = "interrupted"
                job.done.set()
                raise
            finally:
                if receive is not None:
                    receive.cancel()
                    await asyncio.gather(receive, return_exceptions=True)
                gateway.config["capabilities"].pop(token, None)
                try:
                    await asyncio.shield(self._gateway_message(gateway, {"type": "update_config", "auth": gateway.auth, "config": gateway.config}, expected="config_updated", timeout=10))
                except (OSError, RuntimeError, TimeoutError, ValueError):
                    await self.revoke_engagement(engagement_id)

    async def probe_tcp(self, *, engagement_id: str, session_id: str, host: str, ports: list[int], timeout_seconds: int, policy: DiscoveryPolicy) -> list[dict[str, Any]]:
        """Run approved payload-free probes through the gateway's shared scheduler."""
        await self._admit()
        return await self._probe_tcp(engagement_id=engagement_id, session_id=session_id, host=host, ports=ports, timeout_seconds=timeout_seconds, policy=policy)

    async def _probe_tcp(self, *, engagement_id: str, session_id: str, host: str, ports: list[int], timeout_seconds: int, policy: DiscoveryPolicy) -> list[dict[str, Any]]:
        """Own the production TCP probe lifecycle after public admission checks."""
        gateway = await self._ensure_gateway(engagement_id, policy)
        token = secrets.token_urlsafe(32)
        gateway.config["capabilities"][token] = {
            "job_id": uuid.uuid4().hex,
            "expires_unix": time.time() + 600,
            "probe": {"host": host, "ports": ports},
        }
        results: list[dict[str, Any]] = []
        try:
            await self._ensure_budget_capacity(gateway, policy, session_id=session_id)
            await self._update_gateway(gateway, policy, force=True)
            for port in ports:
                await self._ensure_budget_capacity(gateway, policy, session_id=session_id)
                await self._update_gateway(gateway, policy, force=True)
                result = await self._gateway_message(gateway, {"type": "tcp_connect", "auth": gateway.auth, "capability": token, "host": host, "port": port, "timeout_seconds": timeout_seconds}, expected="tcp_result", timeout=125)
                results.append({"port": port, **{key: value for key, value in result.items() if key != "event"}})
                if result.get("status") == "blocked":
                    break
            return results
        finally:
            gateway.config["capabilities"].pop(token, None)
            try:
                await asyncio.shield(self._gateway_message(gateway, {"type": "update_config", "auth": gateway.auth, "config": gateway.config}, expected="config_updated", timeout=10))
            except (OSError, ValueError, RuntimeError, TimeoutError):
                await self.revoke_engagement(engagement_id)

    async def request_http(
        self,
        *,
        engagement_id: str,
        session_id: str,
        action_id: int,
        request: dict[str, Any],
        policy: DiscoveryPolicy,
        workspace: Path,
        timeout_seconds: int,
        registered_secrets: list[str],
    ) -> ManagedHttpResult:
        """Run one exact HTTP exchange through an isolated gateway-bound worker."""
        encoded = json.dumps(request, sort_keys=True, separators=(",", ":")).encode()
        job = await self.start_job(
            engagement_id=engagement_id,
            session_id=session_id,
            action_id=action_id,
            command="python -m app.runtime.http /workspace/dylen-http-request.json",
            workspace=workspace,
            wall_timeout_seconds=timeout_seconds,
            registered_secrets=registered_secrets,
            immutable_files={"dylen-http-request.json": encoded},
            policy=policy,
            exact_requests=[{
                "method": str(request["method"]),
                "url": str(request["url"]),
                "scope_once": bool(request.get("scope_once")),
                "body_limit": int(request.get("body_limit_override") or 0),
                "body_sha256": hashlib.sha256(base64.b64decode(str(request.get("body_base64") or ""), validate=True)).hexdigest(),
            }],
            visible=False,
        )
        await job.done.wait()
        marker = "DYLEN_HTTP_RESULT="
        payload = next((line.split(marker, 1)[1].strip().replace("\r", "") for line in reversed(job.output.splitlines()) if marker in line), "")
        if not payload or job.state != "completed":
            logger.error(
                "Controlled HTTP helper failed: state=%s exit=%s output=%s",
                job.state,
                job.exit_code,
                redact(job.output[-4000:], registered_secrets=registered_secrets),
            )
            raise RuntimeError("the controlled HTTP helper did not return a result")
        try:
            result = json.loads(base64.b64decode(payload, validate=True))
            if not isinstance(result, dict) or result.get("error"):
                raise ValueError("controlled HTTP result is invalid")
            target_tls = result.get("target_tls")
            return ManagedHttpResult(
                status_code=int(result["status_code"]),
                headers={str(key): str(value) for key, value in result.get("headers", {}).items()},
                body=base64.b64decode(str(result.get("body_base64") or ""), validate=True),
                truncated=bool(result.get("truncated")),
                cookies={str(key): str(value) for key, value in result.get("cookies", {}).items()},
                gateway_error=str(result["gateway_error"]) if result.get("gateway_error") else None,
                gateway_request_id=str(result["gateway_request_id"]) if result.get("gateway_request_id") else None,
                target_tls=target_tls if isinstance(target_tls, dict) else None,
            )
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise RuntimeError("the controlled HTTP helper returned an invalid result") from exc

    @staticmethod
    def rate_exception_payload(job: TerminalJob) -> dict[str, Any]:
        """Return the canonical exact-action payload used to bind a rate grant."""
        return {"job_id": job.job_id, "action_id": job.action_id, "command": job.command}

    async def apply_rate_exception(self, job: TerminalJob, grant: RateExceptionGrant, policy: DiscoveryPolicy) -> None:
        """Attach an unexpired exact-action grant to only this job capability."""
        if not grant.matches(
            generation=self.generation,
            action_payload=self.rate_exception_payload(job),
            policy_fingerprint=policy.fingerprint(),
        ):
            raise ValueError("rate exception does not match the current runtime action")
        gateway = self.gateways.get(job.gateway_engagement_id)
        if gateway is None:
            raise RuntimeError("the controlled gateway is unavailable")
        capability = gateway.config.get("capabilities", {}).get(job.gateway_capability)
        if not isinstance(capability, dict):
            raise RuntimeError("the terminal job capability is unavailable")
        capability["exception"] = {
            "exception_id": str(grant.exception_id),
            "expires_unix": grant.expires_at.timestamp(),
            "destinations": list(grant.destinations),
            "protocols": list(grant.protocols),
            "ports": list(grant.ports),
            "waived_controls": list(grant.waived_controls),
        }
        await self._gateway_message(
            gateway,
            {"type": "update_config", "auth": gateway.auth, "config": gateway.config},
            expected="config_updated",
            timeout=10,
        )

    async def update_policy(self, engagement_id: str, policy: DiscoveryPolicy) -> None:
        """Apply an operator-approved policy to an already-running gateway."""
        gateway = self.gateways.get(engagement_id)
        if gateway is not None:
            await self._update_gateway(gateway, policy, force=True)

    async def revoke_engagement(self, engagement_id: str) -> None:
        """Fail closed by stopping jobs and removing the engagement gateway."""
        for job in tuple(self.jobs.values()):
            if job.engagement_id == engagement_id and job.state in {"preparing", "running", "stopping"}:
                try:
                    await self.stop(job.job_id)
                except (OSError, RuntimeError, ValueError):
                    logger.exception("Could not stop job while revoking engagement runtime")
        gateway = self.gateways.pop(engagement_id, None)
        if gateway is not None:
            await self._stop_gateway(gateway)

    async def suspend(self) -> None:
        """Revoke all active gateway generations before host sleep."""
        for engagement_id in tuple(self.gateways):
            await self.revoke_engagement(engagement_id)

    async def take_control(self, job_id: str, owner: Literal["agent", "operator"]) -> TerminalJob:
        """Atomically change who may request terminal input."""
        job = self._live_job(job_id)
        job.owner = owner
        job.owner_revision += 1
        self._emit(job, {"event": "ownership", "owner": owner, "owner_revision": job.owner_revision})
        return job

    def show_manual_handoff(self, job: TerminalJob) -> None:
        """Publish a display notice when the agent can no longer continue a live job."""
        if job.state == "running" and not job.done.is_set() and not job.manual_handoff:
            job.manual_handoff = True
            self._emit(job, {"event": "manual_handoff"})

    async def interrupt(self, job_id: str) -> None:
        """Send SIGINT to the isolated foreground process group."""
        await self._send(self._live_job(job_id), {"type": "interrupt"})

    async def stop(self, job_id: str) -> None:
        """Stop a live job and revoke its process tree."""
        job = self._live_job(job_id)
        await self._revoke_job_capability(job)
        job.state = "stopping"
        self._emit(job, {"event": "state", "state": job.state})
        try:
            async with asyncio.timeout(2):
                await self._send(job, {"type": "stop"})
                await job.done.wait()
        except (OSError, RuntimeError, TimeoutError):
            # Container removal also catches descendants that left the PTY group.
            logger.warning("Escalating Stop to container removal for %s", job.job_id, exc_info=True)
            job.state = "canceled"
            await self.cleanup(job)
            self._emit(job, {"event": "state", "state": job.state})

    async def cleanup(self, job: TerminalJob) -> None:
        """Join the single cleanup owner without canceling it with a waiter."""
        if job.cleanup_task is None:
            job.cleanup_task = asyncio.create_task(self._cleanup_job(job), name=f"cleanup-{job.job_id}")
        await asyncio.shield(job.cleanup_task)

    async def _cleanup_job(self, job: TerminalJob) -> None:
        """Remove owned resources and always publish an honest final outcome."""
        try:
            await self._docker_command("rm", "-f", job.container_name, check=False)
            remaining, _ = await self._docker_command("ps", "-aq", "--filter", f"name=^{job.container_name}$")
            if remaining.strip():
                raise RuntimeError("The controlled command could not be removed.")
            await self._revoke_job_capability(job)
            if job.auth_directory is not None:
                try:
                    for path in job.auth_directory.iterdir():
                        path.unlink(missing_ok=True)
                    job.auth_directory.rmdir()
                except FileNotFoundError:
                    # Already-absent authority is a successful repeated cleanup.
                    pass
        except (OSError, RuntimeError, ValueError):
            job.state = "error"
            logger.exception("Controlled job cleanup failed for %s", job.job_id)
            self._emit(job, {"event": "error", "message": "The controlled command could not be cleaned up."})
            raise
        finally:
            job.done.set()

    async def _revoke_job_capability(self, job: TerminalJob) -> None:
        """Remove a job's gateway authority before stopping its process tree."""
        gateway = self.gateways.get(job.gateway_engagement_id)
        capability = job.gateway_capability
        if gateway is None or not capability:
            return
        job.gateway_capability = ""
        gateway.config.get("capabilities", {}).pop(capability, None)
        try:
            await self._gateway_message(
                gateway,
                {"type": "update_config", "auth": gateway.auth, "config": gateway.config},
                expected="config_updated",
                timeout=10,
            )
        except (OSError, RuntimeError, TimeoutError, ValueError, json.JSONDecodeError):
            logger.exception("Could not revoke terminal job capability %s", job.job_id)
            failed = self.gateways.pop(job.engagement_id, None)
            if failed is not None:
                await self._stop_gateway(failed)
            for affected in tuple(self.jobs.values()):
                if affected.engagement_id != job.engagement_id or affected.state not in {"preparing", "running", "stopping"}:
                    continue
                affected.gateway_capability = ""
                affected.state = "stopping"
                self._emit(affected, {"event": "state", "state": affected.state, "reason": "gateway_revoked"})
                try:
                    await self._send(affected, {"type": "stop"})
                except (OSError, RuntimeError, ValueError):
                    logger.exception("Could not stop job after gateway revocation failure")

    async def await_job(self, job_id: str) -> TerminalJob:
        """Wait for one job's terminal state without polling or model turns."""
        job = self.jobs[job_id]
        await job.done.wait()
        return job

    async def wait_terminal_event(self, job_id: str, cursor: int, *, minimum_seconds: int = 2, idle_seconds: int = 1, until: str = "idle") -> TerminalJob:
        """Wake on final state, ownership change, or new output becoming quiet."""
        job = self.jobs[job_id]
        owner_revision = job.owner_revision
        started = changed_at = time.monotonic()
        seen = job.output_cursor
        while not job.done.is_set():
            job.changed.clear()
            now = time.monotonic()
            if job.owner_revision != owner_revision:
                return job
            if job.output_cursor != seen:
                seen, changed_at = job.output_cursor, now
            meaningful = job.output_cursor > cursor
            remaining = max(minimum_seconds - (now - started), idle_seconds - (now - changed_at))
            if until == "idle" and meaningful and remaining <= 0:
                return job
            changed = asyncio.create_task(job.changed.wait())
            finished = asyncio.create_task(job.done.wait())
            try:
                await asyncio.wait({changed, finished}, timeout=max(0.01, remaining) if until == "idle" and meaningful else None, return_when=asyncio.FIRST_COMPLETED)
            finally:
                changed.cancel()
                finished.cancel()
                await asyncio.gather(changed, finished, return_exceptions=True)
        return job

    async def cleanup_stale(self) -> None:
        """Remove only stale Dylen workers from older runtime generations."""
        stdout, _ = await self._docker_command(
            "ps",
            "-aq",
            "--filter",
            "label=app.dylen.runtime=true",
            "--filter",
            f"label=app.dylen.generation!={self.generation}",
            check=False,
        )
        for container_id in stdout.decode().split():
            await self._docker_command("rm", "-f", container_id, check=False)
        volumes, _ = await self._docker_command(
            "volume",
            "ls",
            "-q",
            "--filter",
            "label=app.dylen.runtime=true",
            # Only generation-scoped volumes are disposable; the workspace volume is persistent.
            "--filter",
            "label=app.dylen.generation",
            "--filter",
            f"label!=app.dylen.generation={self.generation}",
            check=False,
        )
        for volume_name in volumes.decode().split():
            await self._docker_command("volume", "rm", volume_name, check=False)

    async def close(self) -> None:
        """Stop all owned jobs and gateway resources for this runtime generation."""
        for job in tuple(self.jobs.values()):
            if job.state in {"preparing", "running", "stopping"}:
                try:
                    await self.stop(job.job_id)
                except (OSError, RuntimeError, ValueError):
                    logger.exception("Could not stop controlled job %s", job.job_id)
        for job in tuple(self.jobs.values()):
            if not job.done.is_set():
                try:
                    await asyncio.wait_for(job.done.wait(), timeout=5)
                except TimeoutError:
                    await self.cleanup(job)
        for gateway in tuple(self.gateways.values()):
            await self._stop_gateway(gateway)
        self.gateways.clear()
        if self._heartbeat_task is not None:
            self._heartbeat_task.cancel()
            await asyncio.gather(self._heartbeat_task, return_exceptions=True)
            self._heartbeat_task = None
        for watchdog in tuple(self.watchdogs.values()):
            await watchdog.close()
        self.watchdogs.clear()

    async def _ensure_gateway(self, engagement_id: str, policy: DiscoveryPolicy) -> EngagementGatewayRuntime:
        """Start one policy-hashed gateway behind a persistent docker-exec relay."""
        self._policies[engagement_id] = policy
        await self._ensure_ownership(engagement_id)
        existing = self.gateways.get(engagement_id)
        if existing is not None:
            if existing.process.returncode is not None:
                raise RuntimeError("the controlled request gateway stopped")
            await self._update_gateway(existing, policy)
            return existing
        if self._docker is None:
            raise RuntimeSetupError("Install Docker or OrbStack to run target actions.")
        if not self.dns_resolvers:
            raise RuntimeSetupError(SYSTEM_DNS_UNAVAILABLE)
        suffix = hashlib.sha256(f"{engagement_id}:{self.generation}".encode()).hexdigest()[:12]
        container_name = f"dylen-gateway-{suffix}"
        network_name = f"dylen-egress-{suffix}"
        socket_volume = f"dylen-socket-{suffix}"
        labels = [
            *self._compose_container_labels("gateway"),
            "--label",
            "app.dylen.runtime=true",
            "--label",
            "app.dylen.role=gateway",
            "--label",
            f"app.dylen.generation={self.generation}",
            "--label",
            f"app.dylen.engagement={engagement_id}",
        ]
        network_labels = self._compose_resource_labels("network", "egress")
        volume_labels = self._compose_resource_labels("volume", "socket")
        # Recover same-generation leftovers from an earlier failed gateway start.
        await self._docker_command("rm", "-f", container_name, check=False)
        await self._docker_command("network", "rm", network_name, check=False)
        await self._docker_command("volume", "rm", socket_volume, check=False)
        dns_arguments: list[str] = []
        for resolver in self.dns_resolvers:
            dns_arguments.extend(["--dns", resolver])
        dns_arguments.extend(["--dns-option", "ndots:0", "--dns-search", "."])
        try:
            # Reuse a same-generation network instead of failing on "already exists".
            await self._docker_command("network", "create", *network_labels, network_name, check=False)
            await self._docker_command("volume", "create", *volume_labels, socket_volume)
            await self._docker_command(
                "create",
                "--name",
                container_name,
                *labels,
                "--network",
                network_name,
                *dns_arguments,
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges:true",
                "--pids-limit",
                "64",
                "--memory",
                "512m",
                "--memory-swap",
                "512m",
                "--cpus",
                "1",
                "--tmpfs",
                "/tmp:size=32m,mode=1777",
                "--tmpfs",
                "/run/dylen-private:size=64m,mode=0700",
                "--mount",
                f"type=volume,source={socket_volume},target=/run/dylen",
                "--entrypoint",
                "sleep",
                self.gateway_image,
                "infinity",
            )
            await self._docker_command("start", container_name)
            network_gateway_raw, _ = await self._docker_command(
                "network",
                "inspect",
                "--format",
                "{{(index .IPAM.Config 0).Gateway}}",
                network_name,
            )
            network_gateway = network_gateway_raw.decode().strip()
            config = self._gateway_config(policy, dynamic_denied_ips=[network_gateway] if network_gateway else [])
            control = await asyncio.create_subprocess_exec(
                self._docker,
                "exec",
                "-i",
                container_name,
                "python",
                "-m",
                "app.runtime.gateway_service",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            auth = secrets.token_urlsafe(32)
            bridge_secret = secrets.token_hex(32)
            gateway = EngagementGatewayRuntime(
                engagement_id=engagement_id,
                container_name=container_name,
                network_name=network_name,
                socket_volume=socket_volume,
                auth=auth,
                bridge_secret=bridge_secret,
                config=config,
                process=control,
                ca_certificate=b"",
            )
            asyncio.create_task(self._drain_gateway_errors(gateway))
            ready = await self._gateway_message(
                gateway,
                {"type": "bootstrap", "auth": auth, "bridge_secret": bridge_secret, "config": config},
                expected="ready",
                timeout=20,
            )
            gateway.ca_certificate = base64.b64decode(str(ready.get("ca_certificate") or ""), validate=True)
            if not gateway.ca_certificate.startswith(b"-----BEGIN CERTIFICATE-----") or len(gateway.ca_certificate) > 16_384:
                raise ValueError("gateway did not provide its public inspection certificate")
            self.gateways[engagement_id] = gateway
            return gateway
        except Exception:
            await self._docker_command("rm", "-f", container_name, check=False)
            await self._docker_command("volume", "rm", socket_volume, check=False)
            await self._docker_command("network", "rm", network_name, check=False)
            raise

    async def _ensure_ownership(self, engagement_id: str) -> None:
        """Fence one engagement with a crash-releasing database advisory lock."""
        existing = self.watchdogs.get(engagement_id)
        if existing is not None:
            existing.acknowledge_controller()
            return
        if self.database_engine is None:
            raise RuntimeError("runtime ownership database is unavailable")

        async def expired() -> None:
            self.watchdogs.pop(engagement_id, None)
            await self.revoke_engagement(engagement_id)
            asyncio.create_task(watchdog.close())

        watchdog = RuntimeWatchdog(self.database_engine, uuid.UUID(engagement_id), expired)
        if not await watchdog.acquire():
            raise RuntimeError("another application instance owns this engagement runtime")
        self.watchdogs[engagement_id] = watchdog
        await self._cleanup_stale_for_engagement(engagement_id)
        if self._heartbeat_task is None or self._heartbeat_task.done():
            self._heartbeat_task = asyncio.create_task(self._controller_heartbeat(), name="dylen-runtime-controller-heartbeat")

    async def _controller_heartbeat(self) -> None:
        """Renew controller health independently from model and request work."""
        while True:
            await asyncio.sleep(2)
            for watchdog in tuple(self.watchdogs.values()):
                watchdog.acknowledge_controller()
            for gateway in tuple(self.gateways.values()):
                try:
                    reply = await self._gateway_message(gateway, {"type": "health", "auth": gateway.auth}, expected="health", timeout=5)
                    if not reply.get("healthy"):
                        await self.revoke_engagement(gateway.engagement_id)
                        continue
                    policy = self._policies.get(gateway.engagement_id)
                    if policy is not None:
                        await self._ensure_budget_capacity(gateway, policy)
                        await self._update_gateway(gateway, policy, force=True)
                except (OSError, RuntimeError, TimeoutError, ValueError):
                    logger.exception("Controlled gateway lost its health lease")
                    await self.revoke_engagement(gateway.engagement_id)

    async def _cleanup_stale_for_engagement(self, engagement_id: str) -> None:
        """Remove only resources protected by the engagement lock just acquired."""
        containers, _ = await self._docker_command(
            "ps",
            "-aq",
            "--filter",
            "label=app.dylen.runtime=true",
            "--filter",
            f"label=app.dylen.engagement={engagement_id}",
            check=False,
        )
        for container_id in containers.decode().split():
            generation, _ = await self._docker_command(
                "inspect",
                "--format",
                "{{index .Config.Labels \"app.dylen.generation\"}}",
                container_id,
                check=False,
            )
            if generation.decode().strip() != self.generation:
                await self._docker_command("rm", "-f", container_id, check=False)
        volumes, _ = await self._docker_command(
            "volume",
            "ls",
            "-q",
            "--filter",
            f"label=app.dylen.engagement={engagement_id}",
            # Keep the persistent workspace volume; only generation-scoped volumes are stale.
            "--filter",
            "label=app.dylen.generation",
            check=False,
        )
        for volume in volumes.decode().split():
            generation, _ = await self._docker_command(
                "volume",
                "inspect",
                "--format",
                "{{index .Labels \"app.dylen.generation\"}}",
                volume,
                check=False,
            )
            if generation.decode().strip() != self.generation:
                await self._docker_command("volume", "rm", volume, check=False)
        networks, _ = await self._docker_command(
            "network",
            "ls",
            "-q",
            "--filter",
            f"label=app.dylen.engagement={engagement_id}",
            check=False,
        )
        for network in networks.decode().split():
            generation, _ = await self._docker_command(
                "network",
                "inspect",
                "--format",
                "{{index .Labels \"app.dylen.generation\"}}",
                network,
                check=False,
            )
            if generation.decode().strip() != self.generation:
                await self._docker_command("network", "rm", network, check=False)

    def _gateway_config(self, policy: DiscoveryPolicy, *, dynamic_denied_ips: list[str]) -> dict[str, Any]:
        """Build the complete shared-rule and policy handshake snapshot."""
        excluded = [{"kind": target.kind, "value": target.value} for target in policy.excluded]
        excluded.extend({"kind": pattern.kind, "value": pattern.pattern} for pattern in policy.hard_deny)
        return {
            "protocol_version": PROTOCOL_VERSION,
            "source_manifest": source_manifest_hash(self.repository_root),
            "policy_fingerprint": policy.fingerprint(),
            "rate": policy.effective_rate().to_dict(),
            "resolvers": list(self.dns_resolvers),
            "budget": {"limit": 0},
            "scope": {
                "targets": [{"kind": target.kind, "value": target.value} for target in policy.targets],
                "excluded": excluded,
                "overrides": [{"kind": target.kind, "value": target.value} for target in policy.scope_overrides],
                "automatic_methods": list(policy.automatic_methods),
                "review_paths": list(policy.review_paths),
                "max_request_body_bytes": policy.max_request_body_bytes,
                "max_response_bytes": policy.max_response_bytes,
                "local_target_bindings": [binding.model_dump() for binding in policy.local_target_bindings],
                "tls_fingerprint_trust": [trust.model_dump(mode="json") for trust in policy.tls_fingerprint_trust],
                "host_control_ports": sorted({2375, 2376, 5432, 6080, 9222, int(self.database_engine.url.port or 5432) if self.database_engine is not None else 5432}),
                "dynamic_denied_ips": dynamic_denied_ips,
            },
            "capabilities": {},
        }

    async def _update_gateway(self, gateway: EngagementGatewayRuntime, policy: DiscoveryPolicy, *, force: bool = False) -> None:
        """Push one full immutable snapshot while retaining unexpired job capabilities."""
        dynamic = list(gateway.config.get("scope", {}).get("dynamic_denied_ips", []))
        capabilities = {
            token: value
            for token, value in gateway.config.get("capabilities", {}).items()
            if not isinstance(value, dict) or float(value.get("expires_unix", 0)) > time.time()
        }
        if gateway.config.get("policy_fingerprint") != policy.fingerprint():
            for capability in capabilities.values():
                if isinstance(capability, dict):
                    capability.pop("exception", None)
        updated = self._gateway_config(policy, dynamic_denied_ips=dynamic)
        updated["capabilities"] = capabilities
        updated["budget"]["limit"] = sum(int(lease.granted) for lease in gateway.leases)
        if updated == gateway.config and not force:
            return
        reply = await self._gateway_message(gateway, {"type": "update_config", "auth": gateway.auth, "config": updated}, expected="config_updated", timeout=30)
        gateway.config = updated
        raw_certificate = reply.get("ca_certificate")
        if isinstance(raw_certificate, str) and raw_certificate:
            certificate = base64.b64decode(raw_certificate, validate=True)
            if not certificate.startswith(b"-----BEGIN CERTIFICATE-----") or len(certificate) > 16_384:
                raise ValueError("gateway did not provide its rotated inspection certificate")
            gateway.ca_certificate = certificate

    async def _ensure_budget_capacity(self, gateway: EngagementGatewayRuntime, policy: DiscoveryPolicy, *, session_id: str | None = None) -> None:
        """Reserve a small durable credit block before allowing more sends."""
        if self.budget_repository is None:
            raise RuntimeError("the durable request-budget repository is unavailable")
        accounting = await self._gateway_message(
            gateway,
            {"type": "accounting", "auth": gateway.auth},
            expected="accounting",
            timeout=5,
        )
        sent = int(accounting.get("sent", 0))
        granted = sum(int(lease.granted) for lease in gateway.leases)
        if granted - sent >= 4:
            return
        lease = await self.budget_repository.grant(
            engagement_id=uuid.UUID(gateway.engagement_id),
            session_id=session_id or next(
                (job.session_id for job in self.jobs.values() if job.engagement_id == gateway.engagement_id),
                "",
            ),
            generation=self.generation,
            policy_fingerprint=policy.fingerprint(),
            requested=8,
            total_limit=policy.max_auto_requests,
        )
        if lease is None:
            return
        gateway.leases.append(lease)
        gateway.config["budget"]["limit"] = sum(int(item.granted) for item in gateway.leases)

    async def _gateway_message(
        self,
        gateway: EngagementGatewayRuntime,
        message: dict[str, Any],
        *,
        expected: str,
        timeout: int,
    ) -> dict[str, Any]:
        """Serialize one authenticated management request and validate its reply."""
        async with gateway.lock:
            process = gateway.process
            if process.returncode is not None or process.stdin is None or process.stdout is None:
                raise RuntimeError("the controlled gateway management channel is unavailable")
            process.stdin.write(encode_message(message))
            await process.stdin.drain()
            line = await asyncio.wait_for(process.stdout.readline(), timeout=timeout)
            if not line:
                raise RuntimeError("the controlled gateway management channel closed")
            response = decode_message(line)
            if response.get("event") != expected:
                raise RuntimeError("the controlled gateway rejected its configuration")
            return response

    def _job_auth_directory(self, gateway: EngagementGatewayRuntime, capability: str) -> Path:
        """Create root-only files read by the trusted supervisor before UID drop."""
        directory = Path(tempfile.mkdtemp(prefix="dylen-worker-auth-"))
        directory.chmod(0o700)
        files = {
            "bridge.secret": gateway.bridge_secret.encode(),
            "job.capability": capability.encode(),
            "ca.pem": gateway.ca_certificate,
            "resolv.conf": b"nameserver 127.0.0.1\noptions ndots:0 timeout:2 attempts:2\n",
        }
        for name, content in files.items():
            path = directory / name
            path.write_bytes(content)
            path.chmod(0o600)
        return directory

    async def _stop_gateway(self, gateway: EngagementGatewayRuntime) -> None:
        final_accounting: dict[str, Any] | None = None
        try:
            if gateway.process.returncode is None:
                final_accounting = await self._gateway_message(
                    gateway,
                    {"type": "stop", "auth": gateway.auth},
                    expected="stopping",
                    timeout=5,
                )
                await asyncio.wait_for(gateway.process.wait(), timeout=5)
        except (OSError, RuntimeError, TimeoutError, ValueError, json.JSONDecodeError):
            logger.exception("Could not stop the controlled gateway cleanly")
        await self._docker_command("rm", "-f", gateway.container_name, check=False)
        await self._settle_gateway_leases(gateway, final_accounting)
        await self._docker_command("volume", "rm", gateway.socket_volume, check=False)
        await self._docker_command("network", "rm", gateway.network_name, check=False)

    async def _settle_gateway_leases(self, gateway: EngagementGatewayRuntime, accounting: dict[str, Any] | None) -> None:
        """Seal durable credits from authenticated accounting, with no crash refund."""
        if self.budget_repository is None or not gateway.leases:
            return
        # A live snapshot cannot justify refunding credits: more sends may occur.
        # Only the service's post-child-shutdown acknowledgement proves a final count.
        uncertain = accounting is None or not isinstance(accounting.get("sent"), int)
        remaining_sent = 0 if uncertain else int(accounting["sent"])
        for lease in gateway.leases:
            if getattr(lease, "state", "") != "open":
                continue
            granted = int(lease.granted)
            sent = granted if uncertain else min(granted, remaining_sent)
            unused = 0 if uncertain else granted - sent
            remaining_sent = max(0, remaining_sent - sent)
            try:
                await self.budget_repository.settle(lease.lease_id, sent=sent, unused=unused, uncertain=uncertain)
            except (OSError, RuntimeError, ValueError):
                logger.exception("Could not settle runtime budget lease %s", lease.lease_id)

    async def _drain_gateway_errors(self, gateway: EngagementGatewayRuntime) -> None:
        if gateway.process.stderr is None:
            return
        while line := await gateway.process.stderr.readline():
            logger.error("Controlled gateway management error: %s", line.decode(errors="replace").strip()[:1000])

    async def _read_job(self, job: TerminalJob) -> None:
        assert job.process is not None and job.process.stdout is not None
        exported_name: str | None = None
        exported = bytearray()
        exported_size = 0
        exported_hash = ""
        try:
            while line := await job.process.stdout.readline():
                message = decode_message(line)
                event = message.get("event")
                if event == "file_start":
                    name = str(message.get("name") or "")
                    size = message.get("size")
                    if exported_name is not None or name not in job.output_files or not isinstance(size, int) or not 0 <= size <= (MAX_IMAGE_BYTES if is_workspace_image(name) else MAX_FILE_BYTES):
                        raise ValueError("unapproved worker file export")
                    exported_name, exported_size, exported_hash = name, size, str(message.get("sha256") or "")
                    exported.clear()
                    continue
                if event == "file_chunk":
                    if exported_name is None or message.get("name") != exported_name:
                        raise ValueError("worker file chunk has no approved destination")
                    exported.extend(base64.b64decode(str(message.get("data") or ""), validate=True))
                    if len(exported) > exported_size:
                        raise ValueError("worker file exceeded declared size")
                    continue
                if event == "file_end":
                    if exported_name is None or message.get("name") != exported_name or len(exported) != exported_size or hashlib.sha256(exported).hexdigest() != exported_hash:
                        raise ValueError("worker file integrity check failed")
                    async with self._export_lock:
                        await asyncio.to_thread(save_worker_output, job.engagement_id, exported_name, bytes(exported), job.export_versions[exported_name])
                    exported_name = None
                    exported.clear()
                    continue
                if event == "started":
                    job.started_at = datetime.now(timezone.utc)
                    job.state = "running"
                elif event == "output":
                    chunk = str(message.get("text") or "")
                    job.output_cursor += len(chunk)
                    job.output = (job.output + chunk)[-1_000_000:]
                    job.output_start_cursor = job.output_cursor - len(job.output)
                elif event == "finished":
                    reason = str(message.get("reason") or "")
                    job.exit_code = message.get("exit_code")
                    job.duration_ms = message.get("duration_ms")
                    job.output_truncated = bool(message.get("output_truncated"))
                    if reason == "timed_out":
                        job.state = "timed_out"
                    elif reason == "canceled":
                        job.state = "canceled"
                    elif reason == "interrupted":
                        job.state = "interrupted"
                    else:
                        job.state = "completed" if job.exit_code == 0 else "failed"
                    if job.job_id.startswith("shell-"):
                        logger.info("Shared shell %s ended: reason=%s exit=%s", job.job_id, reason, job.exit_code)
                elif event == "error":
                    job.state = "error"
                self._emit(job, message)
            await job.process.wait()
            if job.state in {"preparing", "running", "stopping"}:
                job.state = "interrupted"
                if job.job_id.startswith("shell-"):
                    logger.warning("Shared shell %s ended without a finish event", job.job_id)
                self._emit(job, {"event": "state", "state": job.state})
        except (OSError, ValueError, json.JSONDecodeError):
            logger.exception("Controlled worker protocol failed for %s", job.job_id)
            job.state = "error"
            self._emit(job, {"event": "error", "message": "The controlled command disconnected."})
        finally:
            await self.cleanup(job)
            job.done.set()

    async def _drain_worker_errors(self, job: TerminalJob) -> None:
        """Drain trusted supervisor diagnostics so its Docker pipe cannot block."""
        if job.process is None or job.process.stderr is None:
            return
        while line := await job.process.stderr.readline():
            logger.error("Controlled worker error for %s: %s", job.job_id, line.decode(errors="replace").strip()[:1000])

    async def _stage_workspace(self, job: TerminalJob, workspace: Path, immutable_files: dict[str, bytes]) -> None:
        """Stage bounded files into the live workspace volume, never the hidden image layer."""
        staged_names = set(immutable_files)
        total = sum(len(content) for content in immutable_files.values())
        if total > 128 * 1024 * 1024:
            raise ValueError("reviewed source exceeds the worker workspace quota")
        for name, content in immutable_files.items():
            if Path(name).name != name or not name:
                raise ValueError("immutable workspace filename is invalid")
            await self._stage_worker_file(job, name, content)
        if not workspace.exists():
            return
        for path in workspace.iterdir():
            if path.name in staged_names:
                continue
            try:
                content = read_workspace_path_for_staging(path, 128 * 1024 * 1024 - total)
                host_mtime = int(path.stat().st_mtime)
            except (OSError, ValueError):
                continue
            total += len(content)
            if total > 128 * 1024 * 1024:
                raise ValueError("engagement workspace exceeds the controlled-runtime quota")
            if await self._volume_copy_is_newer(job, path.name, host_mtime):
                continue
            await self._stage_worker_file(job, path.name, content)

    async def _volume_copy_is_newer(self, job: TerminalJob, name: str, host_mtime: int) -> bool:
        """Keep a workspace volume file when it is at least as new as the host copy."""
        stdout, _ = await self._docker_command("exec", job.container_name, "stat", "-c", "%Y", f"/workspace/{name}", check=False)
        try:
            volume_mtime = int(stdout.decode().strip())
        except ValueError:
            return False
        return volume_mtime >= host_mtime

    async def _stage_worker_file(self, job: TerminalJob, name: str, content: bytes) -> None:
        """Write one reviewed file through stdin before starting any tool writers."""
        if Path(name).name != name or name in {"", ".", ".."} or len(content) > 128 * 1024 * 1024:
            raise ValueError("worker staging file is invalid")
        program = "import os,sys; data=sys.stdin.buffer.read(134217729);\nif len(data)>134217728: raise ValueError('staging quota exceeded')\nfd=os.open(sys.argv[1],os.O_WRONLY|os.O_CREAT|os.O_TRUNC|os.O_NOFOLLOW,0o644)\nwith os.fdopen(fd,'wb') as stream: stream.write(data)\n"
        await self._docker_command("exec", "-i", job.container_name, "python", "-c", program, f"/workspace/{name}", input_data=content)

    async def _send(self, job: TerminalJob, message: dict[str, Any]) -> None:
        if job.process is None or job.process.stdin is None or job.process.returncode is not None:
            raise RuntimeError("terminal job is not connected")
        job.process.stdin.write(encode_message(message))
        await job.process.stdin.drain()

    def _live_job(self, job_id: str) -> TerminalJob:
        job = self.jobs.get(job_id)
        if job is None or job.state not in {"preparing", "running", "stopping"}:
            raise ValueError("terminal job is not live")
        return job

    def _emit(self, job: TerminalJob, message: dict[str, Any]) -> None:
        job.changed.set()
        job.seq += 1
        event = {
            **message,
            "engagement_id": job.engagement_id,
            "session_id": job.session_id,
            "action_id": job.action_id,
            "job_id": job.job_id,
            "generation": job.generation,
            "seq": job.seq,
            "state": job.state,
            "owner": job.owner,
            "owner_revision": job.owner_revision,
            "cursor": job.output_cursor,
        }
        for listener in tuple(job.listeners):
            listener(event)

    async def _docker_command(self, *arguments: str, check: bool = True, input_data: bytes | None = None) -> tuple[bytes, bytes]:
        """Execute trusted Docker control with optional bounded staging input."""
        if self._docker is None:
            raise RuntimeError("Docker is unavailable")
        process = await asyncio.create_subprocess_exec(
            self._docker,
            *arguments,
            stdin=asyncio.subprocess.PIPE if input_data is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await process.communicate(input=input_data)
        if check and process.returncode != 0:
            logger.error("Docker runtime command failed: %s", stderr.decode(errors="replace")[:1000])
            raise RuntimeError("The controlled runtime could not prepare the command.")
        return stdout, stderr

