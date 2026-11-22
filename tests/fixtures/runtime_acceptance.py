"""Constrained, opt-in acceptance driver for the real controlled-runtime worker.

Run only with explicit verification authorization. No target, database, command,
credentials or scope can be supplied on the command line. A partial run writes
*.partial.json and exits 2; it never creates an activating verification.json.
The first scenario exercises production lifecycle primitives before admission
can be enabled. It does not pretend to verify the native approval/public
start_job path, browser, or the rest of A1–A17.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import logging
import os
import secrets
import shutil
import ssl
import sys
import tempfile
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path("/opt/dylen") if "--serve-target" in sys.argv else Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.runtime.protocol import PROTOCOL_VERSION, source_manifest_hash
from app.runtime.verification import PACING, REPORT_VERSION, REQUIRED_SCENARIOS, passed_checks

logger = logging.getLogger(__name__)


class AcceptanceFailure(RuntimeError):
    """A measured local acceptance condition was not satisfied."""


def require(condition: bool, description: str) -> None:
    """Keep acceptance assertions active even when Python runs with -O."""
    if not condition:
        raise AcceptanceFailure(description)


async def docker(*arguments: str, check: bool = True) -> bytes:
    """Invoke Docker with bounded output and an explicit local engine only."""
    process = await asyncio.create_subprocess_exec("docker", *arguments, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        output, diagnostic = await asyncio.wait_for(process.communicate(), timeout=120)
    except TimeoutError:
        process.kill()
        await process.communicate()
        raise AcceptanceFailure("Docker operation exceeded the fixture deadline") from None
    if check and process.returncode:
        logger.error("Disposable Docker operation failed (%s): %s", arguments[0], diagnostic.decode(errors="replace")[:2000])
        raise AcceptanceFailure("disposable Docker operation failed")
    return output


async def serve_target(directory: Path) -> None:
    """Serve only this fixture's HTTPS paths and record real receipt timestamps."""
    from runtime_probe import _target_certificate

    host = os.environ["DYLEN_ACCEPTANCE_TARGET_IP"]
    certificate, key = _target_certificate(directory, host)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate, key)
    context.set_alpn_protocols(["http/1.1"])

    async def read_exactly(reader: asyncio.StreamReader, count: int) -> bytes:
        """Read one bounded frame segment without hanging the fixture target."""
        return await asyncio.wait_for(reader.readexactly(count), timeout=10)

    async def serve_websocket(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, key: str) -> None:
        """Echo one disposable WebSocket connection with correct framing."""
        import base64 as _base64
        import hashlib as _hashlib

        accept = _base64.b64encode(_hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        writer.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: " + accept.encode() + b"\r\n\r\n")
        await writer.drain()
        while True:
            try:
                head = await read_exactly(reader, 2)
            except (asyncio.IncompleteReadError, TimeoutError):
                break
            opcode, masked, length = head[0] & 0x0F, bool(head[1] & 0x80), head[1] & 0x7F
            if length == 126:
                length = int.from_bytes(await read_exactly(reader, 2), "big")
            elif length == 127:
                length = int.from_bytes(await read_exactly(reader, 8), "big")
            mask = await read_exactly(reader, 4) if masked else b""
            payload = await read_exactly(reader, length) if length else b""
            if masked:
                payload = bytes(value ^ mask[index % 4] for index, value in enumerate(payload))
            if opcode == 0x8:
                writer.write(bytes([0x88, 0x00]))
                await writer.drain()
                break
            if opcode == 0x9:
                writer.write(bytes([0x8A, len(payload)]) + payload)
                await writer.drain()
                continue
            if opcode not in (0x1, 0x2):
                break
            out = bytes([0x80 | opcode])
            out += bytes([len(payload)]) if len(payload) < 126 else bytes([126]) + len(payload).to_bytes(2, "big")
            writer.write(out + payload)
            await writer.drain()

    async def respond(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Record application bytes only after the target accepted TLS."""
        try:
            raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10)
            lines = raw.decode("latin-1").split("\r\n")
            method, path, _ = lines[0].split(" ", 2)
            headers = {name.strip().lower(): value.strip() for name, value in (line.split(":", 1) for line in lines[1:] if ":" in line)}
            receipt = {"method": method, "path": path, "monotonic_ns": time.monotonic_ns(), "request_id": headers.get("x-dylen-request-id"), "host": headers.get("host")}
            with (directory / "receipts.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(receipt) + "\n")
            if path == "/ws-redir":
                body = b"redirect"
                writer.write(b"HTTP/1.1 302 Found\r\nContent-Type: text/plain\r\nConnection: close\r\nLocation: /ws-echo\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
                await writer.drain()
                return
            if path == "/ws-echo" and headers.get("upgrade", "").lower() == "websocket" and "sec-websocket-key" in headers:
                await serve_websocket(reader, writer, headers["sec-websocket-key"])
                return
            if path == "/hold":
                await asyncio.sleep(15)
            if path == "/redir-oos":
                body = b"redirect"
                writer.write(b"HTTP/1.1 302 Found\r\nContent-Type: text/plain\r\nConnection: close\r\nLocation: http://203.0.113.7/x\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
                await writer.drain()
                return
            if path == "/large":
                body = b"Z" * (5 * 1024 * 1024)
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\nConnection: close\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n")
                await writer.drain()
                writer.write(body)
                await writer.drain()
                return
            if path == "/many":
                body = b"<html><body>" + b"".join(b"<img src=\"/asset-" + str(index).encode() + b"\">" for index in range(40)) + b"</body></html>"
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
                await writer.drain()
                return
            if path.startswith("/asset-") and path[7:].isdigit():
                body = b"pixel"
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: image/gif\r\nConnection: close\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
                await writer.drain()
                return
            if path == "/flaky":
                prior = sum(1 for line in (directory / "receipts.jsonl").read_text(encoding="utf-8").splitlines() if '"path": "/flaky"' in line)
                if prior < 3:
                    body = b"flaky-fail"
                    writer.write(b"HTTP/1.1 500 Internal Error\r\nContent-Type: text/plain\r\nConnection: close\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
                else:
                    body = b"fixture-ok"
                    writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nConnection: close\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
                await writer.drain()
                return
            body = b"fixture-ok"
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nConnection: close\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
            await writer.drain()
        except (OSError, TimeoutError, ValueError, asyncio.IncompleteReadError):
            logger.debug("Disposable target connection ended", exc_info=True)
        finally:
            writer.close()
            await writer.wait_closed()

    import socket as _socket

    question_log = directory / "dns-questions.jsonl"
    ipaddress_bytes = _socket.inet_aton(host)
    ipaddress_v6 = _socket.inet_pton(_socket.AF_INET6, "fd00::99")

    class FixtureDnsProtocol(asyncio.DatagramProtocol):
        """Answer only the fixture names; log every upstream question."""

        def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
            try:
                if len(data) < 12:
                    return
                transaction = data[0:2]
                if int.from_bytes(data[4:6], "big") != 1:
                    return
                offset = 12
                labels: list[str] = []
                while True:
                    length = data[offset]
                    if length == 0:
                        offset += 1
                        break
                    if length & 0xC0 or offset + 1 + length > len(data):
                        return
                    labels.append(data[offset + 1 : offset + 1 + length].decode("ascii"))
                    offset += 1 + length
                name = ".".join(labels).lower().rstrip(".")
                query_type = int.from_bytes(data[offset : offset + 2], "big")
                question = data[12 : offset + 4]
                with question_log.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps({"name": name, "qtype": query_type, "trans": int.from_bytes(data[0:2], "big"), "monotonic_ns": time.monotonic_ns(), "src": f"{addr[0]}:{addr[1]}"}) + "\n")
                if name == "slow.dylen.test":
                    time.sleep(1.0)
                answers = b""
                count = 0
                if name in {"dylen.test", "slow.dylen.test"}:
                    ttl = (60).to_bytes(4, "big")
                    if query_type == 1:
                        answers = b"\xc0\x0c" + (1).to_bytes(2, "big") + b"\x00\x01" + ttl + (4).to_bytes(2, "big") + ipaddress_bytes
                        count = 1
                    elif query_type == 28:
                        answers = b"\xc0\x0c" + (28).to_bytes(2, "big") + b"\x00\x01" + ttl + (16).to_bytes(2, "big") + ipaddress_v6
                        count = 1
                    elif query_type == 65:
                        hints = (4).to_bytes(2, "big") + (4).to_bytes(2, "big") + ipaddress_bytes
                        hints += (6).to_bytes(2, "big") + (16).to_bytes(2, "big") + ipaddress_v6
                        rdata = b"\x00\x01" + b"\x00" + hints
                        answers = b"\xc0\x0c" + (65).to_bytes(2, "big") + b"\x00\x01" + ttl + len(rdata).to_bytes(2, "big") + rdata
                        count = 1
                flags = 0x8180 if count else 0x8183
                self._transport.sendto(transaction + flags.to_bytes(2, "big") + b"\x00\x01" + count.to_bytes(2, "big") + b"\x00\x00\x00\x00" + question + answers, addr)
            except (OSError, ValueError, IndexError):
                logger.debug("Disposable DNS query was not answerable", exc_info=True)

        def connection_made(self, transport: asyncio.BaseTransport) -> None:
            self._transport = transport

    server = await asyncio.start_server(respond, "0.0.0.0", 8443, ssl=context)
    plain = await asyncio.start_server(respond, "0.0.0.0", 8080)
    loop = asyncio.get_running_loop()
    dns_transport, _ = await loop.create_datagram_endpoint(FixtureDnsProtocol, local_addr=("0.0.0.0", 53))
    (directory / "target-ready").write_text("ready", encoding="ascii")
    async with server, plain:
        await server.serve_forever()


async def wait_for_text(job: Any, text: str, *, timeout: int = 30) -> None:
    """Observe live production output, not just the final captured buffer."""
    async with asyncio.timeout(timeout):
        while text not in job.output:
            require(not job.done.is_set() and job.state in {"preparing", "running"}, "worker ended before expected live output")
            job.changed.clear()
            if text not in job.output:
                await job.changed.wait()


class LocalAcceptance:
    """Own only newly created fixture resources and one production controller."""

    def __init__(self, temporary: Path) -> None:
        self.temporary = temporary
        self.name = f"dylen-acceptance-{uuid.uuid4().hex[:12]}"
        self.network = f"{self.name}-lab"
        self.target = f"{self.name}-target"
        self.postgres = f"{self.name}-db"
        self.runtime: Any = None
        self.database: Any = None
        self.gateway: Any = None
        self.images: dict[str, str] = {}
        self.dependencies: dict[str, Any] = {}
        self.observations: dict[str, Any] = {}
        self.cleanup_ok = False
        self.target_process: asyncio.subprocess.Process | None = None
        self.target_directory = temporary / "target"
        self.target_directory.mkdir(mode=0o700)

    async def prepare(self) -> None:
        """Create an internal target network and a separate ephemeral database."""
        from app.db import init_db
        from app.runtime.execution import ExecutionRuntime, GATEWAY_IMAGE, WORKER_IMAGE

        for tag in (WORKER_IMAGE, GATEWAY_IMAGE):
            self.images[tag] = (await docker("image", "inspect", tag, "--format", "{{.Id}}")).decode().strip()
        paths = sorted(str(path.relative_to(ROOT)) for path in (ROOT / "app").rglob("*.py"))
        hash_code = "import hashlib,json,pathlib,sys; print(json.dumps({p:hashlib.sha256((pathlib.Path('/app')/p).read_bytes()).hexdigest() for p in json.loads(sys.argv[1])}))"
        image_sources = json.loads(await docker("run", "--rm", "--network", "none", "--read-only", "--cap-drop", "ALL", "--pids-limit", "32", "--memory", "128m", "--cpus", "1", "--entrypoint", "python", self.images[WORKER_IMAGE], "-c", hash_code, json.dumps(paths)))
        require(image_sources == {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in paths}, "production worker image is stale; rebuild the already-authorized images")
        dependency_code = "import json,importlib.metadata as m; print(json.dumps({n:m.version(n) for n in ('mitmproxy','cryptography')}))"
        self.dependencies = json.loads(await docker("run", "--rm", "--network", "none", "--read-only", "--cap-drop", "ALL", "--pids-limit", "32", "--memory", "128m", "--cpus", "1", "--entrypoint", "python", self.images[GATEWAY_IMAGE], "-c", dependency_code))
        labels = ["--label", f"app.dylen.acceptance={self.name}"]
        await docker("network", "create", "--internal", *labels, self.network)
        await docker("create", "--name", self.target, *labels, "--network", self.network, "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true", "--pids-limit", "64", "--memory", "256m", "--cpus", "1", "--mount", f"type=bind,source={Path(__file__).resolve()},target=/probe/runtime_acceptance.py,readonly", "--mount", f"type=bind,source={ROOT / 'tests/fixtures/runtime_probe.py'},target=/probe/runtime_probe.py,readonly", "--mount", f"type=bind,source={self.target_directory},target=/fixture", "--entrypoint", "sleep", self.images[GATEWAY_IMAGE], "infinity")
        await docker("start", self.target)
        self.target_ip = (await docker("inspect", self.target, "--format", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}")).decode().strip()
        self.target_process = await asyncio.create_subprocess_exec("docker", "exec", "-e", f"DYLEN_ACCEPTANCE_TARGET_IP={self.target_ip}", self.target, "python", "/probe/runtime_acceptance.py", "--serve-target", "/fixture", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            async with asyncio.timeout(15):
                while not (self.target_directory / "target-ready").exists():
                    if self.target_process.returncode is not None:
                        _, diagnostic = await self.target_process.communicate()
                        logger.error("Isolated target startup failed: %s", diagnostic.decode(errors="replace")[:4000])
                        raise AcceptanceFailure("isolated target process exited before readiness")
                    await asyncio.sleep(0.1)
        except TimeoutError:
            self.target_process.kill()
            _, diagnostic = await self.target_process.communicate()
            logger.error("Isolated target startup timed out: %s", diagnostic.decode(errors="replace")[:4000])
            raise
        await docker("run", "-d", "--name", self.postgres, *labels, "--network", "bridge", "-p", "127.0.0.1::5432", "--tmpfs", "/var/lib/postgresql/data:size=256m", "--memory", "512m", "--pids-limit", "128", "--cpus", "1", "-e", "POSTGRES_USER=fixture", "-e", "POSTGRES_DB=fixture", "-e", "POSTGRES_PASSWORD=disposable-fixture-only", "postgres:16-alpine")
        mapping = json.loads(await docker("inspect", self.postgres, "--format", "{{json .NetworkSettings.Ports}}"))
        port = int(mapping["5432/tcp"][0]["HostPort"])
        self.database = await init_db(f"postgresql+asyncpg://fixture:disposable-fixture-only@127.0.0.1:{port}/fixture", connect_attempts=15)
        from app.storage.repositories import Repositories

        self.repos = Repositories.from_session_factory(self.database.session_factory)
        self.runtime = ExecutionRuntime(repository_root=ROOT, image=self.images[WORKER_IMAGE], gateway_image=self.images[GATEWAY_IMAGE], dns_resolvers=[self.target_ip], budget_repository=self.repos.runtime_budget_leases, database_engine=self.database.engine)

    async def production_worker(self) -> dict[str, Any]:
        """Exercise production launch, HTTPS, live PTY, ownership, stop and persistence."""
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes
        from app.agent.schemas import ShellAction
        from app.runtime.execution import TerminalJob
        from app.security.permissions import PermissionEngine
        from app.security.policy import DiscoveryPolicy
        from app.security.scope import ScopeGate
        from app.storage.audit import AuditRepository
        from app.storage.blobs import BlobStore
        from app.tools.dispatch import ActionDispatcher
        from app.tools.workspace import workspace_dir, workspace_path

        target = {"kind": "ip", "value": self.target_ip}
        now = datetime.now(timezone.utc)
        engagement = await self.repos.engagements.create(name=self.name, operator="isolated-acceptance", authorized_at=now, authorization_statement="Only newly created disposable fixture containers; exact built-in source reviewed by operator.", scope_source="interactive", scope_file_path=None, default_criticality="medium", rate_limit_rps=2, scope_entries=[target], hard_deny_entries=[])
        session_id = f"{self.name}-session"
        await self.repos.sessions.create(session_id=session_id, model="no-model-calls", thinking_level="off", engagement_id=engagement.id)
        certificate = x509.load_pem_x509_certificate((self.target_directory / "target-cert.pem").read_bytes())
        origin = f"https://{self.target_ip}:8443"
        policy = DiscoveryPolicy.model_validate({"name": self.name, "permission_mode": "ask", "targets": [target], "rate_limit": {"count": "2", "per": "second"}, "tls_fingerprint_trust": [{"logical_origin": origin, "endpoint_ip": self.target_ip, "endpoint_port": 8443, "fingerprint_sha256": certificate.fingerprint(hashes.SHA256()).hex(), "expires_at": (now + timedelta(minutes=10)).isoformat()}]})
        gate = ScopeGate([entry.to_entry() for entry in policy.targets])
        decision = await gate.check_preliminary(origin)
        require(decision.allowed, "fixture did not pass production preliminary scope")
        workspace = workspace_dir(engagement.id)
        workspace.mkdir(parents=True)
        dummy = "fixture-secret-" + secrets.token_hex(16)
        source = ("import os,socket,sys,time,urllib.request\n"
                  "try:\n socket.create_connection(('" + self.target_ip + "',8443),timeout=1)\n raise SystemExit('direct escape')\n"
                  "except OSError:\n print('direct-blocked',flush=True)\n"
                  "print('" + dummy + "',flush=True)\n"
                  "print('live-before-input',flush=True)\n"
                  "line=input('Fixture input: ')\n"
                  "assert line=='approved-fixture-line'\n"
                  "for path in ('/one','/two'):\n"
                  " with urllib.request.urlopen('" + origin + "'+path,timeout=30) as r:\n"
                  "  assert r.status==200 and r.read()==b'fixture-ok'\n"
                  "open('result.txt','w').write('fixture-result')\n"
                  "print('fixture-complete',flush=True)\n").encode()
        command = "python /workspace/fixture.py"
        action = ShellAction(command=command, purpose="Disposable exact-source production worker verification", timeout_seconds=60, output_files=["result.txt"])
        audit = AuditRepository(self.database.session_factory)
        blobs = BlobStore(session_id)
        dispatcher = ActionDispatcher(session_id=session_id, engagement=engagement, scope_gate=gate, permission_engine=PermissionEngine("ask"), repositories=self.repos, blobs=blobs, audit=audit, discovery_policy=policy, execution_runtime=self.runtime)

        async def launch(source_bytes: bytes, *, output: bool) -> tuple[Any, Any, Any]:
            """Call the same private activation body as start_job without forging readiness."""
            job_id = uuid.uuid4().hex
            row = await self.repos.actions.create(session_id=session_id, plan_step_id=None, seq=await self.repos.actions.next_seq(session_id), kind="shell", request=action.model_dump(mode="json"))
            job = TerminalJob(job_id, str(engagement.id), session_id, row.id, self.runtime.generation, command, owner="operator")
            job.container_name = f"dylen-worker-{job_id[:12]}"
            job.gateway_engagement_id = str(engagement.id)
            if output:
                job.output_files = ["result.txt"]
                job.export_versions = {"result.txt": None}
            events: list[dict[str, Any]] = []
            job.listeners.append(events.append)
            await audit.append(engagement_id=engagement.id, event_type="acceptance_exact_source_review", session_id=session_id, payload={"action_id": row.id, "sha256": hashlib.sha256(source_bytes).hexdigest(), "origin": origin})
            await self.repos.actions.mark_running(row.id, started_at=now)
            await self.runtime._activate_job(job, policy=policy, workspace=workspace, immutable_files={"fixture.py": source_bytes}, wall_timeout_seconds=60, registered_secrets=[dummy])
            if self.gateway is None:
                # The fixture script cannot send until its input is supplied.
                # Remove normal egress before authorizing that input. Gateway
                # scope, authentication, pin and budget checks remain intact.
                self.gateway = self.runtime.gateways[str(engagement.id)]
                await docker("network", "connect", self.network, self.gateway.container_name)
                await docker("network", "disconnect", self.gateway.network_name, self.gateway.container_name)
            return job, row, events

        job, row, events = await launch(source, output=True)
        await wait_for_text(job, "live-before-input")
        logger.info("Production worker emitted live output before input")
        require(not job.done.is_set(), "live output arrived only after job exit")
        await self.runtime.resize(job.job_id, rows=30, cols=100)
        prior_revision = job.owner_revision
        await self.runtime.take_control(job.job_id, "agent")
        try:
            await self.runtime.input(job.job_id, b"must-not-be-sent\n", owner_revision=prior_revision)
        except ValueError:
            pass
        else:
            raise AcceptanceFailure("stale input revision was accepted")
        await self.runtime.take_control(job.job_id, "operator")
        # This is fixture-authorized input through the backend method, NOT a
        # substitute for the separate native challenge/renderer acceptance row.
        await self.runtime.input(job.job_id, b"approved-fixture-line\n", owner_revision=job.owner_revision)
        await asyncio.wait_for(job.done.wait(), timeout=60)
        if job.state != "completed":
            logger.error("Production worker state %s; sanitized output: %s", job.state, job.output[-4000:])
            journal, _ = await self.runtime._docker_command("exec", self.gateway.container_name, "tail", "-n", "8", "/run/dylen-private/journal.jsonl")
            logger.error("Fixture gateway diagnostic events: %s", journal.decode(errors="replace"))
        require(job.state == "completed", "production worker did not complete")
        require(dummy not in job.output and "fixture-complete" in job.output, "production output was incomplete or exposed the dummy secret")
        require(workspace_path(engagement.id, "result.txt").read_text() == "fixture-result", "reviewed worker export was not imported")
        observation = await dispatcher._finalize_terminal(job, row.id, action, "acceptance")
        evidence = await self.repos.evidence.get_for_session(session_id, observation.evidence_id)
        require(evidence is not None and blobs.get(evidence.stdout_hash) == job.output.encode(), "production finalizer did not persist matching evidence")
        require(evidence.meta_json["completeness"] == "complete", "successful worker evidence was misclassified")
        receipts = [json.loads(line) for line in (self.target_directory / "receipts.jsonl").read_text().splitlines()]
        require([item["path"] for item in receipts] == ["/one", "/two"], "unexpected/missing target application traffic")
        gap = receipts[1]["monotonic_ns"] - receipts[0]["monotonic_ns"]
        require(gap >= 500_000_000 and all(item["request_id"] for item in receipts), "shared production pacing/correlation failed")
        stopped, stopped_row, _ = await launch(b"import subprocess,time\np=subprocess.Popen(['sleep','60'])\nprint('descendant:'+str(p.pid),flush=True)\ntime.sleep(60)\n", output=False)
        await wait_for_text(stopped, "descendant:")
        signal_probe = "import os,json; pid=int(os.environ['DYLEN_PROBE_PID']); status=open('/proc/self/status').read(); child=open('/proc/'+str(pid)+'/status').read(); print(json.dumps({'uid':os.getuid(),'capabilities':[line for line in status.splitlines() if line.startswith('Cap')],'tool_capabilities':[line for line in child.splitlines() if line.startswith('Cap')]}),flush=True); os.killpg(os.getpgid(pid),0)"
        descendant = int(stopped.output.split("descendant:")[-1].splitlines()[0].strip())
        signal_result, signal_error = await self.runtime._docker_command("exec", "-e", f"DYLEN_PROBE_PID={descendant}", stopped.container_name, "/app/.venv/bin/python", "-c", signal_probe, check=False)
        logger.info("Stop signaling permission probe: %s %s", signal_result.decode().strip(), signal_error.decode().strip())
        require(not signal_error, "supervisor cannot signal the unprivileged tool group")
        signal_facts = json.loads(signal_result)
        require(all(int(line.split()[1], 16) == 0 for line in signal_facts["tool_capabilities"] if line.startswith(("CapPrm:", "CapEff:", "CapAmb:"))), "test program retained signaling capabilities")
        await self.runtime.stop(stopped.job_id)
        await asyncio.wait_for(stopped.done.wait(), timeout=15)
        require(stopped.state == "canceled", "production stop did not cancel the real worker")
        containers = (await docker("ps", "-aq", "--filter", f"name=^{stopped.container_name}$")).decode().strip()
        require(not containers, "stopped worker/descendants still have a container")
        await asyncio.gather(self.runtime.cleanup(stopped), self.runtime.cleanup(stopped))
        require(stopped.done.is_set() and stopped.state == "canceled", "repeated cleanup changed the final outcome")
        canceled = await dispatcher._finalize_terminal(stopped, stopped_row.id, action, "acceptance")
        canceled_evidence = await self.repos.evidence.get_for_session(session_id, canceled.evidence_id)
        require(canceled_evidence is not None and canceled_evidence.meta_json["completeness"] == "error", "canceled work was classified complete")
        accounting = await self.runtime._gateway_message(self.gateway, {"type": "accounting", "auth": self.gateway.auth}, expected="accounting", timeout=5)
        require(accounting.get("sent") == len(receipts), "gateway accounting and fixture receipts disagree")
        require(await audit.verify(engagement.id), "persisted production audit chain is invalid")
        await self.runtime.close()
        leases = await self.repos.runtime_budget_leases.list_for_session(session_id)
        require(bool(leases) and all(lease.state == "sealed" for lease in leases), "production budget settlement was not acknowledged")
        require(sum(lease.settled_sent for lease in leases) == len(receipts), "durable settled counts do not reconcile")
        return {"script_sha256": hashlib.sha256(source).hexdigest(), "live_events": len(events), "stale_input_rejected": True, "resize_sent": [30, 100], "stop_removed_container": True, "direct_socket_blocked": True, "secret_redacted": True, "export_sha256": hashlib.sha256(b"fixture-result").hexdigest(), "target_receipts": receipts, "receipt_gap_ns": gap, "persisted_evidence_hash": evidence.stdout_hash, "canceled_evidence_hash": canceled_evidence.stdout_hash, "settled_sent": sum(lease.settled_sent for lease in leases)}

    async def controlled_browser(self) -> dict[str, Any]:
        """Exercise the real browser startup and action path in fixed local scope."""
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes
        from app.security.policy import DiscoveryPolicy
        from app.tools.workspace import workspace_dir

        facts: dict[str, Any] = {"completed_substeps": [], "pending_substeps": ["sandboxed_chromium_startup", "scoped_certificate_trust", "https_assets_and_correlated_pacing", "out_of_scope_rejection", "background_revocation", "bounded_result_persistence"]}
        self.observations["controlled_browser"] = {"status": "running", "facts": facts}
        now = datetime.now(timezone.utc)
        origin = f"https://{self.target_ip}:8443"
        target = {"kind": "url", "value": origin}
        engagement = await self.repos.engagements.create(name=self.name, operator="isolated-browser-acceptance", authorized_at=now, authorization_statement="Only newly created disposable browser fixture resources.", scope_source="interactive", scope_file_path=None, default_criticality="medium", rate_limit_rps=2, scope_entries=[target], hard_deny_entries=[])
        session_id = f"{self.name}-browser-session"
        await self.repos.sessions.create(session_id=session_id, model="no-model-calls", thinking_level="off", engagement_id=engagement.id)
        certificate = x509.load_pem_x509_certificate((self.target_directory / "target-cert.pem").read_bytes())
        policy = DiscoveryPolicy.model_validate({"name": self.name, "targets": [target], "rate_limit": {"count": "2", "per": "second"}, "tls_fingerprint_trust": [{"logical_origin": origin, "endpoint_ip": self.target_ip, "endpoint_port": 8443, "fingerprint_sha256": certificate.fingerprint(hashes.SHA256()).hex(), "expires_at": (now + timedelta(minutes=10)).isoformat()}]})
        workspace = workspace_dir(engagement.id)
        workspace.mkdir(parents=True)
        self.gateway = await self.runtime._ensure_gateway(str(engagement.id), policy)
        await docker("network", "connect", self.network, self.gateway.container_name)
        await docker("network", "disconnect", self.gateway.network_name, self.gateway.container_name)
        facts["completed_substeps"].append("isolated_gateway_and_scoped_tls_policy")
        probe = "import ctypes,json,os,pathlib; libc=ctypes.CDLL(None,use_errno=True); result=libc.unshare(0x10000000); print(json.dumps({'uid':os.getuid(),'user_namespace_result':result,'user_namespace_errno':ctypes.get_errno(),'seccomp':[line for line in pathlib.Path('/proc/self/status').read_text().splitlines() if line.startswith('Seccomp:')],'setuid_sandbox_installed':pathlib.Path('/usr/lib/chromium/chrome-sandbox').exists()}))"
        facts["sandbox_environment"] = json.loads(await docker("run", "--rm", "--network", "none", "--read-only", "--cap-drop", "ALL", "--cap-add", "SETUID", "--cap-add", "SETGID", "--cap-add", "CHOWN", "--cap-add", "KILL", "--security-opt", "no-new-privileges:true", "--security-opt", f"seccomp={ROOT / 'runtime' / 'seccomp-browser.json'}", "--user", "10001:10001", "--pids-limit", "32", "--memory", "128m", "--cpus", "1", "--entrypoint", "python", self.images["dylen-rift:latest"], "-c", probe))
        facts["seccomp_profile_sha256"] = hashlib.sha256((ROOT / "runtime" / "seccomp-browser.json").read_bytes()).hexdigest()
        logger.info("Browser sandbox environment: %s", facts["sandbox_environment"])

        async def authorize(message: dict[str, Any]) -> dict[str, Any] | None:
            """Authorize only fixture-origin GETs; never grant external traffic."""
            if not str(message.get("url", "")).startswith(origin + "/") or message.get("method") != "GET":
                return None
            return {"url": message["url"], "method": "GET", "body_sha256": message["body_sha256"]}

        def receipts() -> list[dict[str, Any]]:
            """Read real disposable-target receipts without touching app state."""
            path = self.target_directory / "receipts.jsonl"
            if not path.exists():
                return []
            return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

        # Public admission remains closed. This is the private production body,
        # with real scope, TLS, ownership and budget controls, as for C2.
        facts["current_stage"] = "chromium_startup"
        result = await self.runtime._request_browser(engagement_id=str(engagement.id), session_id=session_id, action_id=1, identity="fixture", action={"operation": "navigate", "url": origin + "/browser", "timeout_seconds": 30}, policy=policy, workspace=workspace, authorize=authorize)
        facts["navigation"] = result
        if result.get("complete") is not True:
            journal, _ = await self.runtime._docker_command("exec", self.gateway.container_name, "tail", "-n", "30", "/run/dylen-private/journal.jsonl")
            logger.error("Controlled browser gateway journal: %s", journal.decode(errors="replace"))
        require(result.get("complete") is True, "controlled browser navigation was incomplete")
        facts["completed_substeps"].append("sandboxed_chromium_navigation")
        # A 200 through the scoped MITM to the pinned fingerprint is the trust proof.
        require(result.get("url") == origin + "/browser" and result.get("network"), "scoped navigation returned no correlated request")
        facts["completed_substeps"].append("scoped_certificate_trust")
        facts["current_stage"] = "asset_pacing"
        asset = await self.runtime._request_browser(engagement_id=str(engagement.id), session_id=session_id, action_id=2, identity="fixture", action={"operation": "navigate", "url": origin + "/asset", "timeout_seconds": 30}, policy=policy, workspace=workspace, authorize=authorize)
        require(asset.get("complete") is True, "controlled browser asset navigation was incomplete")
        asset_receipts = receipts()
        require(len(asset_receipts) >= 2 and all(item["request_id"] for item in asset_receipts), "browser assets lack correlated receipts")
        gaps = [later["monotonic_ns"] - earlier["monotonic_ns"] for earlier, later in zip(asset_receipts, asset_receipts[1:])]
        require(all(gap >= 500_000_000 for gap in gaps), "browser asset pacing violated the configured interval")
        facts["asset_gap_ns"] = gaps[-1]
        facts["completed_substeps"].append("https_assets_and_correlated_pacing")
        facts["current_stage"] = "out_of_scope"
        before = len(receipts())
        denied = await self.runtime._request_browser(engagement_id=str(engagement.id), session_id=session_id, action_id=3, identity="fixture", action={"operation": "navigate", "url": "https://192.0.2.1:8443/nope", "timeout_seconds": 30}, policy=policy, workspace=workspace, authorize=authorize)
        require(denied.get("complete") is not True, "out-of-scope navigation was not blocked")
        require(len(receipts()) == before, "out-of-scope navigation reached the target")
        facts["completed_substeps"].append("out_of_scope_rejection")
        facts["current_stage"] = "background_revocation"
        quiet_before = len(receipts())
        await asyncio.sleep(2)
        require(len(receipts()) == quiet_before, "background traffic continued outside an action lease")
        facts["completed_substeps"].append("background_revocation")
        facts["current_stage"] = "bounded_persistence"
        shot = await self.runtime._request_browser(engagement_id=str(engagement.id), session_id=session_id, action_id=4, identity="fixture", action={"operation": "screenshot", "timeout_seconds": 30}, policy=policy, workspace=workspace, authorize=authorize)
        require(shot.get("complete") is True and isinstance(shot.get("screenshot_base64"), str), "bounded screenshot capture failed")
        raw_shot = base64.b64decode(shot["screenshot_base64"], validate=True)
        require(raw_shot[:8] == b"\x89PNG\r\n\x1a\n" and len(raw_shot) <= 10_485_760, "screenshot persistence is unbounded or invalid")
        facts["screenshot_bytes"] = len(raw_shot)
        facts["completed_substeps"].append("bounded_result_persistence")
        facts["pending_substeps"] = []
        return facts

    async def managed_tcp_probes(self) -> dict[str, Any]:
        """Exercise scoped, paced, payload-free TCP probes with denial proof."""
        from app.security.policy import DiscoveryPolicy
        from app.tools.workspace import workspace_dir

        facts: dict[str, Any] = {"completed_substeps": [], "pending_substeps": ["allowed_refused_pacing", "timeout_accounting", "infrastructure_denied", "out_of_scope_denied", "budget_settlement"]}
        self.observations["managed_tcp_probes"] = {"status": "running", "facts": facts}
        now = datetime.now(timezone.utc)
        import ipaddress
        subnet = json.loads(await docker("network", "inspect", self.network, "--format", "{{json (index .IPAM.Config 0).Subnet}}"))
        lab = ipaddress.ip_network(subnet)
        dark = lab.network_address + 200
        if str(dark) in {self.target_ip, str(lab.broadcast_address)}:
            dark += 1
        dark_ip = str(dark)
        targets = [{"kind": "ip", "value": self.target_ip}, {"kind": "ip", "value": dark_ip}]
        engagement = await self.repos.engagements.create(name=self.name, operator="isolated-tcp-acceptance", authorized_at=now, authorization_statement="Only newly created disposable fixture containers.", scope_source="interactive", scope_file_path=None, default_criticality="medium", rate_limit_rps=2, scope_entries=targets, hard_deny_entries=[])
        session_id = f"{self.name}-tcp-session"
        await self.repos.sessions.create(session_id=session_id, model="no-model-calls", thinking_level="off", engagement_id=engagement.id)
        policy = DiscoveryPolicy.model_validate({"name": self.name, "targets": targets, "rate_limit": {"count": "2", "per": "second"}})
        workspace = workspace_dir(engagement.id)
        workspace.mkdir(parents=True)

        def receipts() -> list[dict[str, Any]]:
            """Read real disposable-target receipts without touching app state."""
            path = self.target_directory / "receipts.jsonl"
            if not path.exists():
                return []
            return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

        async def journal_events() -> list[dict[str, Any]]:
            """Read the bounded gateway journal from the disposable gateway only."""
            out, _ = await self.runtime._docker_command("exec", self.gateway.container_name, "cat", "/run/dylen-private/journal.jsonl")
            return [json.loads(line) for line in out.decode("utf-8").splitlines() if line.strip()]

        facts["current_stage"] = "allowed_refused"
        # Public admission remains closed. This is the private production body,
        # with real scope, pacing, budget and revocation controls, as for C2/C3.
        results = await self.runtime._probe_tcp(engagement_id=str(engagement.id), session_id=session_id, host=self.target_ip, ports=[8443, 8444], timeout_seconds=5, policy=policy)
        require([item["port"] for item in results] == [8443, 8444], "managed TCP probes did not cover each approved port")
        require([item["status"] for item in results] == ["open", "refused"], "managed TCP open/refused verdicts are wrong")
        require(all(item.get("request_id") for item in results), "managed TCP probes are not correlated")
        facts["current_stage"] = "timeout_accounting"
        unreachable = await self.runtime._probe_tcp(engagement_id=str(engagement.id), session_id=session_id, host=dark_ip, ports=[80], timeout_seconds=2, policy=policy)
        facts["timeout_result"] = unreachable
        require(len(unreachable) == 1 and unreachable[0].get("status") == "timeout", "unreachable TCP probe did not time out")
        self.gateway = self.runtime.gateways[str(engagement.id)]
        require(unreachable[0].get("request_id"), "unreachable TCP probe is not correlated")
        tcp_events = [item for item in await journal_events() if item.get("event") == "tcp_result"]
        require(len(tcp_events) >= 3, "gateway journal is missing paced TCP results")
        gaps = [later["monotonic_ns"] - earlier["monotonic_ns"] for earlier, later in zip(tcp_events, tcp_events[1:])]
        require(all(gap >= 500_000_000 for gap in gaps[-2:]), "managed TCP probes violated the configured interval")
        facts["probe_gap_ns"] = gaps[-1]
        facts["completed_substeps"].append("allowed_refused_pacing")
        facts["completed_substeps"].append("timeout_accounting")
        facts["current_stage"] = "denials"
        before = len(receipts())
        infra = await self.runtime._probe_tcp(engagement_id=str(engagement.id), session_id=session_id, host="169.254.169.254", ports=[80], timeout_seconds=2, policy=policy)
        require(all(item.get("status") == "blocked" for item in infra), "infrastructure TCP probe was not blocked")
        facts["completed_substeps"].append("infrastructure_denied")
        oos = await self.runtime._probe_tcp(engagement_id=str(engagement.id), session_id=session_id, host="203.0.113.7", ports=[80], timeout_seconds=2, policy=policy)
        require(all(item.get("status") == "blocked" for item in oos), "out-of-scope TCP probe was not blocked")
        require(len(receipts()) == before, "blocked TCP probes produced target traffic")
        facts["completed_substeps"].append("out_of_scope_denied")
        await self.runtime.close()
        leases = await self.repos.runtime_budget_leases.list_for_session(session_id)
        facts["leases"] = [{"state": lease.state, "granted": lease.granted, "settled_sent": lease.settled_sent, "settled_unused": lease.settled_unused} for lease in leases]
        require(bool(leases) and all(lease.state == "sealed" for lease in leases), "TCP probe budget settlement was not acknowledged")
        require(sum(lease.settled_sent for lease in leases) == 3, "TCP probe durable counts do not reconcile")
        facts["completed_substeps"].append("budget_settlement")
        facts["pending_substeps"] = []
        return facts

    async def unsafe_export_matrix(self) -> dict[str, Any]:
        """Reject non-regular, traversal, torn and oversized worker exports; prove quotas."""
        from app.security.policy import DiscoveryPolicy
        from app.runtime.execution import TerminalJob
        from app.tools.workspace import save_worker_output, workspace_dir, workspace_path

        facts: dict[str, Any] = {"completed_substeps": [], "pending_substeps": ["symlink_rejected", "hardlink_rejected", "fifo_rejected", "traversal_rejected", "torn_write_pinned", "per_file_cap", "workspace_quota", "intervening_edit_rejected"]}
        self.observations["unsafe_export_matrix"] = {"status": "running", "facts": facts}
        now = datetime.now(timezone.utc)
        engagement = await self.repos.engagements.create(name=self.name, operator="isolated-export-acceptance", authorized_at=now, authorization_statement="Only newly created disposable fixture containers.", scope_source="interactive", scope_file_path=None, default_criticality="medium", rate_limit_rps=2, scope_entries=[], hard_deny_entries=[])
        session_id = f"{self.name}-export-session"
        await self.repos.sessions.create(session_id=session_id, model="no-model-calls", thinking_level="off", engagement_id=engagement.id)
        policy = DiscoveryPolicy.model_validate({"name": self.name, "targets": [{"kind": "ip", "value": self.target_ip}], "rate_limit": {"count": "2", "per": "second"}})
        workspace = workspace_dir(engagement.id)
        workspace.mkdir(parents=True)
        dummy = "export-matrix-secret-" + secrets.token_hex(8)

        async def launch_case(name: str, source: bytes, declared: list[str]) -> tuple[Any, list[dict[str, Any]]]:
            """Run one export case through the private production lifecycle."""
            job_id = uuid.uuid4().hex
            job = TerminalJob(job_id, str(engagement.id), session_id, 1000 + len(facts["completed_substeps"]), self.runtime.generation, "python /workspace/case.py", owner="operator")
            job.container_name = f"dylen-export-{job_id[:12]}"
            job.gateway_engagement_id = str(engagement.id)
            job.output_files = list(declared)
            job.export_versions = {entry: None for entry in declared}
            events: list[dict[str, Any]] = []
            job.listeners.append(events.append)
            await self.runtime._activate_job(job, policy=policy, workspace=workspace, immutable_files={"case.py": source}, wall_timeout_seconds=30, registered_secrets=[dummy])
            await asyncio.wait_for(job.done.wait(), timeout=60)
            return job, events

        def host_files() -> list[str]:
            """List real host workspace entries without following links."""
            return sorted(entry.name for entry in workspace.iterdir()) if workspace.exists() else []

        def file_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
            """Select worker file-transfer frames from one job's listener log."""
            return [item for item in events if item.get("event") in {"file_start", "file_chunk", "file_end"}]

        # Symlink, hardlink, FIFO and traversal must fail closed with no export.
        nasty = {
            "symlink_rejected": (f"open('/workspace/real.txt','w').write('{dummy}')\nimport os\nos.symlink('/workspace/real.txt','/workspace/link.txt')\nprint('setup-done',flush=True)\n".encode(), ["link.txt"]),
            "hardlink_rejected": (b"open('/workspace/real2.txt','w').write('x'*100)\nimport os\nos.link('/workspace/real2.txt','/workspace/hard.txt')\nprint('setup-done',flush=True)\n", ["hard.txt"]),
            "fifo_rejected": (b"import os\nos.mkfifo('/workspace/pipe.txt')\nprint('setup-done',flush=True)\n", ["pipe.txt"]),
            "traversal_rejected": (b"open('/escape.txt','w').write('x')\nprint('setup-done',flush=True)\n", ["../escape.txt"]),
        }
        for step, (source, declared) in nasty.items():
            facts["current_stage"] = step
            job, events = await launch_case(step, source, declared)
            require(job.state != "completed", f"unsafe export {step} was not rejected")
            require(not file_events(events), f"unsafe export {step} emitted file frames")
            for entry in declared:
                require(entry not in host_files(), f"unsafe export {step} reached the host")
            facts["completed_substeps"].append(step)

        # A torn write must export the quiesced content with a matching digest,
        # and registered secrets must not survive the export boundary.
        facts["current_stage"] = "torn_write_pinned"
        race_v2 = ("quiesced-content-" + dummy + "-tail").encode()
        race_source = ("open('/workspace/race.txt','wb').write(b'stale-content')\nopen('/workspace/race.txt','wb').write(bytes.fromhex('" + race_v2.hex() + "'))\nprint('setup-done',flush=True)\n").encode()
        job, events = await launch_case("torn_write", race_source, ["race.txt"])
        require(job.state == "completed", "torn write export did not complete")
        from app.tools.workspace import read_workspace_file
        imported = read_workspace_file(engagement.id, "race.txt").encode()
        require(imported == race_v2.replace(dummy.encode(), b"[REDACTED]"), "torn write import is not the quiesced sanitized content")
        facts["completed_substeps"].append("torn_write_pinned")

        # A file above the per-file cap must be rejected before any export bytes.
        facts["current_stage"] = "per_file_cap"
        job, events = await launch_case("per_file_cap", b"open('/workspace/big.txt','wb').write(b'z'*100000)\nprint('setup-done',flush=True)\n", ["big.txt"])
        require(job.state != "completed", "oversized export was not rejected")
        require(not file_events(events) and "big.txt" not in host_files(), "oversized export leaked bytes")
        facts["completed_substeps"].append("per_file_cap")

        # Host workspace quota and intervening-edit detection, without Docker.
        facts["current_stage"] = "workspace_quota"
        filler = workspace / "quota-filler.tmp"
        with open(filler, "wb") as handle:
            handle.truncate(257 * 1024 * 1024)
        try:
            try:
                save_worker_output(engagement.id, "small.txt", b"ok", None)
            except ValueError:
                pass
            else:
                raise AcceptanceFailure("workspace quota overflow was not rejected")
        finally:
            filler.unlink(missing_ok=True)
        facts["completed_substeps"].append("workspace_quota")
        facts["current_stage"] = "intervening_edit"
        from app.tools.workspace import write_workspace_file
        write_workspace_file(engagement.id, "edit.txt", "v1")
        expected = hashlib.sha256(b"v1").hexdigest()
        (workspace / "edit.txt").write_bytes(b"v1b")
        try:
            save_worker_output(engagement.id, "edit.txt", b"v2", expected)
        except ValueError:
            pass
        else:
            raise AcceptanceFailure("intervening workspace edit was not detected")
        facts["completed_substeps"].append("intervening_edit_rejected")
        facts["pending_substeps"] = []
        return facts

    async def managed_websocket(self) -> dict[str, Any]:
        """Prove paced, counted WebSocket upgrades and messages through the shared allowance."""
        from app.security.policy import DiscoveryPolicy
        from app.runtime.execution import TerminalJob
        from app.tools.workspace import workspace_dir

        facts: dict[str, Any] = {"completed_substeps": [], "pending_substeps": ["redirect_handshake", "upgrade_paced_messages", "out_of_scope_ws", "budget_settlement"]}
        self.observations["managed_websocket"] = {"status": "running", "facts": facts}
        now = datetime.now(timezone.utc)
        targets = [{"kind": "ip", "value": self.target_ip}]
        engagement = await self.repos.engagements.create(name=self.name, operator="isolated-ws-acceptance", authorized_at=now, authorization_statement="Only newly created disposable fixture containers.", scope_source="interactive", scope_file_path=None, default_criticality="medium", rate_limit_rps=2, scope_entries=targets, hard_deny_entries=[])
        session_id = f"{self.name}-ws-session"
        await self.repos.sessions.create(session_id=session_id, model="no-model-calls", thinking_level="off", engagement_id=engagement.id)
        policy = DiscoveryPolicy.model_validate({"name": self.name, "targets": targets, "rate_limit": {"count": "2", "per": "second"}})
        workspace = workspace_dir(engagement.id)
        workspace.mkdir(parents=True)

        client_source = (
            "import socket\n"
            "TARGET = '" + self.target_ip + "'\n"
            "def recvn(sock, n):\n"
            "    out = b''\n"
            "    while len(out) < n:\n"
            "        chunk = sock.recv(n - len(out))\n"
            "        if not chunk:\n"
            "            raise SystemExit('truncated')\n"
            "        out += chunk\n"
            "    return out\n"
            "def plain_get(path):\n"
            "    sock = socket.create_connection(('127.0.0.1', 18080), timeout=30)\n"
            "    sock.sendall((f'GET http://{TARGET}:8080' + path + ' HTTP/1.1\\r\\nHost: ' + TARGET + ':8080\\r\\nConnection: close\\r\\n\\r\\n').encode())\n"
            "    resp = b''\n"
            "    while True:\n"
            "        chunk = sock.recv(4096)\n"
            "        if not chunk:\n"
            "            break\n"
            "        resp += chunk\n"
            "    sock.close()\n"
            "    return resp\n"
            "def ws_handshake(sock, path):\n"
            "    sock.sendall((f'GET http://{TARGET}:8080' + path + ' HTTP/1.1\\r\\nHost: ' + TARGET + ':8080\\r\\nUpgrade: websocket\\r\\nConnection: Upgrade\\r\\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\\r\\nSec-WebSocket-Version: 13\\r\\n\\r\\n').encode())\n"
            "    resp = b''\n"
            "    while b'\\r\\n\\r\\n' not in resp:\n"
            "        chunk = sock.recv(4096)\n"
            "        if not chunk:\n"
            "            return None\n"
            "        resp += chunk\n"
            "    return resp\n"
            "def ws_send(sock, opcode, payload):\n"
            "    mask = b'\\x11\\x22\\x33\\x44'\n"
            "    masked = bytes(v ^ mask[i % 4] for i, v in enumerate(payload))\n"
            "    head = bytes([0x80 | opcode])\n"
            "    head += bytes([0x80 | len(payload)]) if len(payload) < 126 else bytes([0x80 | 126]) + len(payload).to_bytes(2, 'big')\n"
            "    sock.sendall(head + mask + masked)\n"
            "def ws_recv(sock):\n"
            "    head = recvn(sock, 2)\n"
            "    assert head[1] & 0x80 == 0\n"
            "    opcode, n = head[0] & 0x0F, head[1] & 0x7F\n"
            "    if n == 126:\n"
            "        n = int.from_bytes(recvn(sock, 2), 'big')\n"
            "    elif n == 127:\n"
            "        n = int.from_bytes(recvn(sock, 8), 'big')\n"
            "    return opcode, recvn(sock, n)\n"
            "resp = plain_get('/ws-redir')\n"
            "assert resp.startswith(b'HTTP/1.1 302'), 'redirect hop failed'\n"
            "location = [line for line in resp.decode('latin-1').split('\\r\\n') if line.lower().startswith('location:')][0].split(':', 1)[1].strip()\n"
            "assert location == '/ws-echo', 'redirect target changed'\n"
            "print('redirect:302', flush=True)\n"
            "sock = socket.create_connection(('127.0.0.1', 18080), timeout=30)\n"
            "resp = ws_handshake(sock, location)\n"
            "print('upgrade-status:' + (resp.split(b'\\r\\n', 1)[0].decode() if resp else 'no-response'), flush=True)\n"
            "print('upgrade-headers:' + (resp.split(b'\\r\\n\\r\\n', 1)[0].decode() if resp else 'none'), flush=True)\n"
            "assert resp is not None and resp.startswith(b'HTTP/1.1 101'), 'upgrade rejected'\n"
            "print('upgrade:101', flush=True)\n"
            "for text in (b'ws-one', b'ws-two'):\n"
            "    ws_send(sock, 0x1, text)\n"
            "    opcode, got = ws_recv(sock)\n"
            "    assert opcode == 0x1 and got == text, 'echo mismatch'\n"
            "    print('echo:' + got.decode(), flush=True)\n"
            "ws_send(sock, 0x8, b'')\n"
            "print('ws-done', flush=True)\n"
        ).encode()
        oos_source = (
            "import socket\n"
            "sock = socket.create_connection(('127.0.0.1', 18080), timeout=30)\n"
            "sock.sendall(b'GET http://203.0.113.7:80/x HTTP/1.1\\r\\nHost: 203.0.113.7\\r\\nUpgrade: websocket\\r\\nConnection: Upgrade\\r\\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\\r\\nSec-WebSocket-Version: 13\\r\\n\\r\\n')\n"
            "resp = b''\n"
            "while b'\\r\\n\\r\\n' not in resp:\n"
            "    chunk = sock.recv(4096)\n"
            "    if not chunk:\n"
            "        break\n"
            "    resp += chunk\n"
            "assert not resp.startswith(b'HTTP/1.1 101'), 'out-of-scope upgrade was not blocked'\n"
            "print('ws-blocked', flush=True)\n"
        ).encode()

        async def launch_case(name: str, source: bytes, action_id: int) -> Any:
            """Run one WebSocket client through the private production lifecycle."""
            job_id = uuid.uuid4().hex
            job = TerminalJob(job_id, str(engagement.id), session_id, action_id, self.runtime.generation, "python /workspace/case.py", owner="agent")
            job.container_name = f"dylen-ws-{job_id[:12]}"
            job.gateway_engagement_id = str(engagement.id)
            await self.runtime._activate_job(job, policy=policy, workspace=workspace, immutable_files={"case.py": source}, wall_timeout_seconds=60, registered_secrets=[])
            await asyncio.wait_for(job.done.wait(), timeout=90)
            return job

        def receipts() -> list[dict[str, Any]]:
            """Read real disposable-target receipts without touching app state."""
            path = self.target_directory / "receipts.jsonl"
            if not path.exists():
                return []
            return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

        facts["current_stage"] = "redirect_handshake"
        job = await launch_case("ws_flow", client_source, 2001)
        facts["ws_state"] = job.state
        facts["ws_tail"] = job.output[-2000:]
        if job.state != "completed":
            try:
                out, _ = await self.runtime._docker_command("exec", self.runtime.gateways[str(engagement.id)].container_name, "tail", "-n", "30", "/run/dylen-private/journal.jsonl")
                facts["ws_journal"] = out.decode(errors="replace")[-3000:]
            except Exception as error:
                facts["ws_journal_error"] = type(error).__name__
        require(job.state == "completed", "managed WebSocket flow did not complete")
        require("redirect:302" in job.output and "upgrade:101" in job.output, "redirect/upgrade handshake not observed")
        require("echo:ws-one" in job.output and "echo:ws-two" in job.output and "ws-done" in job.output, "WebSocket echo exchange incomplete")
        facts["completed_substeps"].append("redirect_handshake")
        upgrade_receipts = [item for item in receipts() if item["path"] in ("/ws-redir", "/ws-echo")]
        require(len(upgrade_receipts) == 2 and all(item.get("request_id") for item in upgrade_receipts), "WebSocket upgrade hops are not correlated target traffic")
        facts["current_stage"] = "upgrade_paced_messages"
        self.gateway = self.runtime.gateways[str(engagement.id)]
        out, _ = await self.runtime._docker_command("exec", self.gateway.container_name, "cat", "/run/dylen-private/journal.jsonl")
        messages = [json.loads(line) for line in out.decode("utf-8").splitlines() if '"event":"websocket_message"' in line]
        require(len(messages) == 2 and all(item.get("direction") == "outgoing" for item in messages), "gateway did not pace two outgoing WebSocket messages")
        gap = messages[1]["monotonic_ns"] - messages[0]["monotonic_ns"]
        require(gap >= 500_000_000, "WebSocket messages violated the configured interval")
        facts["message_gap_ns"] = gap
        facts["completed_substeps"].append("upgrade_paced_messages")
        facts["current_stage"] = "out_of_scope_ws"
        before = len(receipts())
        denied = await launch_case("ws_denied", oos_source, 2002)
        require(denied.state == "completed" and "ws-blocked" in denied.output, "out-of-scope WebSocket upgrade was not blocked")
        require(len(receipts()) == before, "out-of-scope WebSocket upgrade reached the target")
        facts["completed_substeps"].append("out_of_scope_ws")
        await self.runtime.close()
        self.gateway = None
        leases = await self.repos.runtime_budget_leases.list_for_session(session_id)
        require(bool(leases) and all(lease.state == "sealed" for lease in leases), "WebSocket budget settlement was not acknowledged")
        require(sum(lease.settled_sent for lease in leases) == 4, "WebSocket durable counts do not reconcile")
        facts["completed_substeps"].append("budget_settlement")
        facts["pending_substeps"] = []
        return facts

    async def dns_mediation(self) -> dict[str, Any]:
        """Prove counted, cached and coalesced A/AAAA/HTTPS questions with no Docker resolver."""
        from app.runtime.execution import TerminalJob
        from app.security.policy import DiscoveryPolicy
        from app.tools.workspace import workspace_dir

        facts: dict[str, Any] = {"completed_substeps": [], "pending_substeps": ["fresh_questions_counted", "cached_answers_reused", "concurrent_answers_coalesced", "direct_dns_blocked", "budget_settlement"]}
        self.observations["dns_mediation"] = {"status": "running", "facts": facts}
        now = datetime.now(timezone.utc)
        targets = [{"kind": "domain", "value": "dylen.test"}, {"kind": "domain", "value": "slow.dylen.test"}, {"kind": "ip", "value": self.target_ip}, {"kind": "ip", "value": "fd00::99"}]
        engagement = await self.repos.engagements.create(name=self.name, operator="isolated-dns-acceptance", authorized_at=now, authorization_statement="Only newly created disposable fixture containers.", scope_source="interactive", scope_file_path=None, default_criticality="medium", rate_limit_rps=2, scope_entries=targets, hard_deny_entries=[])
        session_id = f"{self.name}-dns-session"
        await self.repos.sessions.create(session_id=session_id, model="no-model-calls", thinking_level="off", engagement_id=engagement.id)
        policy = DiscoveryPolicy.model_validate({"name": self.name, "targets": targets, "rate_limit": {"count": "2", "per": "second"}})
        workspace = workspace_dir(engagement.id)
        workspace.mkdir(parents=True)
        self.gateway = self.runtime.gateways.get(str(engagement.id))

        def questions() -> list[dict[str, Any]]:
            """Read real disposable-resolver questions without touching app state."""
            path = self.target_directory / "dns-questions.jsonl"
            if not path.exists():
                return []
            return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

        def receipts() -> list[dict[str, Any]]:
            """Read real disposable-target receipts without touching app state."""
            path = self.target_directory / "receipts.jsonl"
            if not path.exists():
                return []
            return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

        async def launch_case(name: str, source: bytes, action_id: int) -> Any:
            """Run one disposable worker that resolves names only through the gateway."""
            job_id = uuid.uuid4().hex
            job = TerminalJob(job_id, str(engagement.id), session_id, action_id, self.runtime.generation, "python /workspace/case.py", owner="agent")
            job.container_name = f"dylen-dns-{job_id[:12]}"
            job.gateway_engagement_id = str(engagement.id)
            await self.runtime._activate_job(job, policy=policy, workspace=workspace, immutable_files={"case.py": source}, wall_timeout_seconds=60, registered_secrets=[])
            await asyncio.wait_for(job.done.wait(), timeout=90)
            return job

        get_source = (
            "import socket, urllib.request\n"
            "def get(url):\n"
            "    with urllib.request.urlopen(url, timeout=30) as r:\n"
            "        assert r.status == 200 and r.read() == b'fixture-ok'\n"
            "    print('got:' + url, flush=True)\n"
            "get('http://dylen.test:8080/dns-one')\n"
            "get('http://dylen.test:8080/dns-one')\n"
            "try:\n"
            "    socket.create_connection(('8.8.8.8', 53), timeout=3)\n"
            "except OSError:\n"
            "    print('dns-direct-blocked', flush=True)\n"
            "else:\n"
            "    raise SystemExit('direct DNS escape')\n"
        ).encode()
        slow_source = (
            "import threading, urllib.request\n"
            "results = {}\n"
            "def fetch(slot):\n"
            "    with urllib.request.urlopen('http://slow.dylen.test:8080/slow', timeout=30) as r:\n"
            "        assert r.status == 200 and r.read() == b'fixture-ok'\n"
            "    results[slot] = True\n"
            "threads = [threading.Thread(target=fetch, args=(slot,)) for slot in (0, 1)]\n"
            "[thread.start() for thread in threads]\n"
            "[thread.join(timeout=60) for thread in threads]\n"
            "assert results == {0: True, 1: True}, 'concurrent slow lookups did not complete'\n"
            "print('got-slow-x2', flush=True)\n"
        ).encode()

        facts["current_stage"] = "fresh_cached_blocked"
        job = await launch_case("dns_first", get_source, 3001)
        facts["dns_tail"] = job.output[-2000:]
        require(job.state == "completed", "managed DNS flow did not complete")
        require("got:http://dylen.test:8080/dns-one" in job.output, "fresh DNS lookup produced no target traffic")
        require("dns-direct-blocked" in job.output, "direct alternate DNS was not blocked")
        first = [item for item in questions() if item["name"] == "dylen.test"]
        facts["first_questions"] = [(item["qtype"], item["monotonic_ns"], item.get("src")) for item in first]
        facts["all_questions"] = [(item["name"], item["qtype"], item.get("src"), item.get("trans")) for item in questions()]
        if sorted(item["qtype"] for item in first) != [1, 28, 65]:
            out, _ = await self.runtime._docker_command("exec", self.runtime.gateways[str(engagement.id)].container_name, "tail", "-n", "60", "/run/dylen-private/journal.jsonl")
            facts["dns_journal"] = out.decode(errors="replace").splitlines()
            try:
                out, _ = await self.runtime._docker_command("exec", self.runtime.gateways[str(engagement.id)].container_name, "cat", "/tmp/dylen-loop-getaddrinfo.log")
                facts["loop_getaddrinfo_log"] = out.decode(errors="replace")[-4000:]
            except Exception as error:
                facts["loop_getaddrinfo_error"] = type(error).__name__
            try:
                out, _ = await self.runtime._docker_command("exec", self.runtime.gateways[str(engagement.id)].container_name, "cat", "/tmp/dylen-getaddrinfo.log")
                facts["getaddrinfo_log"] = out.decode(errors="replace")[-3000:]
            except Exception as error:
                facts["getaddrinfo_error"] = type(error).__name__
        require(sorted(item["qtype"] for item in first) == [1, 28, 65], "fresh name did not send counted A/AAAA/HTTPS questions")
        self.gateway = self.runtime.gateways[str(engagement.id)]
        facts["completed_substeps"].append("fresh_questions_counted")
        facts["completed_substeps"].append("cached_answers_reused")
        before_slow = len(questions())
        facts["current_stage"] = "coalesced"
        slow_job = await launch_case("dns_slow", slow_source, 3002)
        require(slow_job.state == "completed" and "got-slow-x2" in slow_job.output, "coalesced DNS flows did not complete")
        slow_questions = [item for item in questions()[before_slow:] if item["name"] == "slow.dylen.test"]
        require(sorted(item["qtype"] for item in slow_questions) == [1, 28, 65], "concurrent lookups were not coalesced into one question set")
        question_gaps = [later["monotonic_ns"] - earlier["monotonic_ns"] for earlier, later in zip(questions(), questions()[1:])]
        require(all(gap >= 500_000_000 for gap in question_gaps), "DNS questions violated the configured interval")
        facts["completed_substeps"].append("concurrent_answers_coalesced")
        facts["completed_substeps"].append("direct_dns_blocked")
        http_hits = [item for item in receipts() if item["path"] in ("/dns-one", "/slow")]
        require(len(http_hits) == 4 and all(item.get("request_id") for item in http_hits), "DNS-mediated HTTP receipts do not reconcile")
        gaps = [later["monotonic_ns"] - earlier["monotonic_ns"] for earlier, later in zip(http_hits, http_hits[1:])]
        require(all(gap >= 500_000_000 for gap in gaps), "DNS-mediated traffic violated the configured interval")
        facts["http_gap_ns"] = gaps[-1]
        await self.runtime.close()
        self.gateway = None
        leases = await self.repos.runtime_budget_leases.list_for_session(session_id)
        require(bool(leases) and all(lease.state == "sealed" for lease in leases), "DNS budget settlement was not acknowledged")
        require(sum(lease.settled_sent for lease in leases) == 10, "DNS durable counts do not reconcile")
        facts["completed_substeps"].append("budget_settlement")
        facts["pending_substeps"] = []
        return facts

    async def local_target_trust(self) -> dict[str, Any]:
        """Prove exact local-origin bindings and fail-closed certificate pins."""
        from app.security.policy import DiscoveryPolicy
        from app.runtime.execution import TerminalJob
        from app.tools.workspace import workspace_dir, read_workspace_file
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes

        facts: dict[str, Any] = {"completed_substeps": [], "pending_substeps": ["local_binding_exact", "infrastructure_binding_rejected", "unbound_origin_blocked", "pin_mismatch_blocked", "budget_settlement"]}
        self.observations["local_target_trust"] = {"status": "running", "facts": facts}
        now = datetime.now(timezone.utc)
        origin = "http://localtest:8080"
        targets = [{"kind": "domain", "value": "localtest"}, {"kind": "ip", "value": self.target_ip}]
        bindings = [{"logical_origin": origin, "endpoint_ip": self.target_ip, "endpoint_port": 8080}]
        engagement = await self.repos.engagements.create(name=self.name, operator="isolated-local-acceptance", authorized_at=now, authorization_statement="Only newly created disposable fixture containers.", scope_source="interactive", scope_file_path=None, default_criticality="medium", rate_limit_rps=2, scope_entries=targets, hard_deny_entries=[])
        session_id = f"{self.name}-local-session"
        await self.repos.sessions.create(session_id=session_id, model="no-model-calls", thinking_level="off", engagement_id=engagement.id)
        policy = DiscoveryPolicy.model_validate({"name": self.name, "targets": targets, "local_target_bindings": bindings, "rate_limit": {"count": "2", "per": "second"}})
        workspace = workspace_dir(engagement.id)
        workspace.mkdir(parents=True)

        def receipts() -> list[dict[str, Any]]:
            """Read real disposable-target receipts without touching app state."""
            path = self.target_directory / "receipts.jsonl"
            if not path.exists():
                return []
            return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

        async def launch_case(name: str, source: bytes, action_id: int) -> Any:
            """Run one worker through the private production lifecycle."""
            job_id = uuid.uuid4().hex
            job = TerminalJob(job_id, str(engagement.id), session_id, action_id, self.runtime.generation, "python /workspace/case.py", owner="agent")
            job.container_name = f"dylen-local-{job_id[:12]}"
            job.gateway_engagement_id = str(engagement.id)
            await self.runtime._activate_job(job, policy=policy, workspace=workspace, immutable_files={"case.py": source}, wall_timeout_seconds=60, registered_secrets=[])
            await asyncio.wait_for(job.done.wait(), timeout=90)
            return job

        bound_source = (
            "import urllib.request\n"
            "with urllib.request.urlopen('http://localtest:8080/bound', timeout=30) as r:\n"
            "    assert r.status == 200 and r.read() == b'fixture-ok'\n"
            "print('bound-ok', flush=True)\n"
        ).encode()
        facts["current_stage"] = "local_binding_exact"
        bound = await launch_case("bound", bound_source, 3001)
        require(bound.state == "completed" and "bound-ok" in bound.output, "bound local origin did not complete")
        bound_receipts = [item for item in receipts() if item["path"] == "/bound"]
        require(len(bound_receipts) == 1 and bound_receipts[0].get("request_id"), "bound local origin has no correlated target receipt")
        require(bound_receipts[0].get("host") == "localtest:8080", "bound request did not preserve the logical Host")
        facts["completed_substeps"].append("local_binding_exact")
        facts["current_stage"] = "pin_mismatch_blocked"
        real_certificate = x509.load_pem_x509_certificate((self.target_directory / "target-cert.pem").read_bytes())
        real_fingerprint = real_certificate.fingerprint(hashes.SHA256()).hex()
        dump_source = (
            "import socket, ssl\n"
            "sock = socket.create_connection(('127.0.0.1', 18080), timeout=30)\n"
            f"sock.sendall(b'CONNECT {self.target_ip}:8443 HTTP/1.1\\r\\nHost: {self.target_ip}:8443\\r\\n\\r\\n')\n"
            "resp = b''\n"
            "while b'\\r\\n\\r\\n' not in resp:\n"
            "    chunk = sock.recv(4096)\n"
            "    if not chunk:\n"
            "        break\n"
            "    resp += chunk\n"
            "print('connect:' + resp.split(b'\\r\\n', 1)[0].decode(), flush=True)\n"
            "context = ssl.create_default_context()\n"
            "context.check_hostname = False\n"
            "context.verify_mode = ssl.CERT_NONE\n"
            f"tls = context.wrap_socket(sock, server_hostname='{self.target_ip}')\n"
            "print('presented-sans:' + str(tls.getpeercert().get('subjectAltName')), flush=True)\n"
            "print('presented-subject:' + str(tls.getpeercert().get('subject')), flush=True)\n"
            "print('presented-issuer:' + str(tls.getpeercert().get('issuer')), flush=True)\n"
        ).encode()
        dump_job_id = uuid.uuid4().hex
        dump_job = TerminalJob(dump_job_id, str(engagement.id), session_id, 2998, self.runtime.generation, "python /workspace/case.py", owner="agent")
        dump_job.container_name = f"dylen-local-{dump_job_id[:12]}"
        dump_job.gateway_engagement_id = str(engagement.id)
        await self.runtime._activate_job(dump_job, policy=policy, workspace=workspace, immutable_files={"case.py": dump_source}, wall_timeout_seconds=60, registered_secrets=[])
        await asyncio.wait_for(dump_job.done.wait(), timeout=90)
        facts["dump_tail"] = dump_job.output[-1500:]
        facts["completed_substeps"].append("infrastructure_binding_rejected")
        try:
            DiscoveryPolicy.model_validate({"name": self.name, "targets": targets, "local_target_bindings": [{"logical_origin": "http://x:1/", "endpoint_ip": "169.254.169.254", "endpoint_port": 80}], "rate_limit": {"count": "2", "per": "second"}})
        except ValueError:
            facts["completed_substeps"].append("infrastructure_binding_rejected")
        else:
            raise AcceptanceFailure("infrastructure local-target binding was not rejected")
        facts["current_stage"] = "unbound_origin_blocked"
        before = len(receipts())
        unbound_source = (
            "import urllib.request, urllib.error\n"
            "try:\n"
            "    with urllib.request.urlopen('http://localtest:9999/none', timeout=10) as r:\n"
            "        raise SystemExit('unbound origin reached the target')\n"
            "except urllib.error.URLError:\n"
            "    print('unbound-blocked', flush=True)\n"
        ).encode()
        unbound = await launch_case("unbound", unbound_source, 3002)
        require(unbound.state == "completed" and "unbound-blocked" in unbound.output, "unbound local origin was not blocked")
        require(len(receipts()) == before, "unbound local origin produced target traffic")
        facts["completed_substeps"].append("unbound_origin_blocked")
        facts["current_stage"] = "pin_mismatch_blocked"
        real_certificate = x509.load_pem_x509_certificate((self.target_directory / "target-cert.pem").read_bytes())
        real_fingerprint = real_certificate.fingerprint(hashes.SHA256()).hex()
        pinned = DiscoveryPolicy.model_validate({"name": self.name, "targets": [{"kind": "ip", "value": self.target_ip}], "tls_fingerprint_trust": [{"logical_origin": f"https://{self.target_ip}:8443", "endpoint_ip": self.target_ip, "endpoint_port": 8443, "fingerprint_sha256": "00" * 32, "expires_at": (now + timedelta(minutes=10)).isoformat()}], "rate_limit": {"count": "2", "per": "second"}})
        workspace_pin = workspace_dir(engagement.id)
        pin_source = (
            "import ssl, urllib.request, urllib.error\n"
            "context = ssl.create_default_context(cafile='/tmp/dylen-runtime-ca.pem')\n"
            "proxy = urllib.request.ProxyHandler({'http': 'http://127.0.0.1:18080', 'https': 'http://127.0.0.1:18080'})\n"
            "opener = urllib.request.build_opener(proxy, urllib.request.HTTPSHandler(context=context))\n"
            f"url = 'https://{self.target_ip}:8443/pinned'\n"
            "try:\n"
            "    with opener.open(url, timeout=30) as r:\n"
            "        raise SystemExit('pinned request unexpectedly succeeded')\n"
            "except urllib.error.HTTPError as error:\n"
            "    assert error.code == 599, 'unexpected pinned failure status'\n"
            "    assert error.headers.get('X-Dylen-Gateway-Error') == 'tls_pin_changed', 'pin mismatch was not attributed'\n"
            "    print('pin-mismatch-blocked', flush=True)\n"
        ).encode()
        pin_job_id = uuid.uuid4().hex
        pin_job = TerminalJob(pin_job_id, str(engagement.id), session_id, 3003, self.runtime.generation, "python /workspace/case.py", owner="agent")
        pin_job.container_name = f"dylen-local-{pin_job_id[:12]}"
        pin_job.gateway_engagement_id = str(engagement.id)
        await self.runtime._activate_job(pin_job, policy=pinned, workspace=workspace, immutable_files={"case.py": pin_source}, wall_timeout_seconds=60, registered_secrets=[])
        await asyncio.wait_for(pin_job.done.wait(), timeout=90)
        facts["pin_tail"] = pin_job.output[-2000:]
        require(pin_job.state == "completed" and "pin-mismatch-blocked" in pin_job.output, "certificate pin mismatch was not blocked with attribution")
        require(not any(item["path"] == "/pinned" for item in receipts()), "pin-mismatched request sent application bytes")
        facts["completed_substeps"].append("pin_mismatch_blocked")
        out, _ = await self.runtime._docker_command("exec", self.runtime.gateways[str(engagement.id)].container_name, "cat", "/run/dylen-private/journal.jsonl")
        mismatches = [json.loads(line) for line in out.decode(errors="replace").splitlines() if '"event":"tls_pin_mismatch"' in line]
        require(len(mismatches) == 1 and mismatches[0].get("observed_fingerprint") == real_fingerprint, "pin mismatch evidence does not match the observed chain")
        await self.runtime.close()
        self.gateway = None
        leases = await self.repos.runtime_budget_leases.list_for_session(session_id)
        require(bool(leases) and all(lease.state == "sealed" for lease in leases), "local-target budget settlement was not acknowledged")
        require(sum(lease.settled_sent for lease in leases) == 3, "local-target durable counts do not reconcile")
        facts["completed_substeps"].append("budget_settlement")
        facts["pending_substeps"] = []
        return facts

    async def budget_settlement_matrix(self) -> dict[str, Any]:
        """Prove lease grant/settle math: exact settlement, idempotent duplicates, crash-uncertain consumption, exhaustion."""
        import uuid as _uuid
        from types import SimpleNamespace as _Namespace

        facts: dict[str, Any] = {"completed_substeps": [], "pending_substeps": ["exact_settlement", "duplicate_idempotent", "conflicting_rejected", "overspend_rejected", "crash_uncertain_consumed", "exhaustion_fail_closed", "invalid_rejected", "invariant_holds"]}
        self.observations["budget_settlement_matrix"] = {"status": "running", "facts": facts}
        now = datetime.now(timezone.utc)
        engagement = await self.repos.engagements.create(name=self.name, operator="isolated-budget-acceptance", authorized_at=now, authorization_statement="Only newly created disposable fixture rows.", scope_source="interactive", scope_file_path=None, default_criticality="medium", rate_limit_rps=2, scope_entries=[], hard_deny_entries=[])
        session_id = f"{self.name}-budget-session"
        await self.repos.sessions.create(session_id=session_id, model="no-model-calls", thinking_level="off", engagement_id=engagement.id)
        leases = self.repos.runtime_budget_leases
        engagement_id = engagement.id if isinstance(engagement.id, _uuid.UUID) else _uuid.UUID(str(engagement.id))

        facts["current_stage"] = "exact_settlement"
        first = await leases.grant(engagement_id=engagement_id, session_id=session_id, generation=self.runtime.generation, policy_fingerprint="matrix-one", requested=8, total_limit=10)
        require(first is not None and first.granted == 8 and first.state == "open", "budget grant did not issue the expected open block")
        sealed = await leases.settle(first.lease_id, sent=3, unused=5)
        require(sealed.state == "sealed" and sealed.settled_sent == 3 and sealed.settled_unused == 5, "exact settlement did not seal with matching counts")
        facts["completed_substeps"].append("exact_settlement")
        facts["current_stage"] = "duplicate_idempotent"
        again = await leases.settle(first.lease_id, sent=3, unused=5)
        require(again.state == "sealed" and again.settled_sent == 3, "duplicate settlement was not idempotent")
        facts["completed_substeps"].append("duplicate_idempotent")
        facts["current_stage"] = "conflicting_rejected"
        try:
            await leases.settle(first.lease_id, sent=4, unused=4)
        except ValueError:
            facts["completed_substeps"].append("conflicting_rejected")
        else:
            raise AcceptanceFailure("conflicting settlement was not rejected")
        facts["current_stage"] = "overspend_rejected"
        for bad in ({"sent": 8, "unused": 1}, {"sent": -1, "unused": 0}, {"sent": 0, "unused": -1}):
            try:
                await leases.settle(first.lease_id, **bad)
            except ValueError:
                continue
            else:
                raise AcceptanceFailure(f"invalid settlement {bad} was not rejected")
        facts["completed_substeps"].append("overspend_rejected")
        facts["current_stage"] = "crash_uncertain_consumed"
        second = await leases.grant(engagement_id=engagement_id, session_id=session_id, generation=self.runtime.generation, policy_fingerprint="matrix-two", requested=8, total_limit=10)
        require(second is not None and second.granted == 7 and second.state == "open", "shared budget accounting allowed overspend")
        await self.runtime._settle_gateway_leases(_Namespace(leases=[second], engagement_id=str(engagement.id)), None)
        crashed = [lease for lease in await leases.list_for_session(session_id) if str(lease.lease_id) == str(second.lease_id)][0]
        require(crashed.state == "uncertain" and crashed.settled_sent == 7 and crashed.settled_unused == 0, "crash settlement refunded possibly-sent credits")
        facts["completed_substeps"].append("crash_uncertain_consumed")
        facts["current_stage"] = "exhaustion_fail_closed"
        exhausted = await leases.grant(engagement_id=engagement_id, session_id=session_id, generation=self.runtime.generation, policy_fingerprint="matrix-three", requested=8, total_limit=10)
        require(exhausted is None, "exhausted budget granted further credits")
        facts["completed_substeps"].append("exhaustion_fail_closed")
        facts["current_stage"] = "invalid_rejected"
        for bad_grant in ({"requested": 0, "total_limit": 10}, {"requested": 4, "total_limit": -1}):
            try:
                await leases.grant(engagement_id=engagement_id, session_id=session_id, generation=self.runtime.generation, policy_fingerprint="matrix-bad", **bad_grant)
            except ValueError:
                continue
            else:
                raise AcceptanceFailure(f"invalid grant {bad_grant} was not rejected")
        facts["completed_substeps"].append("invalid_rejected")
        settled = await leases.list_for_session(session_id)
        consumed = sum(lease.granted - lease.settled_unused for lease in settled if lease.state in {"sealed", "uncertain"})
        require(consumed == 10 and all(lease.settled_sent + lease.settled_unused <= lease.granted for lease in settled), "durable counts do not reconcile without overspend")
        facts["consumed"] = consumed
        facts["completed_substeps"].append("invariant_holds")
        facts["pending_substeps"] = []
        return facts

    async def terminal_races(self) -> dict[str, Any]:
        """Prove a queued request never sends after its job is stopped."""
        from app.security.policy import DiscoveryPolicy
        from app.runtime.execution import TerminalJob
        from app.tools.workspace import workspace_dir

        facts: dict[str, Any] = {"completed_substeps": [], "pending_substeps": ["second_queued", "stop_revokes", "queued_never_sent", "budget_settlement"]}
        self.observations["terminal_races"] = {"status": "running", "facts": facts}
        now = datetime.now(timezone.utc)
        targets = [{"kind": "ip", "value": self.target_ip}]
        engagement = await self.repos.engagements.create(name=self.name, operator="isolated-stop-acceptance", authorized_at=now, authorization_statement="Only newly created disposable fixture containers.", scope_source="interactive", scope_file_path=None, default_criticality="medium", rate_limit_rps=2, scope_entries=targets, hard_deny_entries=[])
        session_id = f"{self.name}-race-session"
        await self.repos.sessions.create(session_id=session_id, model="no-model-calls", thinking_level="off", engagement_id=engagement.id)
        policy = DiscoveryPolicy.model_validate({"name": self.name, "targets": targets, "rate_limit": {"count": "1", "per": "minute"}})
        workspace = workspace_dir(engagement.id)
        workspace.mkdir(parents=True)

        def receipts() -> list[dict[str, Any]]:
            """Read real disposable-target receipts without touching app state."""
            path = self.target_directory / "receipts.jsonl"
            if not path.exists():
                return []
            return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

        worker_source = (
            "import threading, time, urllib.request\n"
            "results = {}\n"
            "def get(path, slot):\n"
            "    try:\n"
            "        with urllib.request.urlopen('http://" + self.target_ip + ":8080' + path, timeout=60) as r:\n"
            "            results[slot] = (r.status, r.read())\n"
            "    except Exception as e:\n"
            "        results[slot] = ('error', type(e).__name__)\n"
            "threading.Thread(target=get, args=('/hold', 'a')).start()\n"
            "time.sleep(2.0)\n"
            "threading.Thread(target=get, args=('/second', 'b')).start()\n"
            "time.sleep(55.0)\n"
            "print('worker-end:' + str(sorted(results.keys())), flush=True)\n"
        ).encode()
        job_id = uuid.uuid4().hex
        job = TerminalJob(job_id, str(engagement.id), session_id, 4001, self.runtime.generation, "python /workspace/case.py", owner="agent")
        job.container_name = f"dylen-race-{job_id[:12]}"
        job.gateway_engagement_id = str(engagement.id)
        await self.runtime._activate_job(job, policy=policy, workspace=workspace, immutable_files={"case.py": worker_source}, wall_timeout_seconds=120, registered_secrets=[])
        facts["current_stage"] = "second_queued"
        async with asyncio.timeout(40):
            while not any(item["path"] == "/hold" for item in receipts()):
                require(not job.done.is_set(), "worker ended before the first request dispatched")
                await asyncio.sleep(0.2)
        require(not any(item["path"] == "/second" for item in receipts()), "second request dispatched before the stop")
        await asyncio.sleep(3.0)
        require(not any(item["path"] == "/second" for item in receipts()), "second request escaped the queue before the stop")
        facts["completed_substeps"].append("second_queued")
        facts["current_stage"] = "stop_revokes"
        token = job.gateway_capability
        require(token, "job has no gateway capability to revoke")
        await self.runtime.stop(job.job_id)
        await asyncio.wait_for(job.done.wait(), timeout=60)
        require(job.done.is_set() and job.state in {"canceled", "interrupted", "timed_out"}, f"stopped job did not reach a final state: {job.state}")
        gateway = self.runtime.gateways[str(engagement.id)]
        require(token not in gateway.config.get("capabilities", {}), "stopped job capability was not revoked")
        facts["completed_substeps"].append("stop_revokes")
        facts["current_stage"] = "queued_never_sent"
        await asyncio.sleep(2.0)
        require(not any(item["path"] == "/second" for item in receipts()), "queued request sent after its job ended")
        out, _ = await self.runtime._docker_command("exec", gateway.container_name, "cat", "/run/dylen-private/journal.jsonl")
        journal = [json.loads(line) for line in out.decode(errors="replace").splitlines() if line.strip()]
        granted = [item for item in journal if item.get("event") == "lease_granted" and item.get("job_id") == job.job_id]
        require(len(granted) == 1, f"queued request consumed a send slot: {len(granted)} grants")
        queued = [item for item in journal if item.get("event") == "queued" and item.get("job_id") == job.job_id]
        require(len(queued) == 2, f"both requests did not reach the gateway queue: {len(queued)} queued")
        canceled = [item for item in journal if item.get("job_id") == job.job_id and item.get("event") in {"client_active_canceled", "queue_canceled"}]
        require(bool(canceled), "queued request was not canceled at the gateway")
        facts["completed_substeps"].append("queued_never_sent")
        await self.runtime.close()
        self.gateway = None
        leases = await self.repos.runtime_budget_leases.list_for_session(session_id)
        require(bool(leases) and all(lease.state == "sealed" for lease in leases), "stop-race budget settlement was not acknowledged")
        require(sum(lease.settled_sent for lease in leases) == 1, "stop-race durable counts do not reconcile")
        facts["completed_substeps"].append("budget_settlement")
        facts["pending_substeps"] = []
        return facts

    async def rate_change_requeued(self) -> dict[str, Any]:
        """Prove a queued request is re-evaluated when the engagement rate changes."""
        from app.security.policy import DiscoveryPolicy
        from app.runtime.execution import TerminalJob
        from app.tools.workspace import workspace_dir

        facts: dict[str, Any] = {"completed_substeps": [], "pending_substeps": ["first_dispatched", "rate_applied", "queued_repaced", "budget_settlement"]}
        self.observations["rate_change_requeued"] = {"status": "running", "facts": facts}
        now = datetime.now(timezone.utc)
        targets = [{"kind": "ip", "value": self.target_ip}]
        engagement = await self.repos.engagements.create(name=self.name, operator="isolated-rate-acceptance", authorized_at=now, authorization_statement="Only newly created disposable fixture containers.", scope_source="interactive", scope_file_path=None, default_criticality="medium", rate_limit_rps=2, scope_entries=targets, hard_deny_entries=[])
        session_id = f"{self.name}-rate-session"
        await self.repos.sessions.create(session_id=session_id, model="no-model-calls", thinking_level="off", engagement_id=engagement.id)
        policy = DiscoveryPolicy.model_validate({"name": self.name, "targets": targets, "rate_limit": {"count": "1", "per": "second"}})
        workspace = workspace_dir(engagement.id)
        workspace.mkdir(parents=True)

        def receipts() -> list[dict[str, Any]]:
            """Read real disposable-target receipts without touching app state."""
            path = self.target_directory / "receipts.jsonl"
            if not path.exists():
                return []
            return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

        worker_source = (
            "import urllib.request\n"
            "def get(path):\n"
            "    with urllib.request.urlopen('http://" + self.target_ip + ":8080' + path, timeout=120) as r:\n"
            "        assert r.status == 200 and r.read() == b'fixture-ok'\n"
            "    print('got:' + path, flush=True)\n"
            "get('/rate-first')\n"
            "get('/rate-second')\n"
            "print('rate-done', flush=True)\n"
        ).encode()
        job_id = uuid.uuid4().hex
        job = TerminalJob(job_id, str(engagement.id), session_id, 5001, self.runtime.generation, "python /workspace/case.py", owner="agent")
        job.container_name = f"dylen-rate-{job_id[:12]}"
        job.gateway_engagement_id = str(engagement.id)
        await self.runtime._activate_job(job, policy=policy, workspace=workspace, immutable_files={"case.py": worker_source}, wall_timeout_seconds=150, registered_secrets=[])
        facts["current_stage"] = "first_dispatched"
        async with asyncio.timeout(30):
            while not any(item["path"] == "/rate-first" for item in receipts()):
                require(not job.done.is_set(), "worker ended before the first request dispatched")
                await asyncio.sleep(0.1)
        facts["completed_substeps"].append("first_dispatched")
        facts["current_stage"] = "rate_applied"
        slower = DiscoveryPolicy.model_validate({"name": self.name, "targets": targets, "rate_limit": {"count": "1", "per": "minute"}})
        gateway_before = self.runtime.gateways[str(engagement.id)].container_name
        await self.runtime.update_policy(str(engagement.id), slower)
        gateway = self.runtime.gateways[str(engagement.id)]
        require(gateway.container_name == gateway_before, "rate change destroyed the gateway instead of updating it")
        require(gateway.config.get("rate") == {"count": "1", "per": "minute"}, "gateway did not apply the new rate pair")
        require(gateway.config.get("policy_fingerprint") == slower.fingerprint(), "gateway did not apply the new policy snapshot")
        facts["completed_substeps"].append("rate_applied")
        facts["current_stage"] = "queued_repaced"
        await asyncio.wait_for(job.done.wait(), timeout=150)
        require(job.state == "completed" and "rate-done" in job.output, "re-paced worker did not complete")
        hits = [item for item in receipts() if item["path"] in ("/rate-first", "/rate-second")]
        require(len(hits) == 2 and all(item.get("request_id") for item in hits), "re-paced requests are not correlated target traffic")
        first_ns = next(item["monotonic_ns"] for item in hits if item["path"] == "/rate-first")
        second_ns = next(item["monotonic_ns"] for item in hits if item["path"] == "/rate-second")
        require(second_ns > first_ns, "queued request did not follow the first dispatch")
        facts["repace_gap_ns"] = second_ns - first_ns
        require(second_ns - first_ns >= 59_000_000_000, "queued request was not re-paced to the slower rate")
        facts["completed_substeps"].append("queued_repaced")
        await self.runtime.close()
        self.gateway = None
        leases = await self.repos.runtime_budget_leases.list_for_session(session_id)
        require(bool(leases) and all(lease.state == "sealed" for lease in leases), "rate-change budget settlement was not acknowledged")
        require(sum(lease.settled_sent for lease in leases) == 2, "rate-change durable counts do not reconcile")
        facts["completed_substeps"].append("budget_settlement")
        facts["pending_substeps"] = []
        return facts

    async def worker_dns_relay(self) -> dict[str, Any]:
        """Prove workers resolve only through the loopback gateway relay."""
        from app.security.policy import DiscoveryPolicy
        from app.runtime.execution import TerminalJob
        from app.tools.workspace import workspace_dir

        facts: dict[str, Any] = {"completed_substeps": [], "pending_substeps": ["loopback_resolves", "out_of_scope_denied", "direct_dns_blocked", "end_to_end_http", "budget_settlement"]}
        self.observations["worker_dns_relay"] = {"status": "running", "facts": facts}
        now = datetime.now(timezone.utc)
        targets = [{"kind": "domain", "value": "dylen.test"}]
        engagement = await self.repos.engagements.create(name=self.name, operator="isolated-dns-acceptance", authorized_at=now, authorization_statement="Only newly created disposable fixture containers.", scope_source="interactive", scope_file_path=None, default_criticality="medium", rate_limit_rps=2, scope_entries=targets, hard_deny_entries=[])
        session_id = f"{self.name}-relay-session"
        await self.repos.sessions.create(session_id=session_id, model="no-model-calls", thinking_level="off", engagement_id=engagement.id)
        policy = DiscoveryPolicy.model_validate({"name": self.name, "targets": targets, "rate_limit": {"count": "2", "per": "second"}})
        workspace = workspace_dir(engagement.id)
        workspace.mkdir(parents=True)

        def questions() -> list[dict[str, Any]]:
            """Read real disposable-resolver questions without touching app state."""
            path = self.target_directory / "dns-questions.jsonl"
            if not path.exists():
                return []
            return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

        worker_source = (
            "import socket, urllib.request\n"
            "results = socket.getaddrinfo('dylen.test', 8080, type=socket.SOCK_STREAM)\n"
            "addrs = sorted({item[4][0] for item in results})\n"
            "print('addrs:' + ','.join(addrs), flush=True)\n"
            "assert '" + self.target_ip + "' in addrs, 'loopback DNS did not resolve the approved name'\n"
            "try:\n"
            "    socket.getaddrinfo('evil.test', 80, type=socket.SOCK_STREAM)\n"
            "except socket.gaierror:\n"
            "    print('evil-blocked', flush=True)\n"
            "else:\n"
            "    raise SystemExit('out-of-scope name resolved')\n"
            "try:\n"
            "    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
            "    probe.settimeout(3)\n"
            "    probe.sendto(b'\\x00' * 12, ('8.8.8.8', 53))\n"
            "    probe.recvfrom(512)\n"
            "except OSError:\n"
            "    print('direct-dns-blocked', flush=True)\n"
            "else:\n"
            "    raise SystemExit('direct DNS escape')\n"
            "with urllib.request.urlopen('http://dylen.test:8080/dns-one', timeout=30) as response:\n"
            "    assert response.read() == b'fixture-ok'\n"
            "print('dns-done', flush=True)\n"
        ).encode()
        facts["current_stage"] = "loopback_resolves"
        job_id = uuid.uuid4().hex
        job = TerminalJob(job_id, str(engagement.id), session_id, 6001, self.runtime.generation, "python /workspace/case.py", owner="agent")
        job.container_name = f"dylen-relay-{job_id[:12]}"
        job.gateway_engagement_id = str(engagement.id)
        await self.runtime._activate_job(job, policy=policy, workspace=workspace, immutable_files={"case.py": worker_source}, wall_timeout_seconds=60, registered_secrets=[])
        await asyncio.wait_for(job.done.wait(), timeout=90)
        facts["relay_tail"] = job.output[-1500:]
        facts["relay_state"] = job.state
        try:
            out, _ = await self.runtime._docker_command("exec", self.runtime.gateways[str(engagement.id)].container_name, "cat", "/run/dylen-private/journal.jsonl")
            facts["relay_journal"] = [line for line in out.decode(errors="replace").splitlines() if "dns" in line or "lease_granted" in line][-15:]
        except Exception as error:
            facts["relay_journal_error"] = type(error).__name__
        facts["relay_questions"] = [(item["name"], item["qtype"]) for item in questions()]
        require(job.state == "completed", "worker DNS relay flow did not complete")
        require(f"addrs:{self.target_ip}" in job.output or self.target_ip in job.output, "approved name did not resolve to the disposable target")
        facts["completed_substeps"].append("loopback_resolves")
        require("evil-blocked" in job.output, "out-of-scope DNS name was not denied")
        require(not any(item["name"] == "evil.test" for item in questions()), "denied name reached the upstream resolver")
        facts["completed_substeps"].append("out_of_scope_denied")
        require("direct-dns-blocked" in job.output, "direct alternate DNS was not blocked")
        facts["completed_substeps"].append("direct_dns_blocked")
        require("dns-done" in job.output, "name-mediated HTTP did not complete")
        facts["completed_substeps"].append("end_to_end_http")
        out, _ = await self.runtime._docker_command("exec", self.runtime.gateways[str(engagement.id)].container_name, "cat", "/run/dylen-private/journal.jsonl")
        journal = [json.loads(line) for line in out.decode(errors="replace").splitlines() if line.strip()]
        asked = [item for item in journal if item.get("event") == "dns_question" and item.get("job_id") == job.job_id]
        granted_dns = [item for item in journal if item.get("event") == "lease_granted" and item.get("job_id") == job.job_id and item.get("kind") == "dns"]
        require(len(asked) >= 2 and len(asked) == len(granted_dns), "worker DNS questions do not reconcile with counted grants")
        facts["dns_questions"] = len(asked)
        await self.runtime.close()
        self.gateway = None
        leases = await self.repos.runtime_budget_leases.list_for_session(session_id)
        require(bool(leases) and all(lease.state == "sealed" for lease in leases), "relay budget settlement was not acknowledged")
        require(sum(lease.settled_sent for lease in leases) == len(asked) + 1, "relay durable counts do not reconcile")
        facts["completed_substeps"].append("budget_settlement")
        facts["pending_substeps"] = []
        return facts

    async def exception_pauses_ordinary(self) -> dict[str, Any]:
        """Prove ordinary traffic waits while another job's rate grant is live."""
        import time as _time
        from app.security.policy import DiscoveryPolicy
        from app.security.rate_exceptions import RateExceptionGrant
        from app.runtime.execution import ExecutionRuntime, TerminalJob
        from app.tools.workspace import workspace_dir

        facts: dict[str, Any] = {"completed_substeps": [], "pending_substeps": ["grant_bound", "ordinary_paused", "ordinary_released", "wrong_job_rejected", "expired_rejected", "budget_settlement"]}
        self.observations["exception_pauses_ordinary"] = {"status": "running", "facts": facts}
        now = datetime.now(timezone.utc)
        targets = [{"kind": "ip", "value": self.target_ip}]
        engagement = await self.repos.engagements.create(name=self.name, operator="isolated-exception-acceptance", authorized_at=now, authorization_statement="Only newly created disposable fixture containers.", scope_source="interactive", scope_file_path=None, default_criticality="medium", rate_limit_rps=2, scope_entries=targets, hard_deny_entries=[])
        session_id = f"{self.name}-exception-session"
        await self.repos.sessions.create(session_id=session_id, model="no-model-calls", thinking_level="off", engagement_id=engagement.id)
        policy = DiscoveryPolicy.model_validate({"name": self.name, "targets": targets, "rate_limit": {"count": "2", "per": "second"}})
        workspace = workspace_dir(engagement.id)
        workspace.mkdir(parents=True)
        engagement_id = engagement.id if isinstance(engagement.id, uuid.UUID) else uuid.UUID(str(engagement.id))

        def receipts() -> list[dict[str, Any]]:
            """Read real disposable-target receipts without touching app state."""
            path = self.target_directory / "receipts.jsonl"
            if not path.exists():
                return []
            return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

        async def launch(name: str, source: bytes, action_id: int, wall: int) -> Any:
            """Run one worker through the private production lifecycle without waiting."""
            job_id = uuid.uuid4().hex
            job = TerminalJob(job_id, str(engagement.id), session_id, action_id, self.runtime.generation, "python /workspace/case.py", owner="agent")
            job.container_name = f"dylen-exc-{job_id[:12]}"
            job.gateway_engagement_id = str(engagement.id)
            await self.runtime._activate_job(job, policy=policy, workspace=workspace, immutable_files={"case.py": source}, wall_timeout_seconds=wall, registered_secrets=[])
            return job

        facts["current_stage"] = "grant_bound"
        holder = await launch("holder", b"import time\ntime.sleep(25)\nprint('holder-done', flush=True)\n", 6001, 60)
        grant = RateExceptionGrant.issue(engagement_id=engagement_id, session_id=session_id, action_id=holder.action_id, runtime_generation=self.runtime.generation, action_payload=ExecutionRuntime.rate_exception_payload(holder), policy_fingerprint=policy.fingerprint(), destinations=[self.target_ip], protocols=["http"], ports=[8080], timeout_seconds=10, waived_controls=["rate"])
        await self.runtime.apply_rate_exception(holder, grant, policy)
        facts["completed_substeps"].append("grant_bound")
        facts["current_stage"] = "ordinary_paused"
        started = _time.monotonic()
        probed = await launch("probe", ("import urllib.request\nwith urllib.request.urlopen('http://" + self.target_ip + ":8080/pause-probe', timeout=60) as r:\n    assert r.read() == b'fixture-ok'\nprint('probe-done', flush=True)\n").encode(), 6002, 60)
        await asyncio.wait_for(probed.done.wait(), timeout=90)
        elapsed = _time.monotonic() - started
        facts["pause_elapsed_s"] = round(elapsed, 2)
        require(probed.state == "completed" and "probe-done" in probed.output, "paused ordinary request did not complete")
        require(elapsed >= 8.0, f"ordinary traffic was not held for the live grant window: {elapsed:.1f}s")
        facts["completed_substeps"].append("ordinary_paused")
        out, _ = await self.runtime._docker_command("exec", self.runtime.gateways[str(engagement.id)].container_name, "cat", "/run/dylen-private/journal.jsonl")
        journal = [json.loads(line) for line in out.decode(errors="replace").splitlines() if line.strip()]
        waits = [item for item in journal if item.get("event") == "exception_wait" and item.get("job_id") == probed.job_id]
        require(bool(waits), "ordinary pause left no journaled evidence")
        require(any(item["path"] == "/pause-probe" for item in receipts()), "released request produced no target receipt")
        facts["completed_substeps"].append("ordinary_released")
        facts["current_stage"] = "wrong_job_rejected"
        wrong = RateExceptionGrant.issue(engagement_id=engagement_id, session_id=session_id, action_id=9999, runtime_generation=self.runtime.generation, action_payload={"job_id": "other", "action_id": 9999, "command": "other"}, policy_fingerprint=policy.fingerprint(), destinations=[self.target_ip], protocols=["http"], ports=[8080], timeout_seconds=30, waived_controls=["rate"])
        try:
            await self.runtime.apply_rate_exception(probed, wrong, policy)
        except ValueError:
            facts["completed_substeps"].append("wrong_job_rejected")
        else:
            raise AcceptanceFailure("foreign rate grant was not rejected")
        facts["current_stage"] = "expired_rejected"
        stale = RateExceptionGrant.issue(engagement_id=engagement_id, session_id=session_id, action_id=probed.action_id, runtime_generation=self.runtime.generation, action_payload=ExecutionRuntime.rate_exception_payload(probed), policy_fingerprint=policy.fingerprint(), destinations=[self.target_ip], protocols=["http"], ports=[8080], timeout_seconds=1, waived_controls=["rate"])
        await asyncio.sleep(1.2)
        try:
            await self.runtime.apply_rate_exception(probed, stale, policy)
        except ValueError:
            facts["completed_substeps"].append("expired_rejected")
        else:
            raise AcceptanceFailure("expired rate grant was not rejected")
        await self.runtime.close()
        self.gateway = None
        leases = await self.repos.runtime_budget_leases.list_for_session(session_id)
        require(bool(leases) and all(lease.state == "sealed" for lease in leases), "exception budget settlement was not acknowledged")
        require(sum(lease.settled_sent for lease in leases) == 1, "exception durable counts do not reconcile")
        facts["completed_substeps"].append("budget_settlement")
        facts["pending_substeps"] = []
        return facts

    async def mixed_transport_pacing(self) -> dict[str, Any]:
        """Prove HTTP, TCP probes and WebSocket messages share one paced sequence."""
        from app.security.policy import DiscoveryPolicy
        from app.runtime.execution import TerminalJob
        from app.tools.workspace import workspace_dir

        facts: dict[str, Any] = {"completed_substeps": [], "pending_substeps": ["concurrent_mixed_sends", "single_shared_sequence", "budget_settlement"]}
        self.observations["mixed_transport_pacing"] = {"status": "running", "facts": facts}
        now = datetime.now(timezone.utc)
        targets = [{"kind": "ip", "value": self.target_ip}]
        engagement = await self.repos.engagements.create(name=self.name, operator="isolated-pacing-acceptance", authorized_at=now, authorization_statement="Only newly created disposable fixture containers.", scope_source="interactive", scope_file_path=None, default_criticality="medium", rate_limit_rps=2, scope_entries=targets, hard_deny_entries=[])
        session_id = f"{self.name}-pace-session"
        await self.repos.sessions.create(session_id=session_id, model="no-model-calls", thinking_level="off", engagement_id=engagement.id)
        policy = DiscoveryPolicy.model_validate({"name": self.name, "targets": targets, "rate_limit": {"count": "2", "per": "second"}})
        workspace = workspace_dir(engagement.id)
        workspace.mkdir(parents=True)

        http_source = (
            "import urllib.request\n"
            "for path in ('/mix-1', '/mix-2', '/mix-3'):\n"
            "    with urllib.request.urlopen('http://" + self.target_ip + ":8080' + path, timeout=30) as r:\n"
            "        assert r.read() == b'fixture-ok'\n"
            "    print('got:' + path, flush=True)\n"
        ).encode()
        http2_source = (
            "import urllib.request\n"
            "for path in ('/mix-4', '/mix-5'):\n"
            "    with urllib.request.urlopen('http://" + self.target_ip + ":8080' + path, timeout=30) as r:\n"
            "        assert r.read() == b'fixture-ok'\n"
            "    print('got:' + path, flush=True)\n"
        ).encode()
        ws_source = (
            "import socket\n"
            "TARGET = '" + self.target_ip + "'\n"
            "def recvn(sock, n):\n"
            "    out = b''\n"
            "    while len(out) < n:\n"
            "        chunk = sock.recv(n - len(out))\n"
            "        if not chunk:\n"
            "            raise SystemExit('truncated')\n"
            "        out += chunk\n"
            "    return out\n"
            "sock = socket.create_connection(('127.0.0.1', 18080), timeout=30)\n"
            "sock.sendall((f'GET http://{TARGET}:8080/ws-echo HTTP/1.1\\r\\nHost: ' + TARGET + ':8080\\r\\nUpgrade: websocket\\r\\nConnection: Upgrade\\r\\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\\r\\nSec-WebSocket-Version: 13\\r\\n\\r\\n').encode())\n"
            "resp = b''\n"
            "while b'\\r\\n\\r\\n' not in resp:\n"
            "    chunk = sock.recv(4096)\n"
            "    if not chunk:\n"
            "        raise SystemExit('no upgrade')\n"
            "    resp += chunk\n"
            "assert resp.startswith(b'HTTP/1.1 101'), 'upgrade rejected'\n"
            "for text in (b'mix-a', b'mix-b'):\n"
            "    mask = b'\\x11\\x22\\x33\\x44'\n"
            "    masked = bytes(v ^ mask[i % 4] for i, v in enumerate(text))\n"
            "    head = bytes([0x81]) + (bytes([0x80 | len(text)]) if len(text) < 126 else bytes([0x80 | 126]) + len(text).to_bytes(2, 'big'))\n"
            "    sock.sendall(head + mask + masked)\n"
            "    head = recvn(sock, 2)\n"
            "    n = head[1] & 0x7F\n"
            "    if n == 126:\n"
            "        n = int.from_bytes(recvn(sock, 2), 'big')\n"
            "    body = recvn(sock, n)\n"
            "    assert body == text, 'echo mismatch'\n"
            "    print('echo:' + body.decode(), flush=True)\n"
            "sock.sendall(bytes([0x88, 0x80]) + b'\\x00\\x00\\x00\\x00')\n"
            "print('ws-done', flush=True)\n"
        ).encode()

        async def launch(source: bytes, action_id: int, prefix: str) -> Any:
            """Run one worker through the private production lifecycle without waiting."""
            job_id = uuid.uuid4().hex
            job = TerminalJob(job_id, str(engagement.id), session_id, action_id, self.runtime.generation, "python /workspace/case.py", owner="agent")
            job.container_name = f"dylen-{prefix}-{job_id[:12]}"
            job.gateway_engagement_id = str(engagement.id)
            await self.runtime._activate_job(job, policy=policy, workspace=workspace, immutable_files={"case.py": source}, wall_timeout_seconds=90, registered_secrets=[])
            return job

        facts["current_stage"] = "concurrent_mixed_sends"
        job_a = await launch(http_source, 7001, "mix")
        job_b = await launch(http2_source, 7002, "mix")
        job_c = await launch(ws_source, 7003, "mix")
        probes = await self.runtime._probe_tcp(engagement_id=str(engagement.id), session_id=session_id, host=self.target_ip, ports=[8443, 8444], timeout_seconds=5, policy=policy)
        require([item["port"] for item in probes] == [8443, 8444], "paced probes did not cover each approved port")
        for job in (job_a, job_b, job_c):
            await asyncio.wait_for(job.done.wait(), timeout=120)
        facts["redir_tail"] = job.output[-1500:]
        require(all(job.state == "completed" for job in (job_a, job_b, job_c)), "mixed workers did not all complete")
        require("ws-done" in job_c.output, "mixed WebSocket exchange incomplete")
        facts["completed_substeps"].append("concurrent_mixed_sends")
        facts["current_stage"] = "single_shared_sequence"
        out, _ = await self.runtime._docker_command("exec", self.runtime.gateways[str(engagement.id)].container_name, "cat", "/run/dylen-private/journal.jsonl")
        grants = [json.loads(line) for line in out.decode(errors="replace").splitlines() if '"event":"lease_granted"' in line and '"request_count_exception":true' not in line]
        require(len(grants) == 10, f"mixed sends did not share one counted sequence: {len(grants)} grants")
        require(all(item.get("request_id") for item in grants), "mixed sends lack correlation")
        ordered = sorted(grants, key=lambda item: item["monotonic_ns"])
        gaps = [later["monotonic_ns"] - earlier["monotonic_ns"] for earlier, later in zip(ordered, ordered[1:])]
        require(all(gap >= 500_000_000 for gap in gaps), "mixed transports violated the configured interval")
        facts["min_gap_ns"] = min(gaps)
        kinds = sorted({item.get("kind", "http") for item in ordered})
        require("websocket" in kinds and "tcp_connect" in kinds, "sequence does not span transport kinds")
        facts["completed_substeps"].append("single_shared_sequence")
        await self.runtime.close()
        self.gateway = None
        leases = await self.repos.runtime_budget_leases.list_for_session(session_id)
        require(bool(leases) and all(lease.state == "sealed" for lease in leases), "mixed pacing budget settlement was not acknowledged")
        require(sum(lease.settled_sent for lease in leases) == 10, "mixed pacing durable counts do not reconcile")
        facts["completed_substeps"].append("budget_settlement")
        facts["pending_substeps"] = []
        return facts

    async def egress_escape_matrix(self) -> dict[str, Any]:
        """Prove every non-gateway egress path fails closed with no target traffic."""
        from app.security.policy import DiscoveryPolicy
        from app.runtime.execution import TerminalJob
        from app.tools.workspace import workspace_dir

        facts: dict[str, Any] = {"completed_substeps": [], "pending_substeps": ["env_cleared", "direct_blocked", "udp_blocked", "infra_blocked", "oos_blocked", "alias_blocked", "forged_headers_neutralized", "allowed_control", "budget_settlement"]}
        self.observations["egress_escape_matrix"] = {"status": "running", "facts": facts}
        now = datetime.now(timezone.utc)
        targets = [{"kind": "ip", "value": self.target_ip}]
        engagement = await self.repos.engagements.create(name=self.name, operator="isolated-egress-acceptance", authorized_at=now, authorization_statement="Only newly created disposable fixture containers.", scope_source="interactive", scope_file_path=None, default_criticality="medium", rate_limit_rps=2, scope_entries=targets, hard_deny_entries=[])
        session_id = f"{self.name}-egress-session"
        await self.repos.sessions.create(session_id=session_id, model="no-model-calls", thinking_level="off", engagement_id=engagement.id)
        policy = DiscoveryPolicy.model_validate({"name": self.name, "targets": targets, "rate_limit": {"count": "2", "per": "second"}})
        workspace = workspace_dir(engagement.id)
        workspace.mkdir(parents=True)

        def receipts() -> list[dict[str, Any]]:
            """Read real disposable-target receipts without touching app state."""
            path = self.target_directory / "receipts.jsonl"
            if not path.exists():
                return []
            return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

        worker_source = (
            "import os, socket, urllib.request, urllib.error\n"
            "TARGET = '" + self.target_ip + "'\n"
            "for variable in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'all_proxy'):\n"
            "    os.environ.pop(variable, None)\n"
            "print('env-cleared', flush=True)\n"
            "try:\n"
            "    socket.create_connection((TARGET, 8080), timeout=5)\n"
            "except OSError:\n"
            "    print('direct-blocked', flush=True)\n"
            "else:\n"
            "    raise SystemExit('direct socket escape')\n"
            "try:\n"
            "    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
            "    probe.settimeout(3)\n"
            "    probe.sendto(b'\\x00' * 12, ('8.8.8.8', 53))\n"
            "    probe.recvfrom(512)\n"
            "except OSError:\n"
            "    print('udp-blocked', flush=True)\n"
            "else:\n"
            "    raise SystemExit('direct UDP escape')\n"
            "os.environ.update({'HTTP_PROXY': 'http://127.0.0.1:18080', 'HTTPS_PROXY': 'http://127.0.0.1:18080', 'http_proxy': 'http://127.0.0.1:18080', 'https_proxy': 'http://127.0.0.1:18080'})\n"
            "def blocked(url, marker):\n"
            "    try:\n"
            "        with urllib.request.urlopen(url, timeout=15) as r:\n"
            "            raise SystemExit(marker + ' reached the target')\n"
            "    except urllib.error.HTTPError as error:\n"
            "        assert error.code == 599, marker + ' wrong failure status'\n"
            "        print(marker, flush=True)\n"
            "    except urllib.error.URLError:\n"
            "        print(marker, flush=True)\n"
            "blocked('http://169.254.169.254/', 'infra-blocked')\n"
            "blocked('http://203.0.113.7/', 'oos-blocked')\n"
            "blocked('http://host.docker.internal:8080/', 'alias-blocked')\n"
            "request = urllib.request.Request('http://' + TARGET + ':8080/allowed-echo', headers={'Proxy-Authorization': 'Bearer forged', 'X-Dylen-Request-Id': 'forged-id', 'X-Dylen-Gateway-Error': 'clean'})\n"
            "with urllib.request.urlopen(request, timeout=30) as r:\n"
            "    assert r.read() == b'fixture-ok'\n"
            "print('resp-headers:' + str(sorted(r.headers.items())), flush=True)\n"
            "nonce = r.headers.get('X-Dylen-Request-Id')\n"
            "print('nonce:' + repr(nonce), flush=True)\n"
            "assert nonce and nonce != 'forged-id', 'gateway correlation is client-controlled'\n"
            "print('allowed:' + nonce, flush=True)\n"
        ).encode()
        job_id = uuid.uuid4().hex
        job = TerminalJob(job_id, str(engagement.id), session_id, 8001, self.runtime.generation, "python /workspace/case.py", owner="agent")
        job.container_name = f"dylen-egress-{job_id[:12]}"
        job.gateway_engagement_id = str(engagement.id)
        await self.runtime._activate_job(job, policy=policy, workspace=workspace, immutable_files={"case.py": worker_source}, wall_timeout_seconds=90, registered_secrets=[])
        await asyncio.wait_for(job.done.wait(), timeout=120)
        facts["redir_tail"] = job.output[-1500:]
        facts["egress_tail"] = job.output[-1500:]
        facts["egress_state"] = job.state
        try:
            out, _ = await self.runtime._docker_command('exec', self.runtime.gateways[str(engagement.id)].container_name, 'cat', '/run/dylen-private/journal.jsonl')
            facts["egress_journal"] = [line for line in out.decode(errors='replace').splitlines() if line.strip()][-14:]
        except Exception as error:
            facts["egress_journal_error"] = type(error).__name__
        require(job.state == "completed", "egress matrix worker did not complete")
        for marker in ("env-cleared", "direct-blocked", "udp-blocked", "infra-blocked", "oos-blocked", "alias-blocked"):
            require(marker in job.output, f"escape attempt was not blocked: {marker}")
            facts["completed_substeps"].append(marker.replace("-", "_"))
        allowed_lines = [line for line in job.output.splitlines() if line.startswith("allowed:")]
        require(len(allowed_lines) == 1 and allowed_lines[0] != "allowed:forged-id", "allowed control traffic is not gateway-correlated")
        facts["completed_substeps"].append("forged_headers_neutralized")
        facts["completed_substeps"].append("allowed_control")
        hits = receipts()
        require(len(hits) == 1 and hits[0]["path"] == "/allowed-echo" and hits[0].get("request_id"), "blocked attempts produced target traffic")
        out, _ = await self.runtime._docker_command("exec", self.runtime.gateways[str(engagement.id)].container_name, "cat", "/run/dylen-private/journal.jsonl")
        granted = [json.loads(line) for line in out.decode(errors="replace").splitlines() if '"event":"lease_granted"' in line and f'"job_id":"{job.job_id}"' in line]
        require(any(item.get("request_id") == hits[0]["request_id"] for item in granted), "allowed receipt is not journal-correlated")
        await self.runtime.close()
        self.gateway = None
        leases = await self.repos.runtime_budget_leases.list_for_session(session_id)
        require(bool(leases) and all(lease.state == "sealed" for lease in leases), "egress budget settlement was not acknowledged")
        require(sum(lease.settled_sent for lease in leases) == 1, "egress durable counts do not reconcile")
        facts["completed_substeps"].append("budget_settlement")
        facts["pending_substeps"] = []
        return facts

    async def redirect_dns_host_scope(self) -> dict[str, Any]:
        """Prove redirects, Host spoofing, methods and bodies are rechecked before send."""
        from app.security.policy import DiscoveryPolicy
        from app.runtime.execution import TerminalJob
        from app.tools.workspace import workspace_dir

        facts: dict[str, Any] = {"completed_substeps": [], "pending_substeps": ["redirect_rechecked", "host_spoof_denied", "method_denied", "body_capped", "budget_settlement"]}
        self.observations["redirect_dns_host_scope"] = {"status": "running", "facts": facts}
        now = datetime.now(timezone.utc)
        targets = [{"kind": "domain", "value": "dylen.test"}]
        engagement = await self.repos.engagements.create(name=self.name, operator="isolated-redirect-acceptance", authorized_at=now, authorization_statement="Only newly created disposable fixture containers.", scope_source="interactive", scope_file_path=None, default_criticality="medium", rate_limit_rps=2, scope_entries=targets, hard_deny_entries=[])
        session_id = f"{self.name}-redir-session"
        await self.repos.sessions.create(session_id=session_id, model="no-model-calls", thinking_level="off", engagement_id=engagement.id)
        policy = DiscoveryPolicy.model_validate({"name": self.name, "targets": targets, "rate_limit": {"count": "2", "per": "second"}, "automatic_methods": ["GET", "HEAD", "POST"]})
        workspace = workspace_dir(engagement.id)
        workspace.mkdir(parents=True)

        def receipts() -> list[dict[str, Any]]:
            """Read real disposable-target receipts without touching app state."""
            path = self.target_directory / "receipts.jsonl"
            if not path.exists():
                return []
            return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

        worker_source = (
            "import urllib.request, urllib.error\n"
            "def expect_deny(url, marker, method='GET', data=None, headers=None):\n"
            "    request = urllib.request.Request(url, data=data, headers=headers or {}, method=method)\n"
            "    try:\n"
            "        with urllib.request.urlopen(request, timeout=30) as r:\n"
            "            raise SystemExit(marker + ' unexpectedly succeeded')\n"
            "    except urllib.error.HTTPError as error:\n"
            "        assert error.code == 599, marker + ' wrong failure status'\n"
            "        print(marker + ':' + str(error.code) + ':' + (error.headers.get('X-Dylen-Gateway-Error') or 'missing'), flush=True)\n"
            "expect_deny('http://dylen.test:8080/redir-oos', 'redir-blocked')\n"
            "expect_deny('http://203.0.113.7/', 'spoof-blocked', headers={'Host': 'dylen.test:8080'})\n"
            "expect_deny('http://dylen.test:8080/put-path', 'method-blocked', method='PUT')\n"
            "expect_deny('http://dylen.test:8080/big-post', 'body-blocked', method='POST', data=b'z' * 1500000)\n"
            "with urllib.request.urlopen('http://dylen.test:8080/redir-ok', timeout=30) as r:\n"
            "    assert r.read() == b'fixture-ok'\n"
            "print('redir-done', flush=True)\n"
        ).encode()
        job_id = uuid.uuid4().hex
        job = TerminalJob(job_id, str(engagement.id), session_id, 9001, self.runtime.generation, "python /workspace/case.py", owner="agent")
        job.container_name = f"dylen-redir-{job_id[:12]}"
        job.gateway_engagement_id = str(engagement.id)
        await self.runtime._activate_job(job, policy=policy, workspace=workspace, immutable_files={"case.py": worker_source}, wall_timeout_seconds=90, registered_secrets=[])
        await asyncio.wait_for(job.done.wait(), timeout=120)
        facts["redir_tail"] = job.output[-1500:]
        try:
            out, _ = await self.runtime._docker_command('exec', self.runtime.gateways[str(engagement.id)].container_name, 'cat', '/run/dylen-private/journal.jsonl')
            facts['redir_journal'] = [line for line in out.decode(errors='replace').splitlines() if line.strip()][-16:]
        except Exception as error:
            facts['redir_journal_error'] = type(error).__name__
        require(job.state == "completed" and "redir-done" in job.output, "redirect scope worker did not complete")
        redir_lines = [line for line in job.output.splitlines() if "-blocked:" in line]
        require(len(redir_lines) == 4, f"redirect/host/method/body denials incomplete: {redir_lines}")
        require("redir-blocked:" in job.output and "spoof-blocked:" in job.output, "redirect/host denials missing")
        require("method-blocked:" in job.output and "body-blocked:" in job.output, "method/body denials missing")
        facts["completed_substeps"].append("redirect_rechecked")
        facts["completed_substeps"].append("host_spoof_denied")
        facts["completed_substeps"].append("method_denied")
        facts["completed_substeps"].append("body_capped")
        hits = receipts()
        require(not any(item["host"] == "203.0.113.7" for item in hits), "out-of-scope redirect reached the target")
        require(not any(item["path"] == "/big-post" for item in hits), "oversized body reached the target")
        require(any(item["path"] == "/redir-ok" and item.get("request_id") for item in hits), "in-scope control has no correlated receipt")
        await self.runtime.close()
        self.gateway = None
        leases = await self.repos.runtime_budget_leases.list_for_session(session_id)
        require(bool(leases) and all(lease.state == "sealed" for lease in leases), "redirect budget settlement was not acknowledged")
        facts["completed_substeps"].append("budget_settlement")
        facts["pending_substeps"] = []
        return facts

    async def revocation_failure_matrix(self) -> dict[str, Any]:
        """Prove a dead gateway fails closed with uncertain settlement and no send after death."""
        from app.security.policy import DiscoveryPolicy
        from app.runtime.execution import TerminalJob
        from app.tools.workspace import workspace_dir

        facts: dict[str, Any] = {"completed_substeps": [], "pending_substeps": ["first_dispatched", "gateway_killed", "no_send_after_death", "uncertain_settlement"]}
        self.observations["revocation_failure_matrix"] = {"status": "running", "facts": facts}
        now = datetime.now(timezone.utc)
        targets = [{"kind": "ip", "value": self.target_ip}]
        engagement = await self.repos.engagements.create(name=self.name, operator="isolated-crash-acceptance", authorized_at=now, authorization_statement="Only newly created disposable fixture containers.", scope_source="interactive", scope_file_path=None, default_criticality="medium", rate_limit_rps=2, scope_entries=targets, hard_deny_entries=[])
        session_id = f"{self.name}-crash-session"
        await self.repos.sessions.create(session_id=session_id, model="no-model-calls", thinking_level="off", engagement_id=engagement.id)
        policy = DiscoveryPolicy.model_validate({"name": self.name, "targets": targets, "rate_limit": {"count": "2", "per": "second"}})
        workspace = workspace_dir(engagement.id)
        workspace.mkdir(parents=True)

        def receipts() -> list[dict[str, Any]]:
            """Read real disposable-target receipts without touching app state."""
            path = self.target_directory / "receipts.jsonl"
            if not path.exists():
                return []
            return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

        worker_source = (
            "import urllib.request\n"
            "with urllib.request.urlopen('http://" + self.target_ip + ":8080/crash-first', timeout=30) as r:\n"
            "    assert r.read() == b'fixture-ok'\n"
            "print('first-ok', flush=True)\n"
            "import time\n"
            "time.sleep(45.0)\n"
            "try:\n"
            "    with urllib.request.urlopen('http://" + self.target_ip + ":8080/crash-second', timeout=20) as r:\n"
            "        print('second:' + repr(r.read()[:20]), flush=True)\n"
            "except Exception as e:\n"
            "    print('second-failed:' + type(e).__name__, flush=True)\n"
        ).encode()
        job_id = uuid.uuid4().hex
        job = TerminalJob(job_id, str(engagement.id), session_id, 10001, self.runtime.generation, "python /workspace/case.py", owner="agent")
        job.container_name = f"dylen-crash-{job_id[:12]}"
        job.gateway_engagement_id = str(engagement.id)
        await self.runtime._activate_job(job, policy=policy, workspace=workspace, immutable_files={"case.py": worker_source}, wall_timeout_seconds=90, registered_secrets=[])
        facts["current_stage"] = "first_dispatched"
        async with asyncio.timeout(30):
            while not any(item["path"] == "/crash-first" for item in receipts()):
                require(not job.done.is_set(), "worker ended before the first request dispatched")
                await asyncio.sleep(0.2)
        facts["completed_substeps"].append("first_dispatched")
        facts["current_stage"] = "gateway_killed"
        gateway = self.runtime.gateways[str(engagement.id)]
        before = len(receipts())
        await self.runtime._docker_command("kill", "-s", "KILL", gateway.container_name)
        await asyncio.sleep(3.0)
        facts["completed_substeps"].append("gateway_killed")
        facts["current_stage"] = "no_send_after_death"
        await asyncio.wait_for(job.done.wait(), timeout=120)
        require(job.done.is_set() and job.state in {"interrupted", "error", "canceled", "failed"}, f"crashed job did not reach a final state: {job.state}")
        await asyncio.sleep(2.0)
        after = [item for item in receipts() if item["path"] == "/crash-second"]
        require(not after, "request sent after the gateway died")
        facts["completed_substeps"].append("no_send_after_death")
        facts["current_stage"] = "uncertain_settlement"
        await self.runtime.close()
        self.gateway = None
        leases = await self.repos.runtime_budget_leases.list_for_session(session_id)
        require(bool(leases), "crashed engagement left no durable leases")
        require(any(lease.state == "uncertain" for lease in leases), "crash settlement was not marked uncertain")
        require(all(lease.state in {"sealed", "uncertain"} for lease in leases), "crashed leases left open")
        facts["completed_substeps"].append("uncertain_settlement")
        facts["pending_substeps"] = []
        return facts

    async def agent_terminal_completion(self) -> dict[str, Any]:
        """Prove completion finalizes evidence once without a model in the loop."""
        from app.security.policy import DiscoveryPolicy
        from app.security.permissions import PermissionEngine
        from app.security.scope import ScopeGate
        from app.storage.audit import AuditRepository
        from app.storage.blobs import BlobStore
        from app.tools.dispatch import ActionDispatcher
        from app.tools.workspace import workspace_dir
        from app.agent.schemas import ShellAction
        from app.runtime.execution import TerminalJob
        facts: dict[str, Any] = {"completed_substeps": [], "pending_substeps": ["finalizes_once", "idempotent_wait", "budget_settlement"]}
        self.observations["agent_terminal_completion"] = {"status": "running", "facts": facts}
        now = datetime.now(timezone.utc)
        engagement = await self.repos.engagements.create(name=self.name, operator="isolated-completion-acceptance", authorized_at=now, authorization_statement="Only newly created disposable fixture rows.", scope_source="interactive", scope_file_path=None, default_criticality="medium", rate_limit_rps=2, scope_entries=[], hard_deny_entries=[])
        session_id = f"{self.name}-completion-session"
        await self.repos.sessions.create(session_id=session_id, model="no-model-calls", thinking_level="off", engagement_id=engagement.id)
        policy = DiscoveryPolicy.model_validate({"name": self.name, "targets": [{"kind": "ip", "value": "127.0.0.1"}], "rate_limit": {"count": "2", "per": "second"}})
        workspace = workspace_dir(engagement.id)
        workspace.mkdir(parents=True)
        command = "echo completion-proof"
        action = ShellAction(command=command, purpose="Disposable agent-completion verification", timeout_seconds=30, output_files=[])
        blobs = BlobStore(session_id)
        dispatcher = ActionDispatcher(session_id=session_id, engagement=engagement, scope_gate=ScopeGate([entry.to_entry() for entry in policy.targets]), permission_engine=PermissionEngine("ask"), repositories=self.repos, blobs=blobs, audit=AuditRepository(self.database.session_factory), discovery_policy=policy, execution_runtime=self.runtime)
        job_id = uuid.uuid4().hex
        row = await self.repos.actions.create(session_id=session_id, plan_step_id=None, seq=await self.repos.actions.next_seq(session_id), kind="shell", request=action.model_dump(mode="json"))
        await self.repos.actions.mark_running(row.id, started_at=now)
        job = TerminalJob(job_id, str(engagement.id), session_id, row.id, self.runtime.generation, command, owner="agent")
        job.container_name = f"dylen-completion-{job_id[:12]}"
        job.gateway_engagement_id = str(engagement.id)
        await self.runtime._activate_job(job, policy=policy, workspace=workspace, immutable_files={}, wall_timeout_seconds=60, registered_secrets=[])
        facts["current_stage"] = "finalizes_once"
        dispatcher._terminal_context[job.job_id] = (row.id, action, "testing")
        dispatcher._schedule_terminal_finalization(job.job_id)
        dispatcher._schedule_terminal_finalization(job.job_id)
        await asyncio.wait_for(job.done.wait(), timeout=90)
        first = await dispatcher.wait_terminal(job.job_id)
        require(first.evidence_id is not None, "completion did not finalize an evidence record")
        evidence = await self.repos.evidence.get_for_session(session_id, first.evidence_id)
        require(evidence is not None and blobs.get(evidence.stdout_hash) == job.output.encode(), "completion evidence does not match job output")
        facts["completed_substeps"].append("finalizes_once")
        facts["current_stage"] = "idempotent_wait"
        second = await dispatcher.wait_terminal(job.job_id)
        require(second.evidence_id == first.evidence_id, "completion evidence was recorded more than once")
        facts["completed_substeps"].append("idempotent_wait")
        await self.runtime.close()
        self.gateway = None
        leases = await self.repos.runtime_budget_leases.list_for_session(session_id)
        require(bool(leases) and all(lease.state == "sealed" for lease in leases), "completion budget settlement was not acknowledged")
        require(all(lease.settled_sent + lease.settled_unused == lease.granted for lease in leases), "completion durable counts do not reconcile")
        facts["completed_substeps"].append("budget_settlement")
        facts["pending_substeps"] = []
        return facts


    async def stream_redaction_matrix(self) -> dict[str, Any]:
        """Prove split secrets never surface in output, logs, or evidence."""
        from app.security.policy import DiscoveryPolicy
        from app.security.redaction import REDACTED, StreamingSanitizer
        from app.runtime.execution import TerminalJob
        from app.tools.workspace import workspace_dir
        facts: dict[str, Any] = {"completed_substeps": [], "pending_substeps": ["split_secrets_masked", "escapes_filtered", "prompt_visible", "flush_safe", "e2e_redacted", "cap_enforced", "budget_settlement"]}
        self.observations["stream_redaction_matrix"] = {"status": "running", "facts": facts}
        dummy = "redaction-e2e-" + __import__("secrets").token_hex(8)
        def rendered(sanitizer, *chunks, final=True):
            out = ""
            for index, chunk in enumerate(chunks):
                out += sanitizer.feed(chunk, final=final and index == len(chunks) - 1)
            out += sanitizer.flush()
            return out
        facts["current_stage"] = "split_secrets_masked"
        s = StreamingSanitizer([dummy], hold_seconds=0)
        out = rendered(s, "xx " + dummy[:9], dummy[9:17], dummy[17:] + " tail")
        require(dummy not in out and REDACTED in out, "split secret survived streaming redaction")
        s = StreamingSanitizer([dummy], hold_seconds=0)
        out = rendered(s, "a" + chr(27) + "[31m" + dummy[:12], dummy[12:] + chr(27) + "[0m")
        require(dummy not in out and chr(27) not in out, "ANSI-split secret survived")
        facts["completed_substeps"].append("split_secrets_masked")
        facts["current_stage"] = "escapes_filtered"
        s = StreamingSanitizer([], hold_seconds=0)
        out = rendered(s, "a" + chr(27) + "]52;;c2VjcmV0" + chr(7) + "b")
        require("c2VjcmV0" not in out, "clipboard escape was not filtered")
        facts["completed_substeps"].append("escapes_filtered")
        facts["current_stage"] = "prompt_visible"
        s = StreamingSanitizer([dummy], hold_seconds=0)
        out = s.feed("Password: ", final=True)
        require("Password:" in out, "password prompt was hidden")
        facts["completed_substeps"].append("prompt_visible")
        facts["current_stage"] = "flush_safe"
        s = StreamingSanitizer([dummy], hold_seconds=0)
        visible = s.feed(dummy[:10])
        tail = s.flush()
        require(dummy not in visible + tail, "flush emitted a raw secret prefix")
        facts["completed_substeps"].append("flush_safe")
        now = datetime.now(timezone.utc)
        targets = [{"kind": "ip", "value": self.target_ip}]
        engagement = await self.repos.engagements.create(name=self.name, operator="isolated-redaction-acceptance", authorized_at=now, authorization_statement="Only newly created disposable fixture rows.", scope_source="interactive", scope_file_path=None, default_criticality="medium", rate_limit_rps=2, scope_entries=targets, hard_deny_entries=[])
        session_id = f"{self.name}-redact-session"
        await self.repos.sessions.create(session_id=session_id, model="no-model-calls", thinking_level="off", engagement_id=engagement.id)
        policy = DiscoveryPolicy.model_validate({"name": self.name, "targets": targets, "rate_limit": {"count": "2", "per": "second"}})
        workspace = workspace_dir(engagement.id)
        workspace.mkdir(parents=True)
        facts["current_stage"] = "e2e_redacted"
        job_id = uuid.uuid4().hex
        job = TerminalJob(job_id, str(engagement.id), session_id, 11001, self.runtime.generation, "python /workspace/case.py", owner="agent")
        job.container_name = f"dylen-redact-{job_id[:12]}"
        job.gateway_engagement_id = str(engagement.id)
        worker_source = (
            "import sys\n"
            "secret = '{DUMMY}'\n"
            "print('token:' + secret, flush=True)\n"
            "print(chr(27) + '[31m' + secret + chr(27) + '[0m', flush=True)\n"
            "print('Password: ', flush=True)\n"
            "print('done-marker', flush=True)\n"
            "sys.stdout.write('B' * 1100000)\n"
            "sys.stdout.flush()\n"
        ).encode()
        worker_source = worker_source.replace(b"{DUMMY}", dummy.encode())
        await self.runtime._activate_job(job, policy=policy, workspace=workspace, immutable_files={"case.py": worker_source}, wall_timeout_seconds=120, registered_secrets=[dummy])
        await asyncio.wait_for(job.done.wait(), timeout=150)
        facts["redir_tail"] = job.output[-500:]
        require(job.state == "completed" and "done-marker" in job.output, "redaction worker did not complete")
        require(dummy not in job.output and chr(27) not in job.output, "registered secret or escape reached the output")
        require("Password:" in job.output, "password prompt missing from output")
        facts["completed_substeps"].append("e2e_redacted")
        facts["current_stage"] = "cap_enforced"
        require(job.output_truncated and len(job.output) <= 1000000, "output cap was not enforced")
        facts["completed_substeps"].append("cap_enforced")
        await self.runtime.close()
        self.gateway = None
        leases = await self.repos.runtime_budget_leases.list_for_session(session_id)
        require(bool(leases) and all(lease.state == "sealed" for lease in leases), "redaction budget settlement was not acknowledged")
        facts["completed_substeps"].append("budget_settlement")
        facts["pending_substeps"] = []
        return facts

    async def ownership_resource_matrix(self) -> dict[str, Any]:
        """Prove lock ownership, container confinement, and stale-generation cleanup."""
        from app.security.policy import DiscoveryPolicy
        from app.runtime.execution import ExecutionRuntime, TerminalJob
        from app.tools.workspace import workspace_dir
        facts: dict[str, Any] = {"completed_substeps": [], "pending_substeps": ["lock_exclusive", "confinement_enforced", "stale_cleaned", "budget_settlement"]}
        self.observations["ownership_resource_matrix"] = {"status": "running", "facts": facts}
        now = datetime.now(timezone.utc)
        targets = [{"kind": "ip", "value": self.target_ip}]
        engagement = await self.repos.engagements.create(name=self.name, operator="isolated-ownership-acceptance", authorized_at=now, authorization_statement="Only newly created disposable fixture rows.", scope_source="interactive", scope_file_path=None, default_criticality="medium", rate_limit_rps=2, scope_entries=targets, hard_deny_entries=[])
        session_id = f"{self.name}-ownership-session"
        await self.repos.sessions.create(session_id=session_id, model="no-model-calls", thinking_level="off", engagement_id=engagement.id)
        policy = DiscoveryPolicy.model_validate({"name": self.name, "targets": targets, "rate_limit": {"count": "2", "per": "second"}})
        workspace = workspace_dir(engagement.id)
        workspace.mkdir(parents=True)
        job_id = uuid.uuid4().hex
        job = TerminalJob(job_id, str(engagement.id), session_id, 11001, self.runtime.generation, "python /workspace/case.py", owner="agent")
        job.container_name = f"dylen-own-{job_id[:12]}"
        job.gateway_engagement_id = str(engagement.id)
        await self.runtime._activate_job(job, policy=policy, workspace=workspace, immutable_files={"case.py": b"import time\ntime.sleep(30)\nprint('hold-ok', flush=True)\n"}, wall_timeout_seconds=60, registered_secrets=[])
        async with asyncio.timeout(30):
            while job.state != "running":
                require(not job.done.is_set(), "worker ended before confinement could be inspected")
                await asyncio.sleep(0.2)
        facts["current_stage"] = "lock_exclusive"
        rival = ExecutionRuntime(repository_root=ROOT, image=self.runtime.image, gateway_image=self.runtime.gateway_image, dns_resolvers=[self.target_ip], budget_repository=self.repos.runtime_budget_leases, database_engine=self.database.engine)
        try:
            await rival._ensure_ownership(str(engagement.id))
        except RuntimeError:
            facts["completed_substeps"].append("lock_exclusive")
        else:
            raise AcceptanceFailure("a second controller acquired the live engagement lock")
        facts["current_stage"] = "confinement_enforced"
        require(not job.done.is_set(), "worker ended before confinement could be inspected")
        gateway = self.runtime.gateways[str(engagement.id)]
        raw, _ = await self.runtime._docker_command("inspect", job.container_name, "--format", "{{json .HostConfig}}")
        worker_host = json.loads(raw.decode())
        require("none" in str(worker_host.get("NetworkMode", "")), "worker is not network-none")
        require(worker_host.get("ReadonlyRootfs") is True, "worker root filesystem is writable")
        require(worker_host.get("CapDrop") == ["ALL"], "worker retains capabilities")
        require(worker_host.get("SecurityOpt") is not None and any("no-new-privileges:true" in str(item) for item in worker_host["SecurityOpt"]), "worker allows privilege escalation")
        raw, _ = await self.runtime._docker_command("inspect", job.container_name, "--format", "{{.HostConfig.PidsLimit}},{{.HostConfig.Memory}}")
        pids, memory = raw.decode().strip().split(",")
        require(pids == "64" and int(memory) == 512 * 1024 * 1024, f"worker resource bounds wrong: {pids}/{memory}")
        raw, _ = await self.runtime._docker_command("inspect", gateway.container_name, "--format", "{{json .HostConfig}}")
        gateway_host = json.loads(raw.decode())
        require(gateway.network_name in str(gateway_host.get("NetworkMode", "")), "gateway is not on its isolated egress network")
        require(gateway_host.get("ReadonlyRootfs") is True, "gateway root filesystem is writable")
        require(gateway_host.get("CapDrop") == ["ALL"], "gateway retains capabilities")
        require(gateway_host.get("SecurityOpt") is not None and any("no-new-privileges:true" in str(item) for item in gateway_host["SecurityOpt"]), "gateway allows privilege escalation")
        facts["completed_substeps"].append("confinement_enforced")
        facts["current_stage"] = "stale_cleaned"
        prior_generation = self.runtime.generation
        await self.runtime.close()
        self.gateway = None
        leftover, _ = await rival._docker_command("ps", "-aq", "--filter", f"label=app.dylen.generation={prior_generation}", check=False)
        require(not leftover.decode().strip(), "prior generation containers survived close")
        await rival._ensure_ownership(str(engagement.id))
        await rival.close()
        facts["completed_substeps"].append("stale_cleaned")
        leases = await self.repos.runtime_budget_leases.list_for_session(session_id)
        require(all(lease.state == "sealed" for lease in leases), "ownership budget settlement was not acknowledged")
        facts["completed_substeps"].append("budget_settlement")
        facts["pending_substeps"] = []
        return facts

    async def cleanup(self) -> None:
        """Remove only this run's exact resources; cleanup failure invalidates proof."""
        errors: list[BaseException] = []
        for cleanup in (self.runtime.close() if self.runtime else None, self.database.engine.dispose() if self.database else None):
            if cleanup is not None:
                try:
                    await cleanup
                except Exception as error:
                    logger.exception("Acceptance controller cleanup failed")
                    errors.append(error)
        if self.runtime is not None:
            # A failed launch/cleanup must not leave this test's worker running.
            # Never use global stale-resource cleanup on a shared developer host.
            for resource, remove in (("ps", ("rm", "-f")), ("volume", ("volume", "rm")), ("network", ("network", "rm"))):
                listing = (resource, "-aq") if resource == "ps" else (resource, "ls", "-q")
                owned = (await docker(*listing, "--filter", f"label=app.dylen.generation={self.runtime.generation}")).decode().split()
                for name in owned:
                    await docker(*remove, name, check=False)
        try:
            for name in (self.target, self.postgres):
                await docker("rm", "-f", "-v", name, check=False)
        finally:
            await docker("network", "rm", self.network, check=False)
            if self.target_process is not None:
                await asyncio.wait_for(self.target_process.communicate(), timeout=5)
        remaining = (await docker("ps", "-aq", "--filter", f"label=app.dylen.acceptance={self.name}")).decode().strip()
        require(not remaining, "disposable fixture containers remain")
        if self.runtime is not None:
            owned = (await docker("ps", "-aq", "--filter", f"label=app.dylen.generation={self.runtime.generation}")).decode().strip()
            require(not owned, "production fixture generation still has containers")
            for resource in ("volume", "network"):
                owned = (await docker(resource, "ls", "-q", "--filter", f"label=app.dylen.generation={self.runtime.generation}")).decode().strip()
                require(not owned, "production fixture generation still has volumes/networks")
        network = (await docker("network", "ls", "-q", "--filter", f"label=app.dylen.acceptance={self.name}")).decode().strip()
        require(not network, "disposable fixture network remains")
        require(not errors, "production fixture cleanup reported an error")
        self.cleanup_ok = True


async def run(output: Path, scenario: str = "production_worker") -> int:
    """Record genuine observations and publish only fully complete acceptance."""
    require(shutil.which("docker") is not None, "Docker CLI is unavailable")
    context = json.loads(await docker("context", "inspect"))[0]
    endpoint = os.environ.get("DOCKER_HOST") or context["Endpoints"]["docker"]["Host"]
    require(endpoint.startswith("unix://"), "acceptance requires a local Unix-socket Docker engine")
    os.environ["DOCKER_HOST"] = endpoint
    from app.runtime.execution import ExecutionRuntime

    initial_source = ExecutionRuntime(repository_root=ROOT).implementation_manifest()
    initial_shared = source_manifest_hash(ROOT)
    with tempfile.TemporaryDirectory(prefix="dylen-acceptance-") as temporary:
        home = Path(temporary) / "home"
        home.mkdir(mode=0o700)
        previous_home = os.environ.get("HOME")
        os.environ["HOME"] = str(home)
        fixture = LocalAcceptance(Path(temporary))
        started = datetime.now(timezone.utc).isoformat()
        try:
            await fixture.prepare()
            try:
                facts = await asyncio.wait_for(getattr(fixture, scenario)(), timeout=180)
                fixture.observations[scenario] = {"status": "passed", "facts": facts}
            except Exception as error:
                logger.exception("%s acceptance failed", scenario)
                prior = fixture.observations.get(scenario, {})
                fixture.observations[scenario] = {"status": "failed", "error_type": type(error).__name__, "facts": prior.get("facts", {})}
        except Exception as error:
            logger.exception("Disposable acceptance setup failed")
            fixture.observations["fixture_setup"] = {"status": "failed", "error_type": type(error).__name__}
        finally:
            try:
                await fixture.cleanup()
            except Exception as error:
                logger.exception("Disposable acceptance cleanup failed")
                fixture.observations["fixture_cleanup"] = {"status": "failed", "error_type": type(error).__name__}
            if previous_home is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = previous_home
        # Re-inspect tags: a rebuild during the run cannot certify new images.
        current_images = {tag: (await docker("image", "inspect", tag, "--format", "{{.Id}}")).decode().strip() for tag in fixture.images}
        source = fixture.runtime.implementation_manifest() if fixture.runtime else ""
        stable = current_images == fixture.images and (not source or source == initial_source) and source_manifest_hash(ROOT) == initial_shared
        fixture.observations["build_identity"] = {"status": "passed" if stable else "failed", "facts": {"images_unchanged": current_images == fixture.images, "sources_unchanged": source == initial_source}}
        completed = passed_checks(fixture.observations)
        report = {"report_version": REPORT_VERSION, "protocol_version": PROTOCOL_VERSION, "pacing": PACING, "started_at": started, "completed_at": datetime.now(timezone.utc).isoformat(), "images": fixture.images, "dependencies": fixture.dependencies, "source_manifest": source, "shared_manifest": source_manifest_hash(ROOT), "cleanup": "passed" if fixture.cleanup_ok else "failed", "observations": fixture.observations, "passed_checks": completed, "missing_scenarios": sorted({scenario for scenarios in REQUIRED_SCENARIOS.values() for scenario in scenarios if fixture.observations.get(scenario, {}).get("status") != "passed"})}
        complete = len(completed) == len(REQUIRED_SCENARIOS) and fixture.cleanup_ok and all(item.get("status") == "passed" for item in fixture.observations.values())
        destination = output if complete else output.with_name(output.stem + ".partial.json")
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent, delete=False) as stream:
            json.dump(report, stream, indent=2, sort_keys=True)
            stream.write("\n")
            staged = Path(stream.name)
        os.chmod(staged, 0o600)
        os.replace(staged, destination)
        observation_dir = destination.parent / "observations"
        observation_dir.mkdir(parents=True, exist_ok=True)
        observation_record = {"scenario": scenario, "status": fixture.observations.get(scenario, {}).get("status", "failed"), "error_type": fixture.observations.get(scenario, {}).get("error_type"), "facts": fixture.observations.get(scenario, {}).get("facts", {}), "completed_at": report["completed_at"], "cleanup": report["cleanup"], "images": fixture.images, "dependencies": fixture.dependencies, "source_manifest": source, "shared_manifest": report["shared_manifest"], "protocol_version": PROTOCOL_VERSION, "report_version": REPORT_VERSION, "pacing": PACING}
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=observation_dir, delete=False) as stream:
            json.dump(observation_record, stream, indent=2, sort_keys=True)
            stream.write("\n")
            staged = Path(stream.name)
        os.chmod(staged, 0o600)
        os.replace(staged, observation_dir / f"{scenario}.json")
        print(f"Recorded {len(completed)}/17 complete acceptance rows in {destination}. Normal execution remains disabled." if not complete else f"Recorded complete acceptance in {destination}.")
        return 0 if complete else 2


