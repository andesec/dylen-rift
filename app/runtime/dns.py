"""Explicit paced DNS resolver used only inside the controlled gateway."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import ipaddress
import secrets
import socket
import struct
import time
from collections.abc import Awaitable, Callable

from app.security.rate_limit import FairSendScheduler

QTYPE_A = 1
QTYPE_AAAA = 28
QTYPE_HTTPS = 65


@dataclass(frozen=True)
class _CacheEntry:
    values: tuple[str, ...]
    expires_at: float


class ExplicitDnsResolver:
    """Resolve through named recursive resolver IPs with TTL cache/coalescing."""

    def __init__(self, resolvers: list[str], scheduler: FairSendScheduler, reserve_credit: Callable[..., Awaitable[None]]) -> None:
        parsed = [str(ipaddress.ip_address(value)) for value in resolvers]
        # The controlled egress network is IPv4-only; try reachable IPv4
        # resolvers before IPv6 entries that would only time out.
        self.resolvers = sorted(parsed, key=lambda value: ipaddress.ip_address(value).version)
        self.scheduler = scheduler
        self.reserve_credit = reserve_credit
        self._cache: dict[tuple[str, str, int], _CacheEntry] = {}
        self._inflight: dict[tuple[str, str, int], asyncio.Task[tuple[tuple[str, ...], int]]] = {}

    async def resolve_type(
        self,
        host: str,
        query_type: int,
        *,
        policy_fingerprint: str,
        job_id: str,
        canceled: Callable[[], bool],
        journal: Callable[..., Awaitable[None]],
    ) -> tuple[list[str], int]:
        """Resolve one question type with its TTL, counting only actual sends."""
        key = (policy_fingerprint, host.lower().rstrip("."), query_type)
        cached = self._cache.get(key)
        if cached is not None and cached.expires_at > time.monotonic():
            return list(cached.values), max(1, int(cached.expires_at - time.monotonic()))
        values = await self._coalesced(host, query_type, policy_fingerprint=policy_fingerprint, job_id=job_id, canceled=canceled, journal=journal)
        return list(values), 300

    async def resolve(
        self,
        host: str,
        *,
        policy_fingerprint: str,
        job_id: str,
        canceled: Callable[[], bool],
        journal: Callable[..., Awaitable[None]],
    ) -> list[str]:
        """Return usable answers, preferring A and not discarding a successful type."""
        try:
            return [str(ipaddress.ip_address(host))]
        except ValueError:
            pass
        answers: list[str] = []
        for query_type in (QTYPE_A, QTYPE_AAAA, QTYPE_HTTPS):
            if answers:
                # A usable IPv4 answer is sufficient for the IPv4-only egress;
                # waiting for AAAA/SVCB timeouts only delays the request.
                break
            try:
                values = await self._coalesced(
                    host,
                    query_type,
                    policy_fingerprint=policy_fingerprint,
                    job_id=job_id,
                    canceled=canceled,
                    journal=journal,
                )
            except (OSError, TimeoutError, ValueError) as exc:
                await journal("dns_error", host=host, query_type=query_type, reason=type(exc).__name__)
                continue
            answers.extend(values)
        return list(dict.fromkeys(answers))

    async def _coalesced(
        self,
        host: str,
        query_type: int,
        *,
        policy_fingerprint: str,
        job_id: str,
        canceled: Callable[[], bool],
        journal: Callable[..., Awaitable[None]],
    ) -> tuple[str, ...]:
        key = (policy_fingerprint, host.lower().rstrip("."), query_type)
        cached = self._cache.get(key)
        if cached is not None and cached.expires_at > time.monotonic():
            return cached.values
        task = self._inflight.get(key)
        if task is None:
            task = asyncio.create_task(
                self._question(key[1], query_type, job_id=job_id, canceled=canceled, journal=journal),
                name=f"dylen-dns-{key[1]}-{query_type}",
            )
            self._inflight[key] = task
        try:
            values, ttl = await task
            self._cache[key] = _CacheEntry(values, time.monotonic() + ttl)
            return values
        finally:
            if self._inflight.get(key) is task:
                self._inflight.pop(key, None)

    async def _question(
        self,
        host: str,
        query_type: int,
        *,
        job_id: str,
        canceled: Callable[[], bool],
        journal: Callable[..., Awaitable[None]],
    ) -> tuple[tuple[str, ...], int]:
        request_id = f"dns-{secrets.token_hex(12)}"
        packet, transaction = _query_packet(host, query_type)
        last_error: OSError | TimeoutError | ValueError | None = None
        for resolver in self.resolvers:
            # A fallback resolver attempt is another actual upstream query.
            request_id = f"dns-{secrets.token_hex(12)}"
            lease = await self.scheduler.acquire(job_id, request_id, canceled=canceled)
            try:
                if canceled():
                    return (), 1
                await self.reserve_credit(job_id=job_id, request_id=request_id)
                try:
                    await journal("dns_question", request_id=request_id, job_id=job_id, host=host, query_type=query_type, resolver=resolver)
                    response = await _udp_question(resolver, packet)
                    values, ttl = _parse_response(response, transaction, query_type)
                    await journal("dns_response", request_id=request_id, job_id=job_id, answers=list(values), ttl=ttl)
                    return values, ttl
                except (OSError, TimeoutError, ValueError) as exc:
                    last_error = exc
            finally:
                await self.scheduler.release(lease)
        if last_error is not None:
            raise last_error
        raise OSError("no explicit DNS resolvers are configured")


def _query_packet(host: str, query_type: int) -> tuple[bytes, int]:
    transaction = secrets.randbelow(65_536)
    labels = host.rstrip(".").split(".")
    if not labels or any(not label or len(label.encode("idna")) > 63 for label in labels):
        raise ValueError("DNS name is invalid")
    question = b"".join(bytes([len(label.encode("idna"))]) + label.encode("idna") for label in labels) + b"\0"
    header = struct.pack("!HHHHHH", transaction, 0x0100, 1, 0, 0, 0)
    return header + question + struct.pack("!HH", query_type, 1), transaction


async def _udp_question(resolver: str, packet: bytes) -> bytes:
    address = ipaddress.ip_address(resolver)
    family = socket.AF_INET6 if address.version == 6 else socket.AF_INET
    destination: tuple = (resolver, 53, 0, 0) if family == socket.AF_INET6 else (resolver, 53)
    sock = socket.socket(family, socket.SOCK_DGRAM)
    sock.setblocking(False)
    try:
        sock.connect(destination)
        loop = asyncio.get_running_loop()
        await loop.sock_sendall(sock, packet)
        return await asyncio.wait_for(loop.sock_recv(sock, 4096), timeout=2)
    finally:
        sock.close()


def _parse_response(packet: bytes, transaction: int, query_type: int) -> tuple[tuple[str, ...], int]:
    if len(packet) < 12:
        raise ValueError("DNS response is truncated")
    response_id, flags, questions, answers, _, _ = struct.unpack("!HHHHHH", packet[:12])
    if response_id != transaction or not flags & 0x8000 or flags & 0x000F:
        raise ValueError("DNS response does not match the query")
    offset = 12
    for _ in range(questions):
        offset = _skip_name(packet, offset) + 4
    values: list[str] = []
    ttl = 300
    for _ in range(answers):
        offset = _skip_name(packet, offset)
        if offset + 10 > len(packet):
            raise ValueError("DNS answer is truncated")
        answer_type, answer_class, answer_ttl, length = struct.unpack("!HHIH", packet[offset : offset + 10])
        offset += 10
        data = packet[offset : offset + length]
        offset += length
        if answer_class != 1:
            continue
        ttl = min(ttl, max(1, min(300, answer_ttl)))
        if answer_type == query_type == QTYPE_A and length == 4:
            values.append(str(ipaddress.ip_address(data)))
        elif answer_type == query_type == QTYPE_AAAA and length == 16:
            values.append(str(ipaddress.ip_address(data)))
        elif answer_type == query_type == QTYPE_HTTPS and length >= 2:
            # AliasMode and malformed records contribute no addresses but the
            # upstream question itself is still counted by the caller.
            values.extend(_parse_https_answers(data))
    return tuple(dict.fromkeys(values)), ttl if values else 30


def _parse_https_answers(data: bytes) -> list[str]:
    """Extract endpoint hint addresses from one SVCB/HTTPS record value."""
    if len(data) < 2:
        return []
    if int.from_bytes(data[0:2], "big") == 0:
        return []
    offset = 2
    while True:
        if offset >= len(data):
            return []
        length = data[offset]
        if length == 0:
            offset += 1
            break
        if length & 0xC0 or offset + 1 + length > len(data):
            return []
        offset += 1 + length
    addresses: list[str] = []
    while offset + 4 <= len(data):
        key = int.from_bytes(data[offset : offset + 2], "big")
        size = int.from_bytes(data[offset + 2 : offset + 4], "big")
        offset += 4
        if offset + size > len(data):
            return []
        value = data[offset : offset + size]
        offset += size
        if key == 4 and size and size % 4 == 0:
            addresses.extend(str(ipaddress.ip_address(value[index : index + 4])) for index in range(0, size, 4))
        elif key == 6 and size and size % 16 == 0:
            addresses.extend(str(ipaddress.ip_address(value[index : index + 16])) for index in range(0, size, 16))
    return addresses


def _skip_name(packet: bytes, offset: int) -> int:
    while True:
        if offset >= len(packet):
            raise ValueError("DNS name is truncated")
        length = packet[offset]
        if length & 0xC0 == 0xC0:
            if offset + 2 > len(packet):
                raise ValueError("DNS compression pointer is truncated")
            return offset + 2
        offset += 1
        if length == 0:
            return offset
        offset += length


def parse_question(packet: bytes) -> tuple[str, int, bytes]:
    """Return one query's name, type, and raw question section without following compression."""
    if len(packet) < 12:
        raise ValueError("DNS query is truncated")
    if int.from_bytes(packet[4:6], "big") != 1:
        raise ValueError("DNS relay answers one question at a time")
    offset = 12
    labels: list[str] = []
    while True:
        if offset >= len(packet):
            raise ValueError("DNS question name is truncated")
        length = packet[offset]
        if length == 0:
            offset += 1
            break
        if length & 0xC0 or offset + 1 + length > len(packet):
            raise ValueError("DNS question name is invalid")
        labels.append(packet[offset + 1 : offset + 1 + length].decode("ascii"))
        offset += 1 + length
    if offset + 4 > len(packet):
        raise ValueError("DNS question tail is truncated")
    question_type = int.from_bytes(packet[offset : offset + 2], "big")
    return ".".join(labels).lower().rstrip("."), question_type, packet[12 : offset + 4]


