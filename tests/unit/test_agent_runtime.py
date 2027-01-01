"""Tests for bounded LLM agent task execution and episodic memory integration."""

import json

import httpx
import pytest
from cryptography.fernet import Fernet

from quanta.agents.memory.fabric import QuantaMemoryFabric
from quanta.agents.runtime import AgentTool, QuantaAgentRuntime
from quanta.llm.gateway import LLMGateway, LLMUnavailable, ProviderConfig


def gateway_with_handler(handler) -> LLMGateway:
    return LLMGateway(
        [ProviderConfig("test", "https://llm.example/v1", "test-model", "test-key")],
        transport=httpx.MockTransport(handler),
    )


def test_agent_runner_records_completed_task_and_reuses_memory_context() -> None:
    seen_messages: list[list[dict[str, str]]] = []
    response_number = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal response_number
        payload = request.read().decode()
        data = json.loads(payload)
        seen_messages.append(data["messages"])
        response_number += 1
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": f"answer-{response_number}"}}]},
        )

    memory = QuantaMemoryFabric(qvm_serial="QVM-AGENT")
    runner = QuantaAgentRuntime("AGENT-1", gateway_with_handler(handler), memory)

    first = runner.run_task("analyze topology", task_id="task-1")
    assert first.response == "answer-1"
    assert first.provider == "test"
    assert memory.has_episode("task-1")
    assert memory.query_episodes(limit=1)[0].action_taken == "answer-1"

    second = runner.run_task("continue analysis", task_id="task-2")
    assert second.response == "answer-2"
    system_context = next(message for message in seen_messages[1] if message["role"] == "system")
    assert "analyze topology" in system_context["content"]
    assert "answer-1" in system_context["content"]
    assert memory.has_episode("task-2")


def test_agent_runner_can_disable_memory_context() -> None:
    seen: list[list[dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.read().decode())["messages"])
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    memory = QuantaMemoryFabric(qvm_serial="QVM-AGENT")
    runner = QuantaAgentRuntime("AGENT-2", gateway_with_handler(handler), memory)
    runner.run_task("prior task", task_id="prior")
    runner.run_task("private new task", task_id="new", include_memory=False)
    assert len(seen[1]) == 2
    assert seen[1][0]["role"] == "system"
    assert "prior task" not in seen[1][0]["content"]
    assert seen[1][1] == {"role": "user", "content": "private new task"}


def test_agent_runner_rejects_duplicate_ids_and_bounds_prompts() -> None:
    runner = QuantaAgentRuntime("AGENT-3", LLMGateway([]), QuantaMemoryFabric("QVM-AGENT"))
    with pytest.raises(ValueError, match="prompt exceeds"):
        runner.run_task("x" * 100_001)
    gateway = gateway_with_handler(
        lambda request: httpx.Response(
            200, json={"choices": [{"message": {"content": "ok"}}]}
        )
    )
    runner = QuantaAgentRuntime("AGENT-3", gateway, QuantaMemoryFabric("QVM-AGENT"))
    runner.run_task("task", task_id="duplicate")
    with pytest.raises(ValueError, match="already exists"):
        runner.run_task("task", task_id="duplicate")


def test_agent_runner_provider_failure_does_not_persist_failed_task() -> None:
    runner = QuantaAgentRuntime("AGENT-4", LLMGateway([]), QuantaMemoryFabric("QVM-AGENT"))
    with pytest.raises(LLMUnavailable):
        runner.run_task("no configured provider", task_id="retryable")
    assert not runner.memory.has_episode("retryable")


def test_agent_runner_requires_boolean_memory_flag() -> None:
    runner = QuantaAgentRuntime("AGENT-5", LLMGateway([]), QuantaMemoryFabric("QVM-AGENT"))
    with pytest.raises(TypeError, match="include_memory"):
        runner.run_task("task", include_memory="false")  # type: ignore[arg-type]


