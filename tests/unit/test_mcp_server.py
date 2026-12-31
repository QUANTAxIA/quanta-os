"""Tests for Quanta MCP JSON-RPC protocol and tool behavior."""

import asyncio
import io
import json
import threading
from typing import Any

import httpx

from quanta.agents.memory.fabric import QuantaMemoryFabric
from quanta.agents.runtime import QuantaAgentRuntime
from quanta.core.jobs import QuantaJobManager
from quanta.core.registry import DeviceClass, QuantaHardwareRegistry, QuantumSpecs
from quanta.core.runtime import QuantaKernelRuntime
from quanta.hal.base import QuantaHardwareDriver
from quanta.interfaces.mcp import QuantaMCPServer
from quanta.llm.gateway import LLMGateway, ProviderConfig


def server() -> QuantaMCPServer:
    return QuantaMCPServer(QuantaHardwareRegistry(kernel_secret=b"mcp-test-secret-0123456789"))


def request(method: str, params: dict | None = None, request_id: int = 1) -> dict:
    if params is None and method == "initialize":
        params = {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "quanta-tests", "version": "0.1.0"},
        }
    return {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}}


def test_initialize_and_tools_list() -> None:
    instance = server()
    init = instance.handle(request("initialize"))
    assert init is not None
    assert init["result"]["serverInfo"]["name"] == "quanta-os"
    tools = instance.handle(request("tools/list"))
    assert tools is not None
    assert {tool["name"] for tool in tools["result"]["tools"]} == {
        "quanta.agent.run",
        "quanta.llm.chat",
        "quanta.hardware.list",
        "quanta.runtime.health",
        "quanta.quantum.compile",
        "quanta.quantum.optimize",
        "quanta.quantum.simulate",
        "quanta.quantum.submit",
        "quanta.job.status",
        "quanta.job.cancel",
        "quanta.quantum.execute",
    }


def test_tools_call_requires_initialize_and_compile_returns_qasm() -> None:
    instance = server()
    args = {
        "name": "quanta.quantum.compile",
        "arguments": {
            "circuit": {
                "num_qubits": 1,
                "operations": [{"gate": "h", "qubits": [0]}, {"gate": "measure", "qubits": [0]}],
            }
        },
    }
    blocked = instance.handle(request("tools/call", args))
    assert blocked is not None
    assert blocked["error"]["code"] == -32002

    instance.handle(request("initialize"))
    result = instance.handle(request("tools/call", args))
    assert result is not None
    payload = result["result"]["structuredContent"]
    assert "OPENQASM 3" in payload["qasm3"]
    assert payload["num_qubits"] == 1


def test_tool_errors_are_structured_and_do_not_leak() -> None:
    instance = server()
    instance.handle(request("initialize"))
    result = instance.handle(
        request("tools/call", {"name": "quanta.quantum.compile", "arguments": {"circuit": {}}})
    )
    assert result is not None
    assert result["result"]["isError"] is True
    assert "Invalid CircuitIR" in result["result"]["content"][0]["text"]


def test_stdio_handles_jsonrpc_and_notifications() -> None:
    instance = server()
    messages = b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"test","version":"1"}}}\n{"jsonrpc":"2.0","method":"notifications/initialized"}\n{"jsonrpc":"2.0","id":2,"method":"ping"}\n'
    output = io.BytesIO()
    instance.serve_stdio(io.BytesIO(messages), output)
    replies = [json.loads(line) for line in output.getvalue().splitlines()]
    assert [reply["id"] for reply in replies] == [1, 2]
    assert replies[1]["result"] == {}


def test_rejects_unknown_method_and_malformed_request() -> None:
    instance = server()
    unknown = instance.handle(request("missing"))
    assert unknown is not None
    assert unknown["error"]["code"] == -32601
    malformed = instance.handle({"method": "ping"})
    assert malformed is not None
    assert malformed["error"]["code"] == -32600


