"""Live IBM Quantum Runtime Driver -> Proprietary QPU-SC-* Adapter."""

from __future__ import annotations

import asyncio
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
                channel="ibm_quantum_platform",
                token=self._token,
                instance=self._instance,
            )
        return self._service

    async def discover_and_register(
        self, registry: QuantaHardwareRegistry
    ) -> list[QuantaDeviceManifest]:
        # Provider discovery and metadata queries are blocking SDK operations too.
        service = await asyncio.to_thread(self._connect)
        backends = await asyncio.to_thread(service.backends, simulator=False, operational=True)
        registered: list[QuantaDeviceManifest] = []

        for backend in backends:
            config = await asyncio.to_thread(backend.configuration)
            props = await asyncio.to_thread(backend.properties)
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
        if not isinstance(payload, dict) or set(payload) - {"openqasm3", "shots"}:
            raise ValueError("IBM workload payload supports only openqasm3 and shots.")
        qasm_source = payload.get("openqasm3")
        if not isinstance(qasm_source, str) or not qasm_source.strip():
            raise ValueError("payload.openqasm3 must be a non-empty string")
        if len(qasm_source.encode("utf-8")) > 1_000_000:
            raise ValueError("payload.openqasm3 exceeds the 1 MB source limit.")
        shots_value = payload.get("shots", 4096)
        if isinstance(shots_value, bool) or not isinstance(shots_value, int) or not 1 <= shots_value <= 100000:
            raise ValueError("payload.shots must be an integer from 1 to 100000")
        shots = shots_value
        if (
            manifest.internal_driver_id != self.driver_id
            or manifest.device_class != DeviceClass.QPU
            or not manifest.internal_endpoint_ref
        ):
            raise ValueError("IBM workload manifest is not bound to this QPU driver.")

        from qiskit import qasm3, transpile  # type: ignore[import-untyped]
        from qiskit_ibm_runtime import SamplerV2

        # IBM SDK calls are blocking. Keep circuit parsing, transpilation, submission,
        # status polling, and result retrieval off the kernel event loop.
        service = await asyncio.to_thread(self._connect)
        backend = await asyncio.to_thread(service.backend, manifest.internal_endpoint_ref)
        circuit = await asyncio.to_thread(qasm3.loads, qasm_source)
        isa_circuit = await asyncio.to_thread(
            transpile, circuit, backend=backend, optimization_level=3
        )
        sampler = SamplerV2(mode=backend)
        submission = asyncio.create_task(asyncio.to_thread(sampler.run, [isa_circuit], shots=shots))
        try:
            job = await asyncio.shield(submission)
        except asyncio.CancelledError:
            # The thread cannot be cancelled; await its job handle, then cancel the remote job.
            try:
                job = await asyncio.shield(submission)
                await asyncio.to_thread(job.cancel)
            finally:
                raise
        try:
            while True:
                status = await asyncio.to_thread(job.status)
                status_name = getattr(status, "name", str(status)).upper()
                if status_name in {"DONE", "ERROR", "CANCELLED"}:
                    break
                await asyncio.sleep(1)
            result = await asyncio.to_thread(job.result)
        except asyncio.CancelledError:
            # Runtime timeouts cancel this coroutine; propagate cancellation to the
            # remote IBM job instead of leaving paid/queued QPU work running.
            try:
                await asyncio.to_thread(job.cancel)
            finally:
                raise
        pub_result = result[0]
        counts = pub_result.join_data().get_counts()

        return {
            "device_serial": manifest.serial_number,
            "qbus_uri": manifest.qbus_uri,
            "job_id": job.job_id(),
            "shots": shots,
            "counts": counts,
        }

    async def health_probe(self, manifest: QuantaDeviceManifest) -> dict[str, Any]:
        service = await asyncio.to_thread(self._connect)
        backend = await asyncio.to_thread(service.backend, manifest.internal_endpoint_ref)
        status = await asyncio.to_thread(backend.status)
        return {
            "device_serial": manifest.serial_number,
            "operational": status.operational,
            "pending_jobs": status.pending_jobs,
            "status_msg": status.status_msg,
        }
