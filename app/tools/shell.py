"""Shell execution with timeout and output capture.

This is the raw executor; ScopeGate, the destructive ceiling, and the
permission engine have already run before it is called.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Callable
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


async def run_shell(command: str, *, timeout_seconds: int = 120, max_output_bytes: int = MAX_OUTPUT_BYTES, on_chunk: Callable[[str], None] | None = None) -> CommandResult:
    """Run a shell command, capturing bounded stdout/stderr and timing."""
    started = time.monotonic()
    try:
        process = await asyncio.create_subprocess_shell(
            command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={key: value for key, value in os.environ.items() if key.lower() not in {"http_proxy", "https_proxy", "all_proxy", "ftp_proxy"}},
        )
    except OSError as exc:
        return CommandResult(command, None, "", "", _elapsed_ms(started), error=str(exc))

    stdout_chunks: list[bytes] = []
    stderr_chunks: list[bytes] = []

    async def _read_stream(reader: asyncio.StreamReader | None, chunks: list[bytes]) -> None:
        if reader is None:
            return
        while True:
            chunk = await reader.read(512)
            if not chunk:
                break
            chunks.append(chunk)
            if on_chunk is not None:
                on_chunk(chunk.decode("utf-8", errors="replace"))

    try:
        await asyncio.wait_for(
            asyncio.gather(
                _read_stream(process.stdout, stdout_chunks),
                _read_stream(process.stderr, stderr_chunks),
                process.wait(),
            ),
            timeout=timeout_seconds,
        )
        timed_out = False
    except asyncio.TimeoutError:
        process.kill()
        try:
            rem_out, rem_err = await asyncio.wait_for(process.communicate(), timeout=2.0)
            if rem_out:
                stdout_chunks.append(rem_out)
            if rem_err:
                stderr_chunks.append(rem_err)
        except Exception:
            pass
        timed_out = True

    stdout_bytes = b"".join(stdout_chunks)
    stderr_bytes = b"".join(stderr_chunks)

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
