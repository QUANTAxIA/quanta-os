"""Minimal MCP JSON-RPC stdio server exposing explicit Quanta kernel tools.

The implementation intentionally supports the MCP stdio transport only. It does not
open network listeners or implicitly grant remote access to hardware or credentials.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import sys
import threading
from collections.abc import Callable
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from typing import Any

from pydantic import ValidationError
from qiskit import qasm3, transpile  # type: ignore[import-untyped]
from qiskit.quantum_info import Statevector  # type: ignore[import-untyped]
from qiskit.transpiler import CouplingMap, TranspilerError  # type: ignore[import-untyped]

from quanta.agents.memory.fabric import QuantaMemoryFabric
from quanta.agents.runtime import AgentTool, QuantaAgentRuntime
from quanta.compiler.ir import CircuitIR, QuantumCircuitCompiler
from quanta.core.jobs import QuantaJobManager
from quanta.core.registry import QuantaHardwareRegistry
from quanta.core.runtime import QuantaKernelRuntime
from quanta.llm.gateway import ChatMessage, LLMCancelled, LLMGateway, LLMUnavailable

MAX_MESSAGE_BYTES = 1_048_576
MAX_RESPONSE_BYTES = 5_000_000
MCP_PROTOCOL_VERSION = "2025-03-26"
SUPPORTED_MCP_PROTOCOLS = {"2024-11-05", "2025-03-26"}


class MCPProtocolError(Exception):
    """A JSON-RPC protocol error with a standard error code."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


ToolHandler = Callable[[dict[str, Any]], dict[str, Any]]


