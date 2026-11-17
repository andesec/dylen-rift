"""Persistent authenticated management process inside one gateway container."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import secrets
import signal
import sys
import tempfile
from pathlib import Path
from typing import Any

from app.runtime.control_stdio import decode_message, encode_message
from app.runtime.tls import write_scoped_ca

CONFIG_PATH = Path(os.environ.get("DYLEN_GATEWAY_CONFIG", "/run/dylen-private/gateway.json"))
SECRET_PATH = Path(os.environ.get("DYLEN_GATEWAY_SECRET", "/run/dylen-private/bridge.secret"))
SOCKET_PATH = Path(os.environ.get("DYLEN_GATEWAY_SOCKET", "/run/dylen/proxy.sock"))
DNS_SOCKET_PATH = Path(os.environ.get("DYLEN_GATEWAY_DNS_SOCKET", "/run/dylen/dns.sock"))
CA_DIR = Path(os.environ.get("DYLEN_GATEWAY_CA_DIR", "/run/dylen-private/mitmproxy"))
CA_CERT = CA_DIR / "mitmproxy-ca-cert.pem"
JOURNAL_PATH = Path(os.environ.get("DYLEN_GATEWAY_JOURNAL", "/run/dylen-private/journal.jsonl"))


def _atomic_private_write(path: Path, data: bytes) -> None:
    """Replace a root-private runtime file without exposing a partial value."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _validate_config(config: object) -> dict[str, Any]:
    """Reject an incomplete host snapshot before starting network service."""
    if not isinstance(config, dict):
        raise ValueError("gateway configuration must be a mapping")
    required = {"protocol_version", "source_manifest", "policy_fingerprint", "rate", "scope", "capabilities"}
    if not required.issubset(config):
        raise ValueError("gateway configuration is incomplete")
    if not isinstance(config["rate"], dict) or not isinstance(config["scope"], dict) or not isinstance(config["capabilities"], dict):
        raise ValueError("gateway configuration fields have invalid shapes")
    return config


def _ca_scope_changed(old_scope: object, new_scope: object) -> bool:
    """Detect scope changes that require a fresh inspection CA."""
    def _relevant(scope: object) -> str:
        if not isinstance(scope, dict):
            return ""
        return json.dumps({"targets": scope.get("targets", []), "overrides": scope.get("overrides", [])}, sort_keys=True, separators=(",", ":"))
    return _relevant(old_scope) != _relevant(new_scope)


def _journal_line_count() -> int:
    """Count journaled lines so rotation can wait for a fresh ready marker."""
    try:
        return len(JOURNAL_PATH.read_text(encoding="utf-8", errors="replace").splitlines())
    except OSError:
        return 0


