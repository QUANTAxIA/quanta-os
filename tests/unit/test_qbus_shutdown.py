"""QBus graceful shutdown regression tests."""

from __future__ import annotations

import asyncio

import pytest

from quanta.core.bus import QBusEvent, QuantaEventBus


@pytest.mark.asyncio
async def test_stop_drains_queued_events_and_rejects_new_publishes() -> None:
    bus = QuantaEventBus()
    handled: list[str] = []
    release_handler = asyncio.Event()

    async def handler(event: QBusEvent) -> None:
        await release_handler.wait()
        handled.append(event.topic)

    bus.subscribe("work.*", handler)
    await bus.start()
    await bus.publish(QBusEvent(topic="work.first", source_uri="qbus://test"))
    await bus.publish(QBusEvent(topic="work.second", source_uri="qbus://test"))

    stop_task = asyncio.create_task(bus.stop())
    await asyncio.sleep(0)
    release_handler.set()
    await stop_task

    assert handled == ["work.first", "work.second"]
    assert bus.stats["queued_events"] == 0
    with pytest.raises(RuntimeError, match="no longer accepts"):
        await bus.publish(QBusEvent(topic="work.late", source_uri="qbus://test"))



@pytest.mark.asyncio
async def test_shutdown_waits_for_backpressured_publish_admission() -> None:
    bus = QuantaEventBus(max_queue_size=1)
    handled: list[str] = []

    async def handler(event: QBusEvent) -> None:
        handled.append(event.topic)

    bus.subscribe("work.*", handler)
    await bus.publish(QBusEvent(topic="work.first", source_uri="qbus://test"))
    blocked_publish = asyncio.create_task(
        bus.publish(QBusEvent(topic="work.second", source_uri="qbus://test"))
    )
    await asyncio.sleep(0)
    stop_task = asyncio.create_task(bus.stop())
    await asyncio.sleep(0)

    await bus.start()
    await blocked_publish
    await stop_task

    assert handled == ["work.first", "work.second"]
    assert bus.stats["queued_events"] == 0
    with pytest.raises(RuntimeError, match="no longer accepts"):
        await bus.publish(QBusEvent(topic="work.late", source_uri="qbus://test"))


@pytest.mark.asyncio
async def test_stop_before_start_and_repeated_lifecycle_calls() -> None:
    bus = QuantaEventBus()
    await bus.stop()
    await bus.start()
    await bus.start()
    await bus.stop()
    await bus.stop()
    await bus.start()
    await bus.stop()
    assert bus.stats["queued_events"] == 0
