"""In-memory pub/sub event bus for SSE refresh progress streaming."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any


class EventBus:
    """Broadcasts JSON-serializable refresh events to connected SSE subscribers."""

    def __init__(
        self,
        *,
        max_queue_size: int = 100,
        heartbeat_interval: float = 15.0,
    ) -> None:
        if max_queue_size < 1:
            raise ValueError("max_queue_size must be at least 1")
        if heartbeat_interval <= 0:
            raise ValueError("heartbeat_interval must be positive")
        self._max_queue_size = max_queue_size
        self._heartbeat_interval = heartbeat_interval
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

    @property
    def subscriber_count(self) -> int:
        """Number of currently connected SSE subscribers."""
        return len(self._subscribers)

    async def publish(self, event: dict[str, Any]) -> None:
        """Publish an event to all active subscribers without blocking on slow clients.

        When a subscriber's bounded queue is full, the oldest queued event is evicted
        so memory stays bounded and publishers are never stalled.
        """
        for queue in list(self._subscribers):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                pass

    async def subscribe(
        self,
        *,
        heartbeat_interval: float | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield events and periodic heartbeats until the subscriber disconnects."""
        interval = (
            self._heartbeat_interval
            if heartbeat_interval is None
            else heartbeat_interval
        )
        if interval <= 0:
            raise ValueError("heartbeat_interval must be positive")

        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(
            maxsize=self._max_queue_size
        )
        self._subscribers.add(queue)
        try:
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=interval)
                except TimeoutError:
                    yield {
                        "type": "heartbeat",
                        "timestamp": datetime.now(UTC).isoformat(),
                    }
                else:
                    yield event
        finally:
            self._subscribers.discard(queue)
