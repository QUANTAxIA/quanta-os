"""Remote Cloud Worker Node Driver (Kaggle/Colab/OCI/RunPod) -> QVG-*/QVT-*/QVC-* Adapter."""

from __future__ import annotations

import hashlib
from typing import Any

import httpx

from quanta.core.exceptions import QuantaHardwareUnreachableError
from quanta.core.registry import (
    ClassicalComputeSpecs,
    DeviceClass,
    DeviceStatus,
    QuantaDeviceManifest,
    QuantaHardwareRegistry,
)
from quanta.hal.base import QuantaHardwareDriver


class RemoteComputeNodeDriver(QuantaHardwareDriver):
    """Connects to reverse-tunneled worker daemons running on cloud GPU/TPU/CPU instances."""

    driver_id = "qhal.driver.classical.remote_worker.v1"

    def __init__(self, worker_endpoints: list[dict[str, str]]) -> None:
        self._endpoints = worker_endpoints
        self._worker_routes: dict[str, tuple[str, str, str]] = {}

    async def discover_and_register(
        self, registry: QuantaHardwareRegistry
    ) -> list[QuantaDeviceManifest]:
        registered: list[QuantaDeviceManifest] = []
        async with httpx.AsyncClient(timeout=15.0) as client:
            for ep in self._endpoints:
                url = ep["url"].rstrip("/")
                headers = {"Authorization": f"Bearer {ep['auth_token']}"}
                try:
                    resp = await client.get(f"{url}/v1/hardware/inventory", headers=headers)
                    resp.raise_for_status()
                except httpx.HTTPError as exc:
                    raise QuantaHardwareUnreachableError(
                        device_serial="QVG-01-UNBOUND",
                        backend_provider="RemoteCloudWorkerDaemon",
                        diagnostic=f"Failed handshake with {url}: {exc}",
                    ) from exc

                inventory = resp.json()
                for item in inventory.get("devices", []):
                    dclass = DeviceClass(item["device_class"])
                    cspecs = ClassicalComputeSpecs(
                        architecture=item["architecture"],
                        compute_units=int(item["compute_units"]),
                        memory_gb=float(item["memory_gb"]),
                        peak_tflops_fp16=item.get("peak_tflops_fp16"),
                        interconnect_gbps=item.get("interconnect_gbps"),
                    )
                    manifest = registry.register_device(
                        device_class=dclass,
                        architecture_code=item["architecture_code"],
                        generation=int(item.get("generation", 1)),
                        region=ep.get("region", "us-central"),
                        cluster=ep.get("cluster", "tensor-pool-01"),
                        provider_fingerprint=f"{url}:{item['local_slot_id']}",
                        internal_driver_id=self.driver_id,
                        internal_endpoint_ref=(
                            f"worker://{hashlib.sha256(url.encode()).hexdigest()[:16]}"
                            f"/slot:{item['local_slot_id']}"
                        ),
                        classical_specs=cspecs,
                        status=DeviceStatus.ONLINE,
                    )
                    self._worker_routes[manifest.serial_number] = (
                        url, str(item["local_slot_id"]), ep["auth_token"]
                    )
                    registered.append(manifest)
        return registered

    async def execute_workload(
        self, manifest: QuantaDeviceManifest, payload: dict[str, Any]
    ) -> dict[str, Any]:
        try:
            url, slot_id, token = self._worker_routes[manifest.serial_number]
        except KeyError as exc:
            raise QuantaHardwareUnreachableError(
                device_serial=manifest.serial_number,
                backend_provider="RemoteCloudWorkerDaemon",
                diagnostic="Worker route is not present in this driver's private route table.",
            ) from exc
        async with httpx.AsyncClient(timeout=120.0) as client:
            resp = await client.post(
                f"{url}/v1/compute/execute",
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "slot_id": slot_id,
                    "device_serial": manifest.serial_number,
                    "payload": payload,
                },
            )
            resp.raise_for_status()
            return dict(resp.json())

    async def health_probe(self, manifest: QuantaDeviceManifest) -> dict[str, Any]:
        try:
            url, slot_id, token = self._worker_routes[manifest.serial_number]
        except KeyError as exc:
            raise QuantaHardwareUnreachableError(
                device_serial=manifest.serial_number,
                backend_provider="RemoteCloudWorkerDaemon",
                diagnostic="Worker route is not present in this driver's private route table.",
            ) from exc
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(
                f"{url}/v1/hardware/health/{slot_id}",
                headers={"Authorization": f"Bearer {token}"},
            )
            resp.raise_for_status()
            return dict(resp.json())