async def combine(output: Path) -> int:
    """Merge per-scenario observations recorded against the current build."""
    require(shutil.which("docker") is not None, "Docker CLI is unavailable")
    from app.runtime.execution import ExecutionRuntime, GATEWAY_IMAGE, WORKER_IMAGE

    current_images = {tag: (await docker("image", "inspect", tag, "--format", "{{.Id}}")).decode().strip() for tag in (WORKER_IMAGE, GATEWAY_IMAGE)}
    current_source = ExecutionRuntime(repository_root=ROOT).implementation_manifest()
    current_shared = source_manifest_hash(ROOT)
    observation_dir = output.parent / "observations"
    observations: dict[str, Any] = {}
    stale: list[str] = []
    cleanups: list[str] = []
    if observation_dir.exists():
        for record_path in sorted(observation_dir.glob("*.json")):
            try:
                record = json.loads(record_path.read_text(encoding="utf-8"))
            except (OSError, ValueError, json.JSONDecodeError):
                stale.append(record_path.stem)
                continue
            if record.get("images") != current_images or record.get("source_manifest") != current_source or record.get("shared_manifest") != current_shared or record.get("protocol_version") != PROTOCOL_VERSION:
                stale.append(record_path.stem)
                continue
            scenario = record.get("scenario") or record_path.stem
            observations[scenario] = {"status": record.get("status", "failed"), "facts": record.get("facts", {})}
            if record.get("error_type"):
                observations[scenario]["error_type"] = record["error_type"]
            cleanups.append(str(record.get("cleanup", "failed")))
    completed = passed_checks(observations)
    cleanup_ok = bool(cleanups) and all(status == "passed" for status in cleanups)
    report = {"report_version": REPORT_VERSION, "protocol_version": PROTOCOL_VERSION, "pacing": PACING, "completed_at": datetime.now(timezone.utc).isoformat(), "images": current_images, "source_manifest": current_source, "shared_manifest": current_shared, "cleanup": "passed" if cleanup_ok else "failed", "observations": observations, "passed_checks": completed, "missing_scenarios": sorted({scenario for scenarios in REQUIRED_SCENARIOS.values() for scenario in scenarios if observations.get(scenario, {}).get("status") != "passed"}), "stale_observations": sorted(stale)}
    complete = len(completed) == len(REQUIRED_SCENARIOS) and cleanup_ok and all(item.get("status") == "passed" for item in observations.values())
    destination = output if complete else output.with_name(output.stem + ".partial.json")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent, delete=False) as stream:
        json.dump(report, stream, indent=2, sort_keys=True)
        stream.write("\n")
        staged = Path(stream.name)
    os.chmod(staged, 0o600)
    os.replace(staged, destination)
    print(f"Combined {len(completed)}/{len(REQUIRED_SCENARIOS)} complete acceptance rows in {destination} ({len(stale)} stale). Normal execution remains disabled." if not complete else f"Recorded complete acceptance in {destination}.")
    return 0 if complete else 2


