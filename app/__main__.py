"""Entry point: ``python -m app`` boots the runtime, then runs the terminal UI.

Startup (config, logging, required Postgres migration, session dirs) happens
first; a startup failure prints a clear message and exits non-zero.
"""

from __future__ import annotations

import asyncio

from app.exceptions import ConfigError, DatabaseUnavailableError
from app.startup import bootstrap
from app.ui.app import DylenApp


async def run() -> int:
    """Bootstrap the runtime, then run the Textual app."""
    try:
        runtime = await bootstrap()
    except ConfigError as exc:
        print(str(exc))
        return 1
    except DatabaseUnavailableError as exc:
        print(str(exc))
        return 1
    await DylenApp(runtime).run_async()
    return 0


def main() -> None:
    """Run startup + TUI and exit with the return code."""
    raise SystemExit(asyncio.run(run()))


if __name__ == "__main__":
    main()
