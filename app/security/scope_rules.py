"""Dependency-free deterministic scope matching shared with the gateway."""

from __future__ import annotations

import fnmatch
import ipaddress
from dataclasses import dataclass
from typing import Literal, Sequence
from urllib.parse import urlsplit

ScopeKind = Literal["domain", "wildcard", "cidr", "ip", "url"]


@dataclass(frozen=True)
class RuleEntry:
    """One normalized scope or infrastructure rule."""

    kind: ScopeKind
    value: str


def host_of(target: str, kind: str) -> str:
    """Return the normalized host represented by a target."""
    if kind == "url":
        return (urlsplit(target).hostname or "").lower().rstrip(".")
    return target.lower().rstrip(".")


def matches(entry: RuleEntry, target: str, kind: str, *, dns_lookup: bool = False) -> bool:
    """Return whether a normalized entry matches the concrete target."""
    host = host_of(target, kind)
    value = entry.value.lower().rstrip(".")
    if entry.kind == "domain":
        return kind in {"domain", "url"} and host == value
    if entry.kind == "wildcard":
        suffix = value[2:] if value.startswith("*.") else value
        return host.endswith(f".{suffix}") and host != suffix
    if entry.kind == "ip":
        return _is_ip(host) and ipaddress.ip_address(host) == ipaddress.ip_address(value)
    if entry.kind == "cidr":
        if kind == "cidr":
            return ipaddress.ip_network(host, strict=False).subnet_of(ipaddress.ip_network(value, strict=False))
        return _is_ip(host) and ipaddress.ip_address(host) in ipaddress.ip_network(value, strict=False)
    if entry.kind == "url":
        entry_url = urlsplit(entry.value)
        if dns_lookup and kind == "domain":
            return host == (entry_url.hostname or "").lower().rstrip(".")
        parsed = urlsplit(target)
        return kind == "url" and (
            parsed.scheme.lower(), parsed.hostname, parsed.port or _default_port(parsed.scheme)
        ) == (entry_url.scheme.lower(), entry_url.hostname, entry_url.port or _default_port(entry_url.scheme))
    return False


def first_match(entries: Sequence[RuleEntry], target: str, kind: str, *, dns_lookup: bool = False) -> RuleEntry | None:
    """Return the first matching entry."""
    return next((entry for entry in entries if matches(entry, target, kind, dns_lookup=dns_lookup)), None)


def path_requires_review(path: str, patterns: Sequence[str]) -> bool:
    """Match one URL path against explicit review patterns."""
    return any(fnmatch.fnmatch(path or "/", pattern) for pattern in patterns)


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def _default_port(scheme: str) -> int | None:
    return {"http": 80, "https": 443, "ws": 80, "wss": 443}.get(scheme.lower())

