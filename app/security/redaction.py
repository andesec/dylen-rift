"""Secret redaction at every write/display boundary.

Tokens, authorization headers, cookies, and API keys are replaced with a fixed
marker. Raw evidence blobs stay intact for integrity; only display, transcript,
and metadata strings pass through here.
"""

from __future__ import annotations

import re

REDACTED = "[REDACTED]"

# Order matters: more specific header patterns run before generic key/value ones.
_PATTERNS: list[re.Pattern[str]] = [
    # Authorization: Bearer <token> / Basic <token>
    re.compile(r"(?i)\b(authorization\s*[:=]\s*)(bearer|basic)\s+[^\s'\";,]+"),
    # Standalone bearer tokens
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9\-._~+/]+=*"),
    # Cookie / Set-Cookie header values (to end of line)
    re.compile(r"(?i)\b(set-)?cookie\s*[:=]\s*[^\n]+"),
    # Named secret key/value pairs
    re.compile(
        r"(?i)\b(api[_-]?key|apikey|access[_-]?token|refresh[_-]?token|id[_-]?token|secret|"
        r"client[_-]?secret|password|passwd|token|x-api-key)\b\s*[:=]\s*[\"']?[A-Za-z0-9\-._~+/=]{6,}"
    ),
    # JWTs
    re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b"),
]


def redact(text: str) -> str:
    """Return text with known secret shapes replaced by the marker."""
    if not text:
        return text
    result = text
    for pattern in _PATTERNS:
        if "authorization" in pattern.pattern.lower():
            result = pattern.sub(rf"\g<1>{REDACTED}", result)
        else:
            result = pattern.sub(REDACTED, result)
    return result


def redact_headers(headers: dict[str, str]) -> dict[str, str]:
    """Return a copy of a header mapping with secret values redacted."""
    return {key: REDACTED if _is_secret_header(key) else redact(value) for key, value in headers.items()}


def _is_secret_header(key: str) -> bool:
    """Return True when a header name carries credentials."""
    lowered = key.lower()
    return lowered in {"authorization", "cookie", "set-cookie", "proxy-authorization", "x-api-key"}