def test_agent_task_idempotency_survives_memory_reconstruction(tmp_path) -> None:
    database = tmp_path / "agent-memory.db"
    key = Fernet.generate_key()
    first_memory = QuantaMemoryFabric(
        qvm_serial="QVM-AGENT", database_path=str(database), encryption_key=key
    )
    first_runner = QuantaAgentRuntime(
        "AGENT-PERSISTENT",
        gateway_with_handler(
            lambda request: httpx.Response(
                200, json={"choices": [{"message": {"content": "persisted answer"}}]}
            )
        ),
        first_memory,
    )
    first_runner.run_task("persist this task", task_id="durable-task")

    reopened_memory = QuantaMemoryFabric(
        qvm_serial="QVM-AGENT", database_path=str(database), encryption_key=key
    )
    restarted_runner = QuantaAgentRuntime(
        "AGENT-PERSISTENT", LLMGateway([]), reopened_memory
    )
    with pytest.raises(ValueError, match="already exists in persistent memory"):
        restarted_runner.run_task("persist this task", task_id="durable-task")


def test_agent_runtime_executes_registered_tool_and_returns_final_answer() -> None:
    requests: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.read().decode())
        requests.append(payload)
        if len(requests) == 1:
            message = {
                "content": "",
                "tool_calls": [
                    {
                        "id": "call-list",
                        "type": "function",
                        "function": {"name": "quanta_test_list", "arguments": "{}"},
                    }
                ],
            }
        else:
            assert payload["messages"][-1]["role"] == "tool"
            assert payload["messages"][-1]["tool_call_id"] == "call-list"
            assert payload["messages"][-1]["content"] == '{"count":3}'
            message = {"content": "There are three resources."}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    runner = QuantaAgentRuntime(
        "AGENT-TOOLS", gateway_with_handler(handler), QuantaMemoryFabric("QVM-AGENT")
    )
    runner.register_tool(
        AgentTool(
            name="quanta_test_list",
            description="List test resources.",
            input_schema={
                "type": "object",
                "properties": {},
                "required": [],
                "additionalProperties": False,
            },
            handler=lambda arguments: {"count": 3},
        )
    )
    result = runner.run_task("count resources", task_id="tool-task")
    assert result.response == "There are three resources."
    assert result.tools_used == ("quanta_test_list",)
    assert result.tool_calls == 1
    assert runner.memory.has_episode("tool-task")


def test_agent_runtime_requires_explicit_approval_for_hardware_tool() -> None:
    executed = False

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.read().decode())
        if len(payload["messages"]) == 1 or payload["messages"][-1]["role"] == "user":
            message = {
                "content": "",
                "tool_calls": [
                    {
                        "id": "call-qpu",
                        "type": "function",
                        "function": {
                            "name": "quanta_test_execute",
                            "arguments": '{"shots":1}',
                        },
                    }
                ],
            }
        else:
            assert "approval" in payload["messages"][-1]["content"].lower()
            message = {"content": "No hardware job was submitted."}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    def execute(arguments: dict[str, object]) -> dict[str, object]:
        nonlocal executed
        executed = True
        return {"submitted": True}

    runner = QuantaAgentRuntime(
        "AGENT-APPROVAL", gateway_with_handler(handler), QuantaMemoryFabric("QVM-AGENT")
    )
    runner.register_tool(
        AgentTool(
            name="quanta.test.safe",
            description="A safe tool.",
            input_schema={"type": "object", "properties": {}, "required": []},
            handler=lambda arguments: {"ok": True},
        )
    )
    runner.register_tool(
        AgentTool(
            name="quanta_test_execute",
            description="Submit a QPU workload.",
            input_schema={
                "type": "object",
                "properties": {"shots": {"type": "integer"}},
                "required": ["shots"],
            },
            handler=execute,
            requires_hardware_approval=True,
        )
    )
    result = runner.run_task("try running a QPU job", task_id="approval-task")
    assert result.response == "No hardware job was submitted."
    assert executed is False
