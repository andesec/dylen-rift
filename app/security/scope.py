"""Deterministic, fail-closed ScopeGate (Level 1).

Runs before every action and denies by default. It matches exact domains,
``*.domain`` wildcards, CIDRs, IPs, and URL origins; honours exclusions and the
hard-deny list; and resolves hostnames to record IPs. Shell commands are parsed
statically; anything whose destination cannot be proven is denied.

Known limitation: Level 1 trusts the parser to see the destination and is weaker
than a network chokepoint. Egress enforcement lands in M2/M5.
"""

from __future__ import annotations

import fnmatch
import ipaddress
import socket
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel

from app.security.targets import analyze_command, bounded_dns_lookup_hosts, classify_target, strip_host_port
from app.security.scope_rules import RuleEntry, matches

ScopeKind = Literal["domain", "wildcard", "cidr", "ip", "url"]
Decision = Literal["allow", "deny"]

Resolver = Callable[[str], list[str]]


class ScopeEntry(BaseModel):
    """One allowed or excluded target entry."""

    kind: ScopeKind
    value: str
    excluded: bool = False
    criticality: str = "medium"
    note: str | None = None


class HardDenyPattern(BaseModel):
    """One never-test pattern (immutable for the engagement)."""

    kind: ScopeKind
    pattern: str
    source: str = "builtin"
    note: str | None = None


@dataclass(frozen=True)
class ScopeDecision:
    """The gate's verdict for one target or command."""

    target_raw: str
    target_kind: str
    resolved_ips: list[str] = field(default_factory=list)
    decision: Decision = "deny"
    reason: str = ""
    rule_matched: str | None = None

    @property
    def allowed(self) -> bool:
        """Return True when the gate allows the target."""
        return self.decision == "allow"


def _default_resolve(host: str) -> list[str]:
    """Resolve a hostname to its IPs via the system resolver."""
    infos = socket.getaddrinfo(host, None)
    return list(dict.fromkeys(info[4][0] for info in infos))


