"""Editable engagement configuration for scope, permissions, and discovery."""

from __future__ import annotations

import hashlib
import fnmatch
import os
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.config import dylen_home
from app.engagement.models import ScopeDocument, ScopeTarget
from app.security.permissions import PermissionRuleSpec, Preset
from app.security.scope import HardDenyPattern

ENGAGEMENT_CONFIG_NAME = "engagement.yaml"


class DiscoveryPolicy(BaseModel):
    """One operator-editable configuration for an engagement."""

    model_config = ConfigDict(extra="forbid")

    version: int = 1
    name: str = ""
    operator: str = "user"
    default_criticality: str = "medium"
    rate_limit_rps: float | None = None
    permission_mode: Preset = "auto"
    targets: list[ScopeTarget] = Field(default_factory=list)
    excluded: list[ScopeTarget] = Field(default_factory=list)
    scope_overrides: list[ScopeTarget] = Field(default_factory=list)
    hard_deny: list[HardDenyPattern] = Field(default_factory=list)
    approved_commands: list[str] = Field(default_factory=list)
    permission_rules: list[PermissionRuleSpec] = Field(default_factory=list)
    automatic_methods: list[str] = Field(default_factory=lambda: ["GET", "HEAD"])
    review_paths: list[str] = Field(default_factory=list)
    max_concurrency: int = Field(default=1, ge=1)
    min_interval_seconds: float = Field(default=1.0, ge=0)
    max_auto_requests: int = Field(default=50, ge=0)
    request_extension_size: int = Field(default=50, ge=1)
    response_extension_size: int = Field(default=1_048_576, ge=1024)
    max_turns_per_objective: int = Field(default=6, ge=1)
    max_response_bytes: int = Field(default=10_485_760, ge=1024)
    automatic_dns_lookup: bool = True
    browser_enabled: bool = True
    browser_timeout_seconds: int = Field(default=30, ge=1, le=120)
    scripts_enabled: bool = True
    script_timeout_seconds: int = Field(default=30, ge=1, le=120)
    max_request_body_bytes: int = Field(default=1_048_576, ge=1)

    @field_validator("automatic_methods")
    @classmethod
    def _methods_are_explicit(cls, methods: list[str]) -> list[str]:
        """Normalize configured method names without imposing a fixed method list."""
        normalized = [method.strip().upper() for method in methods]
        if not normalized or any(not method for method in normalized):
            raise ValueError("automatic_methods must contain at least one method")
        return list(dict.fromkeys(normalized))

    @field_validator("review_paths")
    @classmethod
    def _paths_are_explicit(cls, paths: list[str]) -> list[str]:
        """Require configured paths to be absolute URL paths."""
        if any(not path.startswith("/") for path in paths):
            raise ValueError("configured paths must begin with '/'")
        return list(dict.fromkeys(paths))

    def verdict(self, url: str, method: str) -> tuple[bool, str]:
        """Tell the dispatcher whether an action matches automatic discovery rules."""
        parsed = urlsplit(url)
        normalized_method = method.upper()
        schemes = {"ws", "wss"} if normalized_method == "WEBSOCKET" else {"http", "https"}
        if parsed.scheme not in schemes or not parsed.hostname or parsed.username or parsed.password:
            return False, "target is not a valid URL for the requested network action"
        if normalized_method not in self.automatic_methods:
            return False, f"method {normalized_method} is not listed in automatic_methods"
        path = parsed.path or "/"
        if any(fnmatch.fnmatch(path, pattern) for pattern in self.review_paths):
            return False, f"path {path} matches review_paths in engagement.yaml"
        return True, f"method {normalized_method} is allowed for in-scope inspection"

    def fingerprint(self) -> str:
        """Return a stable identifier for the active configuration."""
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()[:12]


def global_policy_path() -> Path:
    """Return the global template used when creating an engagement."""
    return dylen_home() / "discovery-policy.yaml"


def load_global_policy() -> DiscoveryPolicy:
    """Load the editable global template, creating it from the shipped defaults once."""
    path = global_policy_path()
    if path.exists():
        data = _read_yaml(path)
        try:
            return DiscoveryPolicy.model_validate(data)
        except ValidationError:
            migrated = DiscoveryPolicy.model_validate(_legacy_policy_data(path))
            backup = path.with_name(f"{path.name}.bak")
            if not backup.exists():
                backup.write_bytes(path.read_bytes())
            _write_yaml(path, migrated)
            return migrated
    defaults = DiscoveryPolicy.model_validate(_read_yaml(Path(__file__).parent / "default_policy.yaml"))
    _write_yaml(path, defaults)
    return defaults


