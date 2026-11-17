"""Exact engagement rate configuration and fair request scheduling."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import Awaitable, Callable, Literal

RatePeriod = Literal["second", "minute"]
PERIOD_NANOSECONDS: dict[RatePeriod, int] = {"second": 1_000_000_000, "minute": 60_000_000_000}
MINIMUM_RATE = Fraction(1, 60)
MAXIMUM_RATE = Fraction(100, 1)


@dataclass(frozen=True)
class RateLimit:
    """An exact count per named period, without binary floating-point drift."""

    count: str
    per: RatePeriod

    def __post_init__(self) -> None:
        """Validate and normalize the configured rate."""
        if self.per not in PERIOD_NANOSECONDS:
            raise ValueError("rate period must be second or minute")
        try:
            parsed = Decimal(self.count)
        except InvalidOperation as exc:
            raise ValueError("rate count must be a decimal number") from exc
        if not parsed.is_finite() or parsed <= 0 or "e" in self.count.lower():
            raise ValueError("rate count must be positive, finite, and written without an exponent")
        if max(0, -parsed.as_tuple().exponent) > 6:
            raise ValueError("rate count supports at most six decimal places")
        rate = self.requests_per_second
        if rate < MINIMUM_RATE or rate > MAXIMUM_RATE:
            raise ValueError("rate must be between 1 request/minute and 100 requests/second")

    @property
    def requests_per_second(self) -> Fraction:
        """Return the exact number of requests per second."""
        parsed = Decimal(self.count)
        fraction = Fraction(parsed)
        return fraction if self.per == "second" else fraction / 60

    @property
    def interval_nanoseconds(self) -> int:
        """Return an upward-rounded minimum dispatch interval."""
        count = Fraction(Decimal(self.count))
        interval = Fraction(PERIOD_NANOSECONDS[self.per], 1) / count
        return (interval.numerator + interval.denominator - 1) // interval.denominator

    def to_dict(self) -> dict[str, str]:
        """Serialize the canonical user-facing pair."""
        return {"count": self.count, "per": self.per}


@dataclass(frozen=True)
class DispatchLease:
    """One scheduler lease held until the upstream exchange finishes."""

    job_id: str
    request_id: str
    granted_ns: int


@dataclass
class _QueuedRequest:
    job_id: str
    request_id: str
    future: asyncio.Future[DispatchLease]
    canceled: Callable[[], bool]


class FairSendScheduler:
    """Round-robin jobs while conservatively spacing actual upstream sends.

    The public mitmproxy addon API pauses a request before upstream connection
    creation, but does not expose the exact socket-write command. To preserve a
    provable minimum, this scheduler permits one upstream exchange at a time and
    starts the cooldown only after its response/error hook. A later request can
    therefore never be sent less than one configured interval after the prior
    request was sent, even when connection setup is delayed.
    """

    def __init__(self, rate: RateLimit, *, clock_ns: Callable[[], int] = time.monotonic_ns) -> None:
        self.rate = rate
        self._clock_ns = clock_ns
        self._condition = asyncio.Condition()
        self._queues: dict[str, deque[_QueuedRequest]] = {}
        self._job_order: deque[str] = deque()
        self._active: DispatchLease | None = None
        self._next_eligible_ns = 0
        self._runner: asyncio.Task[None] | None = None
        self._closed = False

    async def acquire(self, job_id: str, request_id: str, *, canceled: Callable[[], bool] = lambda: False) -> DispatchLease:
        """Queue one request and wait for its exclusive upstream lease."""
        loop = asyncio.get_running_loop()
        future: asyncio.Future[DispatchLease] = loop.create_future()
        queued = _QueuedRequest(job_id, request_id, future, canceled)
        async with self._condition:
            if self._closed:
                raise RuntimeError("request scheduler is closed")
            queue = self._queues.setdefault(job_id, deque())
            if len(queue) >= 32:
                raise RuntimeError("job request queue is full")
            if sum(len(items) for items in self._queues.values()) >= 256:
                raise RuntimeError("engagement request queue is full")
            queue.append(queued)
            if job_id not in self._job_order:
                self._job_order.append(job_id)
            if self._runner is None or self._runner.done():
                self._runner = asyncio.create_task(self._run(), name="dylen-send-scheduler")
            self._condition.notify_all()
        try:
            return await future
        except asyncio.CancelledError:
            await self.cancel(job_id, request_id)
            # Cancellation can win after the runner granted a lease but before
            # acquire returned it. No caller then exists to release that lease.
            if future.done() and not future.cancelled():
                await self.release(future.result())
            raise

    async def release(self, lease: DispatchLease) -> None:
        """Finish an exchange and begin its no-burst cooldown."""
        async with self._condition:
            if self._active != lease:
                return
            self._active = None
            self._next_eligible_ns = self._clock_ns() + self.rate.interval_nanoseconds
            self._condition.notify_all()

    async def update_rate(self, rate: RateLimit) -> None:
        """Apply an exact new rate without creating a transition burst."""
        async with self._condition:
            self.rate = rate
            self._next_eligible_ns = max(self._next_eligible_ns, self._clock_ns() + rate.interval_nanoseconds)
            self._condition.notify_all()

    async def cancel(self, job_id: str, request_id: str) -> None:
        """Remove an unsent request; an active send cannot be recalled."""
        async with self._condition:
            queue = self._queues.get(job_id)
            if queue is not None:
                retained: deque[_QueuedRequest] = deque()
                for item in queue:
                    if item.request_id == request_id:
                        if not item.future.done():
                            item.future.cancel()
                    else:
                        retained.append(item)
                if retained:
                    self._queues[job_id] = retained
                else:
                    self._queues.pop(job_id, None)
                    self._remove_job(job_id)
            self._condition.notify_all()

    async def cancel_job(self, job_id: str) -> None:
        """Cancel every unsent request owned by one revoked job."""
        async with self._condition:
            queue = self._queues.pop(job_id, deque())
            self._remove_job(job_id)
            for item in queue:
                if not item.future.done():
                    item.future.cancel()
            self._condition.notify_all()

    async def close(self) -> None:
        """Reject queued work and stop granting leases."""
        async with self._condition:
            self._closed = True
            for queue in self._queues.values():
                for item in queue:
                    if not item.future.done():
                        item.future.cancel()
            self._queues.clear()
            self._job_order.clear()
            self._condition.notify_all()
        if self._runner is not None:
            await self._runner

    async def _run(self) -> None:
        """Grant the next ready request when the active lease and cooldown clear."""
        while True:
            async with self._condition:
                self._prune_canceled()
                if self._closed:
                    return
                if self._active is not None or not self._job_order:
                    await self._condition.wait()
                    continue
                wait_ns = self._next_eligible_ns - self._clock_ns()
                if wait_ns > 0:
                    try:
                        await asyncio.wait_for(self._condition.wait(), timeout=wait_ns / 1_000_000_000)
                    except TimeoutError:
                        pass
                    continue
                queued = self._pop_next()
                if queued is None:
                    continue
                if queued.canceled() or queued.future.cancelled():
                    if not queued.future.done():
                        queued.future.cancel()
                    continue
                lease = DispatchLease(queued.job_id, queued.request_id, self._clock_ns())
                self._active = lease
                if not queued.future.done():
                    queued.future.set_result(lease)

    def _pop_next(self) -> _QueuedRequest | None:
        """Pop one request and rotate its parent job behind other jobs."""
        while self._job_order:
            job_id = self._job_order.popleft()
            queue = self._queues.get(job_id)
            if not queue:
                self._queues.pop(job_id, None)
                continue
            item = queue.popleft()
            if queue:
                self._job_order.append(job_id)
            else:
                self._queues.pop(job_id, None)
            return item
        return None

    def _prune_canceled(self) -> None:
        """Remove client work canceled while it waited."""
        for job_id, queue in list(self._queues.items()):
            retained: deque[_QueuedRequest] = deque()
            for item in queue:
                if item.canceled() or item.future.cancelled():
                    if not item.future.done():
                        item.future.cancel()
                else:
                    retained.append(item)
            if retained:
                self._queues[job_id] = retained
            else:
                self._queues.pop(job_id, None)
                self._remove_job(job_id)

    def _remove_job(self, job_id: str) -> None:
        """Remove all round-robin entries for one empty job."""
        self._job_order = deque(item for item in self._job_order if item != job_id)