class TestQPUDriver(QuantaHardwareDriver):
    driver_id = "test-qpu-driver"

    async def discover_and_register(self, registry: QuantaHardwareRegistry) -> list:
        return []

    async def execute_workload(self, manifest: Any, payload: dict[str, Any]) -> dict[str, Any]:
        assert payload["shots"] == 32
        assert "OPENQASM 3" in payload["openqasm3"]
        assert "cx" in payload["openqasm3"]
        return {"job_id": "fake-job", "counts": {"0": 16, "1": 16}}

    async def health_probe(self, manifest: Any) -> dict[str, Any]:
        return {"healthy": True}


def test_live_execute_tool_compiles_and_dispatches_through_kernel_and_hal() -> None:
    registry = QuantaHardwareRegistry(kernel_secret=b"mcp-test-secret-0123456789")
    driver = TestQPUDriver()
    manifest = registry.register_device(
        device_class=DeviceClass.QPU,
        architecture_code="SC",
        generation=1,
        region="test",
        cluster="unit",
        provider_fingerprint="test-qpu",
        internal_driver_id=driver.driver_id,
        internal_endpoint_ref="test-backend",
        quantum_specs=QuantumSpecs(architecture="SC", qubit_count=2, basis_gates=["h"]),
    )
    runtime = QuantaKernelRuntime(registry=registry, drivers=[driver])
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    try:
        asyncio.run_coroutine_threadsafe(runtime.start(discover_hardware=False), loop).result(timeout=3)
        instance = QuantaMCPServer(registry, runtime=runtime, runtime_loop=loop)
        health = instance._runtime_health({})
        assert health["state"] == "RUNNING"
        assert health["hardware_status"] == "ONLINE"
        assert health["hardware"][manifest.serial_number]["status"] == "ONLINE"
        result = instance._execute_circuit(
            {
                "circuit": {
                    "num_qubits": 2,
                    "operations": [
                        {"gate": "h", "qubits": [0]},
                        {"gate": "cx", "qubits": [0, 1]},
                        {"gate": "measure", "qubits": [0]},
                        {"gate": "measure", "qubits": [1]},
                    ],
                },
                "backend_serial": manifest.serial_number,
                "shots": 32,
            }
        )
        assert result["job_id"] == "fake-job"
        assert result["counts"] == {"0": 16, "1": 16}
    finally:
        asyncio.run_coroutine_threadsafe(runtime.stop(), loop).result(timeout=3)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=2)
        loop.close()


def test_stdio_bounds_oversized_line_and_continues_to_next_request() -> None:
    instance = server()
    messages = b"x" * (1_048_577) + b"\n" + b'{"jsonrpc":"2.0","id":2,"method":"ping"}\n'
    output = io.BytesIO()
    instance.serve_stdio(io.BytesIO(messages), output)
    replies = [json.loads(line) for line in output.getvalue().splitlines()]
    assert replies[0]["error"]["code"] == -32700
    assert replies[1] == {"jsonrpc": "2.0", "id": 2, "result": {}}


def test_stdio_rejects_nonstandard_nonfinite_json() -> None:
    instance = server()
    output = io.BytesIO()
    instance.serve_stdio(io.BytesIO(b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{"n":NaN}}\n'), output)
    reply = json.loads(output.getvalue())
    assert reply["error"]["code"] == -32700


def test_mcp_llm_chat_uses_configured_gateway_without_live_provider() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "model response"}}]},
        )

    gateway = LLMGateway(
        [ProviderConfig("test-provider", "https://llm.example/v1", "test-model", "test-key")],
        transport=httpx.MockTransport(handler),
    )
    instance = QuantaMCPServer(server().registry, llm_gateway=gateway)
    instance.handle(request("initialize"))
    result = instance.handle(
        request(
            "tools/call",
            {
                "name": "quanta.llm.chat",
                "arguments": {"messages": [{"role": "user", "content": "hello"}]},
            },
        )
    )
    assert result is not None
    output = result["result"]["structuredContent"]
    assert output == {
        "content": "model response",
        "provider": "test-provider",
        "model": "test-model",
        "attempts": 1,
    }


def test_mcp_llm_chat_reports_missing_provider_without_secrets() -> None:
    instance = QuantaMCPServer(server().registry, llm_gateway=LLMGateway([]))
    instance.handle(request("initialize"))
    result = instance.handle(
        request(
            "tools/call",
            {
                "name": "quanta.llm.chat",
                "arguments": {"messages": [{"role": "user", "content": "hello"}]},
            },
        )
    )
    assert result is not None
    assert result["result"]["isError"] is True
    assert "No configured LLM provider" in result["result"]["content"][0]["text"]