class QuantaMCPServer:
    """MCP stdio server with hardware inventory and validated circuit compilation tools."""

    def __init__(
        self,
        registry: QuantaHardwareRegistry,
        compiler: QuantumCircuitCompiler | None = None,
        runtime: QuantaKernelRuntime | None = None,
        runtime_loop: asyncio.AbstractEventLoop | None = None,
        llm_gateway: LLMGateway | None = None,
        agent_runtime: QuantaAgentRuntime | None = None,
        job_manager: QuantaJobManager | None = None,
    ) -> None:
        self.registry = registry
        self.compiler = compiler or QuantumCircuitCompiler()
        self.runtime = runtime
        self.runtime_loop = runtime_loop
        self.llm_gateway = llm_gateway or LLMGateway()
        self.job_manager = job_manager
        self.agent_runtime = agent_runtime or QuantaAgentRuntime(
            agent_serial="QVM-MCP-LOCAL",
            gateway=self.llm_gateway,
            memory=QuantaMemoryFabric(qvm_serial="QVM-MCP-LOCAL"),
        )
        self._initialized = False
        self._request_context = threading.local()
        self._cancel_lock = threading.Lock()
        self._active_cancel_events: dict[str, threading.Event] = {}
        self._active_futures: dict[str, Future[dict[str, Any]]] = {}
        self._tools: dict[str, tuple[dict[str, Any], ToolHandler]] = {
            "quanta.agent.run": (
                {
                    "name": "quanta.agent.run",
                    "description": "Run a bounded LLM agent task, optionally inject recent task memory, and persist the completed episode.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "prompt": {"type": "string", "minLength": 1, "maxLength": 100000},
                            "task_id": {"type": "string", "maxLength": 128},
                            "include_memory": {"type": "boolean"},
                            "temperature": {"type": "number", "minimum": 0, "maximum": 2},
                            "max_tokens": {"type": "integer", "minimum": 1, "maximum": 32768},
                            "allow_hardware_execution": {"type": "boolean", "description": "Explicitly allow QPU submit/execute tool calls; may incur provider charges."},
                        },
                        "required": ["prompt"],
                        "additionalProperties": False,
                    },
                },
                self._agent_run,
            ),
            "quanta.llm.chat": (
                {
                    "name": "quanta.llm.chat",
                    "description": "Send bounded chat messages to a configured LLM provider pool. Only explicitly configured providers are eligible.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "messages": {
                                "type": "array",
                                "minItems": 1,
                                "maxItems": 128,
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "role": {"type": "string", "enum": ["system", "developer", "user", "assistant", "tool"]},
                                        "content": {"type": "string", "minLength": 1, "maxLength": 100000},
                                    },
                                    "required": ["role", "content"],
                                    "additionalProperties": False,
                                },
                            },
                            "temperature": {"type": "number", "minimum": 0, "maximum": 2},
                            "max_tokens": {"type": "integer", "minimum": 1, "maximum": 32768},
                        },
                        "required": ["messages"],
                        "additionalProperties": False,
                    },
                },
                self._llm_chat,
            ),
            "quanta.hardware.list": (
                {
                    "name": "quanta.hardware.list",
                    "description": "List registered hardware manifests without secrets or private endpoint references.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {},
                        "additionalProperties": False,
                    },
                },
                self._list_hardware,
            ),
            "quanta.runtime.health": (
                {
                    "name": "quanta.runtime.health",
                    "description": "Return runtime status and bounded live health probes for registered hardware.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {},
                        "additionalProperties": False,
                    },
                },
                self._runtime_health,
            ),
            "quanta.quantum.compile": (
                {
                    "name": "quanta.quantum.compile",
                    "description": "Validate a portable Quanta circuit IR and return OpenQASM 3.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "circuit": {
                                "type": "object",
                                "description": "CircuitIR JSON: name, num_qubits, operations.",
                            },
                            "backend_serial": {
                                "type": "string",
                                "description": "Optional registered QPU serial for capability checks.",
                            },
                        },
                        "required": ["circuit"],
                        "additionalProperties": False,
                    },
                },
                self._compile_circuit,
            ),
            "quanta.quantum.optimize": (
                {
                    "name": "quanta.quantum.optimize",
                    "description": "Transpile a circuit with Qiskit and optionally use a registered backend's basis and connectivity constraints.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "circuit": {"type": "object", "description": "CircuitIR JSON."},
                            "backend_serial": {"type": "string"},
                            "optimization_level": {"type": "integer", "minimum": 0, "maximum": 3},
                        },
                        "required": ["circuit"],
                        "additionalProperties": False,
                    },
                },
                self._optimize_circuit,
            ),
            "quanta.quantum.simulate": (
                {
                    "name": "quanta.quantum.simulate",
                    "description": "Run a bounded local Qiskit statevector simulation without provider credentials or hardware.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "circuit": {"type": "object", "description": "CircuitIR JSON; at most 20 qubits."},
                            "shots": {"type": "integer", "minimum": 1, "maximum": 100000},
                        },
                        "required": ["circuit"],
                        "additionalProperties": False,
                    },
                },
                self._simulate_circuit,
            ),
            "quanta.quantum.submit": (
                {
                    "name": "quanta.quantum.submit",
                    "description": "Submit a validated circuit to a registered QPU and return a persistent job ID without waiting for execution.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "circuit": {"type": "object", "description": "CircuitIR JSON."},
                            "backend_serial": {"type": "string"},
                            "shots": {"type": "integer", "minimum": 1, "maximum": 100000},
                            "job_id": {"type": "string", "maxLength": 128},
                        },
                        "required": ["circuit", "backend_serial"],
                        "additionalProperties": False,
                    },
                },
                self._submit_quantum_job,
            ),
            "quanta.job.status": (
                {
                    "name": "quanta.job.status",
                    "description": "Return persisted quantum job state, result, or sanitized error.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"job_id": {"type": "string", "minLength": 1, "maxLength": 128}},
                        "required": ["job_id"],
                        "additionalProperties": False,
                    },
                },
                self._job_status,
            ),
            "quanta.job.cancel": (
                {
                    "name": "quanta.job.cancel",
                    "description": "Cancel a running quantum job and wait for runtime/HAL cleanup.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"job_id": {"type": "string", "minLength": 1, "maxLength": 128}},
                        "required": ["job_id"],
                        "additionalProperties": False,
                    },
                },
                self._job_cancel,
            ),
            "quanta.quantum.execute": (
                {
                    "name": "quanta.quantum.execute",
                    "description": "Compile and submit a circuit to an explicitly selected registered QPU. This can incur provider charges.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "circuit": {"type": "object", "description": "CircuitIR JSON."},
                            "backend_serial": {"type": "string"},
                            "shots": {"type": "integer", "minimum": 1, "maximum": 100000},
                        },
                        "required": ["circuit", "backend_serial"],
                        "additionalProperties": False,
                    },
                },
                self._execute_circuit,
            ),
        }

        agent_tool_names = {
            "quanta.hardware.list",
            "quanta.runtime.health",
            "quanta.quantum.compile",
            "quanta.quantum.optimize",
            "quanta.quantum.simulate",
            "quanta.quantum.execute",
            "quanta.quantum.submit",
            "quanta.job.status",
            "quanta.job.cancel",
        }
        for tool_name, (definition, handler) in self._tools.items():
            if tool_name not in agent_tool_names or self.agent_runtime.has_tool(tool_name):
                continue
            if tool_name in {"quanta.runtime.health", "quanta.quantum.execute"} and self.runtime is None:
                continue
            if tool_name in {"quanta.quantum.submit", "quanta.job.status", "quanta.job.cancel"} and self.job_manager is None:
                continue
            self.agent_runtime.register_tool(
                AgentTool(
                    name=tool_name,
                    description=definition["description"],
                    input_schema=definition["inputSchema"],
                    handler=handler,
                    requires_hardware_approval=tool_name in {
                        "quanta.quantum.execute",
                        "quanta.quantum.submit",
                        "quanta.job.cancel",
                    },
                )
            )

    def _agent_run(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Run an agent task and record a completed episode into its configured memory."""
        try:
            result = self.agent_runtime.run_task(
                prompt=arguments["prompt"],
                task_id=arguments.get("task_id"),
                include_memory=arguments.get("include_memory", True),
                temperature=arguments.get("temperature", 0.2),
                max_tokens=arguments.get("max_tokens", 4096),
                cancellation_event=getattr(self._request_context, "cancel_event", None),
                allow_hardware_execution=arguments.get("allow_hardware_execution", False),
            )
        except LLMCancelled as exc:
            raise MCPProtocolError(-32001, "Agent task cancelled by MCP client.") from exc
        except (ValueError, TypeError) as exc:
            raise MCPProtocolError(-32602, str(exc)) from exc
        except LLMUnavailable as exc:
            raise MCPProtocolError(-32000, "No configured LLM provider could complete the agent task.") from exc
        return {
            "task_id": result.task_id,
            "agent_serial": result.agent_serial,
            "provider": result.provider,
            "model": result.model,
            "response": result.response,
            "attempts": result.attempts,
            "latency_ms": result.latency_ms,
            "memory_recorded": True,
            "tools_used": list(result.tools_used),
            "tool_calls": result.tool_calls,
        }

    def _llm_chat(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Call the configured provider pool with validated, bounded chat messages."""
        raw_messages = arguments.get("messages")
        if not isinstance(raw_messages, list) or not raw_messages:
            raise MCPProtocolError(-32602, "messages must be a non-empty list.")
        if len(raw_messages) > 128:
            raise MCPProtocolError(-32602, "messages may contain at most 128 entries.")
        messages: list[ChatMessage] = []
        for item in raw_messages:
            if not isinstance(item, dict) or set(item) != {"role", "content"}:
                raise MCPProtocolError(-32602, "Each message requires only role and content.")
            if not isinstance(item["role"], str) or not isinstance(item["content"], str):
                raise MCPProtocolError(-32602, "Message role and content must be strings.")
            messages.append(ChatMessage(role=item["role"], content=item["content"]))
        temperature = arguments.get("temperature", 0.2)
        max_tokens = arguments.get("max_tokens", 4096)
        try:
            response = self.llm_gateway.chat(
                messages,
                temperature=temperature,
                max_tokens=max_tokens,
                cancellation_event=getattr(self._request_context, "cancel_event", None),
            )
        except LLMCancelled as exc:
            raise MCPProtocolError(-32001, "LLM chat cancelled by MCP client.") from exc
        except LLMUnavailable as exc:
            raise MCPProtocolError(-32000, "No configured LLM provider could complete the request.") from exc
        except (TypeError, ValueError) as exc:
            raise MCPProtocolError(-32602, str(exc)) from exc
        return {
            "content": response.content,
            "provider": response.provider,
            "model": response.model,
            "attempts": response.attempts,
        }

    def _runtime_health(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Request bounded provider probes on the runtime's owning event loop."""
        del arguments
        if self.runtime is None or self.runtime_loop is None:
            raise MCPProtocolError(-32000, "Live runtime health is not configured.")
        future = asyncio.run_coroutine_threadsafe(
            self.runtime.health_check(timeout_seconds=8.0, max_concurrency=8),
            self.runtime_loop,
        )
        try:
            return future.result(timeout=15)
        except TimeoutError as exc:
            future.cancel()
            raise MCPProtocolError(-32001, "Runtime health check timed out.") from exc
        except Exception as exc:
            raise MCPProtocolError(-32000, f"Runtime health failed ({type(exc).__name__}).") from exc

    def _list_hardware(self, arguments: dict[str, Any]) -> dict[str, Any]:
        del arguments
        manifests = [
            manifest.model_dump(
                mode="json",
                exclude={"internal_driver_id", "internal_endpoint_ref", "telemetry"},
            )
            for manifest in self.registry.list_devices()
        ]
        return {"devices": manifests, "count": len(manifests)}

    @staticmethod
    def _validate_circuit_size(circuit: CircuitIR) -> None:
        if circuit.num_qubits > 4096 or len(circuit.operations) > 20_000:
            raise MCPProtocolError(
                -32602,
                "MCP circuits are limited to 4096 qubits and 20000 operations.",
            )

    def _compile_circuit(self, arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            circuit = CircuitIR.model_validate(arguments["circuit"])
        except (ValidationError, TypeError, KeyError) as exc:
            raise MCPProtocolError(-32602, "Invalid CircuitIR input.") from exc
        self._validate_circuit_size(circuit)
        capabilities = None
        serial = arguments.get("backend_serial")
        if serial is not None:
            if not isinstance(serial, str) or not serial:
                raise MCPProtocolError(-32602, "backend_serial must be a non-empty string.")
            try:
                manifest = self.registry.get_by_serial(serial)
            except KeyError as exc:
                raise MCPProtocolError(-32602, "Unknown registered backend serial.") from exc
            if manifest.quantum_specs is None:
                raise MCPProtocolError(-32602, "Selected backend has no quantum capabilities.")
            capabilities = manifest.quantum_specs
        try:
            compiled = self.compiler.compile(circuit, capabilities)
            source = qasm3.dumps(compiled)
        except ValueError as exc:
            raise MCPProtocolError(-32602, str(exc)) from exc
        return {
            "qasm3": source,
            "num_qubits": compiled.num_qubits,
            "num_clbits": compiled.num_clbits,
            "depth": compiled.depth(),
            "operation_count": len(compiled.data),
        }

    def _optimize_circuit(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Transpile a bounded circuit and optionally apply a registered QPU's constraints."""
        try:
            circuit = CircuitIR.model_validate(arguments["circuit"])
        except (ValidationError, TypeError, KeyError) as exc:
            raise MCPProtocolError(-32602, "Invalid CircuitIR input.") from exc
        self._validate_circuit_size(circuit)
        if circuit.num_qubits > 100 or len(circuit.operations) > 5000:
            raise MCPProtocolError(-32602, "Circuit optimization is limited to 100 qubits and 5000 operations.")
        level = arguments.get("optimization_level", 2)
        if isinstance(level, bool) or not isinstance(level, int) or not 0 <= level <= 3:
            raise MCPProtocolError(-32602, "optimization_level must be an integer from 0 to 3.")
        serial = arguments.get("backend_serial")
        basis_gates: list[str] | None = None
        coupling_map: list[tuple[int, int]] | None = None
        if serial is not None:
            if not isinstance(serial, str) or not serial:
                raise MCPProtocolError(-32602, "backend_serial must be a non-empty string.")
            try:
                manifest = self.registry.get_by_serial(serial)
            except KeyError as exc:
                raise MCPProtocolError(-32602, "Unknown registered backend serial.") from exc
            if manifest.device_class.value != "QPU" or manifest.quantum_specs is None:
                raise MCPProtocolError(-32602, "Selected backend is not a QPU.")
            if circuit.num_qubits > manifest.quantum_specs.qubit_count:
                raise MCPProtocolError(-32602, "Circuit exceeds the selected QPU qubit capacity.")
            basis_gates = manifest.quantum_specs.basis_gates or None
            coupling_map = manifest.quantum_specs.coupling_map or None
        try:
            source = self.compiler.compile(circuit)
            qiskit_coupling = CouplingMap(coupling_map) if coupling_map else None
            optimized = transpile(
                source,
                basis_gates=basis_gates,
                coupling_map=qiskit_coupling,
                optimization_level=level,
            )
            qasm_source = qasm3.dumps(optimized)
        except (ValueError, TranspilerError) as exc:
            raise MCPProtocolError(-32602, f"Qiskit transpilation failed: {str(exc)[:300]}") from exc
        return {
            "openqasm3": qasm_source,
            "num_qubits": optimized.num_qubits,
            "num_clbits": optimized.num_clbits,
            "depth": optimized.depth(),
            "operation_count": len(optimized.data),
            "optimization_level": level,
            "backend_serial": serial,
        }

    def _simulate_circuit(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Run a small circuit locally with a bounded statevector memory footprint."""
        try:
            circuit = CircuitIR.model_validate(arguments["circuit"])
        except (ValidationError, TypeError, KeyError) as exc:
            raise MCPProtocolError(-32602, "Invalid CircuitIR input.") from exc
        self._validate_circuit_size(circuit)
        if circuit.num_qubits > 20:
            raise MCPProtocolError(-32602, "Local statevector simulation is limited to 20 qubits.")
        if len(circuit.operations) > 2048:
            raise MCPProtocolError(-32602, "Local statevector simulation is limited to 2048 operations.")
        shots = arguments.get("shots", 4096)
        if isinstance(shots, bool) or not isinstance(shots, int) or not 1 <= shots <= 100000:
            raise MCPProtocolError(-32602, "shots must be an integer from 1 to 100000.")
        measured = False
        for operation in circuit.operations:
            if operation.gate == "measure":
                measured = True
            elif measured:
                raise MCPProtocolError(
                    -32602,
                    "Statevector simulation supports terminal measurements only.",
                )
        try:
            compiled = self.compiler.compile(circuit)
            unmeasured = compiled.remove_final_measurements(inplace=False)
            state = Statevector.from_instruction(unmeasured)
            raw_counts = state.sample_counts(shots=shots)
            counts = {str(bitstring): int(count) for bitstring, count in raw_counts.items()}
        except ValueError as exc:
            raise MCPProtocolError(-32602, str(exc)) from exc
        return {
            "simulator": "qiskit-statevector",
            "qubits": circuit.num_qubits,
            "shots": shots,
            "depth": unmeasured.depth(),
            "counts": counts,
        }

    async def _execute_runtime_workload(
        self,
        manifest: Any,
        payload: dict[str, Any],
        completion: threading.Event,
    ) -> dict[str, Any]:
        """Signal only after the kernel/HAL cancellation cleanup has unwound."""
        try:
            if self.runtime is None:
                raise RuntimeError("Live runtime execution is not configured.")
            return await self.runtime.execute_workload(manifest, payload)
        finally:
            completion.set()

    def _submit_quantum_job(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Compile and queue a provider workload with durable job tracking."""
        if self.job_manager is None or self.runtime_loop is None:
            raise MCPProtocolError(-32002, "Persistent quantum job manager is not configured.")
        try:
            circuit = CircuitIR.model_validate(arguments["circuit"])
        except (ValidationError, TypeError, KeyError) as exc:
            raise MCPProtocolError(-32602, "Invalid CircuitIR input.") from exc
        self._validate_circuit_size(circuit)
        serial = arguments.get("backend_serial")
        if not isinstance(serial, str) or not serial:
            raise MCPProtocolError(-32602, "backend_serial must be a non-empty string.")
        try:
            manifest = self.registry.get_by_serial(serial)
        except KeyError as exc:
            raise MCPProtocolError(-32602, "Unknown registered backend serial.") from exc
        if manifest.device_class.value != "QPU" or manifest.quantum_specs is None:
            raise MCPProtocolError(-32602, "Selected backend is not a QPU.")
        shots = arguments.get("shots", 4096)
        if isinstance(shots, bool) or not isinstance(shots, int) or not 1 <= shots <= 100000:
            raise MCPProtocolError(-32602, "shots must be an integer from 1 to 100000.")
        cancellation_event = getattr(self._request_context, "cancel_event", None)
        if cancellation_event is not None and cancellation_event.is_set():
            raise MCPProtocolError(-32001, "Quantum job submission cancelled before enqueue.")
        try:
            compiled = self.compiler.compile(circuit, manifest.quantum_specs)
            qasm_source = qasm3.dumps(compiled)
            job_future = asyncio.run_coroutine_threadsafe(
                self.job_manager.submit(
                    manifest,
                    {"openqasm3": qasm_source, "shots": shots},
                    job_id=arguments.get("job_id"),
                ),
                self.runtime_loop,
            )
            job = job_future.result(timeout=10)
            if cancellation_event is not None and cancellation_event.is_set():
                asyncio.run_coroutine_threadsafe(
                    self.job_manager.cancel(job.job_id), self.runtime_loop
                ).result(timeout=15)
                raise MCPProtocolError(-32001, "Quantum job submission cancelled by MCP client.")
        except (ValueError, TypeError) as exc:
            raise MCPProtocolError(-32602, str(exc)) from exc
        except TimeoutError as exc:
            raise MCPProtocolError(-32000, "Quantum job submission timed out.") from exc
        return {
            "job_id": job.job_id,
            "status": job.status,
            "device_serial": job.device_serial,
            "created_at": job.created_at,
        }

    def _job_status(self, arguments: dict[str, Any]) -> dict[str, Any]:
        if self.job_manager is None or self.runtime_loop is None:
            raise MCPProtocolError(-32002, "Persistent quantum job manager is not configured.")
        job_id = arguments.get("job_id")
        if not isinstance(job_id, str) or not job_id.strip():
            raise MCPProtocolError(-32602, "job_id must be a non-empty string.")
        try:
            job = asyncio.run_coroutine_threadsafe(
                self.job_manager.status(job_id), self.runtime_loop
            ).result(timeout=5)
        except KeyError as exc:
            raise MCPProtocolError(-32602, "Unknown quantum job ID.") from exc
        return {
            "job_id": job.job_id,
            "device_serial": job.device_serial,
            "status": job.status,
            "created_at": job.created_at,
            "updated_at": job.updated_at,
            "result": job.result,
            "error": job.error,
        }

    def _job_cancel(self, arguments: dict[str, Any]) -> dict[str, Any]:
        if self.job_manager is None or self.runtime_loop is None:
            raise MCPProtocolError(-32002, "Persistent quantum job manager is not configured.")
        job_id = arguments.get("job_id")
        if not isinstance(job_id, str) or not job_id.strip():
            raise MCPProtocolError(-32602, "job_id must be a non-empty string.")
        try:
            job = asyncio.run_coroutine_threadsafe(
                self.job_manager.cancel(job_id), self.runtime_loop
            ).result(timeout=getattr(self.runtime, "execution_timeout_seconds", 120) + 15)
        except KeyError as exc:
            raise MCPProtocolError(-32602, "Unknown quantum job ID.") from exc
        return {
            "job_id": job.job_id,
            "status": job.status,
            "cancelled": job.status == "CANCELLED",
        }

    def _execute_circuit(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Compile and dispatch through the already-running kernel on its event loop."""
        if self.runtime is None or self.runtime_loop is None:
            raise MCPProtocolError(-32000, "Live runtime execution is not configured.")
        request_id = getattr(self._request_context, "request_id", None)
        cancel_event = getattr(self._request_context, "cancel_event", None)
        if cancel_event is not None and cancel_event.is_set():
            raise MCPProtocolError(-32001, "Quantum execution cancelled before submission.")
        try:
            circuit = CircuitIR.model_validate(arguments["circuit"])
        except (ValidationError, TypeError, KeyError) as exc:
            raise MCPProtocolError(-32602, "Invalid CircuitIR input.") from exc
        self._validate_circuit_size(circuit)
        serial = arguments.get("backend_serial")
        if not isinstance(serial, str) or not serial:
            raise MCPProtocolError(-32602, "backend_serial must be a non-empty string.")
        try:
            manifest = self.registry.get_by_serial(serial)
        except KeyError as exc:
            raise MCPProtocolError(-32602, "Unknown registered backend serial.") from exc
        if manifest.device_class.value != "QPU" or manifest.quantum_specs is None:
            raise MCPProtocolError(-32602, "Selected backend is not a QPU.")
        shots = arguments.get("shots", 4096)
        if isinstance(shots, bool) or not isinstance(shots, int) or not 1 <= shots <= 100000:
            raise MCPProtocolError(-32602, "shots must be an integer from 1 to 100000.")
        if circuit.num_qubits > manifest.quantum_specs.qubit_count:
            raise MCPProtocolError(-32602, "Circuit exceeds the selected QPU qubit capacity.")
        try:
            compiled = self.compiler.compile(circuit)
            qasm_source = qasm3.dumps(compiled)
        except ValueError as exc:
            raise MCPProtocolError(-32602, str(exc)) from exc
        completion = threading.Event()
        future = asyncio.run_coroutine_threadsafe(
            self._execute_runtime_workload(
                manifest, {"openqasm3": qasm_source, "shots": shots}, completion
            ),
            self.runtime_loop,
        )
        if request_key := (
            self._request_key(request_id) if request_id is not None else None
        ):
            with self._cancel_lock:
                self._active_futures[request_key] = future
                if cancel_event is not None and cancel_event.is_set():
                    future.cancel()
        try:
            result = future.result(timeout=self.runtime.execution_timeout_seconds + 5)
        except TimeoutError as exc:
            future.cancel()
            completion.wait(timeout=15)
            raise MCPProtocolError(-32001, "Quanta workload execution timed out.") from exc
        except CancelledError as exc:
            completion.wait(timeout=15)
            raise MCPProtocolError(-32001, "Quantum execution cancelled by MCP client.") from exc
        except Exception as exc:
            raise MCPProtocolError(-32000, f"Backend execution failed ({type(exc).__name__}).") from exc
        finally:
            if request_key is not None:
                with self._cancel_lock:
                    self._active_futures.pop(request_key, None)
        return result

    @staticmethod
    def _request_key(request_id: Any) -> str:
        return json.dumps(request_id, allow_nan=False, separators=(",", ":"))

    def handle(self, request: Any) -> dict[str, Any] | None:
        """Handle one JSON-RPC message; notifications intentionally return no response."""
        if not isinstance(request, dict) or request.get("jsonrpc") != "2.0":
            request_id = request.get("id") if isinstance(request, dict) else None
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32600, "message": "Invalid JSON-RPC request."},
            }
        method = request.get("method")
        if not isinstance(method, str):
            raise MCPProtocolError(-32600, "Request method must be a string.")
        has_id = "id" in request
        request_id = request.get("id")
        if has_id and not (
            request_id is None or isinstance(request_id, (str, int, float))
        ):
            raise MCPProtocolError(-32600, "Request id must be string, number, or null.")
        params = request.get("params", {})
        if not isinstance(params, dict):
            raise MCPProtocolError(-32600, "Request params must be an object.")

        cancel_event: threading.Event | None = None
        request_key: str | None = None
        if method == "tools/call" and has_id and request_id is not None:
            request_key = self._request_key(request_id)
            cancel_event = threading.Event()
            with self._cancel_lock:
                if request_key in self._active_cancel_events:
                    return {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "error": {"code": -32600, "message": "Request ID is already active."},
                    }
                self._active_cancel_events[request_key] = cancel_event
            self._request_context.request_id = request_id
            self._request_context.cancel_event = cancel_event

        try:
            result = self._dispatch(method, params)
            if not has_id:
                return None
            return {"jsonrpc": "2.0", "id": request_id, "result": result}
        except MCPProtocolError as exc:
            if not has_id:
                return None
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": exc.code, "message": exc.message},
            }
        except Exception as exc:  # noqa: BLE001 - protocol boundary must not leak internals
            if not has_id:
                return None
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32603, "message": f"Internal error: {type(exc).__name__}"},
            }
        finally:
            if request_key is not None:
                with self._cancel_lock:
                    self._active_cancel_events.pop(request_key, None)
                    self._active_futures.pop(request_key, None)
                for attribute in ("request_id", "cancel_event"):
                    if hasattr(self._request_context, attribute):
                        delattr(self._request_context, attribute)


    @staticmethod
    def _validate_json_schema(schema: dict[str, Any], value: Any, path: str = "arguments") -> None:
        """Validate the bounded JSON Schema subset used by advertised MCP tools."""
        expected = schema.get("type")
        if expected == "object":
            if not isinstance(value, dict):
                raise MCPProtocolError(-32602, f"{path} must be an object.")
            properties = schema.get("properties", {})
            required = schema.get("required", [])
            missing = set(required) - set(value)
            if missing:
                raise MCPProtocolError(-32602, f"{path} is missing required fields.")
            if schema.get("additionalProperties") is False and set(value) - set(properties):
                raise MCPProtocolError(-32602, f"{path} contains unsupported fields.")
            for key, item in value.items():
                if key in properties:
                    QuantaMCPServer._validate_json_schema(properties[key], item, f"{path}.{key}")
            return
        if expected == "array":
            if not isinstance(value, list):
                raise MCPProtocolError(-32602, f"{path} must be an array.")
            if len(value) < schema.get("minItems", 0) or len(value) > schema.get("maxItems", 100000):
                raise MCPProtocolError(-32602, f"{path} has invalid item count.")
            item_schema = schema.get("items")
            if isinstance(item_schema, dict):
                for index, item in enumerate(value):
                    QuantaMCPServer._validate_json_schema(item_schema, item, f"{path}[{index}]")
            return
        if expected == "string":
            if not isinstance(value, str):
                raise MCPProtocolError(-32602, f"{path} must be a string.")
            if len(value) < schema.get("minLength", 0) or len(value) > schema.get("maxLength", 1_000_000):
                raise MCPProtocolError(-32602, f"{path} has invalid string length.")
        elif expected == "integer":
            if isinstance(value, bool) or not isinstance(value, int):
                raise MCPProtocolError(-32602, f"{path} must be an integer.")
        elif expected == "number":
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise MCPProtocolError(-32602, f"{path} must be a finite number.")
        elif expected == "boolean" and not isinstance(value, bool):
            raise MCPProtocolError(-32602, f"{path} must be a boolean.")
        if "enum" in schema and value not in schema["enum"]:
            raise MCPProtocolError(-32602, f"{path} is not an allowed value.")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if "minimum" in schema and value < schema["minimum"]:
                raise MCPProtocolError(-32602, f"{path} is below its minimum.")
            if "maximum" in schema and value > schema["maximum"]:
                raise MCPProtocolError(-32602, f"{path} exceeds its maximum.")

    def _dispatch(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "initialize":
            protocol_version = params.get("protocolVersion")
            capabilities = params.get("capabilities")
            client_info = params.get("clientInfo")
            if (
                not isinstance(protocol_version, str)
                or not protocol_version
                or not isinstance(capabilities, dict)
                or not isinstance(client_info, dict)
                or not isinstance(client_info.get("name"), str)
                or not client_info["name"].strip()
                or not isinstance(client_info.get("version"), str)
                or not client_info["version"].strip()
            ):
                raise MCPProtocolError(
                    -32602,
                    "initialize requires protocolVersion, capabilities, and clientInfo name/version.",
                )
            self._initialized = True
            negotiated = (
                protocol_version
                if protocol_version in SUPPORTED_MCP_PROTOCOLS
                else MCP_PROTOCOL_VERSION
            )
            return {
                "protocolVersion": negotiated,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "quanta-os", "version": "0.1.0"},
            }
        if method == "notifications/cancelled":
            cancelled_id = params.get("requestId")
            if cancelled_id is not None and isinstance(cancelled_id, (str, int, float)):
                key = self._request_key(cancelled_id)
                with self._cancel_lock:
                    event = self._active_cancel_events.get(key)
                    future = self._active_futures.get(key)
                if event is not None:
                    event.set()
                if future is not None:
                    future.cancel()
            return {}
        if method == "notifications/initialized":
            return {}
        if method == "ping":
            return {}
        if method == "tools/list":
            if not self._initialized:
                raise MCPProtocolError(-32002, "MCP initialize handshake required.")
            return {"tools": [definition for definition, _ in self._tools.values()]}
        if method == "tools/call":
            if not self._initialized:
                raise MCPProtocolError(-32002, "MCP initialize handshake required.")
            name = params.get("name")
            arguments = params.get("arguments", {})
            if not isinstance(name, str) or name not in self._tools:
                raise MCPProtocolError(-32602, "Unknown tool name.")
            if not isinstance(arguments, dict):
                raise MCPProtocolError(-32602, "Tool arguments must be an object.")
            allowed_by_tool = {
                "quanta.agent.run": {"prompt", "task_id", "include_memory", "temperature", "max_tokens", "allow_hardware_execution"},
                "quanta.llm.chat": {"messages", "temperature", "max_tokens"},
                "quanta.hardware.list": set(),
                "quanta.runtime.health": set(),
                "quanta.quantum.compile": {"circuit", "backend_serial"},
                "quanta.quantum.optimize": {"circuit", "backend_serial", "optimization_level"},
                "quanta.quantum.simulate": {"circuit", "shots"},
                "quanta.quantum.submit": {"circuit", "backend_serial", "shots", "job_id"},
                "quanta.job.status": {"job_id"},
                "quanta.job.cancel": {"job_id"},
                "quanta.quantum.execute": {"circuit", "backend_serial", "shots"},
            }
            if set(arguments) - allowed_by_tool[name]:
                raise MCPProtocolError(-32602, "Tool arguments contain unsupported fields.")
            self._validate_json_schema(self._tools[name][0]["inputSchema"], arguments)
            if name in {
                "quanta.quantum.compile",
                "quanta.quantum.optimize",
                "quanta.quantum.simulate",
                "quanta.quantum.submit",
                "quanta.quantum.execute",
            }:
                circuit_payload = arguments.get("circuit")
                if isinstance(circuit_payload, dict):
                    qubit_count = circuit_payload.get("num_qubits")
                    operations = circuit_payload.get("operations")
                    if (
                        isinstance(qubit_count, int)
                        and not isinstance(qubit_count, bool)
                        and qubit_count > 4096
                    ) or (isinstance(operations, list) and len(operations) > 20_000):
                        raise MCPProtocolError(
                            -32602,
                            "MCP circuits are limited to 4096 qubits and 20000 operations.",
                        )
            try:
                output = self._tools[name][1](arguments)
            except MCPProtocolError as exc:
                return {"content": [{"type": "text", "text": exc.message}], "isError": True}
            return {
                "content": [{"type": "text", "text": json.dumps(output, separators=(",", ":"))}],
                "structuredContent": output,
            }
        if method.startswith("notifications/"):
            return {}
        raise MCPProtocolError(-32601, f"Method not found: {method}")

    @staticmethod
    def _reject_nonfinite_json(value: str) -> None:
        raise ValueError(f"Invalid JSON numeric constant: {value}")

    def _write_response(
        self, response: dict[str, Any] | None, sink: Any, output_lock: Any
    ) -> None:
        if response is None:
            return
        try:
            encoded = json.dumps(
                response, allow_nan=False, separators=(",", ":")
            ).encode("utf-8")
        except (TypeError, ValueError):
            encoded = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32603, "message": "Response is not valid JSON."},
                },
                separators=(",", ":"),
            ).encode("utf-8")
        if len(encoded) > MAX_RESPONSE_BYTES:
            encoded = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32603, "message": "Response exceeds 5 MiB limit."},
                },
                separators=(",", ":"),
            ).encode("utf-8")
        with output_lock:
            try:
                sink.write(encoded + b"\n")
                sink.flush()
            except BrokenPipeError:
                return

    def _handle_async_request(
        self, request: dict[str, Any], sink: Any, output_lock: Any,
        capacity: threading.BoundedSemaphore,
    ) -> None:
        try:
            response = self.handle(request)
            self._write_response(response, sink, output_lock)
        except MCPProtocolError as exc:
            self._write_response(
                {
                    "jsonrpc": "2.0",
                    "id": request.get("id"),
                    "error": {"code": exc.code, "message": exc.message},
                },
                sink,
                output_lock,
            )
        except Exception as exc:  # noqa: BLE001 - protocol boundary must not leak internals
            self._write_response(
                {
                    "jsonrpc": "2.0",
                    "id": request.get("id"),
                    "error": {"code": -32603, "message": f"Internal error: {type(exc).__name__}"},
                },
                sink,
                output_lock,
            )
        finally:
            capacity.release()

    def serve_stdio(self, input_stream: Any = None, output_stream: Any = None) -> None:
        """Read bounded JSON-RPC lines; dispatch tool calls concurrently for cancellation."""
        source = input_stream or sys.stdin.buffer
        sink = output_stream or sys.stdout.buffer
        output_lock = threading.Lock()
        capacity = threading.BoundedSemaphore(8)
        executor = ThreadPoolExecutor(max_workers=8, thread_name_prefix="quanta-mcp")
        try:
            while True:
                line = source.readline(MAX_MESSAGE_BYTES + 1)
                if not line:
                    break
                oversized = len(line) > MAX_MESSAGE_BYTES
                while not line.endswith(b"\n") and len(line) > 0:
                    chunk = source.readline(MAX_MESSAGE_BYTES + 1)
                    if not chunk:
                        break
                    if len(chunk) > MAX_MESSAGE_BYTES:
                        oversized = True
                    line = chunk
                response: dict[str, Any] | None
                if oversized:
                    response = {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32700, "message": "Message exceeds 1 MiB limit."},
                    }
                else:
                    try:
                        request = json.loads(line, parse_constant=self._reject_nonfinite_json)
                        if (
                            isinstance(request, dict)
                            and request.get("method") == "tools/call"
                            and "id" in request
                        ):
                            if not capacity.acquire(blocking=False):
                                response = {
                                    "jsonrpc": "2.0",
                                    "id": request.get("id"),
                                    "error": {"code": -32000, "message": "Too many concurrent MCP tool calls."},
                                }
                            else:
                                executor.submit(
                                    self._handle_async_request, request, sink, output_lock, capacity
                                )
                                response = None
                        else:
                            response = self.handle(request)
                    except (json.JSONDecodeError, UnicodeDecodeError, ValueError, RecursionError):
                        response = {
                            "jsonrpc": "2.0",
                            "id": None,
                            "error": {"code": -32700, "message": "Parse error."},
                        }
                    except MCPProtocolError as exc:
                        response = {
                            "jsonrpc": "2.0",
                            "id": None,
                            "error": {"code": exc.code, "message": exc.message},
                        }
                self._write_response(response, sink, output_lock)
        finally:
            with self._cancel_lock:
                for event in self._active_cancel_events.values():
                    event.set()
                for future in self._active_futures.values():
                    future.cancel()
            executor.shutdown(wait=True)



def main() -> None:
    """Discover configured providers, then serve MCP over stdio."""
    from quanta.agents.memory.fabric import QuantaMemoryFabric
    from quanta.agents.runtime import QuantaAgentRuntime
    from quanta.core.jobs import QuantaJobManager
    from quanta.core.runtime import QuantaKernelRuntime
    from quanta.hal.base import QuantaHardwareDriver
    from quanta.hal.drivers.ibm_quantum import IBMQuantumQPUDriver
    from quanta.hal.drivers.remote_worker import RemoteComputeNodeDriver
    from quanta.llm.gateway import LLMGateway

    secret_hex = os.getenv("QUANTA_KERNEL_SECRET")
    if not secret_hex:
        raise SystemExit("QUANTA_KERNEL_SECRET is required for quanta-mcp.")
    try:
        secret = bytes.fromhex(secret_hex)
    except ValueError as exc:
        raise SystemExit("QUANTA_KERNEL_SECRET must be hexadecimal.") from exc
    if len(secret) < 16:
        raise SystemExit("QUANTA_KERNEL_SECRET must decode to at least 16 bytes.")

    registry = QuantaHardwareRegistry(kernel_secret=secret)
    drivers: list[QuantaHardwareDriver] = []
    if os.getenv("IBM_QUANTUM_TOKEN"):
        drivers.append(IBMQuantumQPUDriver())
    remote_config = os.getenv("QUANTA_REMOTE_WORKERS")
    if remote_config:
        try:
            endpoints = json.loads(remote_config)
        except json.JSONDecodeError as exc:
            raise SystemExit("QUANTA_REMOTE_WORKERS must be a JSON array.") from exc
        if not isinstance(endpoints, list) or any(not isinstance(item, dict) for item in endpoints):
            raise SystemExit("QUANTA_REMOTE_WORKERS must be a JSON array of endpoint objects.")
        drivers.append(RemoteComputeNodeDriver(endpoints))

    runtime = QuantaKernelRuntime(registry=registry, drivers=drivers)
    job_manager = QuantaJobManager(
        runtime, database_path=os.getenv("QUANTA_JOB_DB") or None
    )
    agent_serial = os.getenv("QUANTA_AGENT_SERIAL") or "QVM-MCP"
    memory = QuantaMemoryFabric(
        qvm_serial=agent_serial,
        database_path=os.getenv("QUANTA_MEMORY_DB") or None,
        encryption_key=os.getenv("QUANTA_MEMORY_KEY") or None,
    )
    gateway = LLMGateway()
    agent_runtime = QuantaAgentRuntime(agent_serial, gateway, memory)

    async def run_server() -> None:
        await runtime.start(discover_hardware=True)
        server = QuantaMCPServer(
            registry,
            runtime=runtime,
            runtime_loop=asyncio.get_running_loop(),
            llm_gateway=gateway,
            agent_runtime=agent_runtime,
            job_manager=job_manager,
        )
        try:
            await asyncio.to_thread(server.serve_stdio)
        finally:
            await job_manager.shutdown()
            await runtime.stop()

    asyncio.run(run_server())


if __name__ == "__main__":
    main()
