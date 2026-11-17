"""Disposable Item 1 gateway proof; never points at a real target."""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import json
import ssl
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from typing import Any
from urllib.parse import parse_qs, urlsplit


async def run_gateway_fixture() -> None:
    """Bootstrap the production service with an explicit disposable target policy."""
    from app.runtime.control_stdio import decode_message, encode_message
    from app.runtime.protocol import PROTOCOL_VERSION, source_manifest_hash

    auth = "fixture-management-" + "d" * 64
    config = {
        "protocol_version": PROTOCOL_VERSION,
        "source_manifest": source_manifest_hash(Path("/opt/dylen")),
        "policy_fingerprint": "disposable-gateway-check",
        "rate": {"count": "5", "per": "second"},
        "resolvers": [],
        "budget": {"limit": 100},
        "scope": {
            "targets": [{"kind": "ip", "value": "172.31.0.10"}],
            "excluded": [], "overrides": [], "dynamic_denied_ips": ["172.31.0.20"],
            "automatic_methods": ["GET"], "review_paths": [], "max_request_body_bytes": 65536,
        },
        "capabilities": {
            letter * 64: {"job_id": job, "expires_unix": time.time() + 120}
            for letter, job in (("a", "job-a"), ("b", "job-b"), ("c", "job-cancel"))
        },
    }
    process = await asyncio.create_subprocess_exec(sys.executable, "-m", "app.runtime.gateway_service", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
    try:
        process.stdin.write(encode_message({"type": "bootstrap", "auth": auth, "bridge_secret": Path("/run/secrets/bridge").read_text().strip(), "config": config}))
        await process.stdin.drain()
        reply = decode_message(await asyncio.wait_for(process.stdout.readline(), timeout=20))
        if reply.get("event") != "ready":
            raise RuntimeError("production gateway service failed readiness")
        Path("/results/inspection-ca.pem").write_bytes(Path("/run/dylen-private/mitmproxy/mitmproxy-ca-cert.pem").read_bytes())
        while process.returncode is None:
            await asyncio.sleep(1)
            process.stdin.write(encode_message({"type": "health", "auth": auth}))
            await process.stdin.drain()
            reply = decode_message(await asyncio.wait_for(process.stdout.readline(), timeout=5))
            if not reply.get("healthy"):
                raise RuntimeError("production gateway service lost readiness")
    finally:
        if process.stdin is not None:
            process.stdin.close()
        try:
            await asyncio.wait_for(process.wait(), timeout=5)
        except TimeoutError:
            process.kill()
            await process.wait()


async def run_target(bind_host: str, cert_host: str, port: int, receipt_path: Path, cert_dir: Path) -> None:
    """Run an HTTP/2-only TLS target and log when each request arrives."""
    from h2.config import H2Configuration
    from h2.connection import H2Connection
    from h2.events import DataReceived, RequestReceived, StreamEnded

    cert_path, key_path = _target_certificate(cert_dir, cert_host)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    context.set_alpn_protocols(["h2"])
    receipt_path.parent.mkdir(parents=True, exist_ok=True)

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        connection = H2Connection(config=H2Configuration(client_side=False, header_encoding="utf-8"))
        connection.initiate_connection()
        writer.write(connection.data_to_send())
        await writer.drain()
        requests: dict[int, dict[str, str]] = {}
        write_lock = asyncio.Lock()

        async def respond(stream_id: int, headers: dict[str, str]) -> None:
            path = headers.get(":path", "/")
            delay_ms = int(parse_qs(urlsplit(path).query).get("ms", ["0"])[0])
            record = {
                "request_id": headers.get("x-test-request", ""),
                "gateway_request_id": headers.get("x-dylen-request-id", ""),
                "job": headers.get("x-test-job", ""),
                "monotonic_ns": time.monotonic_ns(),
                "path": path,
            }
            with receipt_path.open("a", encoding="utf-8") as handle_file:
                handle_file.write(json.dumps(record, sort_keys=True) + "\n")
            if delay_ms:
                await asyncio.sleep(delay_ms / 1000)
            async with write_lock:
                connection.send_headers(stream_id, [(":status", "200"), ("content-type", "text/plain")])
                connection.send_data(stream_id, b"ok", end_stream=True)
                writer.write(connection.data_to_send())
                await writer.drain()

        tasks: set[asyncio.Task[None]] = set()
        try:
            while data := await reader.read(65_535):
                for event in connection.receive_data(data):
                    if isinstance(event, RequestReceived):
                        requests[event.stream_id] = dict(event.headers)
                    elif isinstance(event, DataReceived):
                        connection.acknowledge_received_data(event.flow_controlled_length, event.stream_id)
                    elif isinstance(event, StreamEnded):
                        task = asyncio.create_task(respond(event.stream_id, requests.pop(event.stream_id, {})))
                        tasks.add(task)
                        task.add_done_callback(tasks.discard)
                pending = connection.data_to_send()
                if pending:
                    writer.write(pending)
                    await writer.drain()
        finally:
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(handle, bind_host, port, ssl=context)
    async with server:
        await server.serve_forever()


async def run_worker(proxy_host: str, proxy_ports: tuple[int, int, int], target_host: str, target_port: int, ca_path: Path, result_path: Path) -> None:
    """Send concurrent HTTP/2 jobs through the bridge and try one cancellation."""
    direct_blocked = False
    try:
        await asyncio.wait_for(asyncio.open_connection(target_host, target_port), timeout=1)
    except (OSError, TimeoutError):
        direct_blocked = True

    first = await _open_h2(proxy_host, proxy_ports[0], target_host, target_port, ca_path)
    first.send("a-1", "job-a", 250)
    await first.flush()
    await asyncio.sleep(0.05)

    second = await _open_h2(proxy_host, proxy_ports[1], target_host, target_port, ca_path)
    for request_id in ("b-1", "b-2", "b-3"):
        second.send(request_id, "job-b", 10)
    await second.flush()
    first.send("a-2", "job-a", 10)
    first.send("a-3", "job-a", 10)
    await first.flush()

    canceled = await _open_h2(proxy_host, proxy_ports[2], target_host, target_port, ca_path)
    canceled.send("cancel-me", "job-cancel", 10)
    await canceled.flush()
    await canceled.close()

    responses_a, responses_b = await asyncio.gather(first.receive_all(), second.receive_all())
    await asyncio.gather(first.close(), second.close())
    result = {
        "direct_blocked": direct_blocked,
        "http2": first.alpn == "h2" and second.alpn == "h2",
        "responses": sorted([*responses_a, *responses_b]),
    }
    result_path.parent.mkdir(parents=True, exist_ok=True)
    result_path.write_text(json.dumps(result, indent=2, sort_keys=True), encoding="utf-8")
    if not direct_blocked or not result["http2"] or result["responses"] != ["a-1", "a-2", "a-3", "b-1", "b-2", "b-3"]:
        raise SystemExit(1)


class H2ProxyClient:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, connection: Any, alpn: str | None) -> None:
        self.reader = reader
        self.writer = writer
        self.connection = connection
        self.alpn = alpn
        self.streams: dict[int, str] = {}

    def send(self, request_id: str, job: str, delay_ms: int) -> None:
        stream_id = self.connection.get_next_available_stream_id()
        self.streams[stream_id] = request_id
        self.connection.send_headers(
            stream_id,
            [
                (":method", "GET"),
                (":scheme", "https"),
                (":authority", "172.31.0.10:8443"),
                (":path", f"/probe?ms={delay_ms}"),
                ("x-test-request", request_id),
                ("x-test-job", job),
            ],
            end_stream=True,
        )

    async def flush(self) -> None:
        self.writer.write(self.connection.data_to_send())
        await self.writer.drain()

    async def receive_all(self) -> list[str]:
        from h2.events import DataReceived, ResponseReceived, StreamEnded

        complete: list[str] = []
        while len(complete) < len(self.streams):
            data = await asyncio.wait_for(self.reader.read(65_535), timeout=30)
            if not data:
                break
            for event in self.connection.receive_data(data):
                if isinstance(event, ResponseReceived):
                    status = dict(event.headers).get(":status")
                    if status != "200":
                        raise RuntimeError(f"unexpected proxy response {status}")
                elif isinstance(event, DataReceived):
                    self.connection.acknowledge_received_data(event.flow_controlled_length, event.stream_id)
                elif isinstance(event, StreamEnded):
                    complete.append(self.streams[event.stream_id])
            await self.flush()
        return complete

    async def close(self) -> None:
        self.writer.close()
        try:
            await self.writer.wait_closed()
        except (OSError, ssl.SSLError):
            pass


