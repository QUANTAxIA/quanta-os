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


@pytest.mark.parametrize(
    "inventory",
    [
        [],
        [{**INVENTORY[0], "device_class": "QPU"}],
        [{**INVENTORY[0], "local_slot_id": "../unsafe"}],
        [{**INVENTORY[0], "auth_token": "secret"}],
        [{**INVENTORY[0], "memory_gb": float("inf")}],
        [INVENTORY[0], {**INVENTORY[0], "architecture_code": "TPU1"}],
    ],
)
def test_remote_worker_server_rejects_invalid_inventory(inventory: list[dict]) -> None:
    with pytest.raises(ValueError, match="inventory|Inventory|Inventory entry|local_slot_id|device_class|memory_gb"):
        RemoteWorkerServer(
            "127.0.0.1",
            0,
            TOKEN,
            inventory,
            executor=lambda slot, payload: {},
        )


def test_remote_worker_server_rejects_short_token() -> None:
    with pytest.raises(ValueError, match="auth token"):
        RemoteWorkerServer(
            "127.0.0.1",
            0,
            "short",
            INVENTORY,
            executor=lambda slot, payload: {},
        )


def test_remote_worker_server_close_before_start_is_idempotent() -> None:
    instance = RemoteWorkerServer(
        "127.0.0.1",
        0,
        TOKEN,
        INVENTORY,
        executor=lambda slot, payload: {},
    )
    instance.close()
    instance.close()
    with pytest.raises(RuntimeError, match="closed"):
        instance.start()


def test_remote_worker_server_copies_inventory_before_serving() -> None:
    mutable_inventory = [dict(INVENTORY[0])]
    instance = RemoteWorkerServer(
        "127.0.0.1",
        0,
        TOKEN,
        mutable_inventory,
        executor=lambda slot, payload: {},
    )
    mutable_inventory[0]["auth_token"] = "injected-secret"
    instance.start()
    try:
        response = httpx.get(
            endpoint(instance) + "/v1/hardware/inventory",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        assert response.status_code == 200
        assert response.json() == {"devices": INVENTORY}
    finally:
        instance.close()


def test_remote_worker_server_rejects_nonfinite_json_payload(
    worker_server: RemoteWorkerServer,
) -> None:
    response = httpx.post(
        endpoint(worker_server) + "/v1/compute/execute",
        headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
        content=b'{"slot_id":"cpu-0","payload":{"value":NaN}}',
    )
    assert response.status_code == 400
    assert response.json() == {"error": "invalid_json"}


def test_remote_worker_server_bounds_handler_concurrency_configuration() -> None:
    with pytest.raises(ValueError, match="max_connections"):
        RemoteWorkerServer(
            "127.0.0.1",
            0,
            TOKEN,
            INVENTORY,
            executor=lambda slot, payload: {},
            max_connections=0,
        )
