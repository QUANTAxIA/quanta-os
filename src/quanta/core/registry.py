"""Quanta Virtual Hardware Registry (QVHR) & Proprietary Device Serialization."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime
from enum import Enum
from threading import RLock
from typing import Any

from pydantic import BaseModel, Field, computed_field

from quanta.core.exceptions import QuantaSerializationError


class DeviceClass(str, Enum):
    """Proprietary Quanta Virtual Hardware Device Classes."""

    QPU = "QPU"
    QVG = "QVG"
    QVT = "QVT"
    QVC = "QVC"
    QVM = "QVM"


class DeviceStatus(str, Enum):
    ONLINE = "ONLINE"
    CALIBRATING = "CALIBRATING"
    DEGRADED = "DEGRADED"
    UNREACHABLE = "UNREACHABLE"


class QuantumSpecs(BaseModel):
    architecture: str = Field(..., description="e.g. SC (Superconducting), TI (Trapped-Ion), NA (Neutral-Atom)")
    qubit_count: int = Field(..., ge=1)
    coupling_map: list[tuple[int, int]] = Field(default_factory=list)
    basis_gates: list[str] = Field(default_factory=list)
    median_t1_us: float | None = None
    median_t2_us: float | None = None
    median_2q_error: float | None = None


class ClassicalComputeSpecs(BaseModel):
    architecture: str = Field(..., description="e.g. Hopper, Ampere, TPUv5, ARM64-Neoverse")
    compute_units: int = Field(..., ge=1)
    memory_gb: float = Field(..., gt=0)
    peak_tflops_fp16: float | None = None
    interconnect_gbps: float | None = None


class QuantaDeviceManifest(BaseModel):
    """Cryptographically signed proprietary hardware manifest exposed to Quanta OS."""

    device_class: DeviceClass
    architecture_code: str = Field(..., min_length=2, max_length=6)
    generation: int = Field(..., ge=1, le=99)
    region: str = Field(default="us-east")
    cluster: str = Field(default="core-01")
    serial_number: str
    qbus_uri: str
    status: DeviceStatus = DeviceStatus.ONLINE
    registered_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    quantum_specs: QuantumSpecs | None = None
    classical_specs: ClassicalComputeSpecs | None = None
    manifest_signature: str
    internal_driver_id: str = Field(..., repr=False)
    internal_endpoint_ref: str = Field(..., repr=False)
    telemetry: dict[str, Any] = Field(default_factory=dict)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def proprietary_model_code(self) -> str:
        if self.device_class == DeviceClass.QPU:
            return f"QPU-{self.architecture_code.upper()}-{self.generation:02d}"
        return f"{self.device_class.value}-{self.generation:02d}"


class QuantaHardwareRegistry:
    """Central kernel registry mapping aggregated cloud infrastructure to serialized Quanta devices."""

    def __init__(self, kernel_secret: bytes) -> None:
        if len(kernel_secret) < 16:
            raise QuantaSerializationError("Kernel signing secret must be at least 16 bytes.")
        self._kernel_secret = kernel_secret
        self._devices: dict[str, QuantaDeviceManifest] = {}
        self._lock = RLock()

    def mint_serial(
        self,
        device_class: DeviceClass,
        architecture_code: str,
        generation: int,
        provider_fingerprint: str,
    ) -> str:
        """Deterministically derive a unique 6-hex-char proprietary serial number."""
        digest = hmac.new(
            self._kernel_secret,
            f"{device_class.value}:{architecture_code}:{generation}:{provider_fingerprint}".encode(),
            hashlib.sha256,
        ).hexdigest()[:6].upper()

        if device_class == DeviceClass.QPU:
            return f"QPU-{architecture_code.upper()}-{generation:02d}-{digest}"
        return f"{device_class.value}-{generation:02d}-{digest}"

    def _sign_manifest(self, manifest: QuantaDeviceManifest) -> str:
        """Sign every canonical identity/configuration field, excluding telemetry and signature."""
        payload = manifest.model_dump(
            mode="json", exclude={"manifest_signature", "telemetry"}
        )
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        return hmac.new(self._kernel_secret, canonical, hashlib.sha256).hexdigest()

    def register_device(
        self,
        *,
        device_class: DeviceClass,
        architecture_code: str,
        generation: int,
        region: str,
        cluster: str,
        provider_fingerprint: str,
        internal_driver_id: str,
        internal_endpoint_ref: str,
        quantum_specs: QuantumSpecs | None = None,
        classical_specs: ClassicalComputeSpecs | None = None,
        status: DeviceStatus = DeviceStatus.ONLINE,
    ) -> QuantaDeviceManifest:
        if device_class == DeviceClass.QPU and quantum_specs is None:
            raise QuantaSerializationError("QPU devices require valid QuantumSpecs.")
        if device_class in {DeviceClass.QVG, DeviceClass.QVT, DeviceClass.QVC} and classical_specs is None:
            raise QuantaSerializationError(f"{device_class.value} devices require ClassicalComputeSpecs.")

        serial = self.mint_serial(device_class, architecture_code, generation, provider_fingerprint)
        qbus_uri = f"qbus://{region}/{cluster}/{device_class.value.lower()}/{serial}"
        manifest = QuantaDeviceManifest(
            device_class=device_class,
            architecture_code=architecture_code,
            generation=generation,
            region=region,
            cluster=cluster,
            serial_number=serial,
            qbus_uri=qbus_uri,
            status=status,
            quantum_specs=quantum_specs,
            classical_specs=classical_specs,
            manifest_signature="",
            internal_driver_id=internal_driver_id,
            internal_endpoint_ref=internal_endpoint_ref,
        )
        manifest = manifest.model_copy(
            update={"manifest_signature": self._sign_manifest(manifest)}
        )
        with self._lock:
            existing = self._devices.get(serial)
            if existing is not None:
                excluded = {"manifest_signature", "telemetry", "registered_at", "status"}
                existing_config = existing.model_dump(mode="json", exclude=excluded)
                incoming_config = manifest.model_dump(mode="json", exclude=excluded)
                if existing_config != incoming_config:
                    raise QuantaSerializationError(
                        f"Hardware serial collision with different configuration: {serial}."
                    )
                if existing.status == status:
                    return existing
                refreshed = existing.model_copy(update={"status": status})
                refreshed = refreshed.model_copy(
                    update={"manifest_signature": self._sign_manifest(refreshed)}
                )
                self._devices[serial] = refreshed
                return refreshed
            self._devices[serial] = manifest
        return manifest

    def get_by_serial(self, serial: str) -> QuantaDeviceManifest:
        with self._lock:
            if serial not in self._devices:
                raise KeyError(f"Unknown Quanta hardware serial: {serial}")
            return self._devices[serial]

    def list_devices(self, device_class: DeviceClass | None = None) -> list[QuantaDeviceManifest]:
        with self._lock:
            devices = list(self._devices.values())
        if device_class is not None:
            return [d for d in devices if d.device_class == device_class]
        return devices

    def verify_manifest(self, manifest: QuantaDeviceManifest) -> bool:
        expected = self._sign_manifest(manifest)
        return hmac.compare_digest(expected, manifest.manifest_signature)