async def _open_h2(proxy_host: str, proxy_port: int, target_host: str, target_port: int, ca_path: Path) -> H2ProxyClient:
    from h2.config import H2Configuration
    from h2.connection import H2Connection

    reader, writer = await asyncio.open_connection(proxy_host, proxy_port)
    writer.write(
        (
            f"CONNECT {target_host}:{target_port} HTTP/1.1\r\n"
            f"Host: {target_host}:{target_port}\r\n"
            "Proxy-Authorization: Bearer tool-controlled-value-must-be-replaced\r\n\r\n"
        ).encode()
    )
    await writer.drain()
    response = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10)
    if not response.startswith(b"HTTP/1.1 200"):
        raise RuntimeError(response.decode(errors="replace"))
    context = ssl.create_default_context(cafile=str(ca_path))
    context.set_alpn_protocols(["h2"])
    await writer.start_tls(context, server_hostname=target_host)
    ssl_object = writer.get_extra_info("ssl_object")
    alpn = ssl_object.selected_alpn_protocol() if ssl_object else None
    connection = H2Connection(config=H2Configuration(client_side=True, header_encoding="utf-8"))
    connection.initiate_connection()
    writer.write(connection.data_to_send())
    await writer.drain()
    return H2ProxyClient(reader, writer, connection, alpn)


