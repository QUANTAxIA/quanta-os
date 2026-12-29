"""Quanta OS Interactive Kernel & Hardware Inspection Shell (`quanta-sh`)."""

from __future__ import annotations

import os

import typer
from rich.console import Console
from rich.table import Table

from quanta.agents.directory import SwarmDirectory
from quanta.agents.identity import AgentGuild, mint_agent_identity
from quanta.core.registry import (
    ClassicalComputeSpecs,
    DeviceClass,
    DeviceStatus,
    QuantaHardwareRegistry,
    QuantumSpecs,
)
from quanta.llm import LLMGateway

app = typer.Typer(help="Quanta Software-Defined Hybrid Quantum-Classical OS Shell")
console = Console()


def _bootstrap_kernel_state() -> tuple[QuantaHardwareRegistry, SwarmDirectory]:
    secret_hex = os.getenv("QUANTA_KERNEL_SECRET")
    if secret_hex:
        try:
            secret = bytes.fromhex(secret_hex)
        except ValueError as exc:
            raise typer.BadParameter("QUANTA_KERNEL_SECRET must be hexadecimal.") from exc
        if len(secret) < 16:
            raise typer.BadParameter("QUANTA_KERNEL_SECRET must decode to at least 16 bytes.")
    else:
        # Static demo key only for clearly labeled, non-live bootstrap examples.
        secret = b"quanta-demo-bootstrap-key-not-production"
    registry = QuantaHardwareRegistry(kernel_secret=secret)
    directory = SwarmDirectory(kernel_secret=secret)

    registry.register_device(
        device_class=DeviceClass.QPU,
        architecture_code="SC",
        generation=1,
        region="us-east",
        cluster="qpu-fabric-01",
        provider_fingerprint="bootstrap:primary-sc-qpu",
        internal_driver_id="qhal.driver.quantum.superconducting.v1",
        internal_endpoint_ref="unattached-awaiting-live-token",
        status=DeviceStatus.UNREACHABLE,
        quantum_specs=QuantumSpecs(
            architecture="SC",
            qubit_count=156,
            basis_gates=["cz", "id", "rx", "rz", "rzz", "sx", "x"],
            median_t1_us=185.4,
            median_t2_us=142.1,
            median_2q_error=0.0028,
        ),
    )
    registry.register_device(
        device_class=DeviceClass.QVG,
        architecture_code="HPR",
        generation=1,
        region="us-central",
        cluster="tensor-pool-01",
        provider_fingerprint="bootstrap:primary-qvg-node",
        internal_driver_id="qhal.driver.classical.remote_worker.v1",
        internal_endpoint_ref="unattached-awaiting-worker-tunnel",
        status=DeviceStatus.UNREACHABLE,
        classical_specs=ClassicalComputeSpecs(
            architecture="Quanta-Tensor-HPR",
            compute_units=132,
            memory_gb=80.0,
            peak_tflops_fp16=989.0,
            interconnect_gbps=900.0,
        ),
    )

    guild_specs = [
        (AgentGuild.GOV, "KernelScheduler", "Hybrid QPU/QVG Priority Orchestration", 12),
        (AgentGuild.TELEM, "CalibrationSentinel", "QPU T1/T2 Drift & Noise Telemetry", 64),
        (AgentGuild.QOPS, "ZNETranspilerAgent", "Topology Routing & Zero-Noise Extrapolation", 48),
        (AgentGuild.RDEV, "HamiltonianArchitect", "VQE Molecular Simulation & CUDA-Q Synthesis", 32),
        (AgentGuild.SOPT, "FederatedCoordinator", "LoRA Adapter FedAvg & Skill Distillation", 16),
    ]
    idx = 1
    for guild, role, domain, count in guild_specs:
        for _ in range(count):
            ident = mint_agent_identity(
                kernel_secret=secret,
                guild=guild,
                role_name=role,
                specialization_domain=domain,
                instance_index=idx,
            )
            directory.register(ident)
            idx += 1

    return registry, directory



@app.command("llm-health")
def llm_health() -> None:
    """Show configured inference providers without revealing credentials or making API calls."""
    health = LLMGateway().health()
    table = Table(title="Quanta LLM Provider Configuration (local snapshot)")
    table.add_column("Provider", style="bold cyan")
    table.add_column("Model")
    table.add_column("Local")
    table.add_column("Cooldown")
    for provider in health["providers"]:
        table.add_row(
            str(provider["name"]),
            str(provider["model"]),
            "yes" if provider["local"] else "no",
            "active" if provider["cooling_down"] else "clear",
        )
    console.print(table)
    if not health["configured"]:
        console.print("[yellow]No inference providers configured.[/yellow]")


@app.command()
def lsqdev() -> None:
    """List all serialized Quanta Virtual Hardware Devices (Q-HAL)."""
    registry, _ = _bootstrap_kernel_state()
    table = Table(title="Quanta Virtual Hardware Registry — Bootstrap Examples (NOT LIVE)")
    table.add_column("Serial", style="bold cyan")
    table.add_column("Class", style="magenta")
    table.add_column("qbus URI", style="green")
    table.add_column("Specs")
    table.add_column("Status", style="bold yellow")

    for dev in registry.list_devices():
        if dev.quantum_specs:
            specs = f"{dev.quantum_specs.qubit_count} Qubits | T1={dev.quantum_specs.median_t1_us}us"
        elif dev.classical_specs:
            specs = f"{dev.classical_specs.compute_units} CUs | {dev.classical_specs.memory_gb} GB | {dev.classical_specs.peak_tflops_fp16} TFLOPS"
        else:
            specs = "Memory Tier"
        table.add_row(dev.serial_number, dev.device_class.value, dev.qbus_uri, specs, dev.status.value)

    console.print(table)


@app.command()
def qswarm() -> None:
    """Inspect active cognitive agent guilds and swarm self-awareness topology."""
    _, directory = _bootstrap_kernel_state()
    console.print(f"[bold cyan]Seeded Cognitive Agent Topology (NOT RUNNING)[/bold cyan] ({directory.total_agents} sample identities)\n")
    console.print(directory.summarize_topology())


if __name__ == "__main__":
    app()
