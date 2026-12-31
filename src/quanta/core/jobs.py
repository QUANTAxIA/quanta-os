"""Persistent asynchronous quantum workload job manager."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from quanta.core.registry import DeviceClass, QuantaDeviceManifest
from quanta.core.runtime import QuantaKernelRuntime

ACTIVE_STATES = {"QUEUED", "RUNNING"}
TERMINAL_STATES = {"SUCCEEDED", "FAILED", "CANCELLED", "INTERRUPTED"}


@dataclass(frozen=True)
class QuantaJob:
    """Persisted job status envelope; provider secrets are never included."""

    job_id: str
    device_serial: str
    status: str
    created_at: str
    updated_at: str
    result: dict[str, Any] | None = None
    error: str | None = None


class SQLiteJobStore:
    """Small thread-safe SQLite job ledger with restart interruption marking."""

    def __init__(self, database_path: str | Path | None = None, max_records: int = 10_000) -> None:
        if isinstance(max_records, bool) or not isinstance(max_records, int) or max_records < 100:
            raise ValueError("max_records must be an integer of at least 100.")
        self.database_path = str(database_path) if database_path else ":memory:"
        if self.database_path != ":memory:":
            Path(self.database_path).expanduser().resolve().parent.mkdir(
                parents=True, exist_ok=True, mode=0o700
            )
        self.max_records = max_records
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.database_path, timeout=10, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._db:
            self._db.execute(
                """
                CREATE TABLE IF NOT EXISTS quantum_jobs (
                    job_id TEXT PRIMARY KEY,
                    device_serial TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    result_json TEXT,
                    error TEXT
                )
                """
            )
            self._db.execute(
                """
                UPDATE quantum_jobs
                SET status = 'INTERRUPTED',
                    error = 'Process restarted before job completion.',
                    updated_at = ?
                WHERE status IN ('QUEUED', 'RUNNING')
                """,
                (self._now(),),
            )
        if self.database_path != ":memory:":
            os.chmod(self.database_path, 0o600)

    @staticmethod
    def _now() -> str:
        return datetime.now(UTC).isoformat()

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            try:
                yield self._db
                self._db.commit()
            except Exception:
                self._db.rollback()
                raise

    def create(self, job_id: str, device_serial: str) -> QuantaJob:
        now = self._now()
        with self._connection() as connection:
            if connection.execute(
                "SELECT 1 FROM quantum_jobs WHERE job_id = ?", (job_id,)
            ).fetchone() is not None:
                raise ValueError(f"Job ID already exists: {job_id}")
            active_count = connection.execute(
                "SELECT COUNT(*) FROM quantum_jobs WHERE status IN ('QUEUED', 'RUNNING')"
            ).fetchone()[0]
            if active_count >= self.max_records:
                raise ValueError("Quantum job queue reached its maximum persisted capacity.")
            connection.execute(
                """
                INSERT INTO quantum_jobs
                    (job_id, device_serial, status, created_at, updated_at)
                VALUES (?, ?, 'QUEUED', ?, ?)
                """,
                (job_id, device_serial, now, now),
            )
            count = connection.execute("SELECT COUNT(*) FROM quantum_jobs").fetchone()[0]
            if count > self.max_records:
                connection.execute(
                    """
                    DELETE FROM quantum_jobs
                    WHERE job_id IN (
                        SELECT job_id FROM quantum_jobs
                        WHERE status IN ('SUCCEEDED', 'FAILED', 'CANCELLED', 'INTERRUPTED')
                        ORDER BY updated_at ASC
                        LIMIT ?
                    )
                    """,
                    (count - self.max_records,),
                )
        return self.get(job_id)

    def update(
        self,
        job_id: str,
        status: str,
        result: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        if status not in ACTIVE_STATES | TERMINAL_STATES:
            raise ValueError(f"Unsupported job state: {status}")
        if result is not None and status != "SUCCEEDED":
            raise ValueError("Only successful quantum jobs may persist a result.")
        if error is not None and status not in {"FAILED", "CANCELLED", "INTERRUPTED"}:
            raise ValueError("Only failed, cancelled, or interrupted jobs may persist an error.")
        result_json = json.dumps(result, allow_nan=False, separators=(",", ":")) if result is not None else None
        if result_json is not None and len(result_json.encode("utf-8")) > 5_000_000:
            raise ValueError("Quantum job result exceeds the 5 MiB persistence limit.")
        with self._connection() as connection:
            row = connection.execute(
                "SELECT status FROM quantum_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Unknown job ID: {job_id}")
            current = row["status"]
            allowed_transitions = {
                "QUEUED": {"RUNNING", "CANCELLED", "FAILED", "INTERRUPTED"},
                "RUNNING": {"SUCCEEDED", "FAILED", "CANCELLED", "INTERRUPTED"},
            }
            if status != current and status not in allowed_transitions.get(current, set()):
                raise ValueError(f"Invalid quantum job state transition: {current} -> {status}")
            connection.execute(
                """
                UPDATE quantum_jobs
                SET status = ?, updated_at = ?, result_json = ?, error = ?
                WHERE job_id = ?
                """,
                (status, self._now(), result_json, error, job_id),
            )

    def get(self, job_id: str) -> QuantaJob:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM quantum_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
        if row is None:
            raise KeyError(f"Unknown job ID: {job_id}")
        result = json.loads(row["result_json"]) if row["result_json"] else None
        return QuantaJob(
            job_id=row["job_id"],
            device_serial=row["device_serial"],
            status=row["status"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            result=result,
            error=row["error"],
        )

    def close(self) -> None:
        with self._lock:
            self._db.close()


class QuantaJobManager:
    """Submit, inspect, cancel, and persist bounded kernel/HAL workload tasks."""

    def __init__(
        self,
        runtime: QuantaKernelRuntime,
        database_path: str | Path | None = None,
        max_concurrent_jobs: int = 8,
        max_records: int = 10_000,
    ) -> None:
        if isinstance(max_concurrent_jobs, bool) or not isinstance(max_concurrent_jobs, int) or not 1 <= max_concurrent_jobs <= 32:
            raise ValueError("max_concurrent_jobs must be an integer from 1 to 32.")
        self.runtime = runtime
        self.store = SQLiteJobStore(database_path, max_records=max_records)
        self._semaphore = asyncio.Semaphore(max_concurrent_jobs)
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._closed = False

    async def submit(
        self, manifest: QuantaDeviceManifest, payload: dict[str, Any], job_id: str | None = None
    ) -> QuantaJob:
        """Persist a queued job, start its task, and return immediately."""
        if self._closed:
            raise RuntimeError("Job manager is closed.")
        if not isinstance(manifest, QuantaDeviceManifest):
            raise TypeError("manifest must be a QuantaDeviceManifest.")
        if manifest.device_class != DeviceClass.QPU or manifest.quantum_specs is None:
            raise ValueError("Quantum jobs require a registered QPU manifest.")
        if (
            not isinstance(payload, dict)
            or set(payload) - {"openqasm3", "shots"}
            or not isinstance(payload.get("openqasm3"), str)
            or not payload["openqasm3"].strip()
            or len(payload["openqasm3"].encode("utf-8")) > 1_000_000
        ):
            raise ValueError("Quantum job payload must contain OpenQASM 3 no larger than 1 MiB.")
        shots = payload.get("shots", 4096)
        if isinstance(shots, bool) or not isinstance(shots, int) or not 1 <= shots <= 100000:
            raise ValueError("Quantum job shots must be an integer from 1 to 100000.")
        identifier = str(uuid4()) if job_id is None else job_id
        if not isinstance(identifier, str) or not identifier.strip() or len(identifier) > 128:
            raise ValueError("job_id must contain 1-128 characters.")
        record = self.store.create(identifier, manifest.serial_number)
        task = asyncio.create_task(self._run(record.job_id, manifest, payload))
        self._tasks[record.job_id] = task
        return record

    async def _run(
        self, job_id: str, manifest: QuantaDeviceManifest, payload: dict[str, Any]
    ) -> None:
        try:
            async with self._semaphore:
                self.store.update(job_id, "RUNNING")
                result = await self.runtime.execute_workload(manifest, payload)
                self.store.update(job_id, "SUCCEEDED", result=result)
        except asyncio.CancelledError:
            self.store.update(job_id, "CANCELLED", error="Job cancelled by client.")
            raise
        except Exception as exc:  # noqa: BLE001 - persist sanitized failure type only
            self.store.update(
                job_id,
                "FAILED",
                error=f"Workload failed ({type(exc).__name__}).",
            )
        finally:
            self._tasks.pop(job_id, None)

    async def status(self, job_id: str) -> QuantaJob:
        """Return the persisted state and optional result for one job."""
        return self.store.get(job_id)

    async def cancel(self, job_id: str) -> QuantaJob:
        """Cancel a live job and wait for runtime/HAL cleanup before returning."""
        task = self._tasks.get(job_id)
        if task is None:
            return self.store.get(job_id)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        record = self.store.get(job_id)
        if record.status in ACTIVE_STATES:
            self.store.update(job_id, "CANCELLED", error="Job cancelled before execution began.")
            record = self.store.get(job_id)
        return record

    async def shutdown(self) -> None:
        """Cancel all active jobs and close the local status database."""
        if self._closed:
            return
        self._closed = True
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.store.close()
