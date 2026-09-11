"""Single request-header builder for the Go provider.

We identify with our own ``User-Agent`` and keep one stable
``x-opencode-session`` per conversation (routing + cache affinity). We never
forge native-CLI headers (``x-opencode-client/project/request``).
"""

from __future__ import annotations

from app import __version__

SESSION_HEADER = "x-opencode-session"


def user_agent() -> str:
    """Return our client identifier (the ``User-Agent`` source is the app version)."""
    return f"dylen-pt/{__version__}"


def build_headers(session_id: str) -> dict[str, str]:
    """Build the per-request headers for one conversation session."""
    return {"User-Agent": user_agent(), SESSION_HEADER: session_id}
