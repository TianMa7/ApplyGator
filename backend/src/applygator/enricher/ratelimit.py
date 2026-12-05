"""Async monotonic-clock RPM rate limiter for enrichment API calls."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable


class AsyncRateLimiter:
    """Spaces out async API requests to stay within a requests-per-minute (RPM) cap.

    When ``rpm`` is ``None`` or ``<= 0``, pacing is disabled and ``acquire()`` is a no-op.
    """

    def __init__(
        self,
        rpm: float | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._rpm = float(rpm) if rpm is not None and rpm > 0 else 0.0
        self._min_interval = (60.0 / self._rpm) if self._rpm > 0 else 0.0
        self._clock = clock
        self._sleep = sleep
        self._lock = asyncio.Lock()
        self._next_allowed: float | None = None

    @property
    def rpm(self) -> float:
        """Configured requests-per-minute limit (0.0 means unlimited)."""
        return self._rpm

    @property
    def min_interval_seconds(self) -> float:
        """Minimum interval in seconds between consecutive request starts."""
        return self._min_interval

    async def acquire(self) -> float:
        """Wait until the next request slot is available and return seconds waited."""
        if self._min_interval <= 0.0:
            return 0.0

        async with self._lock:
            now = self._clock()
            if self._next_allowed is None or now >= self._next_allowed:
                self._next_allowed = now + self._min_interval
                return 0.0
            wait_seconds = self._next_allowed - now
            self._next_allowed += self._min_interval

        await self._sleep(wait_seconds)
        return wait_seconds
