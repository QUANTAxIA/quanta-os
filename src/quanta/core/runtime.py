"""Quanta kernel runtime lifecycle and HAL dispatch orchestration."""

from __future__ import annotations

import asyncio
import math
from enum import Enum
from typing import Any

from quanta.agents.directory import SwarmDirectory
from quanta.core.bus import QBusEvent, QuantaEventBus
from quanta.core.exceptions import QuantaHardwareUnreachableError, QuantaSerializationError
from quanta.core.registry import QuantaDeviceManifest, QuantaHardwareRegistry
from quanta.hal.base import QuantaHardwareDriver


class RuntimeState(str, Enum):
    STOPPED = "STOPPED"
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    DEGRADED = "DEGRADED"
    STOPPING = "STOPPING"


class QuantaKernelRuntime:
    """Owns bus lifecycle, provider discovery, signed device checks, and HAL dispatch."""

    def __init__(
        self,
        *,
        registry: QuantaHardwareRegistry,
        drivers: list[QuantaHardwareDriver],
        event_bus: QuantaEventBus | None = None,
        agent_directory: SwarmDirectory | None = None,
        execution_timeout_seconds: float = 120.0,
        discovery_timeout_seconds: float = 60.0,
    ) -> None:
        driver_ids = [driver.driver_id for driver in drivers]
        if len(driver_ids) != len(set(driver_ids)):
            raise ValueError("Runtime driver IDs must be unique.")
        if not math.isfinite(execution_timeout_seconds) or execution_timeout_seconds <= 0:
            raise ValueError("Runtime execution timeout must be finite and positive.")
        if not math.isfinite(discovery_timeout_seconds) or discovery_timeout_seconds <= 0:
            raise ValueError("Runtime discovery timeout must be finite and positive.")
        self.registry = registry
        self.discovery_timeout_seconds = discovery_timeout_seconds
        self.event_bus = event_bus or QuantaEventBus()
        self.execution_timeout_seconds = execution_timeout_seconds
        self.agent_directory = agent_directory
        self._drivers = {driver.driver_id: driver for driver in drivers}
        self._state = RuntimeState.STOPPED
        self._lifecycle_lock = asyncio.Lock()
        self._discovery_errors: list[str] = []

    async def start(self, *, discover_hardware: bool = True) -> RuntimeState:
        """Start QBus and optionally discover providers; failures leave a usable degraded runtime."""
        async with self._lifecycle_lock:
            if self._state in {RuntimeState.RUNNING, RuntimeState.DEGRADED}:
                return self._state
            self._state = RuntimeState.STARTING
            self._discovery_errors.clear()
            try:
                await self.event_bus.start()
                if discover_hardware:
                    for driver in self._drivers.values():
                        try:
                            await asyncio.wait_for(
                                driver.discover_and_register(self.registry),
                                timeout=self.discovery_timeout_seconds,
                            )
                        except Exception as exc:  # noqa: BLE001 - provider failures degrade runtime health
                            self._discovery_errors.append(
                                f"{driver.driver_id}: {type(exc).__name__}"
                            )
                self._state = (
                    RuntimeState.DEGRADED if self._discovery_errors else RuntimeState.RUNNING
                )
                return self._state
            except BaseException:  # includes cancellation: never remain in STARTING
                self._state = RuntimeState.STOPPED
                await self.event_bus.stop()
                raise

    async def stop(self) -> None:
        """Drain QBus and transition to STOPPED; safe to call repeatedly."""
        async with self._lifecycle_lock:
            if self._state == RuntimeState.STOPPED:
                return
            self._state = RuntimeState.STOPPING
            try:
                await self.event_bus.stop()
            finally:
                self._state = RuntimeState.STOPPED

    async def execute_workload(
        self, manifest: QuantaDeviceManifest, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Dispatch only a registered, signed manifest through its owning HAL driver."""
        if self._state not in {RuntimeState.RUNNING, RuntimeState.DEGRADED}:
            raise RuntimeError("Quanta runtime must be started before workload dispatch.")
        try:
            registered = self.registry.get_by_serial(manifest.serial_number)
        except KeyError as exc:
            raise QuantaHardwareUnreachableError(
                device_serial=manifest.serial_number,
                backend_provider="QuantaKernelRuntime",
                diagnostic="Device manifest is not registered in this runtime.",
            ) from exc
        if not self.registry.verify_manifest(manifest) or (
            registered.manifest_signature != manifest.manifest_signature
        ):
            raise QuantaSerializationError(
                f"Device manifest signature or registration binding failed: {manifest.serial_number}."
            )
        driver = self._drivers.get(manifest.internal_driver_id)
        if driver is None:
            raise QuantaHardwareUnreachableError(
                device_serial=manifest.serial_number,
                backend_provider="QuantaKernelRuntime",
                diagnostic="No registered HAL driver owns this device manifest.",
            )
        event_payload = {
            "device_serial": registered.serial_number,
            "driver_id": driver.driver_id,
        }
        await self.event_bus.publish(
            QBusEvent(
                topic="runtime.workload.started",
                source_uri="qkernel://runtime",
                target_uri=registered.qbus_uri,
                payload=event_payload,
            )
        )
        try:
            result = await asyncio.wait_for(
                driver.execute_workload(registered, payload),
                timeout=self.execution_timeout_seconds,
            )
        except Exception as exc:
            await self.event_bus.publish(
                QBusEvent(
                    topic="runtime.workload.failed",
                    source_uri="qkernel://runtime",
                    target_uri=registered.qbus_uri,
                    payload={**event_payload, "error_type": type(exc).__name__},
                )
            )
            raise
        await self.event_bus.publish(
            QBusEvent(
                topic="runtime.workload.completed",
                source_uri="qkernel://runtime",
                target_uri=registered.qbus_uri,
                payload={**event_payload, "result_fields": sorted(result)},
            )
        )
        return result


    async def health_check(
        self, *, timeout_seconds: float = 10.0, max_concurrency: int = 16
    ) -> dict[str, Any]:
        """Probe registered devices with bounded parallelism and secret-safe result summaries."""
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("Health probe timeout must be finite and positive.")
        if isinstance(max_concurrency, bool) or not isinstance(max_concurrency, int) or max_concurrency < 1:
            raise ValueError("Health probe concurrency must be a positive integer.")
        semaphore = asyncio.Semaphore(max_concurrency)

        async def probe(manifest: QuantaDeviceManifest) -> dict[str, str]:
            driver = self._drivers.get(manifest.internal_driver_id)
            if driver is None:
                return {"status": "UNAVAILABLE", "reason": "driver_not_registered"}
            if not self.registry.verify_manifest(manifest):
                return {"status": "INVALID_MANIFEST", "reason": "signature_check_failed"}
            async with semaphore:
                try:
                    response = await asyncio.wait_for(
                        driver.health_probe(manifest), timeout=timeout_seconds
                    )
                except TimeoutError:
                    return {"status": "TIMEOUT"}
                except Exception as exc:  # noqa: BLE001 - health probe errors become status data
                    return {"status": "PROBE_ERROR", "error_type": type(exc).__name__}
            return {"status": "ONLINE", "telemetry_fields": ",".join(sorted(response))}

        manifests = self.registry.list_devices()
        results = await asyncio.gather(*(probe(manifest) for manifest in manifests))
        hardware = {
            manifest.serial_number: result for manifest, result in zip(manifests, results)
        }
        snapshot = self.health()
        snapshot["hardware"] = hardware
        snapshot["hardware_status"] = (
            "NO_DEVICES"
            if not results
            else "ONLINE"
            if all(item["status"] == "ONLINE" for item in results)
            else "DEGRADED"
        )
        return snapshot

    @property
    def state(self) -> RuntimeState:
        return self._state

    def health(self) -> dict[str, Any]:
        """Return a secret-free runtime snapshot for CLI, service health, and tests."""
        return {
            "state": self._state.value,
            "registered_devices": len(self.registry.list_devices()),
            "drivers": sorted(self._drivers),
            "discovery_errors": list(self._discovery_errors),
            "swarm_directory": {
                "status": "AVAILABLE" if self.agent_directory is not None else "UNAVAILABLE",
                "registered_agents": (
                    self.agent_directory.total_agents if self.agent_directory is not None else 0
                ),
            },
            "event_bus": self.event_bus.health,
        }