class ScopeGate:
    """Deterministic scope matcher with injected DNS resolution."""

    def __init__(
        self,
        allowed: Sequence[ScopeEntry],
        excluded: Sequence[ScopeEntry] = (),
        hard_deny: Sequence[HardDenyPattern] = (),
        resolver: Resolver | None = None,
        overrides: Sequence[ScopeEntry] = (),
        approved_commands: Sequence[str] = (),
    ) -> None:
        self._allowed = [entry for entry in allowed if not entry.excluded]
        self._excluded = [entry for entry in allowed if entry.excluded] + list(excluded)
        self._hard_deny = list(hard_deny)
        self._resolve = resolver or _default_resolve
        self._overrides = list(overrides)
        self._approved_commands = set(approved_commands)

    async def check(self, target: str, *, approved_once: bool = False) -> ScopeDecision:
        """Check a single target and return an allow/deny verdict."""
        return await self._check_target(target, dns_lookup=False, approved_once=approved_once)

    async def check_preliminary(self, target: str, *, approved_once: bool = False) -> ScopeDecision:
        """Authorize a literal name before controlled DNS resolves its addresses."""
        kind = classify_target(target)
        if kind is None:
            return ScopeDecision(target, "unknown", reason="target is not a recognizable URL, host, IP, or CIDR")
        host = _host_of(target, kind)
        hard = self._match_hard_deny(target, host, kind)
        if hard is not None:
            return ScopeDecision(target, kind, reason=f"hard-deny pattern matched: {hard}", rule_matched=f"hard-deny:{hard}")
        override = self._match_entries(target, host, kind, self._overrides)
        if override is not None:
            return ScopeDecision(target, kind, [host] if kind == "ip" else [], "allow", "explicit target override matched", f"override:{_rule(override)}")
        excluded = None if approved_once else self._match_entries(target, host, kind, self._excluded)
        if excluded is not None:
            return ScopeDecision(target, kind, reason=f"target is excluded: {excluded.value}", rule_matched=f"excluded:{excluded.kind}:{excluded.value}")
        matched = self._match_entries(target, host, kind, self._allowed)
        if matched is None and approved_once:
            matched = ScopeEntry(kind="domain" if kind == "url" else kind, value=host)
        if matched is None:
            return ScopeDecision(target, kind, reason="target is not in the authorized scope")
        return ScopeDecision(target, kind, [host] if kind == "ip" else [], "allow", "target name matched authorized scope", _rule(matched))

    async def _check_target(self, target: str, *, dns_lookup: bool, approved_once: bool = False) -> ScopeDecision:
        """Permit URL-host matching only for the vetted DNS command path."""
        kind = classify_target(target)
        if kind is None:
            return ScopeDecision(target, "unknown", reason="target is not a recognizable URL, host, IP, or CIDR")

        host = _host_of(target, kind)

        hard = self._match_hard_deny(target, host, kind)
        if hard is not None:
            return ScopeDecision(target, kind, reason=f"hard-deny pattern matched: {hard}", rule_matched=f"hard-deny:{hard}")

        override = self._match_entries(target, host, kind, self._overrides, dns_lookup=dns_lookup)
        if override is not None:
            resolved = self._resolved_ips(host) if kind in {"domain", "url"} else ([host] if kind == "ip" else [])
            if not resolved and kind in {"domain", "url"} and not _is_ip(host):
                return ScopeDecision(target, kind, reason=f"could not resolve host '{host}'", rule_matched=_rule(override))
            hard_ip = self._match_resolved_hard_deny(resolved)
            if hard_ip is not None:
                return ScopeDecision(target, kind, resolved, "deny", f"resolved IP is hard-denied: {hard_ip}", f"hard-deny-ip:{hard_ip}")
            return ScopeDecision(target, kind, resolved, "allow", "explicit target override matched", f"override:{_rule(override)}")

        excluded = None if approved_once else self._match_entries(target, host, kind, self._excluded, dns_lookup=dns_lookup)
        if excluded is not None:
            return ScopeDecision(target, kind, reason=f"target is excluded: {excluded.value}", rule_matched=f"excluded:{excluded.kind}:{excluded.value}")

        matched = self._match_entries(target, host, kind, self._allowed, dns_lookup=dns_lookup)
        if matched is None and approved_once:
            matched = ScopeEntry(kind="domain" if kind == "url" else kind, value=host)
        if matched is None:
            return ScopeDecision(target, kind, reason="target is not in the authorized scope")

        resolved: list[str] = []
        if kind in {"domain", "url"}:
            resolved = self._resolved_ips(host)
            if not resolved and not _is_ip(host):
                return ScopeDecision(target, kind, reason=f"could not resolve host '{host}'", rule_matched=_rule(matched))
            hard_ip = self._match_resolved_hard_deny(resolved)
            if hard_ip is not None:
                return ScopeDecision(target, kind, resolved, "deny", f"resolved IP is hard-denied: {hard_ip}", f"hard-deny-ip:{hard_ip}")
            ip_excluded = None if approved_once else self._match_resolved_exclusions(resolved)
            if ip_excluded is not None:
                return ScopeDecision(target, kind, resolved, "deny", f"resolved IP is excluded: {ip_excluded}", "excluded-ip")
            if not approved_once and not self._resolved_ips_allowed(resolved):
                return ScopeDecision(target, kind, resolved, "deny", "a resolved IP is outside the allowed ranges", "allowed-ip")
        elif kind == "ip":
            resolved = [host]

        return ScopeDecision(target, kind, resolved, "allow", "target matched authorized scope", _rule(matched))

    async def check_command(self, command: str, *, approved_once: bool = False) -> ScopeDecision:
        """Check every statically extracted target in a shell command."""
        dns_hosts = bounded_dns_lookup_hosts(command)
        if dns_hosts:
            last: ScopeDecision | None = None
            for dns_host in dns_hosts:
                decision = await self._check_target(dns_host, dns_lookup=True, approved_once=approved_once)
                if not decision.allowed:
                    return ScopeDecision(command, "command", decision.resolved_ips, decision.decision, decision.reason, decision.rule_matched)
                last = decision
            assert last is not None
            return ScopeDecision(command, "command", last.resolved_ips, last.decision, last.reason, last.rule_matched)

        analysis = analyze_command(command)
        if analysis.is_opaque:
            if approved_once or command in self._approved_commands:
                return ScopeDecision(command, "command", decision="allow", reason="this exact opaque command was approved")
            return ScopeDecision(
                command,
                "command",
                decision="deny",
                reason=analysis.opaque_reason or "destination cannot be resolved statically",
            )

        if not analysis.targets:
            if analysis.is_network:
                return ScopeDecision(
                    command,
                    "command",
                    decision="deny",
                    reason=f"network tool '{analysis.tool}' has no statically resolvable target",
                )
            return ScopeDecision(command, "local", decision="allow", reason="local-only command")

        for target in analysis.targets:
            decision = await self.check(target, approved_once=approved_once)
            if not decision.allowed:
                return ScopeDecision(
                    command,
                    "command",
                    resolved_ips=decision.resolved_ips,
                    decision="deny",
                    reason=f"{target}: {decision.reason}",
                    rule_matched=decision.rule_matched,
                )
        return ScopeDecision(command, "command", decision="allow", reason="all extracted targets are in scope")

    def _match_hard_deny(self, target: str, host: str, kind: str) -> str | None:
        """Return the matched hard-deny pattern, if any."""
        for entry in self._hard_deny:
            pattern = entry.pattern.lower()
            if entry.kind in {"domain", "wildcard"} and (fnmatch.fnmatch(host, pattern) or fnmatch.fnmatch(host, f"*.{pattern}")):
                return pattern
            if entry.kind in {"ip", "cidr"} and _ip_matches(host, pattern):
                return pattern
            if entry.kind == "url" and _url_host(pattern) == host:
                return pattern
        return None

    def _match_entries(self, target: str, host: str, kind: str, entries: Sequence[ScopeEntry], *, dns_lookup: bool = False) -> ScopeEntry | None:
        """Return the first entry matching the target, if any."""
        for entry in entries:
            if _entry_matches(entry, target, host, kind, dns_lookup=dns_lookup):
                return entry
        return None

    def _resolved_ips(self, host: str) -> list[str]:
        """Resolve a host, returning an empty list on failure."""
        if _is_ip(host):
            return [host]
        try:
            return self._resolve(host)
        except OSError:
            return []

    def _match_resolved_exclusions(self, resolved: Sequence[str]) -> str | None:
        """Return an excluded IP/CIDR that a resolved IP falls into."""
        for ip in resolved:
            for entry in self._excluded:
                if entry.kind in {"ip", "cidr"} and _ip_matches(ip, entry.value):
                    return entry.value
        return None

    def _match_resolved_hard_deny(self, resolved: Sequence[str]) -> str | None:
        """Reject a hostname whose DNS answer reaches a hard-denied IP range."""
        for ip in resolved:
            for entry in self._hard_deny:
                if entry.kind in {"ip", "cidr"} and _ip_matches(ip, entry.pattern):
                    return entry.pattern
        return None

    def _resolved_ips_allowed(self, resolved: Sequence[str]) -> bool:
        """When IP/CIDR scope is declared, require every resolved IP to match it."""
        ranges = [entry for entry in self._allowed if entry.kind in {"ip", "cidr"}]
        if not ranges:
            return True
        return all(any(_ip_matches(ip, entry.value) for entry in ranges) for ip in resolved)


