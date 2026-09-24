"""Versioned discovery policy copied from the global template per engagement."""

from __future__ import annotations

import hashlib
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, Field, field_validator

from app.config import dylen_home

STANDARD_PATHS = frozenset({"/", "/robots.txt", "/sitemap.xml", "/.well-known/security.txt"})
CANARY_PATH = "/dylen-canary-404"
SENSITIVE_PARTS = frozenset({".env", ".git", ".svn", "backup", "database", "admin", "login", "logout", "signin", "signup", "auth", "token", "secret", "password", "config", "delete", "remove", "update", "edit", "purchase", "checkout", "transfer", "payment", "reset", "submit", "create", "upload", "download"})


class DiscoveryPolicy(BaseModel):
    """Limits and exact paths that may run without individual approval."""

    version: int = 1
    automatic_methods: list[str] = Field(default_factory=lambda: ["GET", "HEAD"])
    standard_paths: list[str] = Field(default_factory=lambda: sorted(STANDARD_PATHS))
    canary_path: str = CANARY_PATH
    allow_observed_html_paths: bool = True
    max_concurrency: int = Field(default=1, ge=1, le=4)
    min_interval_seconds: float = Field(default=1.0, ge=0.1)
    max_auto_requests: int = Field(default=50, ge=0, le=500)
    max_response_bytes: int = Field(default=10_485_760, ge=1024, le=52_428_800)
    additional_get_paths: list[str] = Field(default_factory=list)
    automatic_dns_lookup: bool = True

    @field_validator("automatic_methods")
    @classmethod
    def _read_methods(cls, methods: list[str]) -> list[str]:
        """Keep automatic methods within the non-mutating request set."""
        if not methods or any(method not in {"GET", "HEAD"} for method in methods):
            raise ValueError("automatic methods must be GET and/or HEAD")
        return methods

    @field_validator("standard_paths")
    @classmethod
    def _standard_paths(cls, paths: list[str]) -> list[str]:
        """Only permit the documented baseline paths in the template."""
        if any(path not in STANDARD_PATHS for path in paths):
            raise ValueError("standard paths must be one of the built-in safe discovery paths")
        return paths

    @field_validator("canary_path")
    @classmethod
    def _one_canary(cls, path: str) -> str:
        """Avoid arbitrary route enumeration through the canary setting."""
        if path != CANARY_PATH:
            raise ValueError("only the fixed benign canary path is supported")
        return path

    @field_validator("additional_get_paths")
    @classmethod
    def _safe_paths(cls, paths: list[str]) -> list[str]:
        """Reject paths that could silently grant access to sensitive routes."""
        for path in paths:
            if not path.startswith("/") or "?" in path or "#" in path or "//" in path or "%" in path or "/../" in path or path.endswith("/..") or _sensitive(path):
                raise ValueError("additional automatic paths must be exact, nonsensitive URL paths")
        return paths

    def verdict(self, url: str, method: str, observed_paths: set[str], canary_used: bool, baseline_paths: set[str] | None = None) -> tuple[bool, str]:
        """Evaluate one read-only request without trusting the model's stated purpose."""
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password:
            return False, "only plain HTTP(S) URLs without credentials are eligible"
        if method not in self.automatic_methods or parsed.query or parsed.fragment:
            return False, "automatic discovery only permits GET/HEAD without query or fragment"
        path = parsed.path or "/"
        if "%" in path or "/../" in path or path.endswith("/..") or "//" in path:
            return False, "encoded or ambiguous paths require individual review"
        if _sensitive(path):
            return False, "sensitive and authentication paths require individual review"
        if path == self.canary_path:
            return (not canary_used, "one fallback canary per engagement")
        if path in self.standard_paths or path in self.additional_get_paths or path in (baseline_paths or set()):
            return True, "standard bounded discovery path"
        if self.allow_observed_html_paths and path in observed_paths:
            return True, "path observed in captured HTML"
        return False, "path has not been observed or explicitly allowed"

    def fingerprint(self) -> str:
        """Return a stable version identifier for the exact policy content."""
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()[:12]


def _sensitive(path: str) -> bool:
    """Conservatively reject secrets and authentication routes."""
    parts = [part.lower() for part in path.split("/") if part]
    return any(any(sensitive in part for sensitive in SENSITIVE_PARTS) for part in parts)


def global_policy_path() -> Path:
    """Return the editable global policy template location."""
    return dylen_home() / "discovery-policy.yaml"


def engagement_policy_path(engagement_id: object) -> Path:
    """Return the private policy snapshot path for one engagement."""
    return dylen_home() / "engagements" / str(engagement_id) / "discovery-policy.yaml"


def _read_policy(path: Path) -> DiscoveryPolicy:
    """Validate a policy file; invalid files fail closed at load time."""
    source = path.read_text(encoding="utf-8")
    data = yaml.safe_load(source)
    policy = DiscoveryPolicy.model_validate(data)
    if isinstance(data, dict) and "automatic_dns_lookup" not in data:
        # Existing engagements receive the agreed allowance as an explicit policy entry.
        updated = source.rstrip() + "\nautomatic_dns_lookup: true\n"
        DiscoveryPolicy.model_validate(yaml.safe_load(updated))
        path.write_text(updated, encoding="utf-8")
    return policy


def load_engagement_policy(engagement_id: object) -> DiscoveryPolicy:
    """Load an existing snapshot or copy the global template for a new engagement."""
    global_path = global_policy_path()
    if not global_path.exists():
        global_path.parent.mkdir(parents=True, exist_ok=True)
        global_path.write_text((Path(__file__).parent / "default_policy.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    global_policy = _read_policy(global_path)
    snapshot = engagement_policy_path(engagement_id)
    if not snapshot.exists():
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        snapshot.write_text(yaml.safe_dump(global_policy.model_dump(mode="json"), sort_keys=False), encoding="utf-8")
    return _read_policy(snapshot)


def save_engagement_policy(engagement_id: object, policy: DiscoveryPolicy) -> Path:
    """Write an explicitly confirmed engagement policy change."""
    path = engagement_policy_path(engagement_id)
    path.write_text(yaml.safe_dump(policy.model_dump(mode="json"), sort_keys=False), encoding="utf-8")
    return path


def save_global_policy(policy: DiscoveryPolicy) -> Path:
    """Update the global template only after an explicit global choice."""
    path = global_policy_path()
    path.write_text(yaml.safe_dump(policy.model_dump(mode="json"), sort_keys=False), encoding="utf-8")
    return path
