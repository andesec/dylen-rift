"""Entry point: ``python -m app`` boots the runtime, then runs the terminal UI.

Startup (config, logging, required Postgres migration, session dirs) happens
first; a startup failure prints a clear message and exits non-zero.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys

from app.exceptions import ConfigError, DatabaseUnavailableError
from app.startup import bootstrap
from app.ui.desktop_bridge import run_desktop_flow


async def run() -> int:
    """Bootstrap the runtime, then run the Textual or Desktop app."""
    is_desktop = "--desktop" in sys.argv or os.environ.get("DYLEN_DESKTOP") == "1"
    try:
        runtime = await bootstrap()
    except ConfigError as exc:
        if is_desktop:
            sys.stdout.write(json.dumps({"event": "error", "data": {"message": str(exc), "code": "CONFIG_ERROR"}}) + "\n")
            sys.stdout.flush()
        else:
            print(str(exc))
        return 1
    except DatabaseUnavailableError as exc:
        if is_desktop:
            sys.stdout.write(json.dumps({"event": "error", "data": {"message": str(exc), "code": "DB_UNAVAILABLE"}}) + "\n")
            sys.stdout.flush()
        else:
            print(str(exc))
        return 1
    try:
        if is_desktop:
            await run_desktop_flow(runtime)
        else:
            from app.ui.app import DylenApp
            await DylenApp(runtime).run_async()
    finally:
        await runtime.execution.close()
        await runtime.database.engine.dispose()
    return 0


def main() -> None:
    """Run startup + UI and exit with the return code."""
    raise SystemExit(asyncio.run(run()))


if __name__ == "__main__":
    main()
