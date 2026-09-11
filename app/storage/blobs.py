"""Content-addressed blob store for evidence and other raw artifacts.

Blobs are written to ``~/.dylen-pt/sessions/<session_id>/evidence/<sha256>``.
The DB stores only hashes and paths; raw bytes are retained for evidence
integrity, and redacted copies are produced at display/report boundaries.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

from app.storage.session_dir import ensure_session_dir


@dataclass(frozen=True)
class BlobRef:
    """A handle to one content-addressed blob."""

    sha256: str
    path: Path
    size: int


class BlobStore:
    """Writes and reads content-addressed blobs for a single session."""

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self._evidence_dir = ensure_session_dir(session_id) / "evidence"

    @property
    def evidence_dir(self) -> Path:
        """Return the evidence directory for this session."""
        return self._evidence_dir

    def put_bytes(self, data: bytes) -> BlobRef:
        """Store bytes under their sha256 and return a reference."""
        digest = hashlib.sha256(data).hexdigest()
        target = self._evidence_dir / digest
        if not target.exists():
            # Write to a temp file then rename so a reader never sees a partial blob.
            temp = self._evidence_dir / f".{digest}.tmp"
            temp.write_bytes(data)
            os.replace(temp, target)
        return BlobRef(sha256=digest, path=target, size=len(data))

    def put_text(self, text: str) -> BlobRef:
        """Store UTF-8 text as a blob."""
        return self.put_bytes(text.encode("utf-8"))

    def get(self, sha256: str) -> bytes:
        """Read a blob by hash."""
        return (self._evidence_dir / sha256).read_bytes()
