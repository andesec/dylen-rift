"""Application startup: config, logging, required Postgres, and session dirs.

This runs before the REPL so the database is connected and migrated as part of
boot, not after it. Any failure is printed with a clear fix and the process
exits non-zero; there is no chat-only fallback.
"""

from __future__ import annotations

import logging
import secrets
from dataclasses import dataclass
from logging.handlers import RotatingFileHandler
from pathlib import Path

from app.config import AppConfig, load_config
from app.db import Database, init_db
from app.environment import EnvironmentStatus, discover_system_dns_resolvers, run_preflight
from app.frameworks.catalog import seed_framework_tests
from app.runtime.execution import ExecutionRuntime
from app.storage.audit import AuditRepository
from app.storage.blobs import BlobStore
from app.storage.repositories import Repositories
from app.storage.session_dir import ensure_session_dir, logs_dir

logger = logging.getLogger(__name__)


@dataclass
class Runtime:
    """Everything boot produces for the REPL to consume."""

    config: AppConfig
    session_id: str
    database: Database
    repositories: Repositories
    audit: AuditRepository
    blobs: BlobStore
    execution: ExecutionRuntime
    environment: EnvironmentStatus | None = None


def new_session_id() -> str:
    """Generate a fresh session id; the id doubles as the provider cache key."""
    return f"ses_{secrets.token_hex(16)}"


def configure_logging(level_name: str) -> None:
    """Route normal logs to the session file; keep the console for warnings.

    The console is the app UI, so INFO/DEBUG noise (including Alembic) must not
    bleed into it. Records still reach the file handler at the configured level.
    """
    level = getattr(logging, level_name.upper(), logging.INFO)
    logging.basicConfig(level=level, format="%(message)s")
    for handler in logging.getLogger().handlers:
        if isinstance(handler, logging.StreamHandler) and not isinstance(handler, logging.FileHandler):
            handler.setLevel(logging.WARNING)
            handler.addFilter(lambda record: not getattr(record, "session_file_only", False))


def attach_session_log(session_id: str, level_name: str) -> None:
    """Attach a rotating file handler writing the session's full logs."""
    handler = RotatingFileHandler(logs_dir(session_id) / "dylen-pt.log", maxBytes=5_000_000, backupCount=3)
    handler.setLevel(getattr(logging, level_name.upper(), logging.INFO))
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logging.getLogger().addHandler(handler)


async def bootstrap() -> Runtime:
    """Load config, configure logging, connect+migrate Postgres, prepare the session.

    Raises :class:`ConfigError` or :class:`DatabaseUnavailableError`; the entry
    point turns either into a printed message and a non-zero exit.
    """
    config = load_config()
    session_id = new_session_id()
    ensure_session_dir(session_id)
    configure_logging(config.log_level)
    attach_session_log(session_id, config.log_level)
    database = await init_db(config.database_url)
    repositories = Repositories.from_session_factory(database.session_factory)
    await seed_framework_tests(repositories.framework_tests)
    env_status = await run_preflight()
    dns_resolvers = config.dns_resolvers or await discover_system_dns_resolvers()
    logger.info("startup: session=%s model=%s env_ready=%s", session_id[:10] + "…", config.default_model, env_status.ready)
    return Runtime(
        config=config,
        session_id=session_id,
        database=database,
        repositories=repositories,
        audit=AuditRepository(database.session_factory),
        blobs=BlobStore(session_id),
        execution=ExecutionRuntime(
            repository_root=Path(__file__).resolve().parent.parent,
            dns_resolvers=dns_resolvers,
            budget_repository=repositories.runtime_budget_leases,
            database_engine=database.engine,
            compose_project=config.compose_project,
        ),
        environment=env_status,
    )
