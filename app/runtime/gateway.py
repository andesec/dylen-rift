"""Mitmproxy addon providing authenticated, fair, fail-closed request pacing."""

from __future__ import annotations

import asyncio
import base64
import hashlib
from datetime import datetime, timezone
import json
import ipaddress
import socket
import os
import time
import traceback
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from mitmproxy import ctx, flow, http, tcp, tls, udp
from mitmproxy.connection import Client

from app.runtime.dns import ExplicitDnsResolver, build_empty_response, build_response, parse_question
from app.runtime.control_stdio import decode_message, encode_message
from app.runtime.protocol import DYLEN_TLS_HEADER, PROTOCOL_VERSION, source_manifest_hash
from app.runtime.tls import TLSPinMismatch, pinned_http_exchange
from app.security.infrastructure import check_infrastructure
from app.security.rate_limit import DispatchLease, FairSendScheduler, RateLimit
from app.security.scope_rules import RuleEntry, first_match, path_requires_review

DYLEN_ERROR_HEADER = "X-Dylen-Gateway-Error"
DYLEN_REQUEST_HEADER = "X-Dylen-Request-Id"
PROXY_AUTHORIZATION = "Proxy-Authorization"


def _bounded_name_pairs(pairs: object) -> list[dict[str, str]]:
    """Return at most eight bounded certificate name pairs."""
    names: list[dict[str, str]] = []
    if not isinstance(pairs, (list, tuple)):
        return names
    for pair in list(pairs)[:8]:
        try:
            key, value = pair
        except (TypeError, ValueError):
            continue
        names.append({"key": str(key)[:32], "value": str(value)[:128]})
    return names


def _bounded_alt_names(cert: Any) -> list[str]:
    """Return at most twenty bounded subject alternative names."""
    names: list[str] = []
    for entry in list(getattr(cert, "altnames", ()) or ())[:20]:
        value = getattr(entry, "value", entry)
        names.append(str(value)[:128])
    return names


def _certificate_metadata(cert: Any, *, tls_version: object, cipher: object, chain_length: int) -> dict[str, Any]:
    """Describe one verified upstream leaf certificate without retaining DER."""
    return {
        "fingerprint_sha256": cert.fingerprint().hex(),
        "subject": _bounded_name_pairs(cert.subject),
        "issuer": _bounded_name_pairs(cert.issuer),
        "alt_names": _bounded_alt_names(cert),
        "not_before": cert.notbefore.isoformat(),
        "not_after": cert.notafter.isoformat(),
        "version": str(tls_version or ""),
        "cipher": str(cipher or ""),
        "chain_length": chain_length,
        "validation": "verified",
    }


@dataclass
class _FlowState:
    job_id: str
    request_id: str
    lease: DispatchLease | None
    client_id: str
    request_flow: http.HTTPFlow
    released: bool = False


