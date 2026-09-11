"""Prefix-cache settings for the Go provider.

Every request carries the same session id as both ``x-opencode-session``
(header) and ``prompt_cache_key`` (body) with 24h retention, on every model
family. The REPL keeps one stable system prefix per conversation and reuses
the session id across turns so earlier turns stay cached as the run grows;
a new conversation generates a new id.
"""

from __future__ import annotations

DEFAULT_RETENTION = "24h"


def build_cache_extra_body(session_id: str, retention: str = DEFAULT_RETENTION) -> dict[str, str]:
    """Return the ``extra_body`` slice carrying the cache key and retention."""
    return {"prompt_cache_key": session_id, "prompt_cache_retention": retention}
