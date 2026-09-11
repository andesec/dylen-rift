"""Per-session directory layout and transcript append.

``~/.dylen-pt/sessions/<session_id>/`` holds ``evidence/`` (content-addressed
blobs), ``transcript.jsonl`` (ordered replay events), and ``logs/``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from app.config import dylen_home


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


def secure_file(path: Path) -> None:
    """Best-effort restriction of a session file to the owning user."""
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
