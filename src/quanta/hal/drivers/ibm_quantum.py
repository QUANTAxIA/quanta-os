"""Live IBM Quantum Runtime Driver -> Proprietary QPU-SC-* Adapter."""

from __future__ import annotations

import os
from typing import Any

from quanta.core.exceptions import QuantaHardwareUnreachableError
from quanta.core.registry import (
    DeviceClass,
    DeviceStatus,
    QuantaDeviceManifest,
    QuantaHardwareRegistry,
    QuantumSpecs,
)
from quanta.hal.base import QuantaHardwareDriver


class IBMQuantumQPUDriver(QuantaHardwareDriver):
    """Binds authenticated IBM Quantum QPU processors into serialized Quanta QPU-SC-* devices."""

    driver_id = "qhal.driver.quantum.superconducting.v1"

    def __init__(self, token: str | None = None, instance: str | None = None) -> None:
        self._token = token or os.getenv("IBM_QUANTUM_TOKEN")
        self._instance = instance or os.getenv("IBM_QUANTUM_INSTANCE")
        self._service: Any = None

    def _connect(self) -> Any:
        if not self._token:
            raise QuantaHardwareUnreachableError(
                device_serial="QPU-SC-01-UNBOUND",
                backend_provider="IBMQuantumRuntime",
                diagnostic="IBM_QUANTUM_TOKEN environment variable not configured.",
            )
        if self._service is None:
            from qiskit_ibm_runtime import QiskitRuntimeService  # type: ignore[import-untyped]

            self._service = QiskitRuntimeService(
                channel="ibm_quantum",
                token=self._token,
                instance=self._instance,
            )
        return self._service

    async def discover_and_register(
        self, registry: QuantaHardwareRegistry
    ) -> list[QuantaDeviceManifest]:
        service = self._connect()
        backends = service.backends(simulator=False, operational=True)
        registered: list[QuantaDeviceManifest] = []

        for backend in backends:
            config = backend.configuration()
            props = backend.properties()
            coupling = [tuple(pair) for pair in (config.coupling_map or [])]
            t1_vals = [
                value * 1e6
                for q in range(config.n_qubits)
                if props is not None and (value := props.t1(q)) is not None
            ]
            t2_vals = [
                value * 1e6
                for q in range(config.n_qubits)
                if props is not None and (value := props.t2(q)) is not None
            ]

            qspecs = QuantumSpecs(
                architecture="SC",
                qubit_count=config.n_qubits,
                coupling_map=coupling,
                basis_gates=list(config.basis_gates),
                median_t1_us=round(sum(t1_vals) / len(t1_vals), 2) if t1_vals else None,
                median_t2_us=round(sum(t2_vals) / len(t2_vals), 2) if t2_vals else None,
            )
            manifest = registry.register_device(
                device_class=DeviceClass.QPU,
                architecture_code="SC",
                generation=1,
                region="us-east",
                cluster="qpu-fabric-01",
                provider_fingerprint=f"ibm:{backend.name}",
                internal_driver_id=self.driver_id,
                internal_endpoint_ref=backend.name,
                quantum_specs=qspecs,
                status=DeviceStatus.ONLINE,
            )
            registered.append(manifest)

        return registered

    async def execute_workload(
        self, manifest: QuantaDeviceManifest, payload: dict[str, Any]
    ) -> dict[str, Any]:
        qasm_source = payload.get("openqasm3")
        if not isinstance(qasm_source, str) or not qasm_source.strip():
            raise ValueError("payload.openqasm3 must be a non-empty string")
        try:
            shots = int(payload.get("shots", 4096))
        except (TypeError, ValueError) as exc:
            raise ValueError("payload.shots must be a positive integer") from exc
        if shots <= 0:
            raise ValueError("payload.shots must be a positive integer")

        from qiskit import qasm3, transpile  # type: ignore[import-untyped]
        from qiskit_ibm_runtime import SamplerV2

        service = self._connect()
        backend = service.backend(manifest.internal_endpoint_ref)

        circuit = qasm3.loads(qasm_source)
        isa_circuit = transpile(circuit, backend=backend, optimization_level=3)
        sampler = SamplerV2(mode=backend)
        job = sampler.run([isa_circuit], shots=shots)
        result = job.result()
        pub_result = result[0]
        counts = pub_result.data.meas.get_counts()

        return {
            "device_serial": manifest.serial_number,
            "qbus_uri": manifest.qbus_uri,
            "job_id": job.job_id(),
            "shots": shots,
            "counts": counts,
        }

    async def health_probe(self, manifest: QuantaDeviceManifest) -> dict[str, Any]:
        service = self._connect()
        backend = service.backend(manifest.internal_endpoint_ref)
        status = backend.status()
        return {
            "device_serial": manifest.serial_number,
            "operational": status.operational,
            "pending_jobs": status.pending_jobs,
            "status_msg": status.status_msg,
        }
