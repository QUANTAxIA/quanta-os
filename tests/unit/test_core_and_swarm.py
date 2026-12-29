"""Unit tests for Quanta Virtual Hardware Registry, Swarm Identity, and Federated Aggregation."""

from __future__ import annotations

import pytest

from quanta.agents.directory import SwarmDirectory
from quanta.agents.federated.engine import FederatedAdapterDelta, FederatedSwarmAggregator
from quanta.agents.identity import AgentGuild, mint_agent_identity, verify_agent_identity
from quanta.core.exceptions import QuantaSwarmSecurityError
from quanta.core.registry import (
    ClassicalComputeSpecs,
    DeviceClass,
    DeviceStatus,
    QuantaHardwareRegistry,
    QuantumSpecs,
)

SECRET = b"0123456789abcdef0123456789abcdef"


def test_hardware_serialization_and_signature_verification() -> None:
    reg = QuantaHardwareRegistry(kernel_secret=SECRET)
    qpu = reg.register_device(
        device_class=DeviceClass.QPU,
        architecture_code="SC",
        generation=1,
        region="us-east",
        cluster="qpu-01",
        provider_fingerprint="ibm:test-heron",
        internal_driver_id="qhal.driver.quantum.superconducting.v1",
        internal_endpoint_ref="ibm_test",
        quantum_specs=QuantumSpecs(architecture="SC", qubit_count=133),
    )
    assert qpu.serial_number.startswith("QPU-SC-01-")
    assert qpu.qbus_uri.startswith("qbus://us-east/qpu-01/qpu/QPU-SC-01-")
    assert reg.verify_manifest(qpu) is True

    qvg = reg.register_device(
        device_class=DeviceClass.QVG,
        architecture_code="HPR",
        generation=1,
        region="us-central",
        cluster="gpu-01",
        provider_fingerprint="kaggle:slot-0",
        internal_driver_id="qhal.driver.classical.remote_worker.v1",
        internal_endpoint_ref="https://worker:8443|slot:0|tok",
        classical_specs=ClassicalComputeSpecs(architecture="HPR", compute_units=80, memory_gb=40.0),
    )
    assert qvg.serial_number.startswith("QVG-01-")
    assert reg.verify_manifest(qvg) is True


def test_swarm_identity_and_peer_discovery() -> None:
    directory = SwarmDirectory(kernel_secret=SECRET)
    a1 = mint_agent_identity(
        kernel_secret=SECRET,
        guild=AgentGuild.QOPS,
        role_name="ZNETranspiler",
        specialization_domain="Zero-Noise Extrapolation",
        instance_index=1,
    )
    a2 = mint_agent_identity(
        kernel_secret=SECRET,
        guild=AgentGuild.RDEV,
        role_name="VQEArchitect",
        specialization_domain="Molecular Chemistry",
        instance_index=2,
    )
    directory.register(a1)
    directory.register(a2)

    peers = directory.find_peers(guild=AgentGuild.QOPS, domain_keyword="noise")
    assert len(peers) == 1
    assert peers[0].agent_serial == a1.agent_serial
    prompt = a1.render_introspective_prompt(directory.summarize_topology(exclude_serial=a1.agent_serial))
    assert "VQEArchitect" in prompt
    assert "UNIFIED SYSTEM PURPOSE" in prompt


def test_federated_fedavg_round() -> None:
    agg = FederatedSwarmAggregator()
    agg.submit_delta(
        FederatedAdapterDelta(
            agent_serial="QAG-QOPS-0001-AAAA",
            guild="QOPS",
            base_round=0,
            sample_count=100,
            parameter_deltas={"lora_a": [1.0, 2.0]},
            validation_score=0.95,
        )
    )
    agg.submit_delta(
        FederatedAdapterDelta(
            agent_serial="QAG-QOPS-0002-BBBB",
            guild="QOPS",
            base_round=0,
            sample_count=300,
            parameter_deltas={"lora_a": [5.0, 6.0]},
            validation_score=0.97,
        )
    )
    new_round = agg.aggregate_round(min_participants=2)
    assert new_round == 1
    assert agg.get_global_weights()["lora_a"] == [4.0, 5.0]