def test_stdio_caps_oversized_json_response() -> None:
    instance = server()
    instance.handle = lambda request: {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {"data": "x" * 5_000_001},
    }
    output = io.BytesIO()
    instance.serve_stdio(io.BytesIO(b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n'), output)
    reply = json.loads(output.getvalue())
    assert reply["error"]["code"] == -32603
    assert "5 MiB limit" in reply["error"]["message"]


def test_mcp_initialize_rejects_missing_client_metadata() -> None:
    instance = server()
    result = instance.handle(request("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}}))
    assert result is not None
    assert result["error"]["code"] == -32602
    assert instance._initialized is False


def test_mcp_tools_list_requires_initialize() -> None:
    result = server().handle(request("tools/list"))
    assert result is not None
    assert result["error"]["code"] == -32002


def test_mcp_initialize_negotiates_supported_older_protocol() -> None:
    instance = server()
    result = instance.handle(
        request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "older-client", "version": "1.0"},
            },
        )
    )
    assert result is not None
    assert result["result"]["protocolVersion"] == "2024-11-05"


def test_initialized_notification_cannot_bypass_handshake() -> None:
    instance = server()
    notification = instance.handle(
        {"jsonrpc": "2.0", "method": "notifications/initialized"}
    )
    assert notification is None
    tools = instance.handle(request("tools/list"))
    assert tools is not None
    assert tools["error"]["code"] == -32002


def test_mcp_cancellation_notification_cancels_live_hal_workload() -> None:
    started = threading.Event()
    cancelled = threading.Event()

    class CancellableQPUDriver(TestQPUDriver):
        async def execute_workload(self, manifest: Any, payload: dict[str, Any]) -> dict[str, Any]:
            started.set()
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return {}

    registry = QuantaHardwareRegistry(kernel_secret=b"mcp-test-secret-0123456789")
    driver = CancellableQPUDriver()
    manifest = registry.register_device(
        device_class=DeviceClass.QPU,
        architecture_code="SC",
        generation=1,
        region="test",
        cluster="cancel",
        provider_fingerprint="cancel-qpu",
        internal_driver_id=driver.driver_id,
        internal_endpoint_ref="cancel-backend",
        quantum_specs=QuantumSpecs(architecture="SC", qubit_count=1, basis_gates=["h"]),
    )
    runtime = QuantaKernelRuntime(registry=registry, drivers=[driver])
    loop = asyncio.new_event_loop()
    loop_thread = threading.Thread(target=loop.run_forever, daemon=True)
    loop_thread.start()
    result_holder: dict[str, Any] = {}
    instance = QuantaMCPServer(registry, runtime=runtime, runtime_loop=loop)
    try:
        asyncio.run_coroutine_threadsafe(runtime.start(discover_hardware=False), loop).result(timeout=3)
        instance.handle(request("initialize"))

        def call_tool() -> None:
            result_holder["response"] = instance.handle(
                request(
                    "tools/call",
                    {
                        "name": "quanta.quantum.execute",
                        "arguments": {
                            "circuit": {
                                "num_qubits": 1,
                                "operations": [
                                    {"gate": "h", "qubits": [0]},
                                    {"gate": "measure", "qubits": [0]},
                                ],
                            },
                            "backend_serial": manifest.serial_number,
                            "shots": 16,
                        },
                    },
                    request_id=77,
                )
            )

        tool_thread = threading.Thread(target=call_tool)
        tool_thread.start()
        assert started.wait(timeout=3)
        notification = instance.handle(
            {
                "jsonrpc": "2.0",
                "method": "notifications/cancelled",
                "params": {"requestId": 77, "reason": "client stopped waiting"},
            }
        )
        assert notification is None
        assert cancelled.wait(timeout=3)
        tool_thread.join(timeout=3)
        response = result_holder["response"]
        assert response["result"]["isError"] is True
        assert "cancelled by MCP client" in response["result"]["content"][0]["text"]
    finally:
        asyncio.run_coroutine_threadsafe(runtime.stop(), loop).result(timeout=3)
        loop.call_soon_threadsafe(loop.stop)
        loop_thread.join(timeout=2)
        loop.close()


def test_stdio_can_read_cancellation_while_tool_call_is_running() -> None:
    started = threading.Event()
    cancelled = threading.Event()

    class CancellableQPUDriver(TestQPUDriver):
        async def execute_workload(self, manifest: Any, payload: dict[str, Any]) -> dict[str, Any]:
            started.set()
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return {}

    registry = QuantaHardwareRegistry(kernel_secret=b"mcp-test-secret-0123456789")
    driver = CancellableQPUDriver()
    manifest = registry.register_device(
        device_class=DeviceClass.QPU,
        architecture_code="SC",
        generation=1,
        region="test",
        cluster="stdio-cancel",
        provider_fingerprint="stdio-cancel-qpu",
        internal_driver_id=driver.driver_id,
        internal_endpoint_ref="stdio-cancel-backend",
        quantum_specs=QuantumSpecs(architecture="SC", qubit_count=1, basis_gates=["h"]),
    )
    runtime = QuantaKernelRuntime(registry=registry, drivers=[driver])
    loop = asyncio.new_event_loop()
    loop_thread = threading.Thread(target=loop.run_forever, daemon=True)
    loop_thread.start()
    instance = QuantaMCPServer(registry, runtime=runtime, runtime_loop=loop)
    initialize = json.dumps(request("initialize")).encode() + b"\n"
    tool_call = json.dumps(
        request(
            "tools/call",
            {
                "name": "quanta.quantum.execute",
                "arguments": {
                    "circuit": {
                        "num_qubits": 1,
                        "operations": [
                            {"gate": "h", "qubits": [0]},
                            {"gate": "measure", "qubits": [0]},
                        ],
                    },
                    "backend_serial": manifest.serial_number,
                    "shots": 16,
                },
            },
            request_id=88,
        )
    ).encode() + b"\n"
    cancellation = json.dumps(
        {
            "jsonrpc": "2.0",
            "method": "notifications/cancelled",
            "params": {"requestId": 88, "reason": "test cancellation"},
        }
    ).encode() + b"\n"

    class BlockingInput:
        def __init__(self) -> None:
            self._lines = [initialize, tool_call]
            self._sent_cancel = False

        def readline(self, size: int = -1) -> bytes:
            if self._lines:
                line = self._lines.pop(0)
                return line[:size] if size > 0 else line
            if not self._sent_cancel:
                assert started.wait(timeout=3)
                self._sent_cancel = True
                return cancellation[:size] if size > 0 else cancellation
            return b""

    try:
        asyncio.run_coroutine_threadsafe(runtime.start(discover_hardware=False), loop).result(timeout=3)
        output = io.BytesIO()
        instance.serve_stdio(BlockingInput(), output)
        assert cancelled.is_set()
        replies = [json.loads(line) for line in output.getvalue().splitlines()]
        tool_reply = next(reply for reply in replies if reply.get("id") == 88)
        assert tool_reply["result"]["isError"] is True
    finally:
        asyncio.run_coroutine_threadsafe(runtime.stop(), loop).result(timeout=3)
        loop.call_soon_threadsafe(loop.stop)
        loop_thread.join(timeout=2)
        loop.close()


def test_mcp_statevector_simulates_bell_circuit_locally() -> None:
    instance = server()
    instance.handle(request("initialize"))
    result = instance.handle(
        request(
            "tools/call",
            {
                "name": "quanta.quantum.simulate",
                "arguments": {
                    "circuit": {
                        "num_qubits": 2,
                        "operations": [
                            {"gate": "h", "qubits": [0]},
                            {"gate": "cx", "qubits": [0, 1]},
                            {"gate": "measure", "qubits": [0]},
                            {"gate": "measure", "qubits": [1]},
                        ],
                    },
                    "shots": 512,
                },
            },
        )
    )
    assert result is not None
    output = result["result"]["structuredContent"]
    assert output["simulator"] == "qiskit-statevector"
    assert output["qubits"] == 2
    assert output["shots"] == 512
    assert set(output["counts"]) <= {"00", "11"}
    assert sum(output["counts"].values()) == 512


def test_statevector_rejects_large_and_mid_circuit_measurement() -> None:
    instance = server()
    instance.handle(request("initialize"))
    large = instance.handle(
        request(
            "tools/call",
            {
                "name": "quanta.quantum.simulate",
                "arguments": {"circuit": {"num_qubits": 21, "operations": []}},
            },
        )
    )
    assert large is not None
    assert large["result"]["isError"] is True
    assert "20 qubits" in large["result"]["content"][0]["text"]

    large_operations = instance.handle(
        request(
            "tools/call",
            {
                "name": "quanta.quantum.simulate",
                "arguments": {
                    "circuit": {
                        "num_qubits": 1,
                        "operations": [{"gate": "x", "qubits": [0]}] * 2049,
                    }
                },
            },
        )
    )
    assert large_operations is not None
    assert large_operations["result"]["isError"] is True
    assert "2048 operations" in large_operations["result"]["content"][0]["text"]

    mid_measure = instance.handle(
        request(
            "tools/call",
            {
                "name": "quanta.quantum.simulate",
                "arguments": {
                    "circuit": {
                        "num_qubits": 1,
                        "operations": [
                            {"gate": "measure", "qubits": [0]},
                            {"gate": "x", "qubits": [0]},
                        ],
                    }
                },
            },
        )
    )
    assert mid_measure is not None
    assert mid_measure["result"]["isError"] is True
    assert "terminal measurements" in mid_measure["result"]["content"][0]["text"]


def test_mcp_qiskit_optimizer_returns_openqasm_and_metrics() -> None:
    instance = server()
    instance.handle(request("initialize"))
    result = instance.handle(
        request(
            "tools/call",
            {
                "name": "quanta.quantum.optimize",
                "arguments": {
                    "circuit": {
                        "num_qubits": 2,
                        "operations": [
                            {"gate": "h", "qubits": [0]},
                            {"gate": "cx", "qubits": [0, 1]},
                            {"gate": "measure", "qubits": [0]},
                            {"gate": "measure", "qubits": [1]},
                        ],
                    },
                    "optimization_level": 3,
                },
            },
        )
    )
    assert result is not None
    output = result["result"]["structuredContent"]
    assert "OPENQASM 3" in output["openqasm3"]
    assert output["num_qubits"] == 2
    assert output["optimization_level"] == 3
    assert output["operation_count"] > 0


def test_mcp_optimizer_applies_registered_qpu_constraints() -> None:
    registry = QuantaHardwareRegistry(kernel_secret=b"mcp-test-secret-0123456789")
    manifest = registry.register_device(
        device_class=DeviceClass.QPU,
        architecture_code="SC",
        generation=1,
        region="test",
        cluster="optimize",
        provider_fingerprint="opt-qpu",
        internal_driver_id="opt-driver",
        internal_endpoint_ref="opt-backend",
        quantum_specs=QuantumSpecs(
            architecture="SC",
            qubit_count=2,
            basis_gates=["h", "cx"],
            coupling_map=[(0, 1)],
        ),
    )
    instance = QuantaMCPServer(registry)
    instance.handle(request("initialize"))
    result = instance.handle(
        request(
            "tools/call",
            {
                "name": "quanta.quantum.optimize",
                "arguments": {
                    "circuit": {
                        "num_qubits": 2,
                        "operations": [
                            {"gate": "h", "qubits": [0]},
                            {"gate": "cx", "qubits": [0, 1]},
                            {"gate": "measure", "qubits": [0]},
                            {"gate": "measure", "qubits": [1]},
                        ],
                    },
                    "backend_serial": manifest.serial_number,
                },
            },
        )
    )
    assert result is not None
    assert "structuredContent" in result["result"], result["result"]
    assert result["result"]["structuredContent"]["backend_serial"] == manifest.serial_number


def test_mcp_agent_run_executes_llm_and_persists_episode() -> None:
    gateway = LLMGateway(
        [ProviderConfig("agent-provider", "https://llm.example/v1", "agent-model", "key")],
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200, json={"choices": [{"message": {"content": "agent task output"}}]}
            )
        ),
    )
    memory = QuantaMemoryFabric(qvm_serial="QVM-AGENT-MCP")
    runner = QuantaAgentRuntime("AGENT-MCP", gateway, memory)
    instance = QuantaMCPServer(server().registry, llm_gateway=gateway, agent_runtime=runner)
    instance.handle(request("initialize"))
    result = instance.handle(
        request(
            "tools/call",
            {
                "name": "quanta.agent.run",
                "arguments": {"prompt": "analyze a network", "task_id": "mcp-agent-1"},
            },
        )
    )
    assert result is not None
    output = result["result"]["structuredContent"]
    assert output["response"] == "agent task output"
    assert output["task_id"] == "mcp-agent-1"
    assert output["memory_recorded"] is True
    assert memory.has_episode("mcp-agent-1")