def _rule(entry: ScopeEntry) -> str:
    """Render a matched rule label for the decision row."""
    return f"{entry.kind}:{entry.value}"


def _entry_matches(entry: ScopeEntry, target: str, host: str, kind: str, *, dns_lookup: bool = False) -> bool:
    """Return True when a scope entry authorizes the target."""
    # Host rules match the parsed host; URL rules retain scheme/port or host:port tokens.
    scoped_target = target if kind == "url" or entry.kind == "url" else host
    return matches(RuleEntry(entry.kind, entry.value), scoped_target, kind, dns_lookup=dns_lookup)


def _ip_matches(value: str, pattern: str) -> bool:
    """Return True when an IP or CIDR lies within a pattern IP/CIDR."""
    try:
        if "/" in pattern:
            network = ipaddress.ip_network(pattern, strict=False)
            address = ipaddress.ip_address(value.split("/")[0])
            return address in network
        return ipaddress.ip_address(value.split("/")[0]) == ipaddress.ip_address(pattern)
    except ValueError:
        return False


def _is_ip(value: str) -> bool:
    """Return True when a value is a bare IP address."""
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


def _host_of(target: str, kind: str) -> str:
    """Return the comparable host for a target of a given kind.

    Kept distinct from scope_rules.host_of on purpose: this strips ports and
    CIDR suffixes before hard-deny matching, where scope_rules matches full
    targets. Unifying them would silently miss hard-deny rules with ports.
    """
    if kind == "url":
        return _url_host(target)
    if kind == "cidr":
        return target.split("/")[0]
    return strip_host_port(target).lower().rstrip(".")


def _url_host(value: str) -> str:
    """Return the lowercased hostname of a URL."""
    host = urlsplit(value).hostname or ""
    return host.lower().rstrip(".")
