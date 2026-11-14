"""Async Postgres bootstrap and engine helpers.

M1 requires the database: :func:`init_db` connects, runs Alembic ``upgrade
head``, and returns the engine/session factory. Failure raises
:class:`DatabaseUnavailableError` for the REPL to turn into a clear message and
a non-zero exit; there is no chat-only fallback.
"""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from app.config import DEFAULT_DATABASE_URL, ENV_DATABASE_URL
from app.exceptions import DatabaseUnavailableError
from app.storage.base import Base
from app.storage import models as _models  # noqa: F401  (registers metadata)

logger = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"
CONNECT_ATTEMPTS = 5
CONNECT_RETRY_SECONDS = 1.0

DATABASE_UNAVAILABLE_TEMPLATE = (
    "Could not connect to or prepare PostgreSQL at {host}. dylen-pt needs it to start. "
    "If you use Dylen's Docker setup, start Docker or OrbStack and run 'docker compose up -d postgres' "
    "from the project folder. Otherwise, check the database and DYLEN_PT_DATABASE_URL. "
    "Then restart dylen-pt."
)


def get_database_url() -> str:
    """Return the Postgres URL (env-only; never read from TOML)."""
    return os.environ.get(ENV_DATABASE_URL, DEFAULT_DATABASE_URL)


def database_host(url: str) -> str:
    """Extract a display host from a database URL, falling back to the raw URL."""
    try:
        return make_url(url).host or "the configured host"
    except Exception:
        return "the configured host"


def create_engine(url: str | None = None) -> AsyncEngine:
    """Create the async engine with a pre-pinged pool."""
    return create_async_engine(url or get_database_url(), pool_pre_ping=True)


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker:
    """Create an async session factory bound to the engine."""
    return async_sessionmaker(bind=engine, expire_on_commit=False)


@dataclass
class Database:
    """Connected database handle: engine plus session factory."""

    engine: AsyncEngine
    session_factory: async_sessionmaker


@lru_cache(maxsize=1)
def _get_target_head() -> str | None:
    """Return the migration target head revision without running a migration."""
    try:
        from alembic.script import ScriptDirectory
        cfg = Config()
        cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
        return ScriptDirectory.from_config(cfg).get_current_head()
    except Exception:
        return None


def _alembic_config(url: str) -> Config:
    """Build an Alembic config pointed at the bundled migrations and URL."""
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


async def init_db(url: str | None = None, *, connect_attempts: int = CONNECT_ATTEMPTS) -> Database:
    """Connect, migrate to head, and return the database handle.

    Raises :class:`DatabaseUnavailableError` when the database cannot be reached
    or migrated; the caller prints a clear message and exits non-zero.
    """
    resolved = url or get_database_url()
    engine = create_engine(resolved)
    target_head = _get_target_head()
    already_at_head = False
    try:
        for attempt in range(connect_attempts):
            try:
                async with engine.connect() as conn:
                    if target_head is not None:
                        try:
                            result = await conn.execute(text("SELECT version_num FROM alembic_version LIMIT 1"))
                            row = result.first()
                            if row is not None and row[0] == target_head:
                                already_at_head = True
                        except Exception:
                            pass
                    break
            except Exception:
                if attempt == connect_attempts - 1:
                    raise
                await asyncio.sleep(CONNECT_RETRY_SECONDS)
        if not already_at_head:
            # Alembic runs its own event loop internally, so upgrade off-thread.
            await asyncio.to_thread(command.upgrade, _alembic_config(resolved), "head")
    except Exception as exc:
        await engine.dispose()
        logger.exception("Database bootstrap failed", extra={"session_file_only": True})
        raise DatabaseUnavailableError(DATABASE_UNAVAILABLE_TEMPLATE.format(host=database_host(resolved))) from exc
    return Database(engine=engine, session_factory=create_session_factory(engine))
