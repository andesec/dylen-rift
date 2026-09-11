"""Interop with the two most-used scope formats: HackerOne structured scope and
Burp Suite scope settings JSON.

The native YAML document stays canonical because it must carry the typed
authorization, criticality, and the hard-deny list. These helpers convert only
at the boundary, and fail closed: anything they cannot represent exactly is
reported as skipped rather than widened.
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import ValidationError

from app.engagement.models import ScopeDocument, ScopeTarget
from app.exceptions import EngagementError
from app.security.targets import classify_target

ScopeFormat = Literal["native", "hackerone", "burp"]

# HackerOne asset types that map to something the scope gate can enforce.
_H1_NETWORK_TYPES = {"url", "domain", "wildcard", "cidr", "ip", "ip_address"}

_H1_SEVERITY = {
    "critical": "critical",
    "high": "high",
    "medium": "medium",
    "low": "low",
    "none": "info",
}


@dataclass
class LoadedScope:
    """A parsed scope file, either a full native document or just target lists."""

    format: ScopeFormat
    document: ScopeDocument | None = None
    targets: list[ScopeTarget] = field(default_factory=list)
    excluded: list[ScopeTarget] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def load_scope_file(path: Path) -> LoadedScope:
    """Read a scope file and normalize it from native/HackerOne/Burp format."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise EngagementError(f"Could not read scope file: {path.name}") from exc

    if path.suffix.lower() == ".csv":
        return parse_hackerone_csv(text)

    data = _parse_structured(text, path.name)
    detected = detect_format(data)
    if detected == "burp":
        return parse_burp(data)
    if detected == "hackerone":
        return parse_hackerone(data)
    return _native_document(data, path.name)


def detect_format(data: Any) -> ScopeFormat:
    """Detect native/HackerOne/Burp from a parsed document's shape."""
    if isinstance(data, dict):
        target = data.get("target")
        if isinstance(target, dict) and "scope" in target:
            return "burp"
        if "data" in data or "asset_type" in data:
            return "hackerone"
        return "native"
    if isinstance(data, list):
        return "hackerone"
    return "native"


def parse_hackerone(data: Any) -> LoadedScope:
    """Convert HackerOne structured-scope JSON into target lists."""
    items = _hackerone_items(data)
    targets: list[ScopeTarget] = []
    excluded: list[ScopeTarget] = []
    skipped: list[str] = []
    for attrs in items:
        asset_type = str(attrs.get("asset_type", "")).strip().lower()
        identifier = str(attrs.get("asset_identifier", "") or "").strip()
        if not identifier:
            continue
        if asset_type not in _H1_NETWORK_TYPES:
            skipped.append(f"{asset_type or 'unknown'}: {identifier}")
            continue
        kind = _hackerone_kind(asset_type, identifier)
        if kind is None:
            skipped.append(f"{asset_type}: {identifier} (unsupported pattern)")
            continue
        target = ScopeTarget(
            kind=kind,
            value=identifier,
            criticality=_H1_SEVERITY.get(str(attrs.get("max_severity", "")).lower(), "medium"),
            note=attrs.get("instruction") or attrs.get("reference"),
        )
        if attrs.get("eligible_for_submission") is False:
            excluded.append(target)
        else:
            targets.append(target)
    return LoadedScope(format="hackerone", targets=targets, excluded=excluded, skipped=skipped)


def parse_hackerone_csv(text: str) -> LoadedScope:
    """Convert a HackerOne scope CSV export into target lists."""
    try:
        dialect = csv.Sniffer().sniff(text[:2048], delimiters=",;")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    items: list[dict[str, Any]] = []
    for row in reader:
        normalized = {str(key).strip().lower(): value for key, value in row.items() if key}
        items.append(
            {
                "asset_type": normalized.get("asset_type"),
                "asset_identifier": normalized.get("identifier") or normalized.get("asset_identifier"),
                "eligible_for_submission": _as_bool(normalized.get("eligible_for_submission")),
                "max_severity": normalized.get("max_severity"),
                "instruction": normalized.get("instruction") or normalized.get("description"),
                "reference": normalized.get("reference"),
            }
        )
    return parse_hackerone(items)


def parse_burp(data: Any) -> LoadedScope:
    """Convert Burp Suite scope settings JSON, conservatively.

    Only plain host/wildcard/IP/CIDR include or exclude rules are accepted;
    path- or port-restricted rules are reported as skipped because the gate
    cannot represent them without broadening scope.
    """
    scope = ((data or {}).get("target") or {}).get("scope") or {}
    targets, skipped = _burp_rules(scope.get("include") or [])
    excluded, skipped_excluded = _burp_rules(scope.get("exclude") or [])
    return LoadedScope(format="burp", targets=targets, excluded=excluded, skipped=[*skipped, *skipped_excluded])


