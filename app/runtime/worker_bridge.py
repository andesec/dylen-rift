"""Authenticated byte relay between network-none workers and the gateway."""

from __future__ import annotations

import argparse
import asyncio
import base64
import hmac
import os
from pathlib import Path

from app.runtime.control_stdio import decode_message, encode_message

MAX_HANDSHAKE = 512
CHUNK_SIZE = 65_536
MAX_PROXY_HEADERS = 65_536
MAX_DNS_QUERY = 512
MAX_DNS_RESPONSE = 1024
DNS_TIMEOUT_SECONDS = 10.0
PROTECTED_HEADERS = {b"proxy-authorization", b"x-dylen-request-id", b"x-dylen-gateway-error"}


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(CHUNK_SIZE):
            writer.write(data)
            await writer.drain()
    finally:
        try:
            writer.write_eof()
        except (AttributeError, OSError):
            pass


async def _relay(left_reader: asyncio.StreamReader, left_writer: asyncio.StreamWriter, right_reader: asyncio.StreamReader, right_writer: asyncio.StreamWriter) -> None:
    await asyncio.gather(_pipe(left_reader, right_writer), _pipe(right_reader, left_writer))
    left_writer.close()
    right_writer.close()
    await asyncio.gather(left_writer.wait_closed(), right_writer.wait_closed(), return_exceptions=True)


def _read_secret(path: str) -> bytes:
    data = Path(path).read_bytes().strip()
    if len(data) < 32 or len(data) > 256:
        raise ValueError("bridge capability has an invalid size")
    return data


def _read_capability(path: str) -> bytes:
    """Read one opaque per-job proxy capability from a supervisor-only file."""
    value = Path(path).read_bytes().strip()
    if len(value) < 32 or len(value) > 256 or b"\r" in value or b"\n" in value:
        raise ValueError("job capability has an invalid size")
    return value


async def _authorized_proxy_prefix(reader: asyncio.StreamReader, capability: bytes) -> bytes:
    """Replace tool-controlled transport headers on the first proxy request."""
    headers = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10)
    if len(headers) > MAX_PROXY_HEADERS:
        raise ValueError("proxy request headers exceed the bridge limit")
    lines = headers[:-4].split(b"\r\n")
    if not lines or len(lines[0].split(b" ")) != 3:
        raise ValueError("proxy request line is invalid")
    retained = [lines[0]]
    for line in lines[1:]:
        name, separator, _ = line.partition(b":")
        if not separator or name.strip().lower() in PROTECTED_HEADERS:
            continue
        retained.append(line)
    retained.append(b"Proxy-Authorization: Bearer " + capability)
    return b"\r\n".join(retained) + b"\r\n\r\n"


async def run_worker(listen_host: str, listen_port: int, socket_path: str, secret: bytes, capability: bytes, *, dns_listen_port: int = 53, dns_socket_path: str = "/run/dylen/dns.sock") -> None:
    async def handle(client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter) -> None:
        try:
            prefix = await _authorized_proxy_prefix(client_reader, capability)
            gateway_reader, gateway_writer = await asyncio.open_unix_connection(socket_path)
            gateway_writer.write(secret.hex().encode() + b"\n")
            await gateway_writer.drain()
            response = await gateway_reader.readline()
            if response != b"OK\n":
                raise PermissionError("gateway bridge rejected the capability")
            gateway_writer.write(prefix)
            await gateway_writer.drain()
            await _relay(client_reader, client_writer, gateway_reader, gateway_writer)
        except Exception:
            client_writer.close()
            await client_writer.wait_closed()

    server = await asyncio.start_server(handle, listen_host, listen_port)
    relay = _WorkerDnsRelay(dns_socket_path, secret.hex().encode(), capability.hex().encode())
    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(lambda: relay, local_addr=(listen_host, dns_listen_port))
    try:
        async with server:
            await server.serve_forever()
    finally:
        transport.close()


class _WorkerDnsRelay(asyncio.DatagramProtocol):
    """Answer worker loopback DNS questions through the authenticated gateway relay."""

    def __init__(self, dns_socket_path: str, secret_line: bytes, capability_hex: bytes) -> None:
        self._dns_socket_path = dns_socket_path
        self._secret_line = secret_line
        self._capability_hex = capability_hex
        self._transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self._transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if not data or len(data) > MAX_DNS_QUERY:
            return
        asyncio.create_task(self._answer(bytes(data), addr))

    async def _answer(self, query: bytes, addr: tuple[str, int]) -> None:
        """Forward one question; drop it fail-closed on any failure."""
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(self._dns_socket_path), timeout=DNS_TIMEOUT_SECONDS)
            try:
                writer.write(self._secret_line + b"\n")
                writer.write(encode_message({"capability": self._capability_hex.decode("ascii"), "query": base64.b64encode(query).decode("ascii")}))
                await writer.drain()
                reply = decode_message(await asyncio.wait_for(reader.readline(), timeout=DNS_TIMEOUT_SECONDS))
            finally:
                writer.close()
            encoded = str(reply.get("response") or "")
            if not encoded:
                return
            response = base64.b64decode(encoded, validate=True)
            if not response or len(response) > MAX_DNS_RESPONSE:
                return
            if self._transport is not None:
                self._transport.sendto(response, addr)
        except (OSError, RuntimeError, TimeoutError, ValueError):
            return


async def run_gateway(socket_path: str, upstream_host: str, upstream_port: int, secret: bytes) -> None:
    path = Path(socket_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)

    async def handle(worker_reader: asyncio.StreamReader, worker_writer: asyncio.StreamWriter) -> None:
        try:
            supplied = await asyncio.wait_for(worker_reader.readline(), timeout=2.0)
            expected = secret.hex().encode() + b"\n"
            if len(supplied) > MAX_HANDSHAKE or not hmac.compare_digest(supplied, expected):
                raise PermissionError("invalid bridge capability")
            upstream_reader, upstream_writer = await asyncio.open_connection(upstream_host, upstream_port)
            worker_writer.write(b"OK\n")
            await worker_writer.drain()
            await _relay(worker_reader, worker_writer, upstream_reader, upstream_writer)
        except Exception:
            worker_writer.close()
            await worker_writer.wait_closed()

    server = await asyncio.start_unix_server(handle, path=socket_path)
    os.chmod(socket_path, 0o660)
    async with server:
        await server.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("worker", "gateway"))
    parser.add_argument("--secret-file", required=True)
    parser.add_argument("--capability-file")
    parser.add_argument("--socket", required=True)
    parser.add_argument("--listen-host", default="127.0.0.1")
    parser.add_argument("--listen-port", type=int, default=18080)
    parser.add_argument("--upstream-host", default="127.0.0.1")
    parser.add_argument("--upstream-port", type=int, default=8080)
    args = parser.parse_args()
    secret = _read_secret(args.secret_file)
    if args.mode == "worker":
        if not args.capability_file:
            raise ValueError("worker mode requires a capability file")
        asyncio.run(run_worker(args.listen_host, args.listen_port, args.socket, secret, _read_capability(args.capability_file)))
    else:
        asyncio.run(run_gateway(args.socket, args.upstream_host, args.upstream_port, secret))


if __name__ == "__main__":
    main()

