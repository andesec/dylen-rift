"""Shell execution with timeout and output capture.

This is the raw executor; ScopeGate, the destructive ceiling, and the
permission engine have already run before it is called.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

MAX_OUTPUT_BYTES = 1_000_000


@dataclass(frozen=True)
class CommandResult:
    """Outcome of one shell command."""

    command: str
    exit_code: int | None
    stdout: str
    stderr: str
    duration_ms: int
    timed_out: bool = False
    error: str | None = None


async def run_shell(command: str, *, timeout_seconds: int = 120, max_output_bytes: int = MAX_OUTPUT_BYTES) -> CommandResult:
    """Run a shell command, capturing bounded stdout/stderr and timing."""
    started = time.monotonic()
    try:
        process = await asyncio.create_subprocess_shell(
            command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as exc:
        return CommandResult(command, None, "", "", _elapsed_ms(started), error=str(exc))

    try:
        stdout_bytes, stderr_bytes = await asyncio.wait_for(process.communicate(), timeout=timeout_seconds)
        timed_out = False
    except asyncio.TimeoutError:
        process.kill()
        stdout_bytes, stderr_bytes = await process.communicate()
        timed_out = True

    return CommandResult(
        command=command,
        exit_code=process.returncode,
        stdout=_decode(stdout_bytes, max_output_bytes),
        stderr=_decode(stderr_bytes, max_output_bytes),
        duration_ms=_elapsed_ms(started),
        timed_out=timed_out,
    )


def _elapsed_ms(started: float) -> int:
    """Return whole milliseconds elapsed since a monotonic start."""
    return int((time.monotonic() - started) * 1000)


def _decode(data: bytes, limit: int) -> str:
    """Decode captured bytes, truncating with a clear marker."""
    truncated = data[:limit]
    text = truncated.decode("utf-8", errors="replace")
    if len(data) > limit:
        text += f"\n[output truncated at {limit} bytes]"
    return text
