"""Private, bounded files and reviewed scripts for one engagement."""

from __future__ import annotations

import asyncio
import os
import re
import signal
import sys
import tempfile
import time
from pathlib import Path

from app.config import dylen_home
from app.tools.shell import CommandResult, MAX_OUTPUT_BYTES

MAX_FILE_BYTES = 65_536
MAX_IMAGE_BYTES = 10_485_760
FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}\Z")
IMAGE_SUFFIXES = frozenset({".png"})
VIEWABLE_SUFFIXES = frozenset({".py", ".sh", ".bash", ".zsh", ".js", ".ts", ".md", ".txt", ".json", ".yaml", ".yml", *IMAGE_SUFFIXES})
RUNNERS = {".py": sys.executable, ".sh": "/bin/bash", ".bash": "/bin/bash", ".zsh": "/usr/bin/zsh"}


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
    if path.suffix.lower() in IMAGE_SUFFIXES:
        raise ValueError("Use the image reader for PNG files.")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as handle:
        content = handle.read(MAX_FILE_BYTES + 1)
    if len(content) > MAX_FILE_BYTES:
        raise ValueError("Engagement file exceeds the size limit.")
    return content.decode("utf-8")


def read_workspace_image(engagement_id: object, name: str) -> bytes:
    """Read one bounded PNG from the private workspace without following symlinks."""
    path = workspace_path(engagement_id, name)
    if path.suffix.lower() not in IMAGE_SUFFIXES:
        raise ValueError("Only PNG images can be read as workspace images.")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as handle:
        content = handle.read(MAX_IMAGE_BYTES + 1)
    if len(content) > MAX_IMAGE_BYTES:
        raise ValueError("Engagement image exceeds the size limit.")
    return content


def write_workspace_file(engagement_id: object, name: str, content: str) -> Path:
    """Atomically save one small UTF-8 file with private permissions."""
    path = workspace_path(engagement_id, name)
    if path.suffix.lower() in IMAGE_SUFFIXES:
        raise ValueError("Use the image writer for PNG files.")
    encoded = content.encode("utf-8")
    if len(encoded) > MAX_FILE_BYTES:
        raise ValueError("Engagement file exceeds the size limit.")
    return _write_workspace_bytes(path, encoded)


def write_workspace_image(engagement_id: object, name: str, content: bytes) -> Path:
    """Atomically save one bounded PNG with private permissions."""
    path = workspace_path(engagement_id, name)
    if path.suffix.lower() not in IMAGE_SUFFIXES:
        raise ValueError("Only PNG images can be saved as workspace images.")
    if len(content) > MAX_IMAGE_BYTES:
        raise ValueError("Engagement image exceeds the size limit.")
    return _write_workspace_bytes(path, content)


def is_workspace_image(name: str) -> bool:
    """Return whether a supported workspace filename contains an image."""
    return Path(name).suffix.lower() in IMAGE_SUFFIXES


def _write_workspace_bytes(path: Path, content: bytes) -> Path:
    """Atomically replace one non-symlink workspace file with private permissions."""
    root = path.parent
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise ValueError("Symlinked engagement files cannot be replaced.")
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=root)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


async def run_workspace_script(engagement_id: object, name: str, expected_source: str, timeout_seconds: int = 30, arguments: list[str] | None = None) -> CommandResult:
    """Run exact approved source in the engagement workspace with bounded output."""
    path = workspace_path(engagement_id, name)
    if path.suffix.lower() not in RUNNERS:
        raise ValueError("Only Python and shell scripts can run.")
    if read_workspace_file(engagement_id, name) != expected_source:
        raise ValueError("Script changed after approval; review its current source before running.")
    runner = RUNNERS[path.suffix.lower()]
    if not Path(runner).is_file():
        raise RuntimeError("The configured script interpreter is unavailable.")
    return await _execute_script([runner, str(path), *(arguments or [])], name, path.parent, timeout_seconds)


async def _execute_script(args: list[str], name: str, cwd: Path, timeout_seconds: int) -> CommandResult:
    """Capture bounded output and kill the whole process group on timeout."""
    started = time.monotonic()
    environment = {"PATH": os.defpath, "HOME": str(cwd), "TMPDIR": str(cwd)}
    process = await asyncio.create_subprocess_exec(*args, cwd=cwd, env=environment, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=True)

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
        stdout_task = asyncio.create_task(read_bounded(process.stdout))
        stderr_task = asyncio.create_task(read_bounded(process.stderr))
        await asyncio.wait_for(process.wait(), timeout=timeout_seconds)
        stdout, stderr = await asyncio.gather(stdout_task, stderr_task)
        timed_out = False
    except asyncio.TimeoutError:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await process.wait()
        stdout, stderr = await asyncio.gather(stdout_task, stderr_task)
        timed_out = True
    except asyncio.CancelledError:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await process.wait()
        raise
    return CommandResult(
        command=f"script {name}", exit_code=process.returncode,
        stdout=stdout.decode("utf-8", errors="replace"),
        stderr=stderr.decode("utf-8", errors="replace"),
        duration_ms=int((time.monotonic() - started) * 1000), timed_out=timed_out,
    )
