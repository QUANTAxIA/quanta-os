"""Quanta OS Interactive Kernel & Hardware Inspection Shell (`quanta-sh`)."""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any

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
from quanta.core.runtime import QuantaKernelRuntime
from quanta.hal.base import QuantaHardwareDriver
from quanta.hal.drivers.ibm_quantum import IBMQuantumQPUDriver
from quanta.hal.drivers.remote_worker import RemoteComputeNodeDriver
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
    missing = health.get("missing_credentials", [])
    if missing:
        console.print(
            "[yellow]Cloud provider keys missing:[/yellow] "
            + ", ".join(str(name) for name in missing)
        )
        console.print("Add one or more as environment variables or GitHub Actions secrets.")



@app.command("runtime-health")
def runtime_health() -> None:
    """Perform configured live provider discovery and bounded hardware health probes."""
    secret_hex = os.getenv("QUANTA_KERNEL_SECRET")
    if not secret_hex:
        raise typer.BadParameter("QUANTA_KERNEL_SECRET is required for live runtime health.")
    try:
        secret = bytes.fromhex(secret_hex)
    except ValueError as exc:
        raise typer.BadParameter("QUANTA_KERNEL_SECRET must be hexadecimal.") from exc
    if len(secret) < 16:
        raise typer.BadParameter("QUANTA_KERNEL_SECRET must decode to at least 16 bytes.")

    drivers: list[QuantaHardwareDriver] = []
    if os.getenv("IBM_QUANTUM_TOKEN"):
        drivers.append(IBMQuantumQPUDriver())
    worker_config = os.getenv("QUANTA_REMOTE_WORKERS")
    if worker_config:
        try:
            endpoints = json.loads(worker_config)
        except json.JSONDecodeError as exc:
            raise typer.BadParameter("QUANTA_REMOTE_WORKERS must be a JSON array.") from exc
        if not isinstance(endpoints, list) or any(not isinstance(item, dict) for item in endpoints):
            raise typer.BadParameter("QUANTA_REMOTE_WORKERS must be a JSON array of endpoint objects.")
        allowed_fields = {"url", "auth_token", "region", "cluster"}
        for endpoint in endpoints:
            if set(endpoint) - allowed_fields:
                raise typer.BadParameter("Remote worker endpoint contains unsupported fields.")
            if not isinstance(endpoint.get("url"), str) or not isinstance(
                endpoint.get("auth_token"), str
            ):
                raise typer.BadParameter("Remote worker endpoint requires string url and auth_token.")
            if any(
                field in endpoint and not isinstance(endpoint[field], str)
                for field in ("region", "cluster")
            ):
                raise typer.BadParameter("Remote worker region and cluster must be strings.")
        try:
            drivers.append(RemoteComputeNodeDriver(endpoints))
        except (TypeError, ValueError) as exc:
            raise typer.BadParameter(f"Invalid remote worker configuration: {type(exc).__name__}.") from exc

    registry = QuantaHardwareRegistry(kernel_secret=secret)
    runtime = QuantaKernelRuntime(registry=registry, drivers=drivers)

    async def inspect_runtime() -> dict[str, Any]:
        await runtime.start()
        try:
            return await runtime.health_check(timeout_seconds=10.0, max_concurrency=8)
        finally:
            await runtime.stop()

    health = asyncio.run(inspect_runtime())
    console.print(f"Runtime state: [bold]{health['state']}[/bold]")
    console.print(f"Hardware state: [bold]{health['hardware_status']}[/bold]")
    console.print(f"Registered devices: {health['registered_devices']}")
    console.print(f"Configured drivers: {', '.join(health['drivers']) or 'none'}")
    for serial, result in health["hardware"].items():
        console.print(f"{serial}: {result['status']}")
    if health["state"] == "DEGRADED" or health["hardware_status"] != "ONLINE":
        raise typer.Exit(code=1)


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
