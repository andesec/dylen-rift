"""Authorization record for an explicitly confirmed engagement.

The operator confirms the displayed targets with one deliberate button press.
The authorization is recorded with a timestamp and authorizer.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

AUTHORIZATION_PHRASE = "I am authorized to test these targets"


@dataclass(frozen=True)
class Authorization:
    """A recorded explicit authorization."""

    authorized: bool
    phrase: str
    operator: str
    authorized_at: datetime


def verify_confirmation(text: str) -> bool:
    """Return True when the learner typed the exact authorization phrase."""
    return text.strip() == AUTHORIZATION_PHRASE


def build_authorization(operator: str, *, confirmed: bool) -> Authorization:
    """Build an authorization record, timestamped at decision time."""
    return Authorization(
        authorized=confirmed,
        phrase=AUTHORIZATION_PHRASE,
        operator=operator,
        authorized_at=datetime.now(timezone.utc),
    )


def authorization_statement(name: str, operator: str, targets: list[str]) -> str:
    """Render the statement stored on the engagement record."""
    listed = "\n".join(f"  - {target}" for target in targets) or "  (none)"
    return (
        f"Engagement: {name}\n"
        f"User: {operator}\n"
        f"Targets:\n{listed}\n"
        f"{AUTHORIZATION_PHRASE}."
    )
