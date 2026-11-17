from __future__ import annotations

import asyncio
import importlib.util
import logging
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app.config import AppConfig

logger = logging.getLogger(__name__)


@dataclass
class EnvironmentStatus:
    """Readiness snapshot of runtime dependencies and system tools."""

    ready: bool = True
    packages: dict[str, dict[str, Any]] = field(default_factory=dict)
    tools: dict[str, dict[str, Any]] = field(default_factory=dict)
    browser: dict[str, Any] = field(default_factory=dict)
    runtime: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialize status for UI and audit logs."""
        return {
            "ready": self.ready,
            "packages": self.packages,
            "tools": self.tools,
            "browser": self.browser,
            "runtime": self.runtime,
            "warnings": self.warnings,
            "errors": self.errors,
        }


def check_python_package(name: str) -> bool:
    """Check whether a Python module is importable."""
    return importlib.util.find_spec(name) is not None


def check_system_tool(name: str) -> str | None:
    """Return the absolute path of a system binary if available in PATH."""
    return shutil.which(name)


async def discover_system_dns_resolvers() -> list[str]:
    """Read the system's default DNS servers for the controlled gateway."""
    try:
        if sys.platform == "darwin":
            executable = check_system_tool("scutil")
            if executable is None:
                logger.error("System DNS discovery could not find scutil")
                return []
            process = await asyncio.create_subprocess_exec(executable, "--dns", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            stdout, _ = await process.communicate()
            if process.returncode != 0:
                logger.error("System DNS discovery failed with exit code %s", process.returncode)
                return []
            configuration = stdout.decode("utf-8").split("DNS configuration (for scoped queries)", 1)[0]
            addresses: list[str] = []
            for block in re.split(r"(?m)^resolver #\d+\s*$", configuration):
                # Supplemental/domain-specific resolvers must not become global DNS.
                if re.search(r"(?m)^\s*domain\s*:|^\s*flags\s*:.*\b(?:Scoped|Supplemental)\b", block):
                    continue
                addresses = re.findall(r"(?m)^\s*nameserver\[\d+\]\s*:\s*(\S+)", block)
                if addresses:
                    break
        else:
            configuration = await asyncio.to_thread(Path("/etc/resolv.conf").read_text, encoding="utf-8")
            addresses = re.findall(r"(?m)^\s*nameserver\s+(\S+)", configuration)
        if not addresses:
            logger.error("System DNS configuration has no default resolver addresses")
            return []
        return AppConfig(dns_resolvers=addresses).dns_resolvers
    except (OSError, UnicodeError, ValidationError):
        logger.exception("Could not read usable system DNS settings")
        return []


async def _docker_runtime_status() -> dict[str, Any]:
    """Distinguish a missing Docker CLI from a stopped OrbStack/Docker daemon."""
    executable = check_system_tool("docker")
    if executable is None:
        return {"state": "docker_missing", "ready": False, "recoverable": True, "message": "Install Docker or OrbStack to run target actions."}
    try:
        process = await asyncio.create_subprocess_exec(
            executable,
            "version",
            "--format",
            "{{.Server.Version}}",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await asyncio.wait_for(process.communicate(), timeout=3)
    except (OSError, TimeoutError):
        return {"state": "docker_stopped", "ready": False, "recoverable": True, "message": "Start Docker or OrbStack to run target actions."}
    if process.returncode != 0 or not stdout.strip():
        return {"state": "docker_stopped", "ready": False, "recoverable": True, "message": "Start Docker or OrbStack to run target actions."}
    return {"state": "ready", "ready": True, "recoverable": False, "message": "Docker is running.", "server_version": stdout.decode().strip()}


async def run_preflight(*, auto_provision: bool = False) -> EnvironmentStatus:
    """Detect and verify all environment prerequisites at boot."""
    status = EnvironmentStatus()

    # 1. Essential Python packages
    required_packages = ["httpx", "sqlalchemy", "asyncpg", "rich", "textual", "yaml"]
    for pkg in required_packages:
        installed = check_python_package(pkg)
        status.packages[pkg] = {"installed": installed}
        if not installed:
            status.ready = False
            status.errors.append(f"Required Python package '{pkg}' is missing.")

    # 2. Browser automation runtime (Playwright)
    playwright_installed = check_python_package("playwright")
    status.packages["playwright"] = {"installed": playwright_installed, "host_execution": False}
    status.browser = {
        "playwright_installed": playwright_installed,
        "ready": False,
        "message": "Browser target actions use the controlled Docker runtime.",
    }

    if not playwright_installed:
        status.warnings.append("Host Playwright is unavailable; target actions remain disabled until the controlled image is ready.")

    # 3. System CLI tools
    cli_tools = ["docker", "git"]
    for tool in cli_tools:
        tool_path = check_system_tool(tool)
        status.tools[tool] = {"installed": tool_path is not None, "path": tool_path}
    status.runtime = await _docker_runtime_status()
    if not status.runtime["ready"]:
        status.warnings.append(status.runtime["message"])

    logger.info(
        "startup preflight: ready=%s packages_ok=%s playwright=%s runtime=%s",
        status.ready,
        all(p["installed"] for p in status.packages.values()),
        playwright_installed,
        status.runtime.get("state"),
    )
    return status