def test_mcp_agent_run_requires_configured_provider() -> None:
    runner = QuantaAgentRuntime("AGENT-MCP", LLMGateway([]), QuantaMemoryFabric("QVM-AGENT-MCP"))
    instance = QuantaMCPServer(server().registry, agent_runtime=runner)
    instance.handle(request("initialize"))
    result = instance.handle(
        request(
            "tools/call",
            {"name": "quanta.agent.run", "arguments": {"prompt": "task"}},
        )
    )
    assert result is not None
    assert result["result"]["isError"] is True
    assert "No configured LLM provider" in result["result"]["content"][0]["text"]


def test_mcp_cancellation_stops_llm_failover_and_prevents_response_delivery() -> None:
    started = threading.Event()
    release = threading.Event()

    def handler(request: httpx.Request) -> httpx.Response:
        started.set()
        assert release.wait(timeout=3)
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "cancelled output"}}]}
        )

    gateway = LLMGateway(
        [ProviderConfig("test", "https://llm.example/v1", "model", "key")],
        transport=httpx.MockTransport(handler),
    )
    instance = QuantaMCPServer(server().registry, llm_gateway=gateway)
    instance.handle(request("initialize"))
    result_holder: dict[str, Any] = {}

    def call_tool() -> None:
        result_holder["response"] = instance.handle(
            request(
                "tools/call",
                {
                    "name": "quanta.llm.chat",
                    "arguments": {"messages": [{"role": "user", "content": "cancel me"}]},
                },
                request_id=99,
            )
        )

    tool_thread = threading.Thread(target=call_tool)
    tool_thread.start()
    assert started.wait(timeout=3)
    instance.handle(
        {
            "jsonrpc": "2.0",
            "method": "notifications/cancelled",
            "params": {"requestId": 99},
        }
    )
    release.set()
    tool_thread.join(timeout=3)
    response = result_holder["response"]
    assert response["result"]["isError"] is True
    assert "cancelled by MCP client" in response["result"]["content"][0]["text"]


