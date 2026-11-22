"""In-container PTY supervisor for one approved command job."""

from __future__ import annotations

import asyncio
import base64
import codecs
import ctypes
import fcntl
import hashlib
import json
import os
import pty
import signal
import struct
import sys
import termios
import time
from pathlib import Path
from typing import Any

from app.runtime.control_stdio import decode_message, encode_message
from app.security.redaction import StreamingSanitizer

MAX_OUTPUT_BYTES = 1_000_000
TOOL_UID = 10001
TOOL_GID = 10001
PR_SET_DUMPABLE = 4


def _drop_tool_privileges() -> None:
    """Permanently become the unprivileged command user before exec."""
    os.setgroups([])
    os.setgid(TOOL_GID)
    os.setuid(TOOL_UID)
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "could not protect the command process")


class WorkerSupervisor:
    """Own one controlling terminal and its entire process group."""

    def __init__(self) -> None:
        self.process: asyncio.subprocess.Process | None = None
        self.master_fd: int | None = None
        self.output_bytes = 0
        self.truncated = False
        self.sanitizer = StreamingSanitizer([])
        self.started = time.monotonic()
        self.requested_reason: str | None = None
        self.control_reader: asyncio.StreamReader | None = None
        self._termination_lock = asyncio.Lock()

    async def run(self) -> int:
        """Wait for a start message, then serve control and output concurrently."""
        first = await self._read_message()
        if first.get("type") != "start":
            await self._emit({"event": "error", "message": "The controlled job could not start."})
            return 2
        mode = str(first.get("mode") or "command")
        command = str(first.get("command") or "")
        timeout = int(first.get("wall_timeout_seconds") or (86400 if mode == "interactive" else 0))
        if mode == "interactive":
            if timeout < 1 or timeout > 86400:
                timeout = 86400
        else:
            if not command or timeout < 1 or timeout > 600:
                await self._emit({"event": "error", "message": "The controlled job configuration is invalid."})
                return 2
        secrets = [str(value) for value in first.get("registered_secrets", []) if value]
        self.sanitizer = StreamingSanitizer(secrets)
        rows = max(5, min(200, int(first.get("rows") or 24)))
        cols = max(20, min(400, int(first.get("cols") or 80)))
        await self._spawn(command, rows, cols, interactive=(mode == "interactive"))
        await self._emit({"event": "started", "pid": self.process.pid if self.process else None, "rows": rows, "cols": cols})
        control = asyncio.create_task(self._control_loop())
        output = asyncio.create_task(self._output_loop(interactive=mode == "interactive"))
        try:
            assert self.process is not None
            await asyncio.wait_for(self.process.wait(), timeout=timeout)
            reason = self.requested_reason or "exited"
        except TimeoutError:
            await self._terminate()
            reason = "timed_out"
        finally:
            # Reap background members even after the parent has exited.
            await self._terminate()
            control.cancel()
            await asyncio.gather(control, return_exceptions=True)
            await output
        if reason == "exited" and self.process is not None and self.process.returncode == 0:
            await self._export_files(first.get("output_files", []), secrets)
        assert self.process is not None
        await self._emit(
            {
                "event": "finished",
                "exit_code": self.process.returncode,
                "reason": reason,
                "duration_ms": int((time.monotonic() - self.started) * 1000),
                "output_truncated": self.truncated,
            }
        )
        return 0

    async def _export_files(self, names: list[str], registered_secrets: list[str]) -> None:
        """Export only reviewed regular files after all command writers have stopped."""
        from app.tools.workspace import MAX_FILE_BYTES, MAX_IMAGE_BYTES, is_workspace_image, read_workspace_path_for_staging, workspace_path

        if len(names) > 32 or len(set(names)) != len(names):
            raise ValueError("reviewed output file list is invalid")
        for name in names:
            workspace_path("validation", name)
            maximum = MAX_IMAGE_BYTES if is_workspace_image(name) else MAX_FILE_BYTES
            content = read_workspace_path_for_staging(Path("/workspace") / name, maximum)
            if len(content) > maximum:
                raise ValueError("worker output exceeds its approved file limit")
            if not is_workspace_image(name):
                sanitizer = StreamingSanitizer(registered_secrets)
                content = sanitizer.feed(content.decode("utf-8"), final=True).encode("utf-8")
            digest = hashlib.sha256(content).hexdigest()
            await self._emit({"event": "file_start", "name": name, "size": len(content), "sha256": digest})
            for start in range(0, len(content), 16384):
                await self._emit({"event": "file_chunk", "name": name, "data": base64.b64encode(content[start:start + 16384]).decode()})
            await self._emit({"event": "file_end", "name": name})

    async def _spawn(self, command: str, rows: int, cols: int, interactive: bool = False) -> None:
        master, slave = pty.openpty()
        self.master_fd = master
        self._resize(rows, cols)
        environment = {
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": "/workspace",
            "TMPDIR": "/tmp",
            "TERM": "xterm-256color",
            "LANG": "C.UTF-8",
            "PAGER": "cat",
            "GIT_PAGER": "cat",
        }
        if interactive:
            environment["PS1"] = r"rift@docker \W \$ "
            environment["HISTFILE"] = "/workspace/.bash_history"
            # Skip /etc/profile and bashrc: the image's login profile resets
            # PATH and drops the application virtualenv.
            exec_args = ["/bin/bash", "--noprofile", "--norc", "-i"]
        else:
            exec_args = ["/bin/bash", "-c", command]
        # The image installs the application package on PYTHONPATH; commands run
        # from /workspace, so it must survive the environment rebuild.
        if "PYTHONPATH" in os.environ:
            environment["PYTHONPATH"] = os.environ["PYTHONPATH"]
        for name in (
            "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
            "http_proxy", "https_proxy", "all_proxy", "no_proxy",
            "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "SSL_CERT_FILE", "NODE_EXTRA_CA_CERTS",
        ):
            if name in os.environ:
                environment[name] = os.environ[name]
        def prepare_child() -> None:
            # Make the PTY the shell's controlling terminal before dropping
            # privileges; otherwise bash warns about missing job control.
            try:
                fcntl.ioctl(0, termios.TIOCSCTTY, 0)
            except OSError:
                pass
            _drop_tool_privileges()

        self.process = await asyncio.create_subprocess_exec(
            *exec_args,
            cwd="/workspace",
            env=environment,
            stdin=slave,
            stdout=slave,
            stderr=slave,
            start_new_session=True,
            preexec_fn=prepare_child,
        )
        os.close(slave)
        flags = fcntl.fcntl(master, fcntl.F_GETFL)
        fcntl.fcntl(master, fcntl.F_SETFL, flags | os.O_NONBLOCK)

    async def _control_loop(self) -> None:
        while True:
            message = await self._read_message()
            kind = message.get("type")
            if kind == "input":
                raw = base64.b64decode(str(message.get("data") or ""), validate=True)
                if len(raw) > 16_384 or self.master_fd is None:
                    continue
                os.write(self.master_fd, raw)
            elif kind == "resize":
                self._resize(max(5, min(200, int(message.get("rows") or 24))), max(20, min(400, int(message.get("cols") or 80))))
            elif kind == "secrets":
                raw_values = message.get("values")
                if not isinstance(raw_values, list):
                    continue
                values = [value for value in raw_values if isinstance(value, str) and value]
                if len(values) > 64 or any(len(value) > 4096 for value in values):
                    continue
                held = self.sanitizer.flush()
                if held:
                    await self._emit({"event": "output", "text": held})
                self.sanitizer = StreamingSanitizer(values)
            elif kind == "interrupt" and self.process is not None:
                self.requested_reason = "interrupted"
                os.killpg(self.process.pid, signal.SIGINT)
            elif kind == "stop":
                self.requested_reason = "canceled"
                await self._terminate()
                return

    async def _output_loop(self, *, interactive: bool = False) -> None:
        assert self.master_fd is not None
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        while True:
            try:
                data = await asyncio.to_thread(os.read, self.master_fd, 4096)
            except BlockingIOError:
                held = self.sanitizer.deadline_flush()
                if held:
                    await self._emit({"event": "output", "text": held})
                if self.process is not None and self.process.returncode is not None:
                    break
                await asyncio.sleep(0.01)
                continue
            except OSError:
                break
            if not data:
                break
            self.output_bytes += len(data)
            # A long-lived interactive shell keeps streaming; one-shot jobs stay bounded.
            if not interactive and self.output_bytes > MAX_OUTPUT_BYTES:
                if not self.truncated:
                    self.truncated = True
                    await self._emit({"event": "output", "text": "\r\n[output truncated at 1000000 bytes]\r\n"})
                continue
            safe = self.sanitizer.feed(decoder.decode(data))
            if safe:
                await self._emit({"event": "output", "text": safe})
        final = self.sanitizer.feed(decoder.decode(b"", final=True), final=True) + self.sanitizer.flush()
        if final:
            await self._emit({"event": "output", "text": final})

    async def _terminate(self) -> None:
        """Serialize bounded group termination across Stop and process exit."""
        async with self._termination_lock:
            if self.process is None:
                return
            try:
                os.killpg(self.process.pid, signal.SIGTERM)
            except ProcessLookupError:
                return
            try:
                await asyncio.wait_for(self.process.wait(), timeout=2)
            except TimeoutError:
                # Escalate below when the foreground process ignores SIGTERM.
                pass
            finally:
                try:
                    os.killpg(self.process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await asyncio.wait_for(self.process.wait(), timeout=2)

    def _resize(self, rows: int, cols: int) -> None:
        if self.master_fd is None:
            return
        fcntl.ioctl(self.master_fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    async def _read_message(self) -> dict[str, Any]:
        """Read cancellable pipe frames so exit never waits for a stdin thread."""
        if self.control_reader is None:
            self.control_reader = asyncio.StreamReader()
            await asyncio.get_running_loop().connect_read_pipe(lambda: asyncio.StreamReaderProtocol(self.control_reader), sys.stdin.buffer)
        line = await self.control_reader.readline()
        if not line:
            raise EOFError("runtime control channel closed")
        return decode_message(line)

    async def _emit(self, message: dict[str, Any]) -> None:
        sys.stdout.buffer.write(encode_message(message))
        sys.stdout.buffer.flush()


def main() -> None:
    """Run one supervisor process."""
    raise SystemExit(asyncio.run(WorkerSupervisor().run()))


if __name__ == "__main__":
    main()

