"""Private, bounded files and reviewed scripts for one engagement."""

from __future__ import annotations

import os
import re
import shutil
import hashlib
import stat
import tempfile
from pathlib import Path

from app.config import dylen_home

MAX_FILE_BYTES = 65_536
MAX_IMAGE_BYTES = 10_485_760
FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}\Z")
IMAGE_SUFFIXES = frozenset({".png"})
VIEWABLE_SUFFIXES = frozenset({".py", ".sh", ".bash", ".zsh", ".js", ".ts", ".md", ".txt", ".json", ".yaml", ".yml", *IMAGE_SUFFIXES})


def workspace_dir(engagement_id: object) -> Path:
    """Return the one private file directory owned by an engagement."""
    return dylen_home() / "engagements" / str(engagement_id) / "workspace"


def workspace_path(engagement_id: object, name: str) -> Path:
    """Reject traversal, hidden files, nested paths, and unsupported formats."""
    if not FILE_NAME.fullmatch(name) or name.startswith(".") or Path(name).suffix.lower() not in VIEWABLE_SUFFIXES:
        raise ValueError("Use a simple supported filename in the engagement workspace.")
    return workspace_dir(engagement_id) / name


def list_workspace_files(engagement_id: object) -> list[str]:
    """List only regular supported files in the private engagement directory."""
    root = workspace_dir(engagement_id)
    if not root.exists():
        return []
    result: list[str] = []
    with os.scandir(root) as entries:
        for entry in entries:
            if entry.is_file(follow_symlinks=False) and FILE_NAME.fullmatch(entry.name) and Path(entry.name).suffix.lower() in VIEWABLE_SUFFIXES:
                result.append(entry.name)
    return sorted(result)


def read_workspace_file(engagement_id: object, name: str) -> str:
    """Read one bounded file without following a symlink."""
    path = workspace_path(engagement_id, name)
    if path.suffix.lower() in IMAGE_SUFFIXES:
        raise ValueError("Use the image reader for PNG files.")
    content = _read_regular_workspace_file(path, MAX_FILE_BYTES)
    if len(content) > MAX_FILE_BYTES:
        raise ValueError("Engagement file exceeds the size limit.")
    return content.decode("utf-8")


def read_workspace_image(engagement_id: object, name: str) -> bytes:
    """Read one bounded PNG from the private workspace without following symlinks."""
    path = workspace_path(engagement_id, name)
    if path.suffix.lower() not in IMAGE_SUFFIXES:
        raise ValueError("Only PNG images can be read as workspace images.")
    content = _read_regular_workspace_file(path, MAX_IMAGE_BYTES)
    if len(content) > MAX_IMAGE_BYTES:
        raise ValueError("Engagement image exceeds the size limit.")
    return content


def write_workspace_file(engagement_id: object, name: str, content: str) -> Path:
    """Atomically save one small UTF-8 file with private permissions."""
    path = workspace_path(engagement_id, name)
    if path.suffix.lower() in IMAGE_SUFFIXES:
        raise ValueError("Use the image writer for PNG files.")
    encoded = content.encode("utf-8")
    if len(encoded) > MAX_FILE_BYTES:
        raise ValueError("Engagement file exceeds the size limit.")
    return _write_workspace_bytes(path, encoded)


def write_workspace_image(engagement_id: object, name: str, content: bytes) -> Path:
    """Atomically save one bounded PNG with private permissions."""
    path = workspace_path(engagement_id, name)
    if path.suffix.lower() not in IMAGE_SUFFIXES:
        raise ValueError("Only PNG images can be saved as workspace images.")
    if len(content) > MAX_IMAGE_BYTES:
        raise ValueError("Engagement image exceeds the size limit.")
    return _write_workspace_bytes(path, content)


def is_workspace_image(name: str) -> bool:
    """Return whether a supported workspace filename contains an image."""
    return Path(name).suffix.lower() in IMAGE_SUFFIXES


def read_workspace_path_for_staging(path: Path, limit: int) -> bytes:
    """Read one already-enumerated workspace entry through the safe descriptor path."""
    return _read_regular_workspace_file(path, limit)


def save_worker_output(engagement_id: object, name: str, content: bytes, expected_hash: str | None) -> Path:
    """Import a reviewed output under quotas without overwriting intervening edits."""
    path = workspace_path(engagement_id, name)
    limit = MAX_IMAGE_BYTES if is_workspace_image(name) else MAX_FILE_BYTES
    if len(content) > limit:
        raise ValueError("worker output exceeds its file limit")
    if not is_workspace_image(name):
        content.decode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        original = read_workspace_path_for_staging(path, limit)
    except FileNotFoundError:
        original = None
    if (hashlib.sha256(original).hexdigest() if original is not None else None) != expected_hash:
        raise ValueError("workspace file changed during the action")
    total = sum(entry.stat(follow_symlinks=False).st_size for entry in os.scandir(path.parent) if entry.is_file(follow_symlinks=False))
    if total - len(original or b"") + len(content) > 256 * 1024 * 1024 or shutil.disk_usage(path.parent).free < 512 * 1024 * 1024:
        raise ValueError("engagement workspace export quota is exhausted")
    return _write_workspace_bytes(path, content)


def _write_workspace_bytes(path: Path, content: bytes) -> Path:
    """Atomically replace one non-symlink workspace file with private permissions."""
    root = path.parent
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise ValueError("Symlinked engagement files cannot be replaced.")
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=root)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


def _read_regular_workspace_file(path: Path, limit: int) -> bytes:
    """Read a regular single-link file relative to a non-symlink directory."""
    directory_flags = os.O_RDONLY | os.O_DIRECTORY
    if hasattr(os, "O_NOFOLLOW"):
        directory_flags |= os.O_NOFOLLOW
    directory_fd = os.open(path.parent, directory_flags)
    try:
        file_flags = os.O_RDONLY | os.O_NONBLOCK
        if hasattr(os, "O_NOFOLLOW"):
            file_flags |= os.O_NOFOLLOW
        fd = os.open(path.name, file_flags, dir_fd=directory_fd)
        try:
            metadata = os.fstat(fd)
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                raise ValueError("Engagement files must be regular, single-link files.")
            with os.fdopen(fd, "rb", closefd=False) as handle:
                return handle.read(limit + 1)
        finally:
            os.close(fd)
    finally:
        os.close(directory_fd)