def test_mcp_quantum_submit_and_job_status_are_persistent() -> None:
    registry = QuantaHardwareRegistry(kernel_secret=b"mcp-test-secret-0123456789")
    driver = TestQPUDriver()
    manifest = registry.register_device(
        device_class=DeviceClass.QPU,
        architecture_code="SC",
        generation=1,
        region="test",
        cluster="jobs",
        provider_fingerprint="job-test-qpu",
        internal_driver_id=driver.driver_id,
        internal_endpoint_ref="job-test-backend",
        quantum_specs=QuantumSpecs(architecture="SC", qubit_count=2, basis_gates=["h", "cx"]),
    )
    runtime = QuantaKernelRuntime(registry=registry, drivers=[driver])
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    manager = QuantaJobManager(runtime)
    instance = QuantaMCPServer(
        registry, runtime=runtime, runtime_loop=loop, job_manager=manager
    )
    try:
        asyncio.run_coroutine_threadsafe(runtime.start(discover_hardware=False), loop).result(timeout=3)
        instance.handle(request("initialize"))
        submitted = instance.handle(
            request(
                "tools/call",
                {
                    "name": "quanta.quantum.submit",
                    "arguments": {
                        "circuit": {
                            "num_qubits": 2,
                            "operations": [
                                {"gate": "h", "qubits": [0]},
                                {"gate": "cx", "qubits": [0, 1]},
                                {"gate": "measure", "qubits": [0]},
                                {"gate": "measure", "qubits": [1]},
                            ],
                        },
                        "backend_serial": manifest.serial_number,
                        "shots": 32,
                        "job_id": "mcp-job-1",
                    },
                },
            )
        )
        assert submitted is not None
        assert submitted["result"]["structuredContent"]["job_id"] == "mcp-job-1"
        asyncio.run_coroutine_threadsafe(asyncio.sleep(0.05), loop).result(timeout=1)
        status = instance.handle(
            request(
                "tools/call",
                {"name": "quanta.job.status", "arguments": {"job_id": "mcp-job-1"}},
            )
        )
        assert status is not None
        result = status["result"]["structuredContent"]
        assert result["status"] == "SUCCEEDED"
        assert result["result"]["counts"] == {"0": 16, "1": 16}
        cancelled = instance.handle(
            request(
                "tools/call",
                {"name": "quanta.job.cancel", "arguments": {"job_id": "mcp-job-1"}},
            )
        )
        assert cancelled is not None
        assert cancelled["result"]["structuredContent"]["cancelled"] is False
        assert cancelled["result"]["structuredContent"]["status"] == "SUCCEEDED"
    finally:
        asyncio.run_coroutine_threadsafe(manager.shutdown(), loop).result(timeout=3)
        asyncio.run_coroutine_threadsafe(runtime.stop(), loop).result(timeout=3)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=2)
        loop.close()


