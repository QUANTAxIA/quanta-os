"""Tests for persisted quantum job status, cancellation, and restart behavior."""

import asyncio
from pathlib import Path
from typing import Any

import pytest

from quanta.core.jobs import QuantaJobManager, SQLiteJobStore
from quanta.core.registry import (
    DeviceClass,
    QuantaDeviceManifest,
    QuantaHardwareRegistry,
    QuantumSpecs,
)


class FakeRuntime:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()

    async def execute_workload(self, manifest: Any, payload: dict[str, Any]) -> dict[str, Any]:
        self.started.set()
        try:
            await asyncio.sleep(0.01)
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        return {"counts": {"00": payload["shots"]}, "device": manifest.serial_number}


def qpu_manifest() -> QuantaDeviceManifest:
    registry = QuantaHardwareRegistry(kernel_secret=b"job-test-secret-0123456789")
    return registry.register_device(
        device_class=DeviceClass.QPU,
        architecture_code="SC",
        generation=1,
        region="test",
        cluster="jobs",
        provider_fingerprint="job-qpu",
        internal_driver_id="job-driver",
        internal_endpoint_ref="job-backend",
        quantum_specs=QuantumSpecs(architecture="SC", qubit_count=2, basis_gates=["h", "cx"]),
    )


@pytest.mark.asyncio
async def test_job_manager_persists_success_and_result_across_restart(tmp_path: Path) -> None:
    database = tmp_path / "jobs.db"
    runtime = FakeRuntime()
    manager = QuantaJobManager(runtime, database_path=database)
    manifest = qpu_manifest()
    created = await manager.submit(manifest, {"openqasm3": "OPENQASM 3;", "shots": 10}, job_id="job-success")
    assert created.status == "QUEUED"
    await asyncio.sleep(0.05)
    completed = await manager.status("job-success")
    assert completed.status == "SUCCEEDED"
    assert completed.result == {"counts": {"00": 10}, "device": manifest.serial_number}
    await manager.shutdown()

    restarted = QuantaJobManager(FakeRuntime(), database_path=database)
    restored = await restarted.status("job-success")
    assert restored.status == "SUCCEEDED"
    assert restored.result == completed.result
    await restarted.shutdown()


@pytest.mark.asyncio
async def test_job_manager_cancellation_waits_for_runtime_cleanup() -> None:
    runtime = FakeRuntime()

    async def slow_execution(manifest: Any, payload: dict[str, Any]) -> dict[str, Any]:
        runtime.started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            runtime.cancelled.set()
            raise
        return {}

    runtime.execute_workload = slow_execution  # type: ignore[method-assign]
    manager = QuantaJobManager(runtime)
    await manager.submit(qpu_manifest(), {"openqasm3": "OPENQASM 3;", "shots": 10}, job_id="job-cancel")
    await runtime.started.wait()
    cancelled = await manager.cancel("job-cancel")
    assert cancelled.status == "CANCELLED"
    assert runtime.cancelled.is_set()
    await manager.shutdown()


def test_job_store_marks_running_jobs_interrupted_after_restart(tmp_path: Path) -> None:
    database = tmp_path / "jobs-restart.db"
    store = SQLiteJobStore(database)
    store.create("job-interrupted", "QPU-JOB-TEST")
    store.update("job-interrupted", "RUNNING")
    store.close()

    restarted = SQLiteJobStore(database)
    status = restarted.get("job-interrupted")
    assert status.status == "INTERRUPTED"
    assert "Process restarted" in status.error
    restarted.close()


@pytest.mark.asyncio
async def test_job_manager_rejects_duplicate_job_ids() -> None:
    manager = QuantaJobManager(FakeRuntime())
    await manager.submit(qpu_manifest(), {"openqasm3": "OPENQASM 3;", "shots": 1}, job_id="same-id")
    with pytest.raises(ValueError, match="already exists"):
        await manager.submit(qpu_manifest(), {"openqasm3": "OPENQASM 3;", "shots": 1}, job_id="same-id")
    await manager.shutdown()


@pytest.mark.asyncio
async def test_job_manager_rejects_empty_explicit_job_id() -> None:
    manager = QuantaJobManager(FakeRuntime())
    with pytest.raises(ValueError, match="job_id"):
        await manager.submit(qpu_manifest(), {"openqasm3": "OPENQASM 3;", "shots": 1}, job_id="")
    await manager.shutdown()


@pytest.mark.asyncio
async def test_job_manager_persists_sanitized_failure_state() -> None:
    runtime = FakeRuntime()

    async def failed_execution(manifest: Any, payload: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("provider error with secret token")

    runtime.execute_workload = failed_execution  # type: ignore[method-assign]
    manager = QuantaJobManager(runtime)
    await manager.submit(qpu_manifest(), {"openqasm3": "OPENQASM 3;", "shots": 10}, job_id="job-failed")
    await asyncio.sleep(0.02)
    failed = await manager.status("job-failed")
    assert failed.status == "FAILED"
    assert failed.error == "Workload failed (RuntimeError)."
    assert "secret token" not in (failed.error or "")
    await manager.shutdown()


def test_job_store_rejects_invalid_state_transitions_and_result_shapes() -> None:
    store = SQLiteJobStore()
    store.create("job-state", "QPU-JOB-TEST")
    with pytest.raises(ValueError, match="state transition"):
        store.update("job-state", "SUCCEEDED", result={"counts": {}})
    store.update("job-state", "RUNNING")
    store.update("job-state", "SUCCEEDED", result={"counts": {}})
    with pytest.raises(ValueError, match="state transition"):
        store.update("job-state", "RUNNING")
    with pytest.raises(ValueError, match="Only failed, cancelled, or interrupted"):
        store.update("job-state", "SUCCEEDED", result={"again": True}, error="mixed outcome")
    store.close()


@pytest.mark.asyncio
async def test_job_manager_cancels_before_execution_task_starts() -> None:
    manager = QuantaJobManager(FakeRuntime())
    await manager.submit(
        qpu_manifest(),
        {"openqasm3": "OPENQASM 3;", "shots": 1},
        job_id="cancel-before-start",
    )
    cancelled = await manager.cancel("cancel-before-start")
    assert cancelled.status == "CANCELLED"
    assert cancelled.error == "Job cancelled before execution began."
    await manager.shutdown()
