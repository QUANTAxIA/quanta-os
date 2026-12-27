"""Regression tests for asynchronous QBus topic dispatch and accounting."""

from __future__ import annotations

import asyncio

import pytest

from quanta.core.bus import QBusEvent, QuantaEventBus


@pytest.mark.asyncio
async def test_exact_and_prefix_subscriptions_dispatch_once() -> None:
    bus = QuantaEventBus(max_queue_size=2)
    received: list[str] = []

    async def exact(event: QBusEvent) -> None:
        received.append(f"exact:{event.topic}")

    async def prefix(event: QBusEvent) -> None:
        received.append(f"prefix:{event.topic}")

    bus.subscribe("agent.ready", exact)
    bus.subscribe("agent.*", prefix)
    await bus.start()
    try:
        await bus.publish(QBusEvent(topic="agent.ready", source_uri="qagent://test"))
        await bus.publish(QBusEvent(topic="agent.sleep", source_uri="qagent://test"))
        await bus._queue.join()
    finally:
        await bus.stop()

    assert received == ["exact:agent.ready", "prefix:agent.ready", "prefix:agent.sleep"]
    assert bus.stats == {
        "queued_events": 0,
        "processed_events": 2,
        "topic_subscriptions": 2,
    }


@pytest.mark.asyncio
async def test_unsubscribe_removes_handler_from_topic() -> None:
    bus = QuantaEventBus()
    called = asyncio.Event()

    async def handler(event: QBusEvent) -> None:
        called.set()

    bus.subscribe("kernel.boot", handler)
    bus.unsubscribe("kernel.boot", handler)
    await bus.start()
    try:
        await bus.publish(QBusEvent(topic="kernel.boot", source_uri="qkernel://test"))
        await bus._queue.join()
    finally:
        await bus.stop()

    assert not called.is_set()
    assert bus.stats["processed_events"] == 1
    assert bus.stats["topic_subscriptions"] == 0
