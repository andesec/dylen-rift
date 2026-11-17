"""Crash-releasing engagement ownership and controller health lease."""

from __future__ import annotations

import asyncio
import hashlib
import time
import uuid
from collections.abc import Awaitable, Callable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine


def advisory_lock_key(engagement_id: uuid.UUID) -> int:
    """Derive one stable signed PostgreSQL advisory-lock key."""
    raw = hashlib.sha256(engagement_id.bytes).digest()[:8]
    return int.from_bytes(raw, "big", signed=True)


class RuntimeWatchdog:
    """Hold a session advisory lock and require fresh controller health."""

    def __init__(self, engine: AsyncEngine, engagement_id: uuid.UUID, on_expired: Callable[[], Awaitable[None]]) -> None:
        self.engine = engine
        self.engagement_id = engagement_id
        self.on_expired = on_expired
        self.connection: AsyncConnection | None = None
        self._task: asyncio.Task[None] | None = None
        self._last_health = time.monotonic()
        self._closed = False

    async def acquire(self) -> bool:
        """Acquire ownership on a dedicated, non-pooled checked-out connection."""
        connection = await self.engine.connect()
        result = await connection.execute(text("SELECT pg_try_advisory_lock(CAST(:key AS bigint))"), {"key": advisory_lock_key(self.engagement_id)})
        if not bool(result.scalar_one()):
            await connection.close()
            return False
        self.connection = connection
        self._last_health = time.monotonic()
        self._task = asyncio.create_task(self._run(), name=f"runtime-watchdog-{self.engagement_id}")
        return True

    def acknowledge_controller(self) -> None:
        """Renew controller health independently from the gateway lease."""
        self._last_health = time.monotonic()

    async def close(self) -> None:
        """Release ownership and stop the watchdog."""
        self._closed = True
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        if self.connection is not None:
            try:
                await self.connection.execute(text("SELECT pg_advisory_unlock(CAST(:key AS bigint))"), {"key": advisory_lock_key(self.engagement_id)})
            finally:
                await self.connection.close()
                self.connection = None

    async def _run(self) -> None:
        while not self._closed:
            await asyncio.sleep(2)
            if self.connection is None or time.monotonic() - self._last_health > 15:
                await self.on_expired()
                return
            try:
                await self.connection.execute(text("SELECT 1"))
            except Exception:
                await self.on_expired()
                return

