"""Versioned messages shared by the host, gateway, worker, and desktop."""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

PROTOCOL_VERSION = 1
MAX_CONTROL_BYTES = 65_536
DYLEN_TLS_HEADER = "X-Dylen-Target-TLS"
RuntimeReadiness = Literal["ready", "docker_stopped", "docker_missing", "image_stale", "error"]


@dataclass(frozen=True)
class RuntimeStatus:
    """Display-ready runtime status; UI must not infer readiness."""

    state: RuntimeReadiness
    message: str
    recoverable: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def source_manifest_hash(root: Path) -> str:
    """Hash the exact shared rule sources used by both controller and gateway."""
    digest = hashlib.sha256()
    for relative in (
        "app/runtime/protocol.py",
        "app/runtime/dns.py",
        "app/runtime/gateway.py",
        "app/runtime/tls.py",
        "app/security/scope_rules.py",
        "app/security/infrastructure.py",
        "app/security/rate_limit.py",
    ):
        path = root / relative
        digest.update(relative.encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()

