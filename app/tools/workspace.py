"""Private, bounded files and offline scripts for one engagement."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import signal
import tempfile
import time
from pathlib import Path

from app.config import dylen_home
from app.tools.shell import CommandResult, MAX_OUTPUT_BYTES

MAX_FILE_BYTES = 65_536
FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}\Z")
VIEWABLE_SUFFIXES = frozenset({".py", ".sh", ".bash", ".zsh", ".js", ".ts", ".md", ".txt", ".json", ".yaml", ".yml"})
RUNNERS = {".py": "/usr/local/bin/python3", ".sh": "/usr/bin/bash", ".bash": "/usr/bin/bash", ".zsh": "/usr/bin/zsh"}


def workspace_dir(engagement_id: object) -> Path:
    """Return the one private file directory owned by an engagement."""
    return dylen_home() / "engagements" / str(engagement_id) / "workspace"


def workspace_path(engagement_id: object, name: str) -> Path:
    """Reject traversal, hidden files, nested paths, and unsupported formats."""
    if not FILE_NAME.fullmatch(name) or name.startswith(".") or Path(name).suffix.lower() not in VIEWABLE_SUFFIXES:
        raise ValueError("Use a simple supported filename in the engagement workspace.")
    return workspace_dir(engagement_id) / name


def list_workspace_files(engagement_id: object) -> list[str]:
    """List only regular supported files in the private engagement directory."""
    root = workspace_dir(engagement_id)
    if not root.exists():
        return []
    return sorted(entry.name for entry in root.iterdir() if entry.is_file() and not entry.is_symlink() and FILE_NAME.fullmatch(entry.name) and entry.suffix.lower() in VIEWABLE_SUFFIXES)


def read_workspace_file(engagement_id: object, name: str) -> str:
    """Read one bounded file without following a symlink."""
    path = workspace_path(engagement_id, name)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as handle:
        content = handle.read(MAX_FILE_BYTES + 1)
    if len(content) > MAX_FILE_BYTES:
        raise ValueError("Engagement file exceeds the size limit.")
    return content.decode("utf-8")


def write_workspace_file(engagement_id: object, name: str, content: str) -> Path:
    """Atomically save one small UTF-8 file with private permissions."""
    path = workspace_path(engagement_id, name)
    encoded = content.encode("utf-8")
    if len(encoded) > MAX_FILE_BYTES:
        raise ValueError("Engagement file exceeds the size limit.")
    root = path.parent
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise ValueError("Symlinked engagement files cannot be replaced.")
    fd, temporary_name = tempfile.mkstemp(prefix=f".{name}.", suffix=".tmp", dir=root)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(encoded)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


async def run_workspace_script(engagement_id: object, name: str, expected_source: str, timeout_seconds: int = 30) -> CommandResult:
    """Run the exact approved source inside an offline, read-only sandbox."""
    path = workspace_path(engagement_id, name)
    if path.suffix.lower() not in RUNNERS:
        raise ValueError("Only Python and shell scripts can run.")
    if read_workspace_file(engagement_id, name) != expected_source:
        raise ValueError("Script changed after approval; review its current source before running.")
    bubblewrap = shutil.which("bwrap")
    if bubblewrap is None:
        raise RuntimeError("Offline script sandbox is unavailable.")
    with tempfile.TemporaryDirectory(prefix="dylen-approved-script-") as snapshot:
        (Path(snapshot) / name).write_text(expected_source, encoding="utf-8")
        args = [bubblewrap, "--die-with-parent", "--unshare-net", "--unshare-pid", "--clearenv"]
        for system_path in ("/usr", "/bin", "/lib", "/lib64"):
            if Path(system_path).exists():
                args.extend(["--ro-bind", system_path, system_path])
        args.extend(["--ro-bind", str(path.parent), "/work", "--ro-bind", snapshot, "/script", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--chdir", "/work", "--setenv", "PATH", "/usr/local/bin:/usr/bin:/bin", "--setenv", "HOME", "/tmp", RUNNERS[path.suffix.lower()], f"/script/{name}"])
        return await _execute_offline(args, name, timeout_seconds)


async def _execute_offline(args: list[str], name: str, timeout_seconds: int) -> CommandResult:
    """Capture bounded output and kill the whole sandbox process group on timeout."""
    started = time.monotonic()
    process = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=True)

    async def read_bounded(stream: asyncio.StreamReader | None) -> bytes:
        """Drain output while retaining only the configured evidence cap."""
        captured = bytearray()
        if stream is not None:
            while chunk := await stream.read(8192):
                remaining = MAX_OUTPUT_BYTES - len(captured)
                if remaining > 0:
                    captured.extend(chunk[:remaining])
        return bytes(captured)

    try:
        stdout, stderr, _ = await asyncio.wait_for(
            asyncio.gather(read_bounded(process.stdout), read_bounded(process.stderr), process.wait()),
            timeout=timeout_seconds,
        )
        timed_out = False
    except asyncio.TimeoutError:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await process.wait()
        stdout, stderr = b"", b""
        timed_out = True
    except asyncio.CancelledError:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await process.wait()
        raise
    return CommandResult(
        command=f"offline {name}", exit_code=process.returncode,
        stdout=stdout.decode("utf-8", errors="replace"),
        stderr=stderr.decode("utf-8", errors="replace"),
        duration_ms=int((time.monotonic() - started) * 1000), timed_out=timed_out,
    )