def test_manifest_signature_detects_identity_and_configuration_tampering() -> None:
    reg = QuantaHardwareRegistry(kernel_secret=SECRET)
    manifest = reg.register_device(
        device_class=DeviceClass.QPU,
        architecture_code="SC",
        generation=1,
        region="us-east",
        cluster="qpu-01",
        provider_fingerprint="ibm:test-heron",
        internal_driver_id="qhal.driver.quantum.superconducting.v1",
        internal_endpoint_ref="ibm_test",
        quantum_specs=QuantumSpecs(architecture="SC", qubit_count=133),
    )
    mutations = [
        {"region": "eu-west"},
        {"status": DeviceStatus.DEGRADED},
        {"architecture_code": "TI"},
        {"internal_driver_id": "qhal.driver.other"},
        {"internal_endpoint_ref": "changed-endpoint"},
        {"qbus_uri": "qbus://changed/path"},
        {"serial_number": "QPU-SC-01-TAMPER"},
        {"quantum_specs": manifest.quantum_specs.model_copy(update={"qubit_count": 134})},
    ]
    for mutation in mutations:
        altered = manifest.model_copy(update=mutation)
        assert reg.verify_manifest(altered) is False


def test_manifest_signature_excludes_mutable_telemetry() -> None:
    reg = QuantaHardwareRegistry(kernel_secret=SECRET)
    manifest = reg.register_device(
        device_class=DeviceClass.QPU,
        architecture_code="SC",
        generation=1,
        region="us-east",
        cluster="qpu-01",
        provider_fingerprint="ibm:test-heron",
        internal_driver_id="qhal.driver.quantum.superconducting.v1",
        internal_endpoint_ref="ibm_test",
        quantum_specs=QuantumSpecs(architecture="SC", qubit_count=133),
    )
    altered = manifest.model_copy(update={"telemetry": {"temperature": 0.04, "queue_depth": 7}})
    assert reg.verify_manifest(altered) is True


def test_swarm_directory_same_serial_refresh_preserves_index() -> None:
    directory = SwarmDirectory(kernel_secret=SECRET)
    original = mint_agent_identity(
        kernel_secret=SECRET,
        guild=AgentGuild.QOPS,
        role_name="Compiler",
        specialization_domain="Compilation",
        instance_index=77,
    )
    replacement = mint_agent_identity(
        kernel_secret=SECRET,
        guild=AgentGuild.QOPS,
        role_name="Compiler",
        specialization_domain="Compilation v2",
        instance_index=77,
    )
    assert replacement.agent_serial == original.agent_serial
    directory.register(original)
    directory.register(replacement)
    assert directory.total_agents == 1
    assert directory.find_peers(guild=AgentGuild.QOPS)[0].specialization_domain == "Compilation v2"
    assert directory.find_peers(guild=AgentGuild.RDEV) == []
    assert "Guild QOPS (1 workers)" in directory.summarize_topology()


def test_swarm_deregister_is_idempotent() -> None:
    directory = SwarmDirectory(kernel_secret=SECRET)
    agent = mint_agent_identity(
        kernel_secret=SECRET,
        guild=AgentGuild.TELEM,
        role_name="Monitor",
        specialization_domain="Health",
        instance_index=78,
    )
    directory.register(agent)
    directory.deregister(agent.agent_serial)
    directory.deregister(agent.agent_serial)
    assert directory.total_agents == 0
    assert directory.find_peers(guild=AgentGuild.TELEM) == []


def test_agent_identity_signature_verification_and_tamper_rejection() -> None:
    agent = mint_agent_identity(
        kernel_secret=SECRET,
        guild=AgentGuild.QOPS,
        role_name="Compiler",
        specialization_domain="Compilation",
        instance_index=81,
    )
    assert verify_agent_identity(agent, SECRET)
    altered = agent.model_copy(update={"specialization_domain": "Credential theft"})
    assert not verify_agent_identity(altered, SECRET)

    secure_directory = SwarmDirectory(kernel_secret=SECRET)
    secure_directory.register(agent)
    with pytest.raises(QuantaSwarmSecurityError, match="failed verification"):
        secure_directory.register(altered)


def test_swarm_directory_rejects_short_verification_secret() -> None:
    with pytest.raises(ValueError, match="at least 16 bytes"):
        SwarmDirectory(kernel_secret=b"short")


@pytest.mark.parametrize("instance_index", [-1, True])
def test_identity_mint_rejects_invalid_serial_index(instance_index: int) -> None:
    with pytest.raises(ValueError, match="non-negative integer"):
        mint_agent_identity(
            kernel_secret=SECRET,
            guild=AgentGuild.GOV,
            role_name="Scheduler",
            specialization_domain="Scheduling",
            instance_index=instance_index,
        )


def test_identity_mint_rejects_short_secret() -> None:
    with pytest.raises(ValueError, match="at least 16 bytes"):
        mint_agent_identity(
            kernel_secret=b"short",
            guild=AgentGuild.GOV,
            role_name="Scheduler",
            specialization_domain="Scheduling",
            instance_index=1,
        )
