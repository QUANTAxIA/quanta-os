"""Tests for portable quantum IR validation and Qiskit compilation."""

import math

import pytest
from qiskit import QuantumCircuit

from quanta.compiler.ir import CircuitIR, CircuitOperation, QuantumCircuitCompiler
from quanta.core.registry import QuantumSpecs


def test_compile_portable_circuit_and_measurements() -> None:
    ir = CircuitIR(
        name="bell",
        num_qubits=2,
        operations=(
            CircuitOperation(gate="h", qubits=(0,)),
            CircuitOperation(gate="cx", qubits=(0, 1)),
            CircuitOperation(gate="measure", qubits=(0,)),
            CircuitOperation(gate="measure", qubits=(1,)),
        ),
    )
    result = QuantumCircuitCompiler().compile(ir)
    assert isinstance(result, QuantumCircuit)
    assert result.name == "bell"
    assert result.num_qubits == 2
    assert result.num_clbits == 2
    assert result.count_ops()["measure"] == 2


def test_parameterized_gates_lower_with_parameter() -> None:
    ir = CircuitIR(
        num_qubits=1,
        operations=(CircuitOperation(gate="rx", qubits=(0,), parameters=(math.pi,)),),
    )
    assert QuantumCircuitCompiler().compile(ir).count_ops()["rx"] == 1


def test_rejects_out_of_range_qubit_and_wrong_gate_arity() -> None:
    with pytest.raises(ValueError, match="outside"):
        CircuitIR(num_qubits=1, operations=(CircuitOperation(gate="x", qubits=(1,)),))
    with pytest.raises(ValueError, match="requires 2"):
        CircuitOperation(gate="cx", qubits=(0,))


def test_rejects_non_finite_gate_parameter() -> None:
    with pytest.raises(ValueError, match="finite"):
        CircuitOperation(gate="rz", qubits=(0,), parameters=(math.nan,))


def test_backend_capacity_basis_and_coupling_are_checked() -> None:
    compiler = QuantumCircuitCompiler()
    capabilities = QuantumSpecs(
        architecture="SC",
        qubit_count=2,
        coupling_map=[(0, 1)],
        basis_gates=["h", "cx"],
    )
    supported = CircuitIR(
        num_qubits=2,
        operations=(
            CircuitOperation(gate="h", qubits=(0,)),
            CircuitOperation(gate="cx", qubits=(0, 1)),
        ),
    )
    assert compiler.compile(supported, capabilities).num_qubits == 2

    with pytest.raises(ValueError, match="capacity"):
        compiler.compile(CircuitIR(num_qubits=3), capabilities)
    with pytest.raises(ValueError, match="basis"):
        compiler.compile(CircuitIR(num_qubits=1, operations=(CircuitOperation(gate="x", qubits=(0,)),)), capabilities)
    with pytest.raises(ValueError, match="coupling"):
        compiler.compile(
            CircuitIR(num_qubits=2, operations=(CircuitOperation(gate="cx", qubits=(1, 0)),)),
            QuantumSpecs(architecture="SC", qubit_count=2, coupling_map=[(0, 0)], basis_gates=["cx"]),
        )
