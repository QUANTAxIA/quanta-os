"""Concurrency and duplicate-registration invariants for the hardware registry."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from quanta.core.exceptions import QuantaSerializationError
from quanta.core.registry import ClassicalComputeSpecs, DeviceClass, QuantaHardwareRegistry

SECRET = b"0123456789abcdef0123456789abcdef"


def register(registry: QuantaHardwareRegistry, fingerprint: str) -> str:
    manifest = registry.register_device(
        device_class=DeviceClass.QVG,
        architecture_code="HPR",
        generation=1,
        region="us-central",
        cluster="worker-pool",
        provider_fingerprint=fingerprint,
        internal_driver_id="qhal.driver.classical.remote_worker.v1",
        internal_endpoint_ref=f"worker://{fingerprint}",
        classical_specs=ClassicalComputeSpecs(
            architecture="HPR", compute_units=8, memory_gb=16.0
        ),
    )
    return manifest.serial_number


def test_duplicate_fingerprint_cannot_overwrite_registered_device() -> None:
    registry = QuantaHardwareRegistry(kernel_secret=SECRET)
    register(registry, "same-worker:slot-0")
    with pytest.raises(QuantaSerializationError, match="collision or duplicate"):
        register(registry, "same-worker:slot-0")
    assert len(registry.list_devices()) == 1


def test_concurrent_registration_preserves_every_unique_device() -> None:
    registry = QuantaHardwareRegistry(kernel_secret=SECRET)
    fingerprints = [f"worker-{index}:slot-0" for index in range(40)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        serials = list(pool.map(lambda item: register(registry, item), fingerprints))
    assert len(serials) == len(set(serials)) == 40
    assert len(registry.list_devices()) == 40
    assert all(registry.verify_manifest(registry.get_by_serial(serial)) for serial in serials)
