"""Remote Cloud Worker Node Driver (Kaggle/Colab/OCI/RunPod) -> QVG-*/QVT-*/QVC-* Adapter."""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import math
import re
from typing import Any, cast
from urllib.parse import urlsplit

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
        if not isinstance(worker_endpoints, list):
            raise TypeError("worker_endpoints must be a list of endpoint objects.")
        self._endpoints = [self._validate_endpoint(endpoint) for endpoint in worker_endpoints]
        self._worker_routes: dict[str, tuple[str, str, str]] = {}

    @staticmethod
    def _validate_endpoint(endpoint: dict[str, str]) -> dict[str, str]:
        """Reject malformed or insecure worker endpoints before sending bearer credentials."""
        if not isinstance(endpoint, dict):
            raise TypeError("Remote worker endpoint must be an object.")
        raw_url = endpoint.get("url", "")
        raw_token = endpoint.get("auth_token", "")
        if not isinstance(raw_url, str) or not isinstance(raw_token, str):
            raise TypeError("Remote worker url and auth_token must be strings.")
        url = raw_url.strip()
        token = raw_token.strip()
        if not url or not token:
            raise ValueError("Remote worker endpoint requires url and auth_token.")
        parsed = urlsplit(url)
        if parsed.scheme not in {"https", "http"} or not parsed.hostname:
            raise ValueError("Remote worker URL must be an absolute HTTP(S) URL.")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("Remote worker URL must not contain userinfo, query, or fragment.")
        host = parsed.hostname.lower()
        local = host == "localhost" or host.endswith(".localhost")
        try:
            address = ipaddress.ip_address(host)
            local = local or address.is_loopback
        except ValueError:
            pass
        if parsed.scheme != "https" and not local:
            raise ValueError("Remote worker endpoints must use HTTPS except loopback development hosts.")
        return {**endpoint, "url": url.rstrip("/"), "auth_token": token}

    @staticmethod
    def _bounded_json_response(response: httpx.Response, *, max_bytes: int) -> Any:
        """Decode JSON only after enforcing a response-body size limit."""
        if len(response.content) > max_bytes:
            raise ValueError(f"Remote worker response exceeds the {max_bytes} byte limit.")
        return response.json()

    @staticmethod
    def _inventory_devices(inventory: Any) -> list[dict[str, Any]]:
        """Validate remote inventory shape and prevent unsupported classes or malformed specs."""
        if not isinstance(inventory, dict) or not isinstance(inventory.get("devices"), list):
            raise TypeError("Worker inventory must contain a devices list.")
        devices = inventory["devices"]
        for item in devices:
            if not isinstance(item, dict):
                raise TypeError("Worker inventory device entries must be objects.")
            if item.get("device_class") not in {"QVG", "QVT", "QVC"}:
                raise ValueError("Worker inventory contains an unsupported device class.")
            required = ("architecture", "architecture_code", "compute_units", "memory_gb", "local_slot_id")
            if any(key not in item for key in required):
                raise ValueError("Worker inventory device is missing required fields.")
            if not isinstance(item["local_slot_id"], (str, int)) or isinstance(item["local_slot_id"], bool):
                raise TypeError("Worker inventory local_slot_id must be a string or integer.")
            if not isinstance(item["architecture"], str) or not item["architecture"].strip():
                raise ValueError("Worker inventory architecture must be a non-empty string.")
            if not isinstance(item["architecture_code"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{2,6}", item["architecture_code"]):
                raise ValueError("Worker inventory architecture_code must be 2-6 safe characters.")
            slot = str(item["local_slot_id"])
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", slot):
                raise ValueError("Worker inventory local_slot_id contains unsafe path characters.")
            generation = item.get("generation", 1)
            if isinstance(generation, bool) or not isinstance(generation, int) or not 1 <= generation <= 99:
                raise ValueError("Worker inventory generation must be an integer from 1 to 99.")
            if isinstance(item["compute_units"], bool) or not isinstance(item["compute_units"], int) or item["compute_units"] < 1:
                raise ValueError("Worker inventory compute_units must be a positive integer.")
            if (
                isinstance(item["memory_gb"], bool)
                or not isinstance(item["memory_gb"], (int, float))
                or not math.isfinite(item["memory_gb"])
                or item["memory_gb"] <= 0
            ):
                raise ValueError("Worker inventory memory_gb must be finite and positive.")
            for field in ("peak_tflops_fp16", "interconnect_gbps"):
                value = item.get(field)
                if value is not None and (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(value)
                    or value <= 0
                ):
                    raise ValueError(f"Worker inventory {field} must be finite and positive.")
        return cast(list[dict[str, Any]], devices)


    @staticmethod
    def _validate_payload(payload: Any) -> dict[str, Any]:
        """Require bounded JSON data and reject NaN/Infinity before remote dispatch."""
        if not isinstance(payload, dict):
            raise TypeError("Remote workload payload must be a JSON object.")
        try:
            encoded = json.dumps(payload, allow_nan=False, separators=(",", ":"))
        except (TypeError, ValueError) as exc:
            raise ValueError("Remote workload payload must contain finite JSON values.") from exc
        if len(encoded.encode("utf-8")) > 1_000_000:
            raise ValueError("Remote workload payload exceeds the 1 MB request limit.")
        return payload


    @staticmethod
    async def _get_with_retry(
        client: httpx.AsyncClient,
        url: str,
        headers: dict[str, str],
        *,
        attempts: int = 2,
        backoff_seconds: float = 0.25,
    ) -> httpx.Response:
        """Retry only idempotent inventory/health GETs on transient network/server failures."""
        if attempts < 1 or backoff_seconds < 0:
            raise ValueError("GET retry attempts must be positive and backoff non-negative.")
        for attempt in range(attempts):
            try:
                response = await client.get(url, headers=headers)
            except httpx.HTTPError:
                if attempt + 1 == attempts:
                    raise
                await asyncio.sleep(backoff_seconds * (attempt + 1))
                continue
            if response.status_code == 429 or response.status_code >= 500:
                if attempt + 1 == attempts:
                    response.raise_for_status()
                await response.aclose()
                await asyncio.sleep(backoff_seconds * (attempt + 1))
                continue
            response.raise_for_status()
            return response
        raise RuntimeError("Remote worker GET retry loop exited without a response.")

    async def discover_and_register(
        self, registry: QuantaHardwareRegistry
    ) -> list[QuantaDeviceManifest]:
        registered: list[QuantaDeviceManifest] = []
        async with httpx.AsyncClient(timeout=15.0) as client:
            for ep in self._endpoints:
                url = ep["url"]
                headers = {"Authorization": f"Bearer {ep['auth_token']}"}
                try:
                    resp = await self._get_with_retry(
                        client, f"{url}/v1/hardware/inventory", headers
                    )
                except httpx.HTTPError as exc:
                    raise QuantaHardwareUnreachableError(
                        device_serial="QVG-01-UNBOUND",
                        backend_provider="RemoteCloudWorkerDaemon",
                        diagnostic=f"Worker inventory handshake failed ({type(exc).__name__}).",
                    ) from exc

                try:
                    inventory = self._inventory_devices(\n                        self._bounded_json_response(resp, max_bytes=2_000_000)\n                    )
                except (ValueError, TypeError) as exc:
                    raise QuantaHardwareUnreachableError(
                        device_serial="QVG-01-UNBOUND",
                        backend_provider="RemoteCloudWorkerDaemon",
                        diagnostic=f"Worker returned invalid inventory ({type(exc).__name__}).",
                    ) from exc
                for item in inventory:
                    dclass = DeviceClass(item["device_class"])
                    cspecs = ClassicalComputeSpecs(
                        architecture=item["architecture"],
                        compute_units=item["compute_units"],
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
        payload = self._validate_payload(payload)
        if manifest.internal_driver_id != self.driver_id or manifest.device_class not in {
            DeviceClass.QVG,
            DeviceClass.QVT,
            DeviceClass.QVC,
        }:
            raise QuantaHardwareUnreachableError(
                device_serial=manifest.serial_number,
                backend_provider="RemoteCloudWorkerDaemon",
                diagnostic="Manifest is not bound to this classical worker driver.",
            )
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
            result = self._bounded_json_response(resp, max_bytes=5_000_000)
            if not isinstance(result, dict):
                raise TypeError("Remote worker execution response must be a JSON object.")
            return result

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
            resp = await self._get_with_retry(
                client,
                f"{url}/v1/hardware/health/{slot_id}",
                headers={"Authorization": f"Bearer {token}"},
            )
            result = self._bounded_json_response(resp, max_bytes=2_000_000)
            if not isinstance(result, dict):
                raise TypeError("Remote worker health response must be a JSON object.")
            return result
