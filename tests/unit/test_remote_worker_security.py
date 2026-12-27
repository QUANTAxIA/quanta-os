"""Security and failure-path tests for remote worker routing."""

from __future__ import annotations

import pytest

from quanta.core.exceptions import QuantaHardwareUnreachableError
from quanta.core.registry import (
    ClassicalComputeSpecs,
    DeviceClass,
    QuantaHardwareRegistry,
)
from quanta.hal.drivers.remote_worker import RemoteComputeNodeDriver

SECRET = b"0123456789abcdef0123456789abcdef"


def _manifest() -> object:
    registry = QuantaHardwareRegistry(kernel_secret=SECRET)
    return registry.register_device(
        device_class=DeviceClass.QVG,
        architecture_code="HPR",
        generation=1,
        region="us-central",
        cluster="worker-pool",
        provider_fingerprint="test-worker:slot-0",
        internal_driver_id=RemoteComputeNodeDriver.driver_id,
        internal_endpoint_ref="worker://hashed-route/slot:0",
        classical_specs=ClassicalComputeSpecs(
            architecture="HPR", compute_units=8, memory_gb=16.0
        ),
    )


@pytest.mark.asyncio
async def test_health_probe_requires_private_worker_route() -> None:
    driver = RemoteComputeNodeDriver([])
    manifest = _manifest()

    with pytest.raises(QuantaHardwareUnreachableError, match="private route table"):
        await driver.health_probe(manifest)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_execute_requires_private_worker_route() -> None:
    driver = RemoteComputeNodeDriver([])
    manifest = _manifest()

    with pytest.raises(QuantaHardwareUnreachableError, match="private route table"):
        await driver.execute_workload(manifest, {"task": "test"})  # type: ignore[arg-type]
