"""Abstract Q-HAL Device Drivers for Quantum and Classical Cloud Backends."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from quanta.core.registry import QuantaDeviceManifest, QuantaHardwareRegistry


class QuantaHardwareDriver(ABC):
    """Base contract for any external cloud compute or QPU provider integrated into Quanta."""

    driver_id: str

    @abstractmethod
    async def discover_and_register(
        self, registry: QuantaHardwareRegistry
    ) -> list[QuantaDeviceManifest]:
        """Authenticate with the external service, probe real hardware specs, and register Q-HAL devices."""

    @abstractmethod
    async def execute_workload(
        self, manifest: QuantaDeviceManifest, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Dispatch a real quantum circuit or classical tensor/compute kernel to the bound device."""

    @abstractmethod
    async def health_probe(self, manifest: QuantaDeviceManifest) -> dict[str, Any]:
        """Query live telemetry (calibration drift, queue depth, VRAM, temperature/utilization)."""
