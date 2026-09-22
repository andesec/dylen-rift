"""Per-session directory layout and transcript append.

``~/.dylen-pt/sessions/<session_id>/`` holds ``evidence/`` (content-addressed
blobs), ``transcript.jsonl`` (ordered replay events), and ``logs/``.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from app.config import dylen_home

logger = logging.getLogger(__name__)


def sessions_root() -> Path:
    """Return the root directory for all sessions."""
    return dylen_home() / "sessions"


def session_dir(session_id: str) -> Path:
    """Return the directory for one session (without creating it)."""
    return sessions_root() / session_id


def ensure_session_dir(session_id: str) -> Path:
    """Create the session directory tree and return its path."""
    root = session_dir(session_id)
    (root / "evidence").mkdir(parents=True, exist_ok=True)
    (root / "logs").mkdir(parents=True, exist_ok=True)
    return root


def logs_dir(session_id: str) -> Path:
    """Return the logs directory for one session, creating it if needed."""
    return ensure_session_dir(session_id) / "logs"


def transcript_path(session_id: str) -> Path:
    """Return the JSONL transcript path for one session."""
    return ensure_session_dir(session_id) / "transcript.jsonl"


def append_transcript(session_id: str, event: dict) -> None:
    """Append one ordered event to the session transcript."""
    path = transcript_path(session_id)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, default=str, separators=(",", ":")) + "\n")


def read_transcript(session_id: str) -> list[dict[str, Any]]:
    """Read valid ordered transcript events without creating a missing session directory."""
    path = session_dir(session_id) / "transcript.jsonl"
    if not path.is_file():
        return []
    events: list[dict[str, Any]] = []
    try:
        with open(path, encoding="utf-8") as handle:
            for line_number, line in enumerate(handle, start=1):
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    logger.warning("Skipping invalid transcript event at %s:%d", path, line_number)
                    continue
                if isinstance(event, dict):
                    events.append(event)
    except OSError:
        logger.exception("Could not read transcript for session %s", session_id)
        return []
    return events


def secure_file(path: Path) -> None:
    """Best-effort restriction of a session file to the owning user."""
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
