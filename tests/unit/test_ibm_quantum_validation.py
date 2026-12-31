"""IBM QPU driver input validation tests."""

from __future__ import annotations

import pytest

from quanta.hal.drivers.ibm_quantum import IBMQuantumQPUDriver


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"openqasm3": ""},
        {"openqasm3": 42},
        {"openqasm3": "OPENQASM 3.0;", "shots": 0},
        {"openqasm3": "OPENQASM 3.0;", "shots": -1},
        {"openqasm3": "OPENQASM 3.0;", "shots": True},
        {"openqasm3": "OPENQASM 3.0;", "shots": False},
        {"openqasm3": "OPENQASM 3.0;", "shots": 1.5},
        {"openqasm3": "OPENQASM 3.0;", "shots": "100"},
        {"openqasm3": "OPENQASM 3.0;", "shots": "1.5"},
        {"openqasm3": "OPENQASM 3.0;", "shots": "many"},
        {"openqasm3": "OPENQASM 3.0;", "shots": 100001},
        {"openqasm3": "OPENQASM 3.0;", "extra": "not-allowed"},
        {"openqasm3": "x" * 1_000_001},
    ],
)
async def test_invalid_workload_rejected_before_provider_connection(
    payload: dict[str, object],
) -> None:
    driver = IBMQuantumQPUDriver(token=None)

    with pytest.raises(ValueError):
        await driver.execute_workload(None, payload)  # type: ignore[arg-type]

    assert driver._service is None
