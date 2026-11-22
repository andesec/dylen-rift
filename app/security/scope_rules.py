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
    return _split_host_port(target)[0]


def matches(entry: RuleEntry, target: str, kind: str, *, dns_lookup: bool = False) -> bool:
    """Return whether a normalized entry matches the concrete target."""
    host = host_of(target, kind)
    value = entry.value.lower().rstrip(".")
    if entry.kind == "domain":
        return kind in {"domain", "url"} and _host_matches(value, host)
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
        entry_host = (entry_url.hostname or "").lower().rstrip(".")
        entry_port = entry_url.port or _default_port(entry_url.scheme)
        if kind == "domain":
            _, target_port = _split_host_port(target)
            return _host_matches(entry_host, host) and (dns_lookup or target_port is None or target_port == entry_port)
        parsed = urlsplit(target)
        parsed_host = (parsed.hostname or "").lower().rstrip(".")
        return (
            kind == "url"
            and parsed.scheme.lower() == entry_url.scheme.lower()
            and (parsed.port or _default_port(parsed.scheme)) == entry_port
            and _host_matches(entry_host, parsed_host)
        )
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


def _host_matches(rule_host: str, target_host: str) -> bool:
    """Return True when target_host matches rule_host or its www companion."""
    if target_host == rule_host:
        return True
    if not rule_host or "." not in rule_host or _is_ip(rule_host):
        return False
    return not rule_host.startswith("www.") and target_host == f"www.{rule_host}"


def _split_host_port(value: str) -> tuple[str, int | None]:
    """Split a non-URL host or authority token into its lowercased host and optional port."""
    cleaned = value.strip().lower().rstrip(".")
    if cleaned.startswith("["):
        end = cleaned.find("]")
        if end != -1:
            host = cleaned[1:end]
            rest = cleaned[end + 1:]
            if rest.startswith(":") and rest[1:].isdigit():
                return host, int(rest[1:])
            return host, None
    if cleaned.count(":") == 1:
        host, _, port = cleaned.partition(":")
        if port.isdigit():
            return host.rstrip("."), int(port)
    return cleaned, None

