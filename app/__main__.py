"""Entry point: ``python -m app`` boots the runtime, then runs the Desktop app.

Startup (config, logging, required Postgres migration, session dirs) happens
first; a startup failure emits a JSON error event and exits non-zero.
"""

from __future__ import annotations

import asyncio
import json
import sys

from app.exceptions import ConfigError, DatabaseUnavailableError
from app.startup import bootstrap
from app.ui.desktop_bridge import run_desktop_flow


async def run() -> int:
    """Bootstrap the runtime, then run the Desktop app."""
    try:
        runtime = await bootstrap()
    except ConfigError as exc:
        sys.stdout.write(json.dumps({"event": "error", "data": {"message": str(exc), "code": "CONFIG_ERROR"}}) + "\n")
        sys.stdout.flush()
        return 1
    except DatabaseUnavailableError as exc:
        sys.stdout.write(json.dumps({"event": "error", "data": {"message": str(exc), "code": "DB_UNAVAILABLE"}}) + "\n")
        sys.stdout.flush()
        return 1
    try:
        await run_desktop_flow(runtime)
    finally:
        await runtime.execution.close()
        await runtime.database.engine.dispose()
    return 0


def main() -> None:
    """Run startup + UI and exit with the return code."""
    raise SystemExit(asyncio.run(run()))


if __name__ == "__main__":
    main()