def test_mcp_agent_can_call_registered_hardware_inventory_tool() -> None:
    request_payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.read().decode())
        request_payloads.append(payload)
        if len(request_payloads) == 1:
            message = {
                "content": "",
                "tool_calls": [
                    {
                        "id": "inventory-call",
                        "type": "function",
                        "function": {"name": "quanta_hardware_list", "arguments": "{}"},
                    }
                ],
            }
        else:
            assert request_payloads[-1]["messages"][-1]["role"] == "tool"
            assert request_payloads[-1]["messages"][-1]["content"] == '{"devices":[],"count":0}'
            message = {"content": "No registered hardware is available."}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    gateway = LLMGateway(
        [ProviderConfig("agent-tools", "https://llm.example/v1", "model", "key")],
        transport=httpx.MockTransport(handler),
    )
    memory = QuantaMemoryFabric(qvm_serial="QVM-MCP-TOOLS")
    runner = QuantaAgentRuntime("AGENT-MCP-TOOLS", gateway, memory)
    instance = QuantaMCPServer(
        server().registry, llm_gateway=gateway, agent_runtime=runner
    )
    instance.handle(request("initialize"))
    result = instance.handle(
        request(
            "tools/call",
            {"name": "quanta.agent.run", "arguments": {"prompt": "list hardware"}},
        )
    )
    assert result is not None
    output = result["result"]["structuredContent"]
    assert output["response"] == "No registered hardware is available."
    assert output["tools_used"] == ["quanta.hardware.list"]
    assert output["tool_calls"] == 1


