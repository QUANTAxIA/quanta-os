"""Kernel runtime lifecycle and HAL dispatch integration tests."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from quanta.agents.directory import SwarmDirectory
from quanta.agents.identity import AgentGuild, mint_agent_identity
from quanta.core.bus import QBusEvent, QuantaEventBus
from quanta.core.exceptions import QuantaSerializationError
from quanta.core.registry import (
    ClassicalComputeSpecs,
    DeviceClass,
    QuantaDeviceManifest,
    QuantaHardwareRegistry,
)
from quanta.core.runtime import QuantaKernelRuntime, RuntimeState
from quanta.hal.base import QuantaHardwareDriver

SECRET = b"0123456789abcdef0123456789abcdef"


class RuntimeTestDriver(QuantaHardwareDriver):
    driver_id = "qhal.driver.test.runtime.v1"

    def __init__(self, fail_discovery: bool = False) -> None:
        self.fail_discovery = fail_discovery
        self.fail_execution = False
        self.fail_health = False
        self.health_delay = 0.0
        self.execution_delay = 0.0
        self.executions = 0

    async def discover_and_register(
        self, registry: QuantaHardwareRegistry
    ) -> list[QuantaDeviceManifest]:
        if self.fail_discovery:
            raise ConnectionError("fake provider offline")
        return [
            registry.register_device(
                device_class=DeviceClass.QVG,
                architecture_code="HPR",
                generation=1,
                region="test-region",
                cluster="runtime-test",
                provider_fingerprint="runtime-test:slot-0",
                internal_driver_id=self.driver_id,
                internal_endpoint_ref="worker://test/slot-0",
                classical_specs=ClassicalComputeSpecs(
                    architecture="test-gpu", compute_units=4, memory_gb=8.0
                ),
            )
        ]

    async def execute_workload(
        self, manifest: QuantaDeviceManifest, payload: dict[str, Any]
    ) -> dict[str, Any]:
        self.executions += 1
        if self.execution_delay:
            await asyncio.sleep(self.execution_delay)
        if self.fail_execution:
            raise RuntimeError("test dispatch failed")
        return {"device_serial": manifest.serial_number, "accepted_fields": sorted(payload)}

    async def health_probe(self, manifest: QuantaDeviceManifest) -> dict[str, Any]:
        if self.health_delay:
            await asyncio.sleep(self.health_delay)
        if self.fail_health:
            raise ConnectionError("test health probe failed")
        return {"healthy": True, "device_serial": manifest.serial_number}


@pytest.mark.asyncio
async def test_runtime_discovers_dispatches_and_emits_qbus_events() -> None:
    registry = QuantaHardwareRegistry(kernel_secret=SECRET)
    bus = QuantaEventBus()
    driver = RuntimeTestDriver()
    runtime = QuantaKernelRuntime(registry=registry, drivers=[driver], event_bus=bus)
    observed: list[str] = []

    async def observe(event: QBusEvent) -> None:
        observed.append(event.topic)

    bus.subscribe("runtime.workload.*", observe)
    assert await runtime.start() == RuntimeState.RUNNING
    manifest = registry.list_devices()[0]
    result = await runtime.execute_workload(manifest, {"circuit": "test", "shots": 32})
    await bus._queue.join()
    assert result == {"device_serial": manifest.serial_number, "accepted_fields": ["circuit", "shots"]}
    assert driver.executions == 1
    assert observed == ["runtime.workload.started", "runtime.workload.completed"]
    assert runtime.health()["registered_devices"] == 1
    await runtime.stop()
    await runtime.stop()
    assert runtime.state == RuntimeState.STOPPED
    assert await runtime.start() == RuntimeState.RUNNING
    assert runtime.health()["registered_devices"] == 1
    await runtime.stop()


@pytest.mark.asyncio
async def test_runtime_rejects_tampered_device_manifest() -> None:
    registry = QuantaHardwareRegistry(kernel_secret=SECRET)
    driver = RuntimeTestDriver()
    runtime = QuantaKernelRuntime(registry=registry, drivers=[driver])
    await runtime.start()
    manifest = registry.list_devices()[0]
    altered = manifest.model_copy(update={"region": "attacker-region"})
    with pytest.raises(QuantaSerializationError, match="signature or registration binding"):
        await runtime.execute_workload(altered, {"task": "no"})
    assert driver.executions == 0
    await runtime.stop()


@pytest.mark.asyncio
async def test_runtime_degrades_when_provider_discovery_fails() -> None:
    registry = QuantaHardwareRegistry(kernel_secret=SECRET)
    runtime = QuantaKernelRuntime(registry=registry, drivers=[RuntimeTestDriver(fail_discovery=True)])
    assert await runtime.start() == RuntimeState.DEGRADED
    health = runtime.health()
    assert health["state"] == "DEGRADED"
    assert health["discovery_errors"] == ["qhal.driver.test.runtime.v1: ConnectionError"]
    await runtime.stop()


@pytest.mark.asyncio
async def test_runtime_requires_start_before_dispatch() -> None:
    registry = QuantaHardwareRegistry(kernel_secret=SECRET)
    runtime = QuantaKernelRuntime(registry=registry, drivers=[RuntimeTestDriver()])
    manifest = (await runtime.start()).value
    assert manifest == RuntimeState.RUNNING.value
    await runtime.stop()
    with pytest.raises(RuntimeError, match="must be started"):
        await runtime.execute_workload(
            QuantaDeviceManifest.model_construct(serial_number="missing"),
            {"task": "no"},
        )


def test_runtime_rejects_duplicate_driver_ids() -> None:
    with pytest.raises(ValueError, match="must be unique"):
        QuantaKernelRuntime(
            registry=QuantaHardwareRegistry(kernel_secret=SECRET),
            drivers=[RuntimeTestDriver(), RuntimeTestDriver()],
        )


@pytest.mark.asyncio
async def test_runtime_emits_failure_event_and_preserves_driver_exception() -> None:
    registry = QuantaHardwareRegistry(kernel_secret=SECRET)
    bus = QuantaEventBus()
    driver = RuntimeTestDriver()
    driver.fail_execution = True
    runtime = QuantaKernelRuntime(registry=registry, drivers=[driver], event_bus=bus)
    failures: list[dict[str, Any]] = []

    async def observe(event: QBusEvent) -> None:
        failures.append(event.payload)

    bus.subscribe("runtime.workload.failed", observe)
    await runtime.start()
    manifest = registry.list_devices()[0]
    with pytest.raises(RuntimeError, match="test dispatch failed"):
        await runtime.execute_workload(manifest, {"task": "error-path"})
    await bus._queue.join()
    assert len(failures) == 1
    assert failures[0]["error_type"] == "RuntimeError"
    assert failures[0]["device_serial"] == manifest.serial_number
    await runtime.stop()


@pytest.mark.asyncio
async def test_runtime_health_check_reports_live_device_fields_without_values() -> None:
    registry = QuantaHardwareRegistry(kernel_secret=SECRET)
    runtime = QuantaKernelRuntime(registry=registry, drivers=[RuntimeTestDriver()])
    await runtime.start()
    health = await runtime.health_check()
    manifest = registry.list_devices()[0]
    assert health["hardware_status"] == "ONLINE"
    assert health["hardware"][manifest.serial_number] == {
        "status": "ONLINE",
        "telemetry_fields": "device_serial,healthy",
    }
    assert "telemetry_values" not in health["hardware"][manifest.serial_number]
    await runtime.stop()


@pytest.mark.asyncio
async def test_runtime_health_check_bounds_timeout_and_reports_probe_errors() -> None:
    registry = QuantaHardwareRegistry(kernel_secret=SECRET)
    driver = RuntimeTestDriver()
    runtime = QuantaKernelRuntime(registry=registry, drivers=[driver])
    await runtime.start()
    manifest = registry.list_devices()[0]
    driver.health_delay = 0.05
    timed_out = await runtime.health_check(timeout_seconds=0.001)
    assert timed_out["hardware"][manifest.serial_number]["status"] == "TIMEOUT"
    driver.health_delay = 0.0
    driver.fail_health = True
    failed = await runtime.health_check()
    assert failed["hardware"][manifest.serial_number] == {
        "status": "PROBE_ERROR",
        "error_type": "ConnectionError",
    }
    assert failed["hardware_status"] == "DEGRADED"
    await runtime.stop()


@pytest.mark.asyncio
async def test_runtime_health_check_reports_no_devices() -> None:
    runtime = QuantaKernelRuntime(
        registry=QuantaHardwareRegistry(kernel_secret=SECRET), drivers=[]
    )
    await runtime.start(discover_hardware=False)
    health = await runtime.health_check()
    assert health["hardware"] == {}
    assert health["hardware_status"] == "NO_DEVICES"
    await runtime.stop()


@pytest.mark.asyncio
async def test_runtime_health_includes_swarm_directory_availability() -> None:
    directory = SwarmDirectory(kernel_secret=SECRET)
    directory.register(
        mint_agent_identity(
            kernel_secret=SECRET,
            guild=AgentGuild.QOPS,
            role_name="RuntimeMonitor",
            specialization_domain="Kernel health",
            instance_index=500,
        )
    )
    runtime = QuantaKernelRuntime(
        registry=QuantaHardwareRegistry(kernel_secret=SECRET),
        drivers=[],
        agent_directory=directory,
    )
    health = runtime.health()
    assert health["swarm_directory"] == {
        "status": "AVAILABLE",
        "registered_agents": 1,
    }
    unavailable = QuantaKernelRuntime(
        registry=QuantaHardwareRegistry(kernel_secret=SECRET), drivers=[]
    ).health()
    assert unavailable["swarm_directory"]["status"] == "UNAVAILABLE"


@pytest.mark.asyncio
async def test_runtime_bounds_workload_execution_and_emits_timeout_event() -> None:
    registry = QuantaHardwareRegistry(kernel_secret=SECRET)
    bus = QuantaEventBus()
    driver = RuntimeTestDriver()
    driver.execution_delay = 0.05
    runtime = QuantaKernelRuntime(
        registry=registry, drivers=[driver], event_bus=bus, execution_timeout_seconds=0.001
    )
    failures: list[dict[str, Any]] = []

    async def observe(event: QBusEvent) -> None:
        failures.append(event.payload)

    bus.subscribe("runtime.workload.failed", observe)
    await runtime.start()
    manifest = registry.list_devices()[0]
    with pytest.raises(TimeoutError):
        await runtime.execute_workload(manifest, {"task": "timeout"})
    await bus._queue.join()
    assert failures[0]["error_type"] == "TimeoutError"
    await runtime.stop()


def test_runtime_rejects_invalid_execution_timeout() -> None:
    with pytest.raises(ValueError, match="finite and positive"):
        QuantaKernelRuntime(
            registry=QuantaHardwareRegistry(kernel_secret=SECRET),
            drivers=[],
            execution_timeout_seconds=0,
        )


@pytest.mark.parametrize("concurrency", [0, -1, 1.5, True])
@pytest.mark.asyncio
async def test_runtime_health_rejects_invalid_concurrency(concurrency: int | float) -> None:
    runtime = QuantaKernelRuntime(
        registry=QuantaHardwareRegistry(kernel_secret=SECRET), drivers=[]
    )
    await runtime.start(discover_hardware=False)
    with pytest.raises(ValueError, match="positive integer"):
        await runtime.health_check(max_concurrency=concurrency)
    await runtime.stop()