def verify(receipt_path: Path, result_path: Path, journal_path: Path, minimum_gap_ms: int) -> None:
    """Verify the final target receipts, cancellation, fairness, and journal."""
    result = json.loads(result_path.read_text(encoding="utf-8"))
    receipts = [json.loads(line) for line in receipt_path.read_text(encoding="utf-8").splitlines() if line]
    journal = [json.loads(line) for line in journal_path.read_text(encoding="utf-8").splitlines() if line]
    ids = [row["request_id"] for row in receipts]
    gateway_ids = [row["gateway_request_id"] for row in receipts]
    if sorted(ids) != result["responses"] or "cancel-me" in ids:
        raise SystemExit(f"receipt mismatch: {ids}")
    timestamps = [row["monotonic_ns"] for row in receipts]
    gaps_ms = [(later - earlier) / 1_000_000 for earlier, later in zip(timestamps, timestamps[1:])]
    if any(gap < minimum_gap_ms for gap in gaps_ms):
        raise SystemExit(f"dispatch gap below {minimum_gap_ms}ms: {gaps_ms}")
    jobs = [row["job"] for row in receipts]
    if jobs[:4].count("job-a") == 0 or jobs[:4].count("job-b") == 0:
        raise SystemExit(f"job starvation detected: {jobs}")
    granted = {row["request_id"] for row in journal if row["event"] == "lease_granted"}
    completed = {row["request_id"] for row in journal if row["event"] == "response"}
    disconnected = any(row["event"] == "client_disconnected" for row in journal)
    if not set(gateway_ids).issubset(granted) or not set(gateway_ids).issubset(completed):
        raise SystemExit(f"journal correlation failed: gateway_receipts={gateway_ids} granted={sorted(granted)} completed={sorted(completed)} events={[row['event'] for row in journal]}")
    if "cancel-me" in completed or not disconnected:
        raise SystemExit("journal does not prove client cancellation without a completed send")
    print(json.dumps({"receipts": ids, "jobs": jobs, "gaps_ms": gaps_ms, "direct_blocked": result["direct_blocked"], "http2": result["http2"]}, indent=2))


def _target_certificate(directory: Path, host: str) -> tuple[Path, Path]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    directory.mkdir(parents=True, exist_ok=True)
    cert_path = directory / "target-cert.pem"
    key_path = directory / "target-key.pem"
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(host))]), critical=False)
        .sign(key, hashes.SHA256())
    )
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return cert_path, key_path


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="mode", required=True)
    sub.add_parser("gateway")
    target = sub.add_parser("target")
    target.add_argument("--host", default="0.0.0.0")
    target.add_argument("--cert-host", required=True)
    target.add_argument("--port", type=int, default=8443)
    target.add_argument("--receipts", type=Path, required=True)
    target.add_argument("--cert-dir", type=Path, required=True)
    worker = sub.add_parser("worker")
    worker.add_argument("--proxy-host", default="127.0.0.1")
    worker.add_argument("--proxy-port", type=int, default=18080)
    worker.add_argument("--proxy-port-b", type=int, default=18081)
    worker.add_argument("--proxy-port-cancel", type=int, default=18082)
    worker.add_argument("--target-host", required=True)
    worker.add_argument("--target-port", type=int, default=8443)
    worker.add_argument("--ca", type=Path, required=True)
    worker.add_argument("--result", type=Path, required=True)
    check = sub.add_parser("verify")
    check.add_argument("--receipts", type=Path, required=True)
    check.add_argument("--result", type=Path, required=True)
    check.add_argument("--journal", type=Path, required=True)
    check.add_argument("--minimum-gap-ms", type=int, default=190)
    args = parser.parse_args()
    if args.mode == "gateway":
        asyncio.run(run_gateway_fixture())
    elif args.mode == "target":
        asyncio.run(run_target(args.host, args.cert_host, args.port, args.receipts, args.cert_dir))
    elif args.mode == "worker":
        asyncio.run(run_worker(args.proxy_host, (args.proxy_port, args.proxy_port_b, args.proxy_port_cancel), args.target_host, args.target_port, args.ca, args.result))
    else:
        verify(args.receipts, args.result, args.journal, args.minimum_gap_ms)


if __name__ == "__main__":
    main()

