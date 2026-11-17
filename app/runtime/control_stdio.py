"""Bounded newline-delimited JSON control messages for runtime subprocesses."""

from __future__ import annotations

import json
from typing import Any

from app.runtime.protocol import MAX_CONTROL_BYTES


def encode_message(message: dict[str, Any]) -> bytes:
    """Encode one bounded message without permitting embedded protocol frames."""
    payload = json.dumps(message, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(payload) > MAX_CONTROL_BYTES:
        raise ValueError("runtime control message exceeds the size limit")
    return payload + b"\n"


def decode_message(line: bytes) -> dict[str, Any]:
    """Decode one bounded mapping."""
    if len(line) > MAX_CONTROL_BYTES:
        raise ValueError("runtime control message exceeds the size limit")
    value = json.loads(line)
    if not isinstance(value, dict):
        raise ValueError("runtime control message must be a mapping")
    return value