class EngagementGateway:
    """Authorize capabilities and conservatively pace actual upstream exchanges."""

    def __init__(self) -> None:
        self.config_path = Path(os.environ.get("DYLEN_GATEWAY_CONFIG", "/run/dylen/gateway.json"))
        self._config_mtime_ns = -1
        self.config: dict[str, Any] = {}
        self.config_error = "gateway configuration is unavailable"
        self._load_config_sync(initial=True)
        rate_data = self.config.get("rate", {})
        rate = RateLimit(str(rate_data.get("count", "1")), str(rate_data.get("per", "second")))  # type: ignore[arg-type]
        self.scheduler = FairSendScheduler(rate)
        self.resolver = ExplicitDnsResolver([str(value) for value in self.config.get("resolvers", [])], self.scheduler, self._reserve_dns_credit)
        self.flows: dict[str, _FlowState] = {}
        self.client_flows: dict[str, set[str]] = {}
        self.client_pending: dict[str, set[tuple[str, str]]] = {}
        self.client_pins: dict[tuple[str, str, int], tuple[str, str]] = {}
        self.connection_tokens: dict[str, str] = {}
        self.journal_path = Path(os.environ.get("DYLEN_GATEWAY_JOURNAL", "/tmp/dylen-gateway.jsonl"))
        self._journal_lock = asyncio.Lock()
        self._budget_lock = asyncio.Lock()
        self.sent_count = 0
        self._config_watcher: asyncio.Task[None] | None = None
        self._operations: asyncio.Server | None = None
        self._rules_cache_key = ""
        self._rules_cache: tuple[list[RuleEntry], list[RuleEntry]] = ([], [])

    def _load_config_sync(self, *, initial: bool = False) -> None:
        """Load and verify one controller-authored immutable policy snapshot."""
        try:
            if self.config_path.exists():
                metadata = self.config_path.stat()
                if not initial and metadata.st_mtime_ns == self._config_mtime_ns:
                    return
                loaded = json.loads(self.config_path.read_text(encoding="utf-8"))
                if not isinstance(loaded, dict):
                    raise ValueError("gateway config is not a mapping")
                if loaded.get("protocol_version") != PROTOCOL_VERSION:
                    raise ValueError("gateway protocol version mismatch")
                if loaded.get("source_manifest") != source_manifest_hash(Path("/opt/dylen")):
                    raise ValueError("gateway shared-rule manifest mismatch")
                RateLimit(str(loaded.get("rate", {}).get("count", "")), str(loaded.get("rate", {}).get("per", "")))  # type: ignore[arg-type]
                if not isinstance(loaded.get("capabilities"), dict) or not isinstance(loaded.get("scope"), dict):
                    raise ValueError("gateway policy snapshot is incomplete")
                self.config = loaded
                self._config_mtime_ns = metadata.st_mtime_ns
                self.config_error = ""
                self._rules_cache_key = ""
                return
            raise ValueError("gateway configuration file is missing")
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            self.config = {"rate": {"count": "1", "per": "second"}, "capabilities": {}, "scope": {}}
            self.config_error = str(exc)
            self._rules_cache_key = ""

    async def _reload_config(self) -> None:
        previous = self.scheduler.rate.to_dict()
        self._load_config_sync()
        current = self.config.get("rate", {})
        if not self.config_error and current != previous:
            await self.scheduler.update_rate(RateLimit(str(current.get("count", "")), str(current.get("per", ""))))  # type: ignore[arg-type]
        resolvers = sorted((str(ipaddress.ip_address(value)) for value in self.config.get("resolvers", [])), key=lambda value: ipaddress.ip_address(value).version)
        if resolvers != self.resolver.resolvers:
            self.resolver = ExplicitDnsResolver(resolvers, self.scheduler, self._reserve_dns_credit)

    async def _reserve_dns_credit(self, *, job_id: str, request_id: str, kind: str = "dns") -> None:
        """Pace resolver activity without consuming the managed request budget."""
        if kind == "dns":
            # DNS is a prerequisite lookup, not a target request. The fair
            # scheduler still paces every upstream question, and the
            # dns_question / dns_response events keep the audit trail.
            return
        async with self._budget_lock:
            if self.config_error or not any((capability := self._capability(token)) is not None and capability.get("job_id") == job_id for token in self.config.get("capabilities", {})):
                raise RuntimeError("DNS job authority is unavailable")
            limit = int(self.config.get("budget", {}).get("limit", 0))
            if self.sent_count >= limit:
                raise RuntimeError("the shared request budget is exhausted")
            self.sent_count += 1
            await self._journal("lease_granted", request_id=request_id, job_id=job_id, kind=kind, sent_count=self.sent_count)

    def _capability(self, token: str) -> dict[str, Any] | None:
        raw = self.config.get("capabilities", {}).get(token)
        capability = {"job_id": raw} if isinstance(raw, str) else raw
        if not isinstance(capability, dict) or not capability.get("job_id"):
            return None
        expires = capability.get("expires_unix")
        if isinstance(expires, (int, float)) and datetime.now(timezone.utc).timestamp() >= expires:
            return None
        return capability

    def running(self) -> None:
        """Record addon readiness before accepting controlled traffic."""
        event = "gateway_not_ready" if self.config_error else "gateway_ready"
        self._journal_sync(
            event,
            capabilities=len(self.config.get("capabilities", {})),
            interval_ns=self.scheduler.rate.interval_nanoseconds,
            policy_fingerprint=self.config.get("policy_fingerprint"),
        )
        self._config_watcher = asyncio.create_task(self._watch_config(), name="dylen-gateway-config-watch")
        asyncio.create_task(self._start_operations(), name="dylen-gateway-operations")

    async def _start_operations(self) -> None:
        """Expose structured probes only on the root-private management socket."""
        path = self.config_path.parent / "operations.sock"
        path.unlink(missing_ok=True)
        self._operations = await asyncio.start_unix_server(self._operation, path=str(path))
        path.chmod(0o600)

    async def _answer_dns_query(self, reader: asyncio.StreamReader, message: dict[str, Any]) -> dict[str, Any]:
        """Answer one worker DNS question through the paced, counted resolver."""
        try:
            await self._reload_config()
            token = str(message.get("capability") or "")
            capability = self._capability(token)
            if capability is None or self.config_error:
                raise ValueError("DNS relay capability is unavailable")
            query = base64.b64decode(str(message.get("query") or ""), validate=True)
            if len(query) < 12 or len(query) > 512:
                raise ValueError("DNS relay question has an invalid size")
            name, question_type, _ = parse_question(query)
            if not name or question_type not in (1, 5, 28):
                raise ValueError("DNS relay answers only A/AAAA/CNAME questions")
            try:
                ipaddress.ip_address(name)
            except ValueError:
                pass
            else:
                raise ValueError("DNS relay does not answer address literals")
            scope = self.config["scope"]
            allowed, excluded = self._scope_rules(scope)
            if first_match(allowed, name, "domain", dns_lookup=True) is None or first_match(excluded, name, "domain", dns_lookup=True) is not None or not check_infrastructure(name, dynamic_denied_ips=scope.get("dynamic_denied_ips", [])).allowed:
                raise ValueError("DNS relay name is outside scope")
            if question_type == 5:
                # The relay does not forward aliases. Return an explicit empty
                # answer so a CNAME lookup does not masquerade as a timeout.
                await self._journal("dns_empty", host=name, query_type=question_type, reason="cname_not_relayed")
                return {"event": "dns_response", "response": base64.b64encode(build_empty_response(query)).decode("ascii")}
            job_id = str(capability["job_id"])
            canceled = lambda: reader.at_eof() or self._capability(token) != capability
            values, ttl = await self.resolver.resolve_type(name, question_type, policy_fingerprint=str(self.config["policy_fingerprint"]), job_id=job_id, canceled=canceled, journal=self._journal)
            if not values:
                # A negative answer is valid DNS. Return NOERROR with no
                # records instead of turning it into a relay timeout.
                await self._journal("dns_empty", host=name, query_type=question_type, reason="no_answers")
                return {"event": "dns_response", "response": base64.b64encode(build_empty_response(query)).decode("ascii")}
            if not check_infrastructure(name, values, dynamic_denied_ips=scope.get("dynamic_denied_ips", [])).allowed:
                raise ValueError("DNS relay answer is outside permitted infrastructure")
            return {"event": "dns_response", "response": base64.b64encode(build_response(query, values, ttl)).decode("ascii")}
        except (OSError, RuntimeError, TimeoutError, ValueError) as exc:
            await self._journal("dns_blocked", reason=type(exc).__name__, detail=str(exc)[:200])
            return {"event": "dns_response", "status": "blocked", "reason": type(exc).__name__}

    async def _operation(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Execute one controller-authorized, payload-free TCP connection probe."""
        result: dict[str, Any] = {"event": "tcp_result", "status": "blocked"}
        lease: DispatchLease | None = None
        upstream: asyncio.StreamWriter | None = None
        try:
            message = decode_message(await asyncio.wait_for(reader.readline(), timeout=5))
            if message.get("type") == "queue_status":
                result = {"event": "queue_status", "queued": sum(len(items) for items in self.client_pending.values()), "active": len(self.flows)}
                return
            if message.get("type") == "dns_query":
                result = await self._answer_dns_query(reader, message)
                return
            await self._reload_config()
            token = str(message.get("capability") or "")
            capability = self._capability(token)
            host = str(message.get("host") or "")
            port = message.get("port")
            if message.get("type") != "tcp_connect" or capability is None or self.config_error:
                raise ValueError("probe capability is unavailable")
            approved = capability.get("probe", {})
            if host != approved.get("host") or not isinstance(port, int) or port not in approved.get("ports", []) or not 1 <= port <= 65535:
                raise ValueError("probe is not approved")
            scope = self.config["scope"]
            allowed, excluded = self._scope_rules(scope)
            kind = "ip" if self._is_ip(host) else "domain"
            if first_match(allowed, host, kind) is None or first_match(excluded, host, kind) is not None or not check_infrastructure(host, dynamic_denied_ips=scope.get("dynamic_denied_ips", [])).allowed:
                raise ValueError("probe destination is outside scope")
            job_id = str(capability["job_id"])
            canceled = lambda: reader.at_eof() or self._capability(token) != capability
            if not await self._wait_for_exception_window(job_id=job_id, journal_fields={"kind": "tcp_connect", "host": host, "port": port}, canceled=canceled):
                raise ValueError("probe paused by a live rate exception")
            addresses = await self.resolver.resolve(host, policy_fingerprint=str(self.config["policy_fingerprint"]), job_id=job_id, canceled=canceled, journal=self._journal)
            if not addresses or not check_infrastructure(host, addresses, dynamic_denied_ips=scope.get("dynamic_denied_ips", [])).allowed:
                raise ValueError("probe resolved outside permitted infrastructure")
            ranges = [rule for rule in allowed if rule.kind in {"ip", "cidr"}]
            if any(first_match(excluded, value, "ip") is not None or (ranges and first_match(ranges, value, "ip") is None) for value in addresses):
                raise ValueError("probe resolved outside scope")
            request_id = str(uuid.uuid4())
            lease = await self.scheduler.acquire(job_id, request_id, canceled=canceled)
            if canceled():
                raise ValueError("probe canceled")
            await self._reserve_dns_credit(job_id=job_id, request_id=request_id, kind="tcp_connect")
            result = {"event": "tcp_result", "status": "timeout", "request_id": request_id, "port": port}
            try:
                _, upstream = await asyncio.wait_for(asyncio.open_connection(addresses[0], port, family=socket.AF_INET6 if ":" in addresses[0] else socket.AF_INET), timeout=min(30, max(1, int(message.get("timeout_seconds", 5)))))
                result["status"] = "open"
            except ConnectionRefusedError:
                result["status"] = "refused"
            except TimeoutError:
                pass
            except OSError:
                result["status"] = "error"
            await self._journal("tcp_result", job_id=job_id, **{key: value for key, value in result.items() if key != "event"})
        except (ValueError, RuntimeError, OSError, TimeoutError):
            result = {"event": "tcp_result", "status": "blocked"}
        finally:
            if upstream is not None:
                upstream.close()
                await upstream.wait_closed()
            if lease is not None:
                await self.scheduler.release(lease)
            writer.write(encode_message(result))
            try:
                await writer.drain()
            finally:
                writer.close()

    @staticmethod
    def _is_ip(host: str) -> bool:
        """Distinguish address literals without triggering host DNS."""
        try:
            ipaddress.ip_address(host)
            return True
        except ValueError:
            return False

    def _live_exceptions(self, exclude_job_id: str) -> list[tuple[str, dict[str, Any]]]:
        """List unexpired rate grants held by jobs other than the given one."""
        now = time.time()
        found: list[tuple[str, dict[str, Any]]] = []
        for candidate in self.config.get("capabilities", {}).values():
            if not isinstance(candidate, dict):
                continue
            holder = str(candidate.get("job_id", ""))
            if holder == exclude_job_id:
                continue
            exception = candidate.get("exception")
            if not isinstance(exception, dict) or float(exception.get("expires_unix", 0)) <= now:
                continue
            found.append((holder, exception))
        return found

    async def _wait_for_exception_window(self, *, job_id: str, journal_fields: dict[str, Any], canceled: Callable[[], bool]) -> bool:
        """Hold ordinary traffic while another job's rate grant is live."""
        live = self._live_exceptions(job_id)
        if not live:
            return True
        await self._journal("exception_wait", job_id=job_id, delayed_by_jobs=sorted({holder for holder, _ in live}), **journal_fields)
        deadline = min(float(exception.get("expires_unix", 0)) for _, exception in live) + 5.0
        while self._live_exceptions(job_id):
            if canceled():
                return False
            if time.time() > deadline:
                return False
            await asyncio.sleep(0.1)
        await self.scheduler.update_rate(self.scheduler.rate)
        return True

    async def requestheaders(self, request_flow: http.HTTPFlow) -> None:
        """Bind one authorized resolved destination before any upstream bytes flow."""
        if request_flow.request.method.upper() == "CONNECT":
            # Tunnels are decided exactly once in http_connect; never double-deny.
            return
        if request_flow.response is not None:
            return
        await self._reload_config()
        request_id = str(uuid.uuid4())
        request_flow.metadata["dylen_request_id"] = request_id
        token = self._bearer_token(request_flow.request.headers.pop(PROXY_AUTHORIZATION, ""))
        request_flow.request.headers.pop(DYLEN_REQUEST_HEADER, None)
        request_flow.request.headers.pop(DYLEN_ERROR_HEADER, None)
        client_id = str(request_flow.client_conn.id)
        if token:
            self.connection_tokens[client_id] = token
        capability = self._capability(token or self.connection_tokens.get(client_id, ""))
        if self.config_error or capability is None:
            await self._journal("denied", request_id=request_id, reason="capability_denied", client_id=client_id)
            self._deny(request_flow, request_id, "capability_denied")
            return
        job_id = str(capability["job_id"])
        allowed, reason = self._authorize_request(request_flow, capability)
        if not allowed:
            await self._journal("blocked", request_id=request_id, job_id=job_id, reason=reason)
            self._deny(request_flow, request_id, reason)
            return
        canceled = lambda: not request_flow.live or request_flow.error is not None
        try:
            binding = self._local_binding(request_flow.request.url)
            resolved = [str(binding["endpoint_ip"])] if binding is not None else await self.resolver.resolve(
                request_flow.request.host,
                policy_fingerprint=str(self.config.get("policy_fingerprint", "")),
                job_id=job_id,
                canceled=canceled,
                journal=self._journal,
            )
        except (OSError, RuntimeError, ValueError, TimeoutError):
            resolved = []
        if not resolved:
            self._deny(request_flow, request_id, "dns_resolution_failed")
            return
        allowed, reason = self._authorize_request(request_flow, capability, resolved=resolved)
        if not allowed:
            await self._journal("blocked", request_id=request_id, job_id=job_id, reason=reason, resolved_ips=resolved)
            self._deny(request_flow, request_id, reason)
            return
        if request_flow.server_conn.connected:
            self._deny(request_flow, request_id, "upstream_connection_preopened")
            return
        request_flow.server_conn.address = (resolved[0], int(binding["endpoint_port"]) if binding is not None else request_flow.request.port)
        if request_flow.request.scheme == "https":
            request_flow.server_conn.sni = request_flow.request.host
        exception = self._exception_allows(request_flow, capability)
        waived = set(exception.get("waived_controls", [])) if exception else set()
        if "request_count" not in waived:
            async with self._budget_lock:
                limit = int(self.config.get("budget", {}).get("limit", 0))
                if limit < 1 or self.sent_count >= limit:
                    await self._journal("blocked", request_id=request_id, job_id=job_id, reason="request_budget_exhausted")
                    self._deny(request_flow, request_id, "request_budget_exhausted")
                    return
        pin_key = (client_id, request_flow.request.host.lower().rstrip("."), int(request_flow.server_conn.address[1]))
        previous_pin = self.client_pins.get(pin_key)
        self.client_pins[pin_key] = (job_id, resolved[0])
        if previous_pin is not None and previous_pin != (job_id, resolved[0]):
            for flow_id in tuple(self.client_flows.get(client_id, ())):
                live = self.flows.get(flow_id)
                if live is not None and not live.released:
                    await self._disconnect_active(flow_id, live)
        await self._journal("upstream_prepared", request_id=request_id, job_id=job_id, resolved_ips=resolved)

    async def request(self, request_flow: http.HTTPFlow) -> None:
        """Hold a request until its authenticated job obtains the send lease."""
        if request_flow.request.method.upper() == "CONNECT":
            # Tunnels are decided exactly once in http_connect; never double-deny.
            return
        if request_flow.response is not None:
            # Already decided in requestheaders; the paced handoff below runs only
            # for requests that still need an upstream exchange.
            return
        await self._reload_config()
        request_id = str(request_flow.metadata.get("dylen_request_id") or uuid.uuid4())
        request_flow.metadata["dylen_request_id"] = request_id
        token = self._bearer_token(request_flow.request.headers.pop(PROXY_AUTHORIZATION, ""))
        await self._journal("request_seen", request_id=request_id, method=request_flow.request.method, host=request_flow.request.host, port=request_flow.request.port, path=request_flow.request.path, content_length=int(request_flow.request.headers.get("content-length", "0") or 0))
        request_flow.request.headers.pop(DYLEN_REQUEST_HEADER, None)
        request_flow.request.headers.pop(DYLEN_ERROR_HEADER, None)
        client_id = str(request_flow.client_conn.id)
        if token:
            self.connection_tokens[client_id] = token
        capability = self._capability(token or self.connection_tokens.get(client_id, ""))
        if self.config_error or capability is None:
            await self._journal(
                "denied",
                request_id=request_id,
                reason="capability_denied",
                client_id=client_id,
                token_present=bool(token),
                known_connection=client_id in self.connection_tokens,
                configured_tokens=len(self.config.get("capabilities", {})),
                config_error=bool(self.config_error),
            )
            self._deny(request_flow, request_id, "capability_denied")
            return
        job_id = str(capability["job_id"])
        allowed, reason = self._authorize_request(request_flow, capability)
        if not allowed:
            await self._journal("blocked", request_id=request_id, job_id=job_id, reason=reason)
            self._deny(request_flow, request_id, reason)
            return
        try:
            binding = self._local_binding(request_flow.request.url)
            resolved = [str(binding["endpoint_ip"])] if binding is not None else await self.resolver.resolve(
                request_flow.request.host,
                policy_fingerprint=str(self.config.get("policy_fingerprint") or ""),
                job_id=job_id,
                canceled=lambda: not request_flow.live or request_flow.error is not None,
                journal=self._journal,
            )
        except (OSError, RuntimeError, ValueError, TimeoutError):
            resolved = []
        if not resolved:
            self._deny(request_flow, request_id, "dns_resolution_failed")
            return
        allowed, reason = self._authorize_request(request_flow, capability, resolved=resolved)
        if not allowed:
            await self._journal("blocked", request_id=request_id, job_id=job_id, reason=reason, resolved_ips=resolved)
            self._deny(request_flow, request_id, reason)
            return
        if request_flow.server_conn.connected:
            self._deny(request_flow, request_id, "upstream_connection_preopened")
            return
        request_flow.server_conn.address = (resolved[0], int(binding["endpoint_port"]) if binding is not None else request_flow.request.port)
        if request_flow.request.scheme == "https":
            request_flow.server_conn.sni = request_flow.request.host
        exception = self._exception_allows(request_flow, capability)
        waived = set(exception.get("waived_controls", [])) if exception else set()
        if "request_count" not in waived:
            async with self._budget_lock:
                limit = int(self.config.get("budget", {}).get("limit", 0))
                if limit < 1 or self.sent_count >= limit:
                    await self._journal("blocked", request_id=request_id, job_id=job_id, reason="request_budget_exhausted")
                    self._deny(request_flow, request_id, "request_budget_exhausted")
                    return
        canceled = lambda: not request_flow.live or request_flow.error is not None
        if "rate" not in waived:
            if not await self._wait_for_exception_window(job_id=job_id, journal_fields={"request_id": request_id, "client_id": client_id}, canceled=canceled):
                self._deny(request_flow, request_id, "client_gone" if canceled() else "exception_wait_expired")
                return
        await self._journal("queued", request_id=request_id, job_id=job_id, client_id=client_id)
        self.client_pending.setdefault(client_id, set()).add((job_id, request_id))
        lease: DispatchLease | None = None
        if "rate" not in waived:
            try:
                lease = await self.scheduler.acquire(job_id, request_id, canceled=canceled)
            except (asyncio.CancelledError, RuntimeError):
                await self._journal("queue_canceled", request_id=request_id, job_id=job_id, client_id=client_id)
                self._deny(request_flow, request_id, "queue_canceled")
                return
            finally:
                pending = self.client_pending.get(client_id)
                if pending is not None:
                    pending.discard((job_id, request_id))
                    if not pending:
                        self.client_pending.pop(client_id, None)
        if canceled():
            if lease is not None:
                await self.scheduler.release(lease)
            self._deny(request_flow, request_id, "client_gone")
            return
        await self._reload_config()
        current_capability = self._capability(token or self.connection_tokens.get(client_id, ""))
        still_allowed, _ = self._authorize_request(request_flow, capability, resolved=resolved)
        if self.config_error or current_capability != capability or not still_allowed:
            if lease is not None:
                await self.scheduler.release(lease)
            self._deny(request_flow, request_id, "capability_revoked")
            return
        if "request_count" not in waived:
            async with self._budget_lock:
                limit = int(self.config.get("budget", {}).get("limit", 0))
                if self.sent_count >= limit:
                    if lease is not None:
                        await self.scheduler.release(lease)
                    self._deny(request_flow, request_id, "request_budget_exhausted")
                    return
                self.sent_count += 1
        state = _FlowState(job_id, request_id, lease, client_id, request_flow)
        self.flows[request_flow.id] = state
        self.client_flows.setdefault(client_id, set()).add(request_flow.id)
        pin_key = (client_id, request_flow.request.host.lower().rstrip("."), int(request_flow.server_conn.address[1]))
        previous_pin = self.client_pins.get(pin_key)
        self.client_pins[pin_key] = (job_id, resolved[0])
        if previous_pin is not None and previous_pin != (job_id, resolved[0]):
            for flow_id in tuple(self.client_flows.get(client_id, ())):
                live = self.flows.get(flow_id)
                if live is not None and not live.released and flow_id != request_flow.id:
                    await self._disconnect_active(flow_id, live)
        granted_ns = lease.granted_ns if lease is not None else time.monotonic_ns()
        request_flow.metadata.update(dylen_request_id=request_id, dylen_job_id=job_id, dylen_granted_ns=granted_ns)
        request_flow.request.headers[DYLEN_REQUEST_HEADER] = request_id
        await self._journal(
            "lease_granted",
            request_id=request_id,
            job_id=job_id,
            granted_ns=granted_ns,
            rate_exception="rate" in waived,
            request_count_exception="request_count" in waived,
            sent_count=self.sent_count,
        )
        if request_flow.request.scheme == "https":
            parsed = urlsplit(request_flow.request.url)
            origin = f"https://{parsed.netloc}"
            for trust in self.config.get("scope", {}).get("tls_fingerprint_trust", []):
                approved_origin = str(trust.get("logical_origin", "")).rstrip("/")
                expires = datetime.fromisoformat(str(trust.get("expires_at", "")))
                if approved_origin != origin or expires.timestamp() <= time.time() or trust.get("endpoint_ip") != resolved[0] or int(trust.get("endpoint_port", 0)) != request_flow.server_conn.address[1]:
                    continue
                try:
                    result = await asyncio.to_thread(pinned_http_exchange, host=request_flow.request.host, address=resolved[0], port=request_flow.server_conn.address[1], fingerprint=str(trust["fingerprint_sha256"]), method=request_flow.request.method, path=request_flow.request.path, headers=list(request_flow.request.headers.items()), body=request_flow.request.raw_content or b"", maximum=int(self.config.get("scope", {}).get("max_response_bytes", 10_485_760)))
                except TLSPinMismatch as mismatch:
                    if lease is not None:
                        await self.scheduler.release(lease)
                        lease = None
                    self._deny(request_flow, request_id, "tls_pin_changed")
                    await self._journal("tls_pin_mismatch", request_id=request_id, job_id=job_id, host=mismatch.host, observed_fingerprint=mismatch.observed, expected_fingerprint=mismatch.expected, chain_der=mismatch.chain_der)
                    return
                response_headers = [(name.encode("ascii"), value.encode("latin-1")) for name, value in result["headers"] if name.lower() not in {"transfer-encoding", "content-length", "connection"}]
                request_flow.response = http.Response.make(result["status"], result["body"], response_headers)
                pinned = result["tls"]
                cipher = pinned.get("cipher")
                cipher_name = cipher[0] if isinstance(cipher, (list, tuple)) and cipher else cipher
                self._stamp_target_tls(request_flow, {
                    "fingerprint_sha256": str(pinned.get("fingerprint_sha256") or ""),
                    "version": str(pinned.get("version") or ""),
                    "cipher": str(cipher_name or ""),
                    "chain_length": len(pinned.get("chain_der_base64") or []),
                    "validation": "operator_pinned",
                })
                await self._journal("target_tls", request_id=request_id, **result["tls"])
                break

    async def response(self, request_flow: http.HTTPFlow) -> None:
        """Release after the upstream response has been received."""
        await self._finish(request_flow, "response")

    def responseheaders(self, request_flow: http.HTTPFlow) -> None:
        """Stream bounded upstream bodies instead of retaining whole proxy flows."""
        if request_flow.id not in self.flows or request_flow.response is None:
            return
        if request_flow.metadata.get("dylen_denied") is None:
            # Headers must be stamped here: bodies stream, so by the time the
            # response hook runs the headers are already on the wire.
            request_flow.response.headers.pop(DYLEN_ERROR_HEADER, None)
            request_flow.response.headers.pop(DYLEN_TLS_HEADER, None)
            request_flow.response.headers[DYLEN_REQUEST_HEADER] = self.flows[request_flow.id].request_id
            if request_flow.request.scheme == "https":
                self._stamp_target_tls(request_flow)
        received = 0
        maximum = int(self.config.get("scope", {}).get("max_response_bytes", 10_485_760))

        def stream(chunk: bytes) -> bytes:
            """Abort the actual upstream exchange once its approved cap is crossed."""
            nonlocal received
            received += len(chunk)
            if received > maximum:
                request_flow.metadata["dylen_truncated"] = True
                request_flow.kill()
                self._journal_sync("response_truncated", request_id=request_flow.metadata.get("dylen_request_id"), received=received)
                return b""
            return chunk

        request_flow.response.stream = stream

    async def error(self, request_flow: http.HTTPFlow) -> None:
        """Release after an upstream error."""
        await self._journal("error_detail", error=str(request_flow.error), url=request_flow.request.url)
        await self._finish(request_flow, "error")

    def client_disconnected(self, client: Client) -> None:
        """Cancel queued addon tasks belonging to a disconnected client."""
        client_id = str(client.id)
        asyncio.create_task(self._journal("client_disconnected", client_id=client_id))
        self.connection_tokens.pop(client_id, None)
        for key in [key for key in self.client_pins if key[0] == client_id]:
            del self.client_pins[key]
        for job_id, request_id in tuple(self.client_pending.pop(client_id, ())):
            asyncio.create_task(self.scheduler.cancel(job_id, request_id))
        for flow_id in tuple(self.client_flows.pop(client_id, ())):
            state = self.flows.get(flow_id)
            if state is not None and not state.released:
                asyncio.create_task(self._disconnect_active(flow_id, state))

    async def _disconnect_active(self, flow_id: str, state: _FlowState) -> None:
        """Release one granted exchange when its client disappears."""
        current = self.flows.pop(flow_id, None)
        if current is None or current.released:
            return
        current.released = True
        current.request_flow.kill()
        if current.lease is not None:
            await self.scheduler.release(current.lease)
        await self._journal("client_active_canceled", request_id=current.request_id, job_id=current.job_id)

    async def http_connect(self, connect_flow: http.HTTPFlow) -> None:
        """Bind HTTPS tunnel requests to one authenticated job capability."""
        await self._reload_config()
        token = self._bearer_token(connect_flow.request.headers.pop(PROXY_AUTHORIZATION, ""))
        capability = self._capability(token)
        if self.config_error or capability is None:
            connect_flow.response = http.Response.make(407, b"Proxy authorization required.", {DYLEN_ERROR_HEADER: "capability_denied"})
            await self._journal(
                "connect_denied",
                host=connect_flow.request.host,
                port=connect_flow.request.port,
                token_present=bool(token),
                configured_tokens=len(self.config.get("capabilities", {})),
                config_error=bool(self.config_error),
            )
            return
        self.connection_tokens[str(connect_flow.client_conn.id)] = token
        await self._journal(
            "tunnel",
            client_id=str(connect_flow.client_conn.id),
            job_id=str(capability.get("job_id")),
            host=connect_flow.request.host,
            port=connect_flow.request.port,
        )
        try:
            resolved = await self.resolver.resolve(connect_flow.request.host, policy_fingerprint=str(self.config.get("policy_fingerprint", "")), job_id=str(capability["job_id"]), canceled=lambda: not connect_flow.live or connect_flow.error is not None, journal=self._journal)
        except (OSError, TimeoutError, ValueError):
            resolved = []
        if not resolved:
            connect_flow.response = http.Response.make(502, b"The controlled request could not be sent.", {DYLEN_ERROR_HEADER: "dns_resolution_failed"})
            return
        self.client_pins[(str(connect_flow.client_conn.id), connect_flow.request.host.lower().rstrip("."), int(connect_flow.request.port))] = (str(capability["job_id"]), resolved[0])

    async def websocket_message(self, flow: http.HTTPFlow) -> None:
        """Pace and account each outgoing WebSocket application message."""
        data = flow.websocket
        message = data.messages[-1] if data is not None and data.messages else None
        if message is None or not message.from_client or message.injected:
            return
        # Only assembled TEXT (0x1) and BINARY (0x2) frames reach this hook;
        # ping/pong/close are forwarded without consuming request slots.
        if int(message.type) not in (0x1, 0x2):
            message.dropped = True
            return
        client_id = str(flow.client_conn.id)
        token = self.connection_tokens.get(client_id, "")
        capability = self._capability(token)
        request_id = uuid.uuid4().hex
        journal_base = {
            "request_id": request_id,
            "client_id": client_id,
            "token_present": bool(token),
            "known_connection": client_id in self.connection_tokens,
            "configured_tokens": len(self.config.get("capabilities", {})),
            "config_error": bool(self.config_error),
        }
        if self.config_error or capability is None:
            message.dropped = True
            await self._journal("denied", reason="capability_denied", **journal_base)
            return
        maximum = int(self.config.get("scope", {}).get("max_request_body_bytes", 0))
        if maximum > 0 and len(message.content) > maximum:
            message.dropped = True
            await self._journal("blocked", job_id=str(capability.get("job_id")), reason="websocket_message_limit", **journal_base)
            return
        job_id = str(capability["job_id"])
        try:
            lease = await self.scheduler.acquire(job_id, request_id, canceled=lambda: not flow.live or flow.error is not None)
        except (asyncio.CancelledError, RuntimeError):
            message.dropped = True
            await self._journal("denied", reason="queue_canceled", **journal_base)
            return
        try:
            await self._reserve_dns_credit(job_id=job_id, request_id=request_id, kind="websocket")
            await self._journal(
                "websocket_message", job_id=job_id, direction="outgoing",
                message_bytes=len(message.content), opcode=int(message.type), **journal_base,
            )
        except (OSError, RuntimeError, TimeoutError, ValueError):
            message.dropped = True
            await self._journal("denied", reason="websocket_not_scheduled", **journal_base)
        finally:
            await self.scheduler.release(lease)

    async def websocket_end(self, flow: http.HTTPFlow) -> None:
        """Forget one closed WebSocket connection without retaining its identity."""
        client_id = str(flow.client_conn.id)
        self.connection_tokens.pop(client_id, None)
        await self._journal("websocket_end", client_id=client_id)

    def server_connect(self, data: Any) -> None:
        """Pin every upstream connection to an authorized resolved destination."""
        try:
            host = str(data.server.address[0]).lower().rstrip(".")
            port = int(data.server.address[1])
        except (IndexError, TypeError, ValueError):
            data.server.error = "connect_not_bound"
            return
        client_id = str(data.client.id)
        pinned = self.client_pins.get((client_id, host, port))
        if pinned is None:
            data.server.error = "connect_not_bound"
            try:
                self._journal_sync("connect_denied", client_id=client_id, host=host, port=port)
            except (OSError, ValueError, RuntimeError):
                pass
            return
        data.server.address = (pinned[1], port)
        try:
            self._journal_sync("connect_pinned", client_id=client_id, host=host, port=port)
        except (OSError, ValueError, RuntimeError):
            data.server.error = "connect_not_bound"

    async def done(self) -> None:
        """Fail queued work closed on gateway shutdown."""
        if self._config_watcher is not None:
            self._config_watcher.cancel()
            await asyncio.gather(self._config_watcher, return_exceptions=True)
        await self.scheduler.close()
        if self._operations is not None:
            self._operations.close()
            await self._operations.wait_closed()

    async def _watch_config(self) -> None:
        """Apply controller revocations even when no new request enters the addon."""
        while True:
            await asyncio.sleep(0.1)
            before = {
                str(value.get("job_id")) if isinstance(value, dict) else str(value)
                for value in self.config.get("capabilities", {}).values()
            }
            await self._reload_config()
            after = {
                str(value.get("job_id")) if isinstance(value, dict) else str(value)
                for value in self.config.get("capabilities", {}).values()
            }
            for job_id in before - after:
                await self.scheduler.cancel_job(job_id)
                await self._journal("job_revoked", job_id=job_id)

    async def _finish(self, request_flow: http.HTTPFlow, outcome: str) -> None:
        state = self.flows.pop(request_flow.id, None)
        if state is None or state.released:
            return
        state.released = True
        await self._journal(outcome, request_id=state.request_id, job_id=state.job_id, timestamp_ns=time.monotonic_ns())
        if state.lease is not None:
            await self.scheduler.release(state.lease)
        flow_ids = self.client_flows.get(state.client_id)
        if flow_ids is not None:
            flow_ids.discard(request_flow.id)
            if not flow_ids:
                self.client_flows.pop(state.client_id, None)

    def _stamp_target_tls(self, request_flow: http.HTTPFlow, metadata: dict[str, Any] | None = None) -> None:
        """Attach bounded upstream certificate metadata to one controlled response."""
        response = request_flow.response
        if response is None:
            return

        # Never trust a target-supplied value: remove it, then stamp the
        # certificate the gateway itself verified.
        response.headers.pop(DYLEN_TLS_HEADER, None)
        metadata = metadata or request_flow.metadata.get("dylen_target_tls")
        if metadata is None:
            chain = list(request_flow.server_conn.certificate_list or ())
            if not chain:
                return
            metadata = _certificate_metadata(
                chain[0],
                tls_version=request_flow.server_conn.tls_version,
                cipher=request_flow.server_conn.cipher,
                chain_length=len(chain),
            )
        request_flow.metadata["dylen_target_tls"] = metadata
        encoded = base64.b64encode(json.dumps(metadata, separators=(",", ":"), sort_keys=True).encode("utf-8")).decode("ascii")
        if len(encoded) > 12_000:
            # The bounded fields normally stay well below this. If a target
            # still produces an outsized value, keep the identity fields.
            metadata = {key: metadata[key] for key in ("fingerprint_sha256", "version", "cipher", "chain_length", "validation") if key in metadata}
            encoded = base64.b64encode(json.dumps(metadata, separators=(",", ":"), sort_keys=True).encode("utf-8")).decode("ascii")
        response.headers[DYLEN_TLS_HEADER] = encoded

    def _deny(self, request_flow: http.HTTPFlow, request_id: str, reason: str) -> None:
        request_flow.metadata["dylen_denied"] = reason
        request_flow.response = http.Response.make(
            599,
            b"The controlled request could not be sent.",
            {DYLEN_ERROR_HEADER: reason, DYLEN_REQUEST_HEADER: request_id, "content-type": "text/plain"},
        )

    def _authorize_request(self, request_flow: http.HTTPFlow, capability: dict[str, Any], *, resolved: list[str] | None = None) -> tuple[bool, str]:
        """Apply infrastructure, scope, exact-action and body controls before send."""
        request = request_flow.request
        upgrade = request.headers.get("upgrade", "")
        if request.method.upper() == "CONNECT" or (upgrade and upgrade.lower() != "websocket"):
            return False, "unsupported_transport"
        # A WebSocket upgrade is one ordinary HTTP request here; each subsequent
        # application message is scheduled separately in websocket_message.
        host = request.host.lower().rstrip(".")
        resolved_ips = list(resolved or [])
        address = request_flow.server_conn.ip_address
        if not resolved_ips and address is not None:
            resolved_ips.append(str(address[0]))
        scope = self.config.get("scope", {})
        infrastructure = check_infrastructure(host, resolved_ips, dynamic_denied_ips=scope.get("dynamic_denied_ips", []))
        if not infrastructure.allowed:
            return False, "infrastructure_denied"
        url = request.url
        binding = self._local_binding(url)
        if binding is not None and int(binding["endpoint_port"]) in scope.get("host_control_ports", []):
            return False, "infrastructure_port_denied"
        exact = capability.get("requests", [])
        exact_match = next((
            item for item in exact
            if isinstance(item, dict)
            and str(item.get("method", "")).upper() == request.method.upper()
            and str(item.get("url", "")) == url
        ), None)
        allowed, excluded = self._scope_rules(scope)
        if first_match(excluded, url, "url") is not None:
            return False, "scope_excluded"
        if first_match(allowed, url, "url") is None and not (isinstance(exact_match, dict) and exact_match.get("scope_once") is True):
            return False, "scope_denied"
        if any(first_match(excluded, value, "ip") is not None for value in resolved_ips):
            return False, "scope_resolved_excluded"
        ranges = [rule for rule in allowed if rule.kind in {"ip", "cidr"}]
        if resolved_ips and ranges and not all(first_match(ranges, value, "ip") is not None for value in resolved_ips):
            return False, "scope_resolved_denied"
        automatic = {str(method).upper() for method in scope.get("automatic_methods", [])}
        if exact_match is None and (request.method.upper() not in automatic or path_requires_review(request.path, [str(pattern) for pattern in scope.get("review_paths", [])])):
            return False, "policy_review_required"
        maximum = int(scope.get("max_request_body_bytes", 0))
        if isinstance(exact_match, dict):
            maximum = max(maximum, int(exact_match.get("body_limit", 0)))
            expected_body = exact_match.get("body_sha256")
            if expected_body is not None and hashlib.sha256(request.raw_content or b"").hexdigest() != expected_body:
                return False, "approved_body_changed"
        length = request.headers.get("content-length")
        if maximum < 1 or (length and (not length.isdigit() or int(length) > maximum)):
            return False, "request_body_limit"
        if request.raw_content is not None and len(request.raw_content) > maximum:
            return False, "request_body_limit"
        return True, "allowed"

    def _local_binding(self, url: str) -> dict[str, Any] | None:
        """Match an approved logical origin without resolving routing aliases."""
        parsed = urlsplit(url)
        origin = (parsed.scheme, parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
        for binding in self.config.get("scope", {}).get("local_target_bindings", []):
            candidate = urlsplit(str(binding.get("logical_origin") or ""))
            if origin == (candidate.scheme, candidate.hostname, candidate.port or (443 if candidate.scheme == "https" else 80)):
                return binding
        return None

    @staticmethod
    def _exception_allows(request_flow: http.HTTPFlow, capability: dict[str, Any]) -> dict[str, Any] | None:
        exception = capability.get("exception")
        if not isinstance(exception, dict) or float(exception.get("expires_unix", 0)) <= time.time():
            return None
        request = request_flow.request
        scheme = request.scheme.lower()
        port = request.port
        destinations = {str(value).lower().rstrip(".") for value in exception.get("destinations", [])}
        protocols = {str(value).lower() for value in exception.get("protocols", [])}
        ports = {int(value) for value in exception.get("ports", []) if isinstance(value, int)}
        if request.host.lower().rstrip(".") not in destinations or scheme not in protocols or port not in ports:
            return None
        waived = set(exception.get("waived_controls", []))
        return exception if waived and waived.issubset({"rate", "request_count"}) and "rate" in waived else None

    def _scope_rules(self, scope: dict[str, Any]) -> tuple[list[RuleEntry], list[RuleEntry]]:
        """Return cached (allowed, excluded) rules; parsing runs once per policy snapshot."""
        key = json.dumps(
            {
                "fingerprint": scope.get("policy_fingerprint", self.config.get("policy_fingerprint")),
                "targets": scope.get("targets", []),
                "overrides": scope.get("overrides", []),
                "excluded": scope.get("excluded", []),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        if key != self._rules_cache_key:
            allowed = [*self._rules(scope.get("targets", [])), *self._rules(scope.get("overrides", []))]
            excluded = self._rules(scope.get("excluded", []))
            self._rules_cache = (allowed, excluded)
            self._rules_cache_key = key
        return self._rules_cache

    @staticmethod
    def _rules(values: object) -> list[RuleEntry]:
        if not isinstance(values, list):
            return []
        rules: list[RuleEntry] = []
        for item in values:
            if not isinstance(item, dict):
                continue
            kind = item.get("kind")
            value = item.get("value")
            if kind in {"domain", "wildcard", "cidr", "ip", "url"} and isinstance(value, str):
                rules.append(RuleEntry(kind, value))  # type: ignore[arg-type]
        return rules

    @staticmethod
    def _bearer_token(value: str) -> str:
        scheme, _, token = value.partition(" ")
        return token if scheme.lower() == "bearer" else ""

    async def _journal(self, event: str, **fields: Any) -> None:
        async with self._journal_lock:
            self._journal_sync(event, **fields)

    def _journal_sync(self, event: str, **fields: Any) -> None:
        """Append and fsync one bounded gateway lifecycle record."""
        if self.journal_path.exists() and self.journal_path.stat().st_size >= 64 * 1024 * 1024:
            raise RuntimeError("gateway journal capacity is exhausted")
        record = {"event": event, "monotonic_ns": time.monotonic_ns(), **fields}
        payload = json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n"
        self.journal_path.parent.mkdir(parents=True, exist_ok=True)
        with self.journal_path.open("a", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())


_gateway = EngagementGateway()
_gateway._journal_sync(
    "gateway_imported",
    capabilities=len(_gateway.config.get("capabilities", {})),
    interval_ns=_gateway.scheduler.rate.interval_nanoseconds,
)


def running() -> None:
    """Register module-script readiness with mitmproxy's stable script API."""
    _gateway.running()


async def request(request_flow: http.HTTPFlow) -> None:
    """Delegate a complete HTTP request to the controlled gateway."""
    try:
        await _gateway.request(request_flow)
    except (OSError, RuntimeError, ValueError, TypeError, AttributeError) as error:
        # Mitmproxy logs addon exceptions and can otherwise continue forwarding.
        # Terminate this flow before propagating an infrastructure failure.
        request_flow.kill()
        frames = traceback.extract_tb(error.__traceback__)
        location = frames[-1] if frames else None
        await _gateway._journal("internal_failure", request_id=request_flow.metadata.get("dylen_request_id"), error_type=type(error).__name__, location=f"{Path(location.filename).name}:{location.lineno}:{location.name}" if location else "unknown")
        state = _gateway.flows.pop(request_flow.id, None)
        if state is not None and state.lease is not None:
            await _gateway.scheduler.release(state.lease)
        ctx.log.error("Controlled gateway request stopped after an internal failure.")


async def requestheaders(request_flow: http.HTTPFlow) -> None:
    """Bind the authorized destination before any upstream bytes flow."""
    try:
        await _gateway.requestheaders(request_flow)
    except (OSError, RuntimeError, ValueError, TypeError, AttributeError) as error:
        # Never leave an unbound upstream path open after an internal failure.
        request_flow.response = http.Response.make(599, b"The controlled request could not be sent.", {DYLEN_ERROR_HEADER: "requestheaders_failed"})
        ctx.log.error(f"Controlled gateway request headers stopped after an internal failure: {type(error).__name__}.")


async def response(request_flow: http.HTTPFlow) -> None:
    """Delegate an upstream response to the controlled gateway."""
    await _gateway.response(request_flow)


def responseheaders(request_flow: http.HTTPFlow) -> None:
    """Enforce response streaming limits at the upstream boundary."""
    _gateway.responseheaders(request_flow)


async def error(request_flow: http.HTTPFlow) -> None:
    """Delegate an upstream failure to the controlled gateway."""
    await _gateway.error(request_flow)


def client_disconnected(client: Client) -> None:
    """Cancel queued work for a disconnected client."""
    _gateway.client_disconnected(client)


async def http_connect(connect_flow: http.HTTPFlow) -> None:
    """Bind an HTTPS tunnel to an authenticated job before it is established."""
    try:
        await _gateway.http_connect(connect_flow)
    except (OSError, RuntimeError, ValueError, TypeError, AttributeError) as error:
        # Never leave an unauthenticated tunnel open after an internal failure.
        connect_flow.response = http.Response.make(502, b"The controlled request could not be sent.", {DYLEN_ERROR_HEADER: "connect_failed"})
        ctx.log.error(f"Controlled gateway tunnel stopped after an internal failure: {type(error).__name__}.")


async def websocket_message(flow: http.HTTPFlow) -> None:
    """Pace one outgoing WebSocket application message; drop it on any failure."""
    try:
        await _gateway.websocket_message(flow)
    except (OSError, RuntimeError, ValueError, TypeError, AttributeError) as error:
        data = flow.websocket
        if data is not None and data.messages:
            data.messages[-1].dropped = True
        ctx.log.error(f"Controlled gateway WebSocket message stopped after an internal failure: {type(error).__name__}.")


async def websocket_end(flow: http.HTTPFlow) -> None:
    """Release one closed WebSocket connection without retaining its identity."""
    try:
        await _gateway.websocket_end(flow)
    except (OSError, RuntimeError, ValueError, TypeError, AttributeError) as error:
        ctx.log.error(f"Controlled gateway WebSocket close stopped after an internal failure: {type(error).__name__}.")


def tls_clienthello(data: tls.ClientHelloData) -> None:
    """Use the CONNECT IP identity instead of the proxy's local IP for certificates."""
    context = data.context
    if context.client.sni or context.server.address is None:
        return
    host = context.server.address[0]
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return
    # IP TLS clients omit SNI. Mitmproxy otherwise adds its loopback listener
    # to the generated SANs, which is outside the constrained signing scope.
    context.client.sni = str(address)


def server_connect(data: Any) -> None:
    """Pin every upstream connection to an authorized resolved destination."""
    try:
        _gateway.server_connect(data)
    except (OSError, RuntimeError, ValueError, TypeError, AttributeError) as error:
        try:
            data.server.error = "connect_not_bound"
        except (AttributeError, TypeError):
            pass
        ctx.log.error(f"Controlled gateway connection stopped before establishment: {type(error).__name__}.")


async def done() -> None:
    """Close the gateway scheduler."""
    await _gateway.done()


def tcp_start(connection: tcp.TCPFlow) -> None:
    """Reject opaque TCP because it has no managed request accounting."""
    connection.kill()


def udp_start(connection: udp.UDPFlow) -> None:
    """Reject opaque UDP because it has no managed request accounting."""
    connection.kill()

