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


@pytest.mark.parametrize(
    "endpoint",
    [
        {"url": "http://worker.example.com", "auth_token": "secret"},
        {"url": "https://user:pass@worker.example.com", "auth_token": "secret"},
        {"url": "https://worker.example.com?token=leak", "auth_token": "secret"},
        {"url": "https://worker.example.com", "auth_token": ""},
        {"url": "https://worker.example.com", "auth_token": "   "},
        {"url": "/relative/path", "auth_token": "secret"},
    ],
)
def test_rejects_insecure_or_malformed_worker_endpoints(endpoint: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        RemoteComputeNodeDriver([endpoint])


@pytest.mark.parametrize("url", ["http://localhost:8080", "http://127.0.0.1:8080"])
def test_allows_loopback_http_for_local_development(url: str) -> None:
    driver = RemoteComputeNodeDriver([{"url": url, "auth_token": "dev-token"}])
    assert driver._endpoints[0]["url"] == url


def test_inventory_rejects_qpu_devices_from_classical_worker() -> None:
    with pytest.raises(ValueError, match="unsupported device class"):
        RemoteComputeNodeDriver._inventory_devices(
            {"devices": [{"device_class": "QPU"}]}
        )


def test_inventory_rejects_missing_or_invalid_specs() -> None:
    with pytest.raises(ValueError, match="missing required fields"):
        RemoteComputeNodeDriver._inventory_devices({"devices": [{"device_class": "QVG"}]})
    invalid = {
        "device_class": "QVG",
        "architecture": "GPU",
        "architecture_code": "HPR",
        "compute_units": True,
        "memory_gb": 16,
        "local_slot_id": 0,
    }
    with pytest.raises(ValueError, match="positive integer"):
        RemoteComputeNodeDriver._inventory_devices({"devices": [invalid]})


def test_inventory_accepts_valid_classical_worker() -> None:
    valid = {
        "device_class": "QVG",
        "architecture": "GPU",
        "architecture_code": "HPR",
        "compute_units": 8,
        "memory_gb": 16.0,
        "local_slot_id": "slot-0",
    }
    assert RemoteComputeNodeDriver._inventory_devices({"devices": [valid]}) == [valid]


def test_remote_payload_rejects_non_object_and_non_finite_values() -> None:
    with pytest.raises(TypeError, match="JSON object"):
        RemoteComputeNodeDriver._validate_payload(["not", "an", "object"])
    with pytest.raises(ValueError, match="finite JSON"):
        RemoteComputeNodeDriver._validate_payload({"weight": float("nan")})


def test_remote_payload_rejects_oversized_requests() -> None:
    with pytest.raises(ValueError, match="1 MB"):
        RemoteComputeNodeDriver._validate_payload({"input": "x" * 1_000_001})


def test_remote_payload_accepts_valid_json() -> None:
    payload = {"circuit": "OPENQASM 3;", "shots": 1024, "options": {"optimize": True}}
    assert RemoteComputeNodeDriver._validate_payload(payload) == payload


@pytest.mark.parametrize(
    "field,value",
    [
        ("local_slot_id", "../other"),
        ("generation", True),
        ("memory_gb", float("nan")),
        ("peak_tflops_fp16", float("inf")),
        ("interconnect_gbps", -1.0),
        ("architecture_code", "unsafe/route"),
    ],
)
def test_inventory_rejects_unsafe_identifiers_and_non_finite_metrics(
    field: str, value: object
) -> None:
    valid: dict[str, object] = {
        "device_class": "QVG",
        "architecture": "GPU",
        "architecture_code": "HPR",
        "compute_units": 8,
        "memory_gb": 16.0,
        "local_slot_id": "slot-0",
    }
    valid[field] = value
    with pytest.raises(ValueError):
        RemoteComputeNodeDriver._inventory_devices({"devices": [valid]})


@pytest.mark.parametrize("endpoint", [None, "https://worker.example", {"url": 1, "auth_token": "secret"}, {"url": "https://worker.example", "auth_token": None}])
def test_rejects_endpoint_container_and_field_type_errors(endpoint: object) -> None:
    with pytest.raises(TypeError):
        RemoteComputeNodeDriver([endpoint])  # type: ignore[list-item]


@pytest.mark.parametrize("endpoints", [None, {}, "https://worker.example"])
def test_rejects_non_list_endpoint_container(endpoints: object) -> None:
    with pytest.raises(TypeError, match="worker_endpoints must be a list"):
        RemoteComputeNodeDriver(endpoints)  # type: ignore[arg-type]


@pytest.mark.parametrize("size,limit", [(2_000_001, 2_000_000), (5_000_001, 5_000_000)])
def test_remote_response_json_rejects_oversized_body(size: int, limit: int) -> None:
    import httpx

    response = httpx.Response(200, content=b" " * size)
    with pytest.raises(ValueError, match="response exceeds"):
        RemoteComputeNodeDriver._bounded_json_response(response, max_bytes=limit)


def test_remote_response_json_decodes_within_limit() -> None:
    import httpx

    response = httpx.Response(200, json={"status": "ok"})
    assert RemoteComputeNodeDriver._bounded_json_response(response, max_bytes=100) == {
        "status": "ok"
    }
