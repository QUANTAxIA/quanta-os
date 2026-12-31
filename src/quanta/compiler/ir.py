"""Portable quantum circuit IR and validated Qiskit lowering."""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from qiskit import QuantumCircuit  # type: ignore[import-untyped]

from quanta.core.registry import QuantumSpecs

GateName = Literal["h", "x", "y", "z", "s", "t", "rx", "ry", "rz", "cx", "cz", "swap", "measure"]
_ONE_QUBIT_GATES = {"h", "x", "y", "z", "s", "t", "rx", "ry", "rz"}
_TWO_QUBIT_GATES = {"cx", "cz", "swap"}
_PARAMETERIZED_GATES = {"rx", "ry", "rz"}


class CircuitOperation(BaseModel):
    """One gate or measurement operation in a portable circuit."""

    model_config = ConfigDict(frozen=True)

    gate: GateName
    qubits: tuple[int, ...]
    parameters: tuple[float, ...] = ()

    @field_validator("parameters")
    @classmethod
    def finite_parameters(cls, values: tuple[float, ...]) -> tuple[float, ...]:
        if any(not math.isfinite(value) for value in values):
            raise ValueError("Gate parameters must be finite real numbers.")
        return values

    @model_validator(mode="after")
    def validate_arity_and_parameters(self) -> CircuitOperation:
        expected_qubits = 1 if self.gate in _ONE_QUBIT_GATES or self.gate == "measure" else 2
        expected_parameters = 1 if self.gate in _PARAMETERIZED_GATES else 0
        if len(self.qubits) != expected_qubits:
            raise ValueError(f"{self.gate} requires {expected_qubits} qubit operand(s).")
        if len(set(self.qubits)) != len(self.qubits):
            raise ValueError("A gate cannot use the same qubit operand more than once.")
        if len(self.parameters) != expected_parameters:
            raise ValueError(f"{self.gate} requires {expected_parameters} parameter(s).")
        if any(index < 0 for index in self.qubits):
            raise ValueError("Qubit indexes must be non-negative.")
        return self


class CircuitIR(BaseModel):
    """Portable, provider-neutral circuit representation."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(default="quanta-circuit", min_length=1, max_length=128)
    num_qubits: int = Field(ge=1, le=4096)
    operations: tuple[CircuitOperation, ...] = ()

    @model_validator(mode="after")
    def validate_qubit_bounds(self) -> CircuitIR:
        for operation in self.operations:
            if any(index >= self.num_qubits for index in operation.qubits):
                raise ValueError(
                    f"Operation {operation.gate} references a qubit outside [0, {self.num_qubits})."
                )
        return self


class QuantumCircuitCompiler:
    """Lower portable circuit IR to Qiskit after optional device capability checks."""

    def compile(
        self, circuit: CircuitIR, capabilities: QuantumSpecs | None = None
    ) -> QuantumCircuit:
        """Compile without silently rewriting unsupported gates or connectivity."""
        if capabilities is not None:
            if circuit.num_qubits > capabilities.qubit_count:
                raise ValueError("Circuit exceeds the backend's qubit capacity.")
            basis = {gate.lower() for gate in capabilities.basis_gates}
            if basis:
                unsupported = sorted(
                    {operation.gate for operation in circuit.operations if operation.gate != "measure"}
                    - basis
                )
                if unsupported:
                    raise ValueError(f"Backend basis does not support gates: {', '.join(unsupported)}.")
            if capabilities.coupling_map:
                edges = {
                    (min(left, right), max(left, right))
                    for left, right in capabilities.coupling_map
                }
                for operation in circuit.operations:
                    if operation.gate in _TWO_QUBIT_GATES:
                        left, right = operation.qubits
                        if (min(left, right), max(left, right)) not in edges:
                            raise ValueError(
                                f"Gate {operation.gate} uses qubits {left},{right} "
                                "outside the backend coupling map."
                            )

        measured = sum(operation.gate == "measure" for operation in circuit.operations)
        output = QuantumCircuit(circuit.num_qubits, measured, name=circuit.name)
        classical_index = 0
        for operation in circuit.operations:
            q = operation.qubits
            p = operation.parameters
            gate = operation.gate
            if gate == "measure":
                output.measure(q[0], classical_index)
                classical_index += 1
            elif gate == "h":
                output.h(q[0])
            elif gate == "x":
                output.x(q[0])
            elif gate == "y":
                output.y(q[0])
            elif gate == "z":
                output.z(q[0])
            elif gate == "s":
                output.s(q[0])
            elif gate == "t":
                output.t(q[0])
            elif gate == "rx":
                output.rx(p[0], q[0])
            elif gate == "ry":
                output.ry(p[0], q[0])
            elif gate == "rz":
                output.rz(p[0], q[0])
            elif gate == "cx":
                output.cx(q[0], q[1])
            elif gate == "cz":
                output.cz(q[0], q[1])
            elif gate == "swap":
                output.swap(q[0], q[1])
        return output
