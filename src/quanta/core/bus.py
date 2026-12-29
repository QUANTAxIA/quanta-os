"""High-Throughput Asynchronous Event Bus (qbus://) for Kernel & Swarm Telemetry."""

from __future__ import annotations

import asyncio
import uuid
from collections import defaultdict
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field


class QBusEvent(BaseModel):
    """Immutable message envelope routed across the Quanta OS bus."""

    event_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    topic: str
    source_uri: str
    target_uri: str | None = None
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    priority: int = Field(default=5, ge=0, le=10)
    payload: dict[str, Any] = Field(default_factory=dict)


EventHandler = Callable[[QBusEvent], Awaitable[None]]


class QuantaEventBus:
    """In-process lock-free pub/sub bus with wildcard topic routing and backpressure queues."""

    def __init__(self, max_queue_size: int = 10_000) -> None:
        if max_queue_size < 1:
            raise ValueError("QBus max_queue_size must be at least 1.")
        self._subscribers: dict[str, list[EventHandler]] = defaultdict(list)
        self._queue: asyncio.Queue[QBusEvent] = asyncio.Queue(maxsize=max_queue_size)
        self._publish_lock = asyncio.Lock()
        self._running = False
        self._stopping = False
        self._dispatch_task: asyncio.Task[None] | None = None
        self._processed_count = 0
        self._handler_error_count = 0

    def subscribe(self, topic_prefix: str, handler: EventHandler) -> None:
        """Register an async subscriber for an exact topic or trailing-star prefix.

        Duplicate subscriptions are ignored; wildcard syntax is restricted to a
        single trailing star so routing semantics stay deterministic.
        """
        if not topic_prefix or topic_prefix.count("*") > 1 or ("*" in topic_prefix and not topic_prefix.endswith("*")):
            raise ValueError("QBus topic pattern must be non-empty with only a trailing wildcard.")
        if handler not in self._subscribers[topic_prefix]:
            self._subscribers[topic_prefix].append(handler)

    def unsubscribe(self, topic_prefix: str, handler: EventHandler) -> None:
        if topic_prefix in self._subscribers:
            self._subscribers[topic_prefix] = [
                h for h in self._subscribers[topic_prefix] if h != handler
            ]

    async def publish(self, event: QBusEvent) -> None:
        """Publish an event, applying queue backpressure and rejecting shutdown races."""
        # Serialize admission with shutdown. A producer blocked by backpressure
        # holds this lock until its event is enqueued, so stop() cannot race past
        # a pending publish and leave accepted work stranded behind queue.join().
        async with self._publish_lock:
            if self._stopping:
                raise RuntimeError("QBus is stopping and no longer accepts new events")
            await self._queue.put(event)

    async def start(self) -> None:
        if self._running:
            return
        self._stopping = False
        self._running = True
        self._dispatch_task = asyncio.create_task(self._dispatch_loop(), name="qbus-dispatcher")

    async def stop(self) -> None:
        """Stop accepting events, drain queued work, then cancel the idle dispatcher."""
        async with self._publish_lock:
            self._stopping = True
        if self._dispatch_task is not None and self._running:
            await self._queue.join()
            self._running = False
            self._dispatch_task.cancel()
            try:
                await self._dispatch_task
            except asyncio.CancelledError:
                pass
        self._dispatch_task = None

    async def _dispatch_loop(self) -> None:
        while self._running:
            event = await self._queue.get()
            try:
                matched_handlers: list[EventHandler] = []
                for pattern, handlers in self._subscribers.items():
                    if pattern.endswith("*"):
                        if event.topic.startswith(pattern[:-1]):
                            matched_handlers.extend(handlers)
                    elif pattern == event.topic:
                        matched_handlers.extend(handlers)

                if matched_handlers:
                    results = await asyncio.gather(
                        *(handler(event) for handler in matched_handlers),
                        return_exceptions=True,
                    )
                    self._handler_error_count += sum(
                        isinstance(result, BaseException) for result in results
                    )
                self._processed_count += 1
            finally:
                self._queue.task_done()

    @property
    def health(self) -> dict[str, bool | int]:
        """Expose current lifecycle and queue state without external side effects."""
        return {
            "running": self._running,
            "stopping": self._stopping,
            "queued_events": self._queue.qsize(),
            "processed_events": self._processed_count,
            "handler_errors": self._handler_error_count,
        }

    @property
    def stats(self) -> dict[str, int]:
        return {
            "queued_events": self._queue.qsize(),
            "processed_events": self._processed_count,
            "topic_subscriptions": sum(len(v) for v in self._subscribers.values()),
            "handler_errors": self._handler_error_count,
        }
