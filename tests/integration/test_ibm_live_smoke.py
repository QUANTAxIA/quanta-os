"""Opt-in IBM Quantum provider smoke tests; never submits quantum workloads."""

import os
import secrets

import pytest

from quanta.core.registry import QuantaHardwareRegistry
from quanta.core.runtime import QuantaKernelRuntime
from quanta.hal.drivers.ibm_quantum import IBMQuantumQPUDriver


@pytest.mark.asyncio
@pytest.mark.skipif(
    not os.getenv("IBM_QUANTUM_TOKEN"),
    reason="Set IBM_QUANTUM_TOKEN to run live IBM provider discovery and health checks.",
)
async def test_live_ibm_provider_discovery_and_health() -> None:
    registry = QuantaHardwareRegistry(kernel_secret=secrets.token_bytes(32))
    runtime = QuantaKernelRuntime(registry=registry, drivers=[IBMQuantumQPUDriver()])
    try:
        await runtime.start(discover_hardware=True)
        assert registry.list_devices(), "IBM provider returned no QPU devices."
        health = await runtime.health_check(timeout_seconds=30, max_concurrency=4)
        assert health["hardware_status"] == "ONLINE"
    finally:
        await runtime.stop()
