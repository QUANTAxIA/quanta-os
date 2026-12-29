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
        "handler_errors": 0,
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
    assert bus.stats["handler_errors"] == 0


@pytest.mark.asyncio
async def test_qbus_counts_handler_errors_without_blocking_other_subscribers() -> None:
    bus = QuantaEventBus()
    completed = asyncio.Event()

    async def broken(event: QBusEvent) -> None:
        raise RuntimeError("subscriber failure")

    async def healthy(event: QBusEvent) -> None:
        completed.set()

    bus.subscribe("kernel.*", broken)
    bus.subscribe("kernel.*", healthy)
    await bus.start()
    try:
        await bus.publish(QBusEvent(topic="kernel.ready", source_uri="qkernel://test"))
        await bus._queue.join()
    finally:
        await bus.stop()

    assert completed.is_set()
    assert bus.stats["processed_events"] == 1
    assert bus.stats["handler_errors"] == 1
    assert bus.health["running"] is False


def test_qbus_rejects_invalid_queue_capacity_and_topic_patterns() -> None:
    with pytest.raises(ValueError, match="at least 1"):
        QuantaEventBus(max_queue_size=0)
    bus = QuantaEventBus()
    async def handler(event: QBusEvent) -> None:
        return None
    for pattern in ("", "agent.*.ready", "*agent", "agent.**"):
        with pytest.raises(ValueError, match="topic pattern"):
            bus.subscribe(pattern, handler)


def test_qbus_duplicate_subscriptions_are_idempotent() -> None:
    bus = QuantaEventBus()

    async def handler(event: QBusEvent) -> None:
        return None

    bus.subscribe("kernel.ready", handler)
    bus.subscribe("kernel.ready", handler)
    assert bus.stats["topic_subscriptions"] == 1
