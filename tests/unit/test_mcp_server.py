"""Tests for Quanta MCP JSON-RPC protocol and tool behavior."""

import io
import json

from quanta.core.registry import QuantaHardwareRegistry
from quanta.interfaces.mcp import QuantaMCPServer


def server() -> QuantaMCPServer:
    return QuantaMCPServer(QuantaHardwareRegistry(kernel_secret=b"mcp-test-secret-0123456789"))


def request(method: str, params: dict | None = None, request_id: int = 1) -> dict:
    return {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}}


def test_initialize_and_tools_list() -> None:
    instance = server()
    init = instance.handle(request("initialize"))
    assert init is not None
    assert init["result"]["serverInfo"]["name"] == "quanta-os"
    tools = instance.handle(request("tools/list"))
    assert tools is not None
    assert {tool["name"] for tool in tools["result"]["tools"]} == {
        "quanta.hardware.list",
        "quanta.quantum.compile",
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
    messages = b'{"jsonrpc":"2.0","id":1,"method":"initialize"}\n{"jsonrpc":"2.0","method":"notifications/initialized"}\n{"jsonrpc":"2.0","id":2,"method":"ping"}\n'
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
