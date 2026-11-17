"""One-run operator grants that waive named request controls only."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

WaivedControl = Literal["rate", "request_count"]


@dataclass(frozen=True)
class RateExceptionGrant:
    """Immutable, expiring authority for one exact action and generation."""

    exception_id: uuid.UUID
    engagement_id: uuid.UUID
    session_id: str
    action_id: int
    runtime_generation: str
    action_digest: str
    policy_fingerprint: str
    destinations: tuple[str, ...]
    protocols: tuple[str, ...]
    ports: tuple[int, ...]
    expires_at: datetime
    waived_controls: tuple[WaivedControl, ...]
    approved_at: datetime
    approved_by: str = "operator"
    source_sha256: str | None = None

    @classmethod
    def issue(
        cls,
        *,
        engagement_id: uuid.UUID,
        session_id: str,
        action_id: int,
        runtime_generation: str,
        action_payload: dict,
        policy_fingerprint: str,
        destinations: list[str],
        protocols: list[str],
        ports: list[int],
        timeout_seconds: int,
        waived_controls: list[WaivedControl],
        source_sha256: str | None = None,
    ) -> RateExceptionGrant:
        """Create one bounded grant after a trusted operator decision."""
        if timeout_seconds < 1 or timeout_seconds > 120:
            raise ValueError("rate exception timeout must be between 1 and 120 seconds")
        if not waived_controls or waived_controls[0] != "rate":
            raise ValueError("rate exceptions must explicitly waive the rate control")
        if not destinations or not protocols or any(port < 1 or port > 65_535 for port in ports):
            raise ValueError("rate exception target constraints are invalid")
        now = datetime.now(timezone.utc)
        payload = json.dumps(action_payload, sort_keys=True, separators=(",", ":"), default=str).encode()
        return cls(
            exception_id=uuid.uuid4(),
            engagement_id=engagement_id,
            session_id=session_id,
            action_id=action_id,
            runtime_generation=runtime_generation,
            action_digest=hashlib.sha256(payload).hexdigest(),
            source_sha256=source_sha256,
            policy_fingerprint=policy_fingerprint,
            destinations=tuple(destinations),
            protocols=tuple(protocols),
            ports=tuple(ports),
            expires_at=now + timedelta(seconds=timeout_seconds),
            waived_controls=tuple(dict.fromkeys(waived_controls)),
            approved_at=now,
        )

    @property
    def expired(self) -> bool:
        """Return whether this grant can no longer authorize a transport."""
        return datetime.now(timezone.utc) >= self.expires_at

    def matches(self, *, generation: str, action_payload: dict, policy_fingerprint: str) -> bool:
        """Validate all immutable bindings before opening exempt transport."""
        payload = json.dumps(action_payload, sort_keys=True, separators=(",", ":"), default=str).encode()
        return (
            not self.expired
            and self.runtime_generation == generation
            and self.policy_fingerprint == policy_fingerprint
            and self.action_digest == hashlib.sha256(payload).hexdigest()
        )

    def to_audit_dict(self) -> dict:
        """Return JSON-safe audit metadata without any bearer authority."""
        data = asdict(self)
        data["exception_id"] = str(self.exception_id)
        data["engagement_id"] = str(self.engagement_id)
        data["expires_at"] = self.expires_at.isoformat()
        data["approved_at"] = self.approved_at.isoformat()
        return data

