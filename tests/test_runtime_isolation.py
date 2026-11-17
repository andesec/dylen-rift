"""Focused disposable proof for the Item 1 gateway boundary."""

from __future__ import annotations

import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path


def test_runtime_gateway_boundary() -> None:
    """Prove target receipt pacing, HTTP/2, cancellation, and worker isolation."""
    root = Path(__file__).resolve().parents[1]
    compose = root / "tests" / "fixtures" / "docker-compose.runtime-check.yml"
    probe = root / "tests" / "fixtures" / "runtime_probe.py"
    with tempfile.TemporaryDirectory(prefix="dylen-runtime-gate-") as directory:
        temporary = Path(directory)
        for name in ("bridge", "journal", "mitmproxy", "results", "target-cert"):
            (temporary / name).mkdir()
        (temporary / "secret").write_text(secrets.token_hex(32), encoding="ascii")
        os.chmod(temporary / "secret", 0o600)
        (temporary / "capability").write_text("a" * 64, encoding="ascii")
        os.chmod(temporary / "capability", 0o600)
        (temporary / "capability-b").write_text("b" * 64, encoding="ascii")
        os.chmod(temporary / "capability-b", 0o600)
        (temporary / "capability-cancel").write_text("c" * 64, encoding="ascii")
        os.chmod(temporary / "capability-cancel", 0o600)
        environment = {**os.environ, "DYLEN_GATE_TMP": str(temporary)}
        command = ["docker", "compose", "-f", str(compose)]
        try:
            subprocess.run([*command, "up", "--build", "--abort-on-container-exit", "--exit-code-from", "worker"], cwd=root, env=environment, check=True, timeout=180)
            subprocess.run(
                [
                    sys.executable,
                    str(probe),
                    "verify",
                    "--receipts",
                    str(temporary / "results" / "receipts.jsonl"),
                    "--result",
                    str(temporary / "results" / "worker.json"),
                    "--journal",
                    str(temporary / "journal" / "gateway.jsonl"),
                ],
                cwd=root,
                check=True,
            )
        finally:
            subprocess.run([*command, "down", "--volumes", "--remove-orphans"], cwd=root, env=environment, check=False)