def test_mcp_agent_tool_rejects_missing_required_prompt_schema_field() -> None:
    instance = server()
    instance.handle(request("initialize"))
    response = instance.handle(
        request("tools/call", {"name": "quanta.agent.run", "arguments": {}})
    )
    assert response is not None
    assert response["error"]["code"] == -32602
    assert "required" in response["error"]["message"]


def test_mcp_agent_tool_rejects_boolean_for_integer_token_limit() -> None:
    instance = server()
    instance.handle(request("initialize"))
    response = instance.handle(
        request(
            "tools/call",
            {
                "name": "quanta.agent.run",
                "arguments": {"prompt": "test", "max_tokens": True},
            },
        )
    )
    assert response is not None
    assert response["error"]["code"] == -32602
    assert "integer" in response["error"]["message"]


def test_mcp_compile_rejects_circuit_above_operation_limit() -> None:
    instance = server()
    instance.handle(request("initialize"))
    circuit = {
        "num_qubits": 1,
        "operations": [{"gate": "h", "qubits": [0]}] * 20_001,
    }
    response = instance.handle(
        request(
            "tools/call",
            {"name": "quanta.quantum.compile", "arguments": {"circuit": circuit}},
        )
    )
    assert response is not None
    assert response["error"]["code"] == -32602
    assert "20000 operations" in response["error"]["message"]
