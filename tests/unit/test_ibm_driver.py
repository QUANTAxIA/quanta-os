"""IBM Quantum driver async-boundary and cancellation regression tests."""

from __future__ import annotations

import asyncio
import sys
import threading
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from quanta.core.registry import DeviceClass, QuantaDeviceManifest
from quanta.hal.drivers.ibm_quantum import IBMQuantumQPUDriver


class FakeJob:
    def __init__(self, *, complete: bool = True) -> None:
        self.complete = complete
        self.cancelled = False

    def status(self) -> str:
        return "DONE" if self.complete else "RUNNING"

    def result(self) -> list[Any]:
        return [SimpleNamespace(join_data=lambda: SimpleNamespace(get_counts=lambda: {"00": 7}))]

    def job_id(self) -> str:
        return "fake-job-123"

    def cancel(self) -> None:
        self.cancelled = True


class FakeBackend:
    pass


class FakeService:
    def backend(self, name: str) -> FakeBackend:
        assert name == "backend-test"
        return FakeBackend()


def install_fake_ibm_sdk(monkeypatch: pytest.MonkeyPatch, job: FakeJob) -> None:
    qiskit = ModuleType("qiskit")
    qiskit.qasm3 = SimpleNamespace(loads=lambda source: {"qasm": source})
    qiskit.transpile = lambda circuit, **kwargs: circuit
    runtime = ModuleType("qiskit_ibm_runtime")
    runtime.SamplerV2 = lambda mode: SimpleNamespace(
        run=lambda circuits, shots: job
    )
    monkeypatch.setitem(sys.modules, "qiskit", qiskit)
    monkeypatch.setitem(sys.modules, "qiskit_ibm_runtime", runtime)


def test_ibm_workload_offloads_sdk_and_returns_result(monkeypatch: pytest.MonkeyPatch) -> None:
    job = FakeJob()
    install_fake_ibm_sdk(monkeypatch, job)
    driver = IBMQuantumQPUDriver(token="test-token")
    driver._service = FakeService()
    manifest = QuantaDeviceManifest.model_construct(
        serial_number="QPU-SC-TEST",
        qbus_uri="qbus://test",
        internal_endpoint_ref="backend-test",
        internal_driver_id=driver.driver_id,
        device_class=DeviceClass.QPU,
    )

    result = asyncio.run(driver.execute_workload(manifest, {"openqasm3": "OPENQASM 3;", "shots": 7}))

    assert result == {
        "device_serial": "QPU-SC-TEST",
        "qbus_uri": "qbus://test",
        "job_id": "fake-job-123",
        "shots": 7,
        "counts": {"00": 7},
    }


@pytest.mark.asyncio
async def test_ibm_workload_cancels_remote_job_when_runtime_timeout_cancels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = FakeJob(complete=False)
    install_fake_ibm_sdk(monkeypatch, job)
    driver = IBMQuantumQPUDriver(token="test-token")
    driver._service = FakeService()
    manifest = QuantaDeviceManifest.model_construct(
        serial_number="QPU-SC-TEST",
        qbus_uri="qbus://test",
        internal_endpoint_ref="backend-test",
        internal_driver_id=driver.driver_id,
        device_class=DeviceClass.QPU,
    )

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(
            driver.execute_workload(manifest, {"openqasm3": "OPENQASM 3;", "shots": 7}),
            timeout=0.05,
        )
    assert job.cancelled


@pytest.mark.asyncio
async def test_ibm_cancels_remote_job_if_cancelled_during_submission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = FakeJob()
    release_submission = threading.Event()
    qiskit = ModuleType("qiskit")
    qiskit.qasm3 = SimpleNamespace(loads=lambda source: {"qasm": source})
    qiskit.transpile = lambda circuit, **kwargs: circuit
    runtime = ModuleType("qiskit_ibm_runtime")

    def submit(circuits: list[Any], shots: int) -> FakeJob:
        release_submission.wait(timeout=2)
        return job

    runtime.SamplerV2 = lambda mode: SimpleNamespace(run=submit)
    monkeypatch.setitem(sys.modules, "qiskit", qiskit)
    monkeypatch.setitem(sys.modules, "qiskit_ibm_runtime", runtime)
    driver = IBMQuantumQPUDriver(token="test-token")
    driver._service = FakeService()
    manifest = QuantaDeviceManifest.model_construct(
        serial_number="QPU-SC-TEST",
        qbus_uri="qbus://test",
        internal_endpoint_ref="backend-test",
        internal_driver_id=driver.driver_id,
        device_class=DeviceClass.QPU,
    )

    task = asyncio.create_task(
        driver.execute_workload(manifest, {"openqasm3": "OPENQASM 3;", "shots": 7})
    )
    await asyncio.sleep(0.02)
    task.cancel()
    release_submission.set()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert job.cancelled
