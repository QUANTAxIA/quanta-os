"""Tests for the authenticated remote worker protocol server."""

from __future__ import annotations

import httpx
import pytest

from quanta.hal.remote_worker_server import RemoteWorkerServer

TOKEN = "reference-worker-token-0123456789"
INVENTORY = [
    {
        "device_class": "QVG",
        "architecture": "CPU",
        "architecture_code": "CPU1",
        "compute_units": 4,
        "memory_gb": 16,
        "local_slot_id": "cpu-0",
    }
]


@pytest.fixture
def worker_server() -> RemoteWorkerServer:
    server = RemoteWorkerServer(
        "127.0.0.1",
        0,
        TOKEN,
        INVENTORY,
        executor=lambda slot, payload: {"slot_id": slot, "output": payload["value"] * 2},
    )
    server.start()
    yield server
    server.close()


def endpoint(server: RemoteWorkerServer) -> str:
    return f"http://{server.address[0]}:{server.address[1]}"


def test_remote_worker_server_requires_bearer_token(
    worker_server: RemoteWorkerServer,
) -> None:
    response = httpx.get(endpoint(worker_server) + "/v1/hardware/inventory")
    assert response.status_code == 401
    assert response.json() == {"error": "unauthorized"}


def test_remote_worker_server_inventory_health_and_execute(
    worker_server: RemoteWorkerServer,
) -> None:
    headers = {"Authorization": f"Bearer {TOKEN}"}
    base = endpoint(worker_server)
    inventory = httpx.get(base + "/v1/hardware/inventory", headers=headers)
    health = httpx.get(base + "/v1/hardware/health/cpu-0", headers=headers)
    result = httpx.post(
        base + "/v1/compute/execute",
        headers=headers,
        json={"slot_id": "cpu-0", "payload": {"value": 21}},
    )

    assert inventory.status_code == 200
    assert inventory.json() == {"devices": INVENTORY}
    assert health.json()["operational"] is True
    assert result.status_code == 200
    assert result.json() == {"slot_id": "cpu-0", "output": 42}


def test_remote_worker_server_rejects_invalid_execution_request(
    worker_server: RemoteWorkerServer,
) -> None:
    response = httpx.post(
        endpoint(worker_server) + "/v1/compute/execute",
        headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
        content=b"not-json",
    )
    assert response.status_code == 400
    assert response.json() == {"error": "invalid_json"}
