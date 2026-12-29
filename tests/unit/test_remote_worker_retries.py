"""Retry policy tests for idempotent remote worker GET operations."""

import httpx
import pytest

from quanta.hal.drivers.remote_worker import RemoteComputeNodeDriver


@pytest.mark.asyncio
async def test_inventory_health_get_retries_transient_server_error() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503, json={"error": "temporarily unavailable"})
        return httpx.Response(200, json={"devices": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        response = await RemoteComputeNodeDriver._get_with_retry(
            client, "https://worker.example/inventory", {"Authorization": "Bearer token"},
            backoff_seconds=0,
        )
    assert response.status_code == 200
    assert calls == 2


@pytest.mark.asyncio
async def test_remote_get_does_not_retry_authentication_failure() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(401, json={"error": "unauthorized"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(httpx.HTTPStatusError):
            await RemoteComputeNodeDriver._get_with_retry(
                client, "https://worker.example/inventory", {"Authorization": "Bearer token"},
                backoff_seconds=0,
            )
    assert calls == 1


@pytest.mark.asyncio
async def test_remote_get_retries_transient_connection_failure() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectError("temporary network error", request=request)
        return httpx.Response(200, json={"healthy": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        response = await RemoteComputeNodeDriver._get_with_retry(
            client, "https://worker.example/health", {"Authorization": "Bearer token"},
            backoff_seconds=0,
        )
    assert response.json() == {"healthy": True}
    assert calls == 2


def test_remote_get_retry_configuration_is_bounded() -> None:
    with pytest.raises(ValueError, match="attempts must be positive"):
        # Client is unused because validation occurs before the first request.
        import asyncio

        async def call() -> None:
            async with httpx.AsyncClient() as client:
                await RemoteComputeNodeDriver._get_with_retry(
                    client, "https://worker.example", {}, attempts=0
                )

        asyncio.run(call())