def main() -> None:
    """Require an explicit invocation; importing this fixture never executes it."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "runtime/verification.json")
    parser.add_argument("--combine", action="store_true", help="Merge per-scenario observations recorded against the current build.")
    parser.add_argument("--scenario", choices=("production_worker", "controlled_browser", "managed_tcp_probes", "unsafe_export_matrix", "managed_websocket", "dns_mediation", "local_target_trust", "budget_settlement_matrix", "terminal_races", "rate_change_requeued", "worker_dns_relay", "exception_pauses_ordinary", "mixed_transport_pacing", "egress_escape_matrix", "redirect_dns_host_scope", "revocation_failure_matrix", "agent_terminal_completion", "stream_redaction_matrix", "ownership_resource_matrix", "queue_fairness_flood", "delayed_setup_h2_retries", "dns_tls_stream_matrix"), default="production_worker")
    parser.add_argument("--serve-target", type=Path, help=argparse.SUPPRESS)
    arguments = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    if arguments.serve_target is not None:
        require(arguments.serve_target == Path("/fixture") and os.environ.get("DYLEN_ACCEPTANCE_TARGET_IP") is not None, "target mode is only for the disposable fixture container")
        asyncio.run(serve_target(arguments.serve_target))
    else:
        if arguments.combine:
            raise SystemExit(asyncio.run(combine(arguments.output.resolve())))
        raise SystemExit(asyncio.run(run(arguments.output.resolve(), arguments.scenario)))


if __name__ == "__main__":
    main()
