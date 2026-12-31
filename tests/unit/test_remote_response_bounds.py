"""Execute and health responses must honour the response size limit."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from quanta.core.registry import DeviceClass
from quanta.hal.drivers.remote_worker import RemoteComputeNodeDriver


@pytest.mark.asyncio
@pytest.mark.parametrize("method,size", [("execute", 5_000_001), ("health", 2_000_001)])
async def test_oversized_response_rejected(
    monkeypatch: pytest.MonkeyPatch, method: str, size: int
) -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=b" " * size))
    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real_client(transport=transport))
    driver = RemoteComputeNodeDriver([])
    driver._worker_routes["S"] = ("https://worker.example", "0", "token")
    manifest: Any = SimpleNamespace(
        serial_number="S", internal_driver_id=driver.driver_id, device_class=DeviceClass.QVG
    )

    with pytest.raises(ValueError, match="response exceeds"):
        if method == "execute":
            await driver.execute_workload(manifest, {})
        else:
            await driver.health_probe(manifest)
