"""IBM QPU driver regression tests for missing backend properties."""

from __future__ import annotations

from typing import ClassVar

import pytest

from quanta.core.registry import QuantaHardwareRegistry
from quanta.hal.drivers.ibm_quantum import IBMQuantumQPUDriver


class _BackendConfig:
    n_qubits: ClassVar[int] = 5
    coupling_map: ClassVar[list[list[int]]] = [[0, 1], [1, 2]]
    basis_gates: ClassVar[list[str]] = ["rz", "sx", "x", "cx"]


class _Backend:
    name = "test-qpu"

    def configuration(self) -> _BackendConfig:
        return _BackendConfig()

    def properties(self) -> None:
        return None


class _RuntimeService:
    def backends(self, *, simulator: bool, operational: bool) -> list[_Backend]:
        assert simulator is False
        assert operational is True
        return [_Backend()]


@pytest.mark.asyncio
async def test_discovery_handles_missing_backend_properties() -> None:
    driver = IBMQuantumQPUDriver(token="test-token")
    driver._service = _RuntimeService()

    manifests = await driver.discover_and_register(
        QuantaHardwareRegistry(kernel_secret=b"0123456789abcdef0123456789abcdef")
    )

    assert len(manifests) == 1
    assert manifests[0].quantum_specs is not None
    assert manifests[0].quantum_specs.median_t1_us is None
    assert manifests[0].quantum_specs.median_t2_us is None
    assert manifests[0].quantum_specs.qubit_count == 5