def build_empty_response(query: bytes) -> bytes:
    """Answer an unsupported read-only question type with NOERROR and no records."""
    name, _question_type, question = parse_question(query)
    if not name:
        raise ValueError("DNS question name is empty")
    return query[0:2] + (0x8180).to_bytes(2, "big") + b"\x00\x01\x00\x00\x00\x00\x00\x00" + question


def build_response(query: bytes, addresses: list[str], ttl: int) -> bytes:
    """Answer one A/AAAA question from already-authorized resolved addresses."""
    name, question_type, question = parse_question(query)
    if not name or question_type not in (QTYPE_A, QTYPE_AAAA):
        raise ValueError("DNS relay answers only A/AAAA questions")
    clamped = max(1, min(300, ttl))
    answers = b""
    count = 0
    for address in addresses:
        packed = ipaddress.ip_address(address).packed
        if (question_type == QTYPE_A and len(packed) == 4) or (question_type == QTYPE_AAAA and len(packed) == 16):
            answers += b"\xc0\x0c" + question_type.to_bytes(2, "big") + b"\x00\x01" + clamped.to_bytes(4, "big") + len(packed).to_bytes(2, "big") + packed
            count += 1
    return query[0:2] + (0x8180).to_bytes(2, "big") + b"\x00\x01" + count.to_bytes(2, "big") + b"\x00\x00\x00\x00" + question + answers
