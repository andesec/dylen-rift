"""Secret redaction at every write/display boundary.

Tokens, authorization headers, cookies, and API keys are replaced with a fixed
marker. Raw evidence blobs stay intact for integrity; only display, transcript,
and metadata strings pass through here.
"""

from __future__ import annotations

import re
import time
from collections.abc import Iterable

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
_TERMINAL_CONTROL = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")
_PRIVILEGED_TERMINAL = re.compile(
    r"\x1b(?:\](?:7|9|52|1337);[^\x07]*(?:\x07|\x1b\\)|\[[0-?]*[ -/]*t)"
)


def redact(text: str, *, registered_secrets: Iterable[str] = ()) -> str:
    """Replace registered values and known secret shapes with the marker."""
    if not text:
        return text
    result = text
    if registered_secrets:
        for secret in sorted((value for value in registered_secrets if value), key=len, reverse=True):
            result = result.replace(secret, REDACTED)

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


class StreamingSanitizer:
    """Redact registered values and recognized patterns across output chunks."""

    def __init__(self, secrets: list[str] | None = None, *, hold_seconds: float = 0.1) -> None:
        self._secrets = sorted((value for value in secrets or [] if value), key=len, reverse=True)
        self._hold_seconds = hold_seconds
        self._tail = ""
        self._tail_started = time.monotonic()
        self._tail_masked = False

    def feed(self, text: str, *, final: bool = False) -> str:
        """Return safe output while retaining only possible registered-secret prefixes."""
        previous_tail = self._tail
        previously_masked = self._tail_masked
        combined = previous_tail + text
        hold = "" if final else max(
            self._longest_secret_prefix_suffix(combined),
            self._incomplete_control_suffix(combined),
            key=len,
        )
        visible = combined[: len(combined) - len(hold)] if hold else combined
        visible = _PRIVILEGED_TERMINAL.sub("", visible)
        self._tail = hold
        for secret in self._secrets:
            visible = self._replace_registered(visible, secret)
        if previously_masked and previous_tail and visible.startswith(previous_tail):
            visible = visible[len(previous_tail) :]
        if hold and time.monotonic() - self._tail_started >= self._hold_seconds and not self._tail_masked:
            visible += REDACTED
            self._tail_masked = True
        elif hold:
            if not previous_tail:
                self._tail_started = time.monotonic()
        else:
            self._tail_started = time.monotonic()
            self._tail_masked = False
        return redact(visible)

    def deadline_flush(self) -> str:
        """Mask a held secret prefix; drop a control sequence that never completed."""
        if not self._tail or time.monotonic() - self._tail_started < self._hold_seconds:
            return ""
        if self._tail_masked:
            return ""
        if self._secrets and any(secret.startswith(self._tail) for secret in self._secrets):
            self._tail_masked = True
            return REDACTED
        if self._incomplete_control_suffix(self._tail):
            # Keep waiting: a terminal sequence may complete on the next read.
            # Masking it would inject a marker into otherwise valid output.
            return ""
        self._tail_masked = True
        return REDACTED

    def flush(self) -> str:
        """Finish the stream without emitting a possible secret prefix."""
        if not self._tail:
            return ""
        value = self._tail
        self._tail = ""
        masked = self._tail_masked
        self._tail_masked = False
        if any(secret.startswith(value) for secret in self._secrets):
            return "" if masked else REDACTED
        if self._incomplete_control_suffix(value):
            return ""
        return redact(_PRIVILEGED_TERMINAL.sub("", value))

    def _longest_secret_prefix_suffix(self, text: str) -> str:
        """Return the longest suffix that may become a registered secret."""
        units = self._visible_units(text)
        comparable = "".join(character for character, _, _ in units)
        longest = ""
        best_length = 0
        for secret in self._secrets:
            upper = min(len(secret) - 1, len(comparable))
            for length in range(upper, 0, -1):
                suffix = comparable[-length:]
                if secret.startswith(suffix) and len(suffix) > best_length:
                    longest = text[units[-length][1] :]
                    best_length = len(suffix)
                    break
        return longest

    @staticmethod
    def _visible_units(text: str) -> list[tuple[str, int, int]]:
        """Map printable characters to raw spans while ignoring ANSI and redraw controls."""
        controls = {index for match in _TERMINAL_CONTROL.finditer(text) for index in range(match.start(), match.end())}
        return [(character, index, index + 1) for index, character in enumerate(text) if index not in controls and character != "\r"]

    def _replace_registered(self, text: str, secret: str) -> str:
        """Mask a secret even when terminal controls occur between its characters."""
        while True:
            units = self._visible_units(text)
            comparable = "".join(character for character, _, _ in units)
            start = comparable.find(secret)
            if start < 0:
                return text
            raw_start = units[start][1]
            raw_end = units[start + len(secret) - 1][2]
            text = text[:raw_start] + REDACTED + text[raw_end:]

    @staticmethod
    def _incomplete_control_suffix(text: str) -> str:
        """Hold a terminal escape split across chunks until it can be classified."""
        start = text.rfind("\x1b")
        if start < 0:
            return ""
        suffix = text[start:]
        if suffix == "\x1b":
            return suffix
        if suffix.startswith("\x1b["):
            # Match only the sequence at the start; output may follow it.
            return "" if re.match(r"\x1b\[[0-?]*[ -/]*[@-~]", suffix) else suffix
        if suffix.startswith("\x1b]"):
            return "" if re.match(r"\x1b\][^\x07]*(?:\x07|\x1b\\)", suffix) else suffix
        return ""

