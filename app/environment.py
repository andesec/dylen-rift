from __future__ import annotations

import asyncio
import importlib.util
import logging
import os
import shutil
import sys
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class EnvironmentStatus:
    """Readiness snapshot of runtime dependencies and system tools."""

    ready: bool = True
    packages: dict[str, dict[str, Any]] = field(default_factory=dict)
    tools: dict[str, dict[str, Any]] = field(default_factory=dict)
    browser: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialize status for UI and audit logs."""
        return {
            "ready": self.ready,
            "packages": self.packages,
            "tools": self.tools,
            "browser": self.browser,
            "warnings": self.warnings,
            "errors": self.errors,
        }


def check_python_package(name: str) -> bool:
    """Check whether a Python module is importable."""
    return importlib.util.find_spec(name) is not None


def check_system_tool(name: str) -> str | None:
    """Return the absolute path of a system binary if available in PATH."""
    return shutil.which(name)


async def auto_install_package(package_spec: str) -> bool:
    """Attempt automatic runtime provisioning for a missing Python dependency."""
    try:
        logger.info("Attempting auto-install of missing dependency: %s", package_spec)
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "pip", "install", package_spec,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
        if proc.returncode == 0:
            logger.info("Successfully provisioned %s", package_spec)
            return True
        logger.warning("Auto-install failed for %s (exit %d): %s", package_spec, proc.returncode, stderr.decode(errors="replace")[:300])
        return False
    except Exception as exc:
        logger.warning("Auto-install encountered an error for %s: %s", package_spec, exc)
        return False


async def ensure_playwright_browsers() -> bool:
    """Verify Chromium binaries or trigger automated Playwright browser installation."""
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "playwright", "install", "chromium",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await proc.communicate()
        if proc.returncode == 0:
            logger.info("Playwright Chromium browser is verified and ready.")
            return True
        logger.warning("Playwright browser installation exited %d: %s", proc.returncode, stderr.decode(errors="replace")[:300])
        return False
    except Exception as exc:
        logger.warning("Could not auto-install Playwright browser: %s", exc)
        return False


async def run_preflight(*, auto_provision: bool = True) -> EnvironmentStatus:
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
    if not playwright_installed and auto_provision:
        playwright_installed = await auto_install_package("playwright>=1.49,<2")

    status.packages["playwright"] = {"installed": playwright_installed}

    cdp_host = os.environ.get("CDP_HOST", "localhost")
    cdp_port = os.environ.get("CDP_PORT", "9222")
    status.browser = {
        "playwright_installed": playwright_installed,
        "cdp_endpoint": f"http://{cdp_host}:{cdp_port}",
        "ready": playwright_installed,
    }

    if not playwright_installed:
        status.warnings.append("Playwright is not installed; browser navigation and SPA inspection will be degraded.")

    # 3. System CLI tools
    cli_tools = ["curl", "dig", "nmap", "git"]
    for tool in cli_tools:
        tool_path = check_system_tool(tool)
        status.tools[tool] = {"installed": tool_path is not None, "path": tool_path}
        if tool == "curl" and tool_path is None:
            status.warnings.append("System 'curl' command not found; shell HTTP steps will fail.")

    logger.info(
        "startup preflight: ready=%s packages_ok=%s playwright=%s curl=%s",
        status.ready,
        all(p["installed"] for p in status.packages.values()),
        playwright_installed,
        status.tools.get("curl", {}).get("installed", False),
    )
    return status
