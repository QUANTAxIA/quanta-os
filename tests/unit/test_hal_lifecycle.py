"""Regression tests for IBM SDK compatibility and runtime cancellation behaviour."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any

import pytest
import qiskit_ibm_runtime
from qiskit.primitives.containers import BitArray, DataBin, SamplerPubResult

from quanta.core.registry import DeviceClass, QuantaDeviceManifest, QuantaHardwareRegistry
from quanta.core.runtime import QuantaKernelRuntime, RuntimeState
from quanta.hal.base import QuantaHardwareDriver
from quanta.hal.drivers.ibm_quantum import IBMQuantumQPUDriver

QASM = (
    'OPENQASM 3.0; include "stdgates.inc"; qubit[2] q; bit[2] c; '
    "h q[0]; cx q[0], q[1]; c = measure q;"
)
MANIFEST = QuantaDeviceManifest.model_construct(
    serial_number="QPU-SC-TEST",
    qbus_uri="qbus://test",
    internal_endpoint_ref="b",
    internal_driver_id=IBMQuantumQPUDriver.driver_id,
    device_class=DeviceClass.QPU,
)


class _Job:
    cancelled = False

    def status(self) -> str:
        return "DONE"

    def result(self) -> list[SamplerPubResult]:
        return [SamplerPubResult(DataBin(c=BitArray.from_samples(["00", "11"], 2)))]

    def job_id(self) -> str:
        return "job"

    def cancel(self) -> None:
        self.cancelled = True


def _driver(
    monkeypatch: pytest.MonkeyPatch, job: _Job, submit_delay: float = 0.0
) -> IBMQuantumQPUDriver:
    def run(circuits: Any, shots: int) -> _Job:
        time.sleep(submit_delay)
        return job

    monkeypatch.setattr(qiskit_ibm_runtime, "SamplerV2", lambda mode: SimpleNamespace(run=run))
    monkeypatch.setattr("qiskit.transpile", lambda circuit, **kwargs: circuit)
    driver = IBMQuantumQPUDriver(token="t")
    driver._service = SimpleNamespace(backend=lambda name: object())
    return driver


def test_connect_uses_supported_channel(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(qiskit_ibm_runtime, "QiskitRuntimeService", lambda **kw: seen.update(kw))
    IBMQuantumQPUDriver(token="t")._connect()
    assert seen["channel"] == "ibm_quantum_platform"


@pytest.mark.asyncio
async def test_real_qasm_and_custom_register_name(monkeypatch: pytest.MonkeyPatch) -> None:
    driver = _driver(monkeypatch, _Job())
    result = await driver.execute_workload(MANIFEST, {"openqasm3": QASM, "shots": 2})
    assert result["counts"] == {"00": 1, "11": 1}


@pytest.mark.asyncio
async def test_cancel_during_submission_cancels_job(monkeypatch: pytest.MonkeyPatch) -> None:
    job = _Job()
    driver = _driver(monkeypatch, job, submit_delay=0.5)
    # Warm the lazy parser import so the timeout lands inside submission.
    from qiskit import qasm3

    qasm3.loads(QASM)
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(
            driver.execute_workload(MANIFEST, {"openqasm3": QASM, "shots": 2}), timeout=0.2
        )
    assert job.cancelled


@pytest.mark.asyncio
async def test_health_probe_does_not_block_event_loop() -> None:
    def backend(name: str) -> Any:
        time.sleep(0.3)
        return None

    driver = IBMQuantumQPUDriver(token="t")
    driver._service = SimpleNamespace(backend=backend)
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(driver.health_probe(MANIFEST), timeout=0.02)


class _HangingDriver(QuantaHardwareDriver):
    driver_id = "hang"

    async def discover_and_register(
        self, registry: QuantaHardwareRegistry
    ) -> list[QuantaDeviceManifest]:
        await asyncio.sleep(60)
        return []

    async def execute_workload(
        self, manifest: QuantaDeviceManifest, payload: dict[str, Any]
    ) -> dict[str, Any]:
        return {}

    async def health_probe(self, manifest: QuantaDeviceManifest) -> dict[str, Any]:
        return {}


def _runtime(**kwargs: Any) -> QuantaKernelRuntime:
    registry = QuantaHardwareRegistry(kernel_secret=b"0123456789abcdef")
    return QuantaKernelRuntime(registry=registry, drivers=[_HangingDriver()], **kwargs)


@pytest.mark.asyncio
async def test_hung_discovery_degrades_instead_of_blocking() -> None:
    runtime = _runtime(discovery_timeout_seconds=0.02)
    assert await runtime.start() == RuntimeState.DEGRADED
    await runtime.stop()


@pytest.mark.asyncio
async def test_cancelled_start_cleans_up_and_can_restart() -> None:
    runtime = _runtime()
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(runtime.start(), timeout=0.02)
    assert runtime.state == RuntimeState.STOPPED
    assert runtime.event_bus.health["running"] is False
    assert await runtime.start(discover_hardware=False) == RuntimeState.RUNNING
    await runtime.stop()