def engagement_policy_path(engagement_id: object) -> Path:
    """Return the canonical editable configuration for one engagement."""
    return dylen_home() / "engagements" / str(engagement_id) / ENGAGEMENT_CONFIG_NAME


def scope_document_from_policy(policy: DiscoveryPolicy) -> ScopeDocument:
    """Project the authoritative engagement configuration into the scope model."""
    return ScopeDocument(
        name=policy.name,
        operator=policy.operator,
        default_criticality=policy.default_criticality,
        rate_limit_rps=policy.rate_limit_rps,
        targets=policy.targets,
        excluded=policy.excluded,
        hard_deny=policy.hard_deny,
    )


def _read_yaml(path: Path) -> dict:
    """Read a YAML mapping and reject malformed or non-mapping content."""
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} must contain a YAML mapping")
    return data


def _write_yaml(path: Path, policy: DiscoveryPolicy) -> Path:
    """Atomically write a private, validated YAML configuration."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    payload = yaml.safe_dump(policy.model_dump(mode="json", exclude_none=True), sort_keys=False).encode()
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


def _legacy_policy_data(path: Path) -> dict:
    """Map the prior discovery-policy shape into the explicit engagement config."""
    data = _read_yaml(path)
    legacy_fields = {
        "version", "name", "operator", "default_criticality", "rate_limit_rps", "automatic_methods",
        "standard_paths", "canary_path", "allow_observed_html_paths", "max_concurrency",
        "min_interval_seconds", "max_auto_requests", "max_response_bytes", "additional_get_paths",
        "automatic_dns_lookup", "permission_mode", "targets", "excluded", "scope_overrides", "hard_deny", "approved_commands", "permission_rules",
        "automatic_paths", "review_paths", "max_turns_per_objective", "request_extension_size", "browser_enabled", "browser_timeout_seconds",
        "scripts_enabled", "script_timeout_seconds", "max_request_body_bytes",
    }
    unknown = set(data) - legacy_fields
    if unknown:
        raise ValueError(f"legacy policy contains unsupported fields: {', '.join(sorted(unknown))}")
    mapped = {key: value for key, value in data.items() if key in DiscoveryPolicy.model_fields}
    return mapped


def load_engagement_policy(
    engagement_id: object,
    scope_document: ScopeDocument | None = None,
    permission_rules: list[PermissionRuleSpec] | None = None,
) -> DiscoveryPolicy:
    """Load the canonical config or migrate existing engagement data once."""
    defaults = load_global_policy()
    canonical_path = engagement_policy_path(engagement_id)
    if canonical_path.exists():
        return DiscoveryPolicy.model_validate(_read_yaml(canonical_path))

    legacy_path = canonical_path.with_name("discovery-policy.yaml")
    legacy_data = _legacy_policy_data(legacy_path) if legacy_path.exists() else {}
    scope = scope_document or ScopeDocument(name=str(engagement_id), targets=[])
    legacy = defaults.model_dump(mode="python")
    legacy.update(legacy_data)
    def merge_values(first: list, second: list) -> list:
        """Keep distinct database and legacy-file entries during conversion."""
        result = []
        seen = set()
        for item in [*first, *second]:
            key = str(item.model_dump(mode="json") if isinstance(item, BaseModel) else item)
            if key not in seen:
                seen.add(key)
                result.append(item)
        return result

    legacy.update(
        name=scope.name,
        operator=scope.operator,
        default_criticality=scope.default_criticality,
        rate_limit_rps=scope.rate_limit_rps,
        targets=merge_values(scope.targets, legacy.get("targets", [])),
        excluded=merge_values(scope.excluded, legacy.get("excluded", [])),
        scope_overrides=legacy.get("scope_overrides", []),
        hard_deny=merge_values(scope.hard_deny, legacy.get("hard_deny", [])),
        permission_rules=merge_values(permission_rules or [], legacy.get("permission_rules", [])),
    )
    migrated = DiscoveryPolicy.model_validate(legacy)
    if legacy_path.exists():
        backup = legacy_path.with_name("discovery-policy.yaml.bak")
        if not backup.exists():
            backup.write_bytes(legacy_path.read_bytes())
    _write_yaml(canonical_path, migrated)
    return migrated


def save_engagement_policy(engagement_id: object, policy: DiscoveryPolicy) -> Path:
    """Validate and save an operator-approved engagement configuration change."""
    validated = DiscoveryPolicy.model_validate(policy.model_dump(mode="python"))
    return _write_yaml(engagement_policy_path(engagement_id), validated)


def save_global_policy(policy: DiscoveryPolicy) -> Path:
    """Update the explicit global defaults template."""
    validated = DiscoveryPolicy.model_validate(policy.model_dump(mode="python"))
    return _write_yaml(global_policy_path(), validated)