class GatewayService:
    """Own mitmproxy and the private socket relay for one controller lease."""

    def __init__(self) -> None:
        self.auth = ""
        self.bridge_secret = ""
        self.bridge: asyncio.subprocess.Process | None = None
        self.proxy: asyncio.subprocess.Process | None = None
        self.dns_server: asyncio.Server | None = None
        self.config: dict[str, Any] = {}

    async def run(self) -> int:
        """Bootstrap once, then accept authenticated update/health/stop frames."""
        try:
            first = await self._read()
            if first.get("type") != "bootstrap":
                raise ValueError("gateway bootstrap frame is required")
            self.auth = str(first.get("auth") or "")
            bridge_secret = str(first.get("bridge_secret") or "")
            if len(self.auth) < 32 or len(bridge_secret) < 32 or not secrets.compare_digest(self.auth, str(first.get("auth"))):
                raise ValueError("gateway bootstrap authority is invalid")
            config = _validate_config(first.get("config"))
            _atomic_private_write(SECRET_PATH, bridge_secret.encode())
            _atomic_private_write(CONFIG_PATH, json.dumps(config, sort_keys=True, separators=(",", ":")).encode())
            write_scoped_ca(config["scope"], CA_DIR)
            self.config = config
            self.bridge_secret = bridge_secret
            await self._start_children()
            await self._ready()
            await self._emit({"event": "ready", "policy_fingerprint": config["policy_fingerprint"], "ca_certificate": base64.b64encode(CA_CERT.read_bytes()).decode("ascii")})
            while True:
                message = await asyncio.wait_for(self._read(), timeout=15)
                if not secrets.compare_digest(str(message.get("auth") or ""), self.auth):
                    await self._emit({"event": "denied"})
                    continue
                kind = message.get("type")
                if kind == "update_config":
                    updated = _validate_config(message.get("config"))
                    if _ca_scope_changed(self.config.get("scope", {}), updated.get("scope", {})):
                        try:
                            write_scoped_ca(updated["scope"], CA_DIR)
                        except ValueError:
                            await self._emit({"event": "invalid", "reason": "scope_has_no_representable_names"})
                            continue
                        self.config = updated
                        _atomic_private_write(CONFIG_PATH, json.dumps(updated, sort_keys=True, separators=(",", ":")).encode())
                        journal_mark = _journal_line_count()
                        await self._restart_proxy()
                        try:
                            await self._wait_for_proxy_ready(updated["policy_fingerprint"], journal_mark)
                        except RuntimeError:
                            await self._emit({"event": "invalid", "reason": "proxy_did_not_return_after_rotation"})
                            continue
                        await self._emit({"event": "config_updated", "policy_fingerprint": updated["policy_fingerprint"], "ca_certificate": base64.b64encode(CA_CERT.read_bytes()).decode("ascii")})
                    else:
                        self.config = updated
                        _atomic_private_write(CONFIG_PATH, json.dumps(updated, sort_keys=True, separators=(",", ":")).encode())
                        await self._emit({"event": "config_updated", "policy_fingerprint": updated["policy_fingerprint"]})
                elif kind == "health":
                    healthy = self._children_healthy()
                    await self._emit({"event": "health", "healthy": healthy})
                    if not healthy:
                        return 2
                elif kind == "accounting":
                    await self._emit({"event": "accounting", "sent": self._sent_count()})
                elif kind in {"tcp_connect", "queue_status"}:
                    reader, writer = await asyncio.open_unix_connection(str(CONFIG_PATH.parent / "operations.sock"))
                    try:
                        writer.write(encode_message({key: value for key, value in message.items() if key != "auth"}))
                        await writer.drain()
                        result = decode_message(await asyncio.wait_for(reader.readline(), timeout=120))
                        await self._emit(result)
                    finally:
                        writer.close()
                        await writer.wait_closed()
                elif kind == "stop":
                    await self._stop_children()
                    await self._emit({"event": "stopping", "sent": self._sent_count()})
                    return 0
                else:
                    await self._emit({"event": "invalid"})
        except (EOFError, OSError, RuntimeError, ValueError, TimeoutError, json.JSONDecodeError):
            await self._emit({"event": "error", "message": "The gateway management channel failed."})
            return 2
        finally:
            await self._stop_children()
            SECRET_PATH.unlink(missing_ok=True)
            CONFIG_PATH.unlink(missing_ok=True)

    async def _start_children(self) -> None:
        """Start the private relay, DNS relay socket, and pinned mitmproxy process without shared logs."""
        CA_DIR.mkdir(parents=True, exist_ok=True)
        self.bridge = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "app.runtime.worker_bridge",
            "gateway",
            "--secret-file",
            str(SECRET_PATH),
            "--socket",
            str(SOCKET_PATH),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )
        await self._serve_dns()
        await self._start_proxy()

    async def _serve_dns(self) -> None:
        """Answer worker DNS questions on the shared volume without shared logs."""
        DNS_SOCKET_PATH.parent.mkdir(parents=True, exist_ok=True)
        DNS_SOCKET_PATH.unlink(missing_ok=True)
        self.dns_server = await asyncio.start_unix_server(self._answer_dns, path=str(DNS_SOCKET_PATH))
        os.chmod(DNS_SOCKET_PATH, 0o660)

    async def _answer_dns(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Forward one authenticated worker DNS question to the private operations socket."""
        try:
            supplied = await asyncio.wait_for(reader.readline(), timeout=5)
            # The bridge sends secret.hex(): the file already holds hex, so both ends
            # compare the double-hex form. Keep this in sync with worker_bridge.
            expected = self.bridge_secret.encode().hex().encode() + b"\n"
            if len(supplied) > 512 or not secrets.compare_digest(supplied, expected):
                raise PermissionError("invalid DNS relay secret")
            message = decode_message(await asyncio.wait_for(reader.readline(), timeout=10))
            if not isinstance(message.get("capability"), str) or not isinstance(message.get("query"), str):
                raise ValueError("DNS relay question is invalid")
            try:
                capability = bytes.fromhex(message["capability"]).decode("ascii")
            except (ValueError, UnicodeDecodeError):
                raise ValueError("DNS relay capability is invalid")
            operations_reader, operations_writer = await asyncio.open_unix_connection(str(CONFIG_PATH.parent / "operations.sock"))
            try:
                operations_writer.write(encode_message({"type": "dns_query", "capability": capability, "query": message["query"]}))
                await operations_writer.drain()
                reply = decode_message(await asyncio.wait_for(operations_reader.readline(), timeout=30))
            finally:
                operations_writer.close()
                await operations_writer.wait_closed()
            writer.write(encode_message(reply if isinstance(reply, dict) else {"event": "dns_response", "status": "blocked"}))
            await writer.drain()
        except (OSError, RuntimeError, TimeoutError, ValueError, PermissionError):
            try:
                writer.write(encode_message({"event": "dns_response", "status": "blocked"}))
                await writer.drain()
            except (OSError, RuntimeError):
                pass
        finally:
            writer.close()

    def _proxy_arguments(self) -> list[str]:
        """Build the pinned mitmproxy invocation for the current CA directory."""
        proxy_arguments = [
            "mitmdump",
            "-s",
            "/opt/dylen/app/runtime/gateway.py",
            "--listen-host",
            "127.0.0.1",
            "--listen-port",
            "8080",
            "--set",
            "connection_strategy=lazy",
            "--set",
            "upstream_cert=false",
            "--set",
            "rawtcp=false",
            # Stream only absurd bodies at the proxy layer: request pinning happens
            # in the headers hook, so any earlier upstream open would bypass it.
            # Response streaming and byte caps live in the gateway addon itself.
            "--set",
            "stream_large_bodies=1g",
            "--set",
            "flow_detail=0",
            "--set",
            "termlog_verbosity=error",
            "--set",
            f"confdir={CA_DIR}",
        ]
        upstream_ca = os.environ.get("DYLEN_GATEWAY_UPSTREAM_CA")
        if upstream_ca:
            proxy_arguments.extend(["--set", f"ssl_verify_upstream_trusted_ca={upstream_ca}"])
        return proxy_arguments

    async def _start_proxy(self) -> None:
        """Start one pinned mitmproxy child without touching the relay."""
        environment = {**os.environ, "DYLEN_GATEWAY_CONFIG": str(CONFIG_PATH), "DYLEN_GATEWAY_JOURNAL": str(JOURNAL_PATH)}
        self.proxy = await asyncio.create_subprocess_exec(*self._proxy_arguments(), env=environment, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL, start_new_session=True)

    async def _restart_proxy(self) -> None:
        """Replace the inspection child so in-flight TLS fails closed on rotation."""
        old = self.proxy
        self.proxy = None
        if old is not None and old.returncode is None:
            try:
                os.killpg(old.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(old.wait(), timeout=3)
            except TimeoutError:
                try:
                    os.killpg(old.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await old.wait()
        await self._start_proxy()

    async def _wait_for_proxy_ready(self, fingerprint: str, from_line: int) -> None:
        """Wait for a fresh addon-ready marker after a CA rotation."""
        for _ in range(200):
            if self.proxy is None or self.proxy.returncode is not None:
                raise RuntimeError("rotated gateway child exited during startup")
            if (CONFIG_PATH.parent / "operations.sock").exists() and JOURNAL_PATH.exists():
                try:
                    lines = JOURNAL_PATH.read_text(encoding="utf-8", errors="replace").splitlines()[from_line:]
                except OSError:
                    lines = []
                for line in lines:
                    try:
                        record = json.loads(line)
                    except (ValueError, json.JSONDecodeError):
                        continue
                    if record.get("event") == "gateway_ready" and record.get("policy_fingerprint") == fingerprint:
                        return
            await asyncio.sleep(0.05)
        raise RuntimeError("rotated gateway did not become ready")

    async def _ready(self) -> None:
        """Wait for the relay, scoped CA, and addon-ready journal record."""
        for _ in range(200):
            if not self._children_healthy():
                raise RuntimeError("gateway child exited during startup")
            if SOCKET_PATH.exists() and DNS_SOCKET_PATH.exists() and CA_CERT.exists() and JOURNAL_PATH.exists() and (CONFIG_PATH.parent / "operations.sock").exists():
                lines = JOURNAL_PATH.read_text(encoding="utf-8", errors="replace").splitlines()
                if any('"event":"gateway_ready"' in line or '"event": "gateway_ready"' in line for line in lines):
                    return
            await asyncio.sleep(0.05)
        raise RuntimeError("gateway did not become ready")

    def _children_healthy(self) -> bool:
        return self.bridge is not None and self.proxy is not None and self.bridge.returncode is None and self.proxy.returncode is None

    @staticmethod
    def _sent_count() -> int:
        """Count journaled actual-send grants without trusting worker responses."""
        try:
            return sum(
                1
                for line in JOURNAL_PATH.read_text(encoding="utf-8", errors="replace").splitlines()
                if (record := json.loads(line)).get("event") == "lease_granted" and not record.get("request_count_exception")
            )
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            raise RuntimeError("gateway accounting is unavailable") from exc

    async def _stop_children(self) -> None:
        if self.dns_server is not None:
            self.dns_server.close()
            await self.dns_server.wait_closed()
            self.dns_server = None
        for process in (self.proxy, self.bridge):
            if process is not None and process.returncode is None:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
        for process in (self.proxy, self.bridge):
            if process is not None and process.returncode is None:
                try:
                    await asyncio.wait_for(process.wait(), timeout=3)
                except TimeoutError:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    await process.wait()

    async def _read(self) -> dict[str, Any]:
        line = await asyncio.to_thread(sys.stdin.buffer.readline)
        if not line:
            raise EOFError("gateway control channel closed")
        return decode_message(line)

    async def _emit(self, message: dict[str, Any]) -> None:
        sys.stdout.buffer.write(encode_message(message))
        sys.stdout.buffer.flush()


def main() -> None:
    """Run the gateway service control loop."""
    raise SystemExit(asyncio.run(GatewayService().run()))


if __name__ == "__main__":
    main()