def _parse_structured(text: str, name: str) -> Any:
    """Parse JSON, falling back to YAML, raising a user-facing error on failure."""
    stripped = text.lstrip()
    if stripped.startswith(("{", "[")):
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise EngagementError(f"Scope file is not valid JSON: {name}") from exc
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise EngagementError(f"Scope file is not valid YAML: {name}") from exc


def _native_document(data: Any, name: str) -> LoadedScope:
    """Validate a native scope document."""
    try:
        return LoadedScope(format="native", document=ScopeDocument.model_validate(data))
    except ValidationError as exc:
        raise EngagementError(f"Scope file is invalid: {exc.error_count()} validation error(s)") from exc


def _hackerone_items(data: Any) -> list[dict[str, Any]]:
    """Return the asset attribute mappings from HackerOne JSON."""
    if isinstance(data, dict) and "data" in data:
        data = data["data"]
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return []
    items: list[dict[str, Any]] = []
    for entry in data:
        if not isinstance(entry, dict):
            continue
        attrs = entry.get("attributes")
        items.append(attrs if isinstance(attrs, dict) else entry)
    return items


def _hackerone_kind(asset_type: str, identifier: str) -> str | None:
    """Map one HackerOne asset to a gate kind, or None when unsupported."""
    if asset_type == "wildcard":
        return "wildcard" if identifier.startswith("*.") else None
    if asset_type == "cidr":
        return "cidr"
    if asset_type == "ip_address":
        return "ip"
    if identifier.startswith("*."):
        return "wildcard"
    kind = classify_target(identifier)
    if kind in {"url", "domain"}:
        return kind
    return None


def _burp_rules(rules: list[Any]) -> tuple[list[ScopeTarget], list[str]]:
    """Convert Burp include/exclude rules, skipping anything inexact."""
    targets: list[ScopeTarget] = []
    skipped: list[str] = []
    for rule in rules:
        if not isinstance(rule, dict) or not rule.get("enabled", True):
            continue
        host = str(rule.get("host", "")).strip()
        port = str(rule.get("port", "")).strip()
        protocol = str(rule.get("protocol", "any")).strip().lower()
        file_pattern = str(rule.get("file", "")).strip()
        if not host:
            skipped.append("rule with no host")
            continue
        if file_pattern and file_pattern not in {"^/.*", "/.*"}:
            skipped.append(f"{host} (path-restricted; add it to the native scope manually)")
            continue
        parsed = _burp_host(host)
        if parsed is None:
            skipped.append(f"{host} (unsupported pattern)")
            continue
        kind, value = parsed
        if port:
            targets.extend(_burp_port_targets(kind, value, port, protocol, skipped, host))
            continue
        if protocol in {"http", "https"}:
            if kind in {"domain", "ip"}:
                targets.append(ScopeTarget(kind="url", value=f"{protocol}://{value}"))
            else:
                skipped.append(f"{host} (protocol-restricted wildcard/CIDR; add it to the native scope manually)")
            continue
        targets.append(ScopeTarget(kind=kind, value=value))
    return targets, skipped


def _burp_port_targets(
    kind: str, value: str, port: str, protocol: str, skipped: list[str], host: str
) -> list[ScopeTarget]:
    """Represent a port-scoped Burp host as URL origins, or skip it."""
    if kind not in {"domain", "ip"}:
        skipped.append(f"{host}:{port} (port with a wildcard/CIDR pattern)")
        return []
    schemes = [protocol] if protocol in {"http", "https"} else ["http", "https"]
    return [ScopeTarget(kind="url", value=f"{scheme}://{value}:{port}") for scheme in schemes]


def _burp_host(host: str) -> tuple[str, str] | None:
    """Convert a Burp host regex/range into a gate kind and value."""
    pattern = host
    if pattern.startswith("^"):
        pattern = pattern[1:]
    if pattern.endswith("$"):
        pattern = pattern[:-1]
    if pattern.startswith(".*\\."):
        suffix = pattern[4:].replace("\\.", ".")
        return ("wildcard", f"*.{suffix}") if suffix else None
    unescaped = pattern.replace("\\.", ".")
    kind = classify_target(unescaped)
    if kind in {"domain", "ip", "cidr"}:
        return kind, unescaped
    return None


def _as_bool(value: Any) -> bool | None:
    """Parse a CSV boolean, returning None when absent."""
    if value is None or value == "":
        return None
    return str(value).strip().lower() in {"true", "1", "yes"}
