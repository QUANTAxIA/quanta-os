"""Tests for provider fallback and safe provider reporting."""

import json
import threading

import httpx
import pytest

from quanta.llm.gateway import (
    ChatMessage,
    LLMCancelled,
    LLMGateway,
    LLMResponse,
    LLMUnavailable,
    ProviderConfig,
    providers_from_env,
)


def test_skips_first_provider_after_rate_limit() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host)
        if request.url.host == "first.example":
            return httpx.Response(429, json={"error": "quota"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "answer"}}]})

    gateway = LLMGateway(
        [ProviderConfig("first", "https://first.example/v1", "m1", "secret1"),
         ProviderConfig("second", "https://second.example/v1", "m2", "secret2")],
        transport=httpx.MockTransport(handler),
    )
    result = gateway.chat([ChatMessage("user", "hello")])
    assert result == LLMResponse("answer", "second", "m2", 2)
    assert calls == ["first.example", "second.example"]


def test_no_providers_fails_explicitly() -> None:
    with pytest.raises(LLMUnavailable, match="no providers configured"):
        LLMGateway([]).chat([ChatMessage("user", "hello")])


def test_empty_messages_rejected() -> None:
    with pytest.raises(ValueError, match="must not be empty"):
        LLMGateway([]).chat([])


def test_health_never_returns_api_keys() -> None:
    gateway = LLMGateway([ProviderConfig("p", "https://example.com/v1", "model", "secret-token")])
    health = str(gateway.health())
    assert "secret-token" not in health
    assert "example.com" not in health


def test_http_status_failures_include_status_without_response_body() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, text="private provider error detail")

    gateway = LLMGateway(
        [ProviderConfig("provider", "https://provider.example/v1", "model", "secret")],
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(LLMUnavailable, match="provider: HTTP 400") as exc:
        gateway.chat([ChatMessage("user", "hello")])
    assert "private provider error detail" not in str(exc.value)
    assert "secret" not in str(exc.value)


@pytest.mark.parametrize("timeout", [0, -1, float("inf"), float("nan")])
def test_invalid_timeout_rejected(timeout: float) -> None:
    with pytest.raises(ValueError, match="timeout"):
        LLMGateway(timeout=timeout)


@pytest.mark.parametrize("attempts", [0, -1, True])
def test_invalid_retry_count_rejected(attempts: int) -> None:
    with pytest.raises(ValueError, match="max_attempts"):
        LLMGateway(max_attempts_per_provider=attempts)


@pytest.mark.parametrize("cooldown", [-1, float("inf"), float("nan")])
def test_invalid_cooldown_rejected(cooldown: float) -> None:
    with pytest.raises(ValueError, match="cooldown"):
        LLMGateway(cooldown_seconds=cooldown)


@pytest.mark.parametrize("temperature", [-0.1, 2.1, float("inf"), float("nan")])
def test_invalid_temperature_rejected(temperature: float) -> None:
    gateway = LLMGateway([])
    with pytest.raises(ValueError, match="temperature"):
        gateway.chat([ChatMessage("user", "hello")], temperature=temperature)


@pytest.mark.parametrize("max_tokens", [0, -1, 2.5, True, 32769])
def test_invalid_max_tokens_rejected(max_tokens: float) -> None:
    gateway = LLMGateway([])
    with pytest.raises(ValueError, match="max_tokens"):
        gateway.chat([ChatMessage("user", "hello")], max_tokens=max_tokens)


@pytest.mark.parametrize("role", ["", "system-admin", "invalid"])
def test_invalid_message_role_rejected(role: str) -> None:
    gateway = LLMGateway([])
    with pytest.raises(ValueError, match="unsupported message role"):
        gateway.chat([ChatMessage(role, "hello")])


@pytest.mark.parametrize("content", ["", "   "])
def test_blank_message_content_rejected(content: str) -> None:
    gateway = LLMGateway([])
    with pytest.raises(ValueError, match="message content"):
        gateway.chat([ChatMessage("user", content)])


@pytest.mark.parametrize("attempts", [1.5, "2", None])
def test_non_integer_retry_count_rejected(attempts: object) -> None:
    with pytest.raises(ValueError, match="max_attempts"):
        LLMGateway(max_attempts_per_provider=attempts)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "base_url",
    [
        "ftp://provider.example/v1",
        "https://user:password@provider.example/v1",
        "https://provider.example/v1?token=secret",
        "https://provider.example/v1#fragment",
        "not-a-url",
    ],
)
def test_unsafe_or_invalid_provider_url_rejected(base_url: str) -> None:
    with pytest.raises(ValueError, match="base_url"):
        LLMGateway([ProviderConfig("provider", base_url, "model", "secret")])


@pytest.mark.parametrize("field", ["name", "base_url", "model", "api_key"])
def test_empty_provider_fields_rejected(field: str) -> None:
    values = {"name": "provider", "base_url": "https://provider.example/v1",
              "model": "model", "api_key": "secret"}
    values[field] = "  "
    with pytest.raises(ValueError, match="non-empty strings"):
        LLMGateway([ProviderConfig(**values)])


def test_provider_health_does_not_expose_endpoint_or_credentials() -> None:
    gateway = LLMGateway(
        [ProviderConfig("provider", "https://private.example/v1", "model", "secret-token")]
    )
    assert "private.example" not in str(gateway.health())
    assert "secret-token" not in str(gateway.health())


@pytest.mark.parametrize("timeout", [True, "10"])
def test_non_numeric_timeout_rejected(timeout: object) -> None:
    with pytest.raises(ValueError, match="timeout"):
        LLMGateway(timeout=timeout)  # type: ignore[arg-type]


@pytest.mark.parametrize("cooldown", [True, "10", None])
def test_non_numeric_cooldown_rejected(cooldown: object) -> None:
    with pytest.raises(ValueError, match="cooldown"):
        LLMGateway(cooldown_seconds=cooldown)  # type: ignore[arg-type]


@pytest.mark.parametrize("temperature", [True, "0.2", None])
def test_non_numeric_temperature_rejected(temperature: object) -> None:
    with pytest.raises(ValueError, match="temperature"):
        LLMGateway([]).chat([ChatMessage("user", "hello")], temperature=temperature)  # type: ignore[arg-type]


@pytest.mark.parametrize("base_url", ["https://provider.example:bad/v1", "https://provider.example:99999/v1"])
def test_malformed_provider_port_rejected(base_url: str) -> None:
    with pytest.raises(ValueError, match="base_url"):
        LLMGateway([ProviderConfig("provider", base_url, "model", "secret")])


def test_health_reports_missing_cloud_credential_names(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    health = LLMGateway([]).health()
    assert health["missing_credentials"] == [
        "GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY"
    ]


def test_health_reports_configured_credential_without_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "never-print-this")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    health = LLMGateway([]).health()
    assert health["missing_credentials"] == ["GROQ_API_KEY", "OPENROUTER_API_KEY"]
    assert "never-print-this" not in str(health)


def test_retries_transient_http_failure_before_success() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503, json={"error": "temporary"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "recovered"}}]})

    gateway = LLMGateway(
        [ProviderConfig("provider", "https://provider.example/v1", "model", "secret")],
        max_attempts_per_provider=2,
        transport=httpx.MockTransport(handler),
    )
    response = gateway.chat([ChatMessage("user", "hello")])
    assert response.content == "recovered"
    assert response.attempts == 2
    assert calls == 2


def test_retries_network_error_with_bounded_attempts() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectError("temporary network failure", request=request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "connected"}}]})

    gateway = LLMGateway(
        [ProviderConfig("provider", "https://provider.example/v1", "model", "secret")],
        max_attempts_per_provider=2,
        transport=httpx.MockTransport(handler),
    )
    response = gateway.chat([ChatMessage("user", "hello")])
    assert response.content == "connected"
    assert response.attempts == 2


def test_non_retryable_http_failure_does_not_repeat_provider() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(401, json={"error": "invalid credentials"})

    gateway = LLMGateway(
        [ProviderConfig("provider", "https://provider.example/v1", "model", "secret")],
        max_attempts_per_provider=3,
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(LLMUnavailable, match="HTTP 401"):
        gateway.chat([ChatMessage("user", "hello")])
    assert calls == 1


def test_retry_exhaustion_moves_to_next_provider() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host)
        if request.url.host == "first.example":
            return httpx.Response(429)
        return httpx.Response(200, json={"choices": [{"message": {"content": "fallback"}}]})

    gateway = LLMGateway(
        [ProviderConfig("first", "https://first.example/v1", "m1", "secret1"),
         ProviderConfig("second", "https://second.example/v1", "m2", "secret2")],
        max_attempts_per_provider=2,
        transport=httpx.MockTransport(handler),
    )
    result = gateway.chat([ChatMessage("user", "hello")])
    assert result.provider == "second"
    assert result.attempts == 3
    assert calls == ["first.example", "first.example", "second.example"]


def test_rejects_oversized_message_list_before_provider_calls() -> None:
    gateway = LLMGateway([])
    messages = [ChatMessage("user", "x")] * 129
    with pytest.raises(ValueError, match="at most 128"):
        gateway.chat(messages)


def test_rejects_oversized_single_message_before_provider_calls() -> None:
    gateway = LLMGateway([])
    with pytest.raises(ValueError, match="100000 character"):
        gateway.chat([ChatMessage("user", "x" * 100_001)])


def test_rejects_oversized_total_message_content() -> None:
    gateway = LLMGateway([])
    messages = [ChatMessage("user", "x" * 100_000)] * 6
    with pytest.raises(ValueError, match="total message content"):
        gateway.chat(messages)


@pytest.mark.parametrize("role", [None, 1, [], {}])
def test_non_string_message_role_rejected(role: object) -> None:
    gateway = LLMGateway([])
    with pytest.raises(ValueError, match="message role"):
        gateway.chat([ChatMessage(role, "hello")])  # type: ignore[arg-type]


@pytest.mark.parametrize("message", [None, "hello", {}, 42])
def test_non_chat_message_entries_rejected(message: object) -> None:
    gateway = LLMGateway([])
    with pytest.raises(TypeError, match="ChatMessage instances"):
        gateway.chat([message])  # type: ignore[list-item]


@pytest.mark.parametrize("messages", [None, "hello", {}, 42])
def test_non_list_message_container_rejected(messages: object) -> None:
    gateway = LLMGateway([])
    with pytest.raises(TypeError, match="must be a list"):
        gateway.chat(messages)  # type: ignore[arg-type]


def test_rejects_oversized_provider_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": "x" * 1_000_001}}]})

    gateway = LLMGateway(
        [ProviderConfig("provider", "https://provider.example/v1", "model", "secret")],
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(LLMUnavailable, match="response exceeds 1000000 character limit"):
        gateway.chat([ChatMessage("user", "hello")])


def test_rejects_oversized_raw_provider_response_body_before_json_parsing() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * 5_000_001)

    gateway = LLMGateway(
        [ProviderConfig("provider", "https://provider.example/v1", "model", "secret")],
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(LLMUnavailable, match="response body exceeds 5000000 byte limit"):
        gateway.chat([ChatMessage("user", "hello")])


@pytest.mark.parametrize("url", ["http://provider.example/v1", "http://10.0.0.5/v1"])
def test_remote_llm_provider_requires_tls(url: str) -> None:
    with pytest.raises(ValueError, match="require HTTPS"):
        LLMGateway([ProviderConfig("provider", url, "model", "secret")])


@pytest.mark.parametrize("url", ["http://127.0.0.1:11434/v1/", "http://localhost:11434/v1/"])
def test_local_loopback_provider_can_use_http(url: str) -> None:
    gateway = LLMGateway([ProviderConfig("ollama", url, "model", "local", local=True)])
    assert len(gateway.providers) == 1


def test_local_provider_cannot_use_remote_http_endpoint() -> None:
    with pytest.raises(ValueError, match="require HTTPS"):
        LLMGateway(
            [ProviderConfig("ollama", "http://gpu-worker.example/v1", "model", "local", local=True)]
        )


def test_environment_provider_order_is_free_first_and_models_are_configurable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "openrouter-key")
    monkeypatch.setenv("GROQ_API_KEY", "groq-key")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-key")
    monkeypatch.setenv("QUANTA_LLM_PROVIDER_ORDER", "openrouter,ollama,groq,gemini")
    monkeypatch.setenv("OPENROUTER_MODEL", "openrouter/free")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.8-flash")
    providers = providers_from_env()
    assert [provider.name for provider in providers] == ["openrouter", "ollama", "groq", "gemini"]
    assert providers[0].model == "openrouter/free"
    assert providers[1].local is True
    assert providers[2].model == "openai/gpt-oss-120b"
    assert providers[3].model == "gemini-3.8-flash"


@pytest.mark.parametrize("order", ["gemini,gemini", "unknown", "openrouter,not-a-provider"])
def test_environment_provider_order_rejects_duplicates_and_unknowns(
    monkeypatch: pytest.MonkeyPatch, order: str
) -> None:
    monkeypatch.setenv("QUANTA_LLM_PROVIDER_ORDER", order)
    with pytest.raises(ValueError, match="duplicate or unknown"):
        providers_from_env()


def test_gateway_reads_timeout_limit_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QUANTA_LLM_TIMEOUT_SECONDS", "12.5")
    assert LLMGateway([]).timeout == 12.5


def test_gateway_rejects_invalid_environment_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QUANTA_LLM_TIMEOUT_SECONDS", "fast")
    with pytest.raises(ValueError, match="QUANTA_LLM_TIMEOUT_SECONDS"):
        LLMGateway([])


def test_gateway_observes_cancellation_before_provider_request() -> None:
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json={"choices": [{"message": {"content": "should not run"}}]})

    gateway = LLMGateway(
        [ProviderConfig("test", "https://llm.example/v1", "model", "key")],
        transport=httpx.MockTransport(handler),
    )
    cancellation = threading.Event()
    cancellation.set()
    with pytest.raises(LLMCancelled, match="cancelled"):
        gateway.chat([ChatMessage("user", "hello")], cancellation_event=cancellation)
    assert called is False


def test_gateway_does_not_fail_over_to_next_provider_after_cancellation() -> None:
    cancellation = threading.Event()
    called: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        called.append(request.url.host)
        cancellation.set()
        return httpx.Response(503, json={"error": "busy"})

    gateway = LLMGateway(
        [
            ProviderConfig("first", "https://first.example/v1", "model", "key"),
            ProviderConfig("second", "https://second.example/v1", "model", "key"),
        ],
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(LLMCancelled, match="cancelled"):
        gateway.chat(
            [ChatMessage("user", "hello")], cancellation_event=cancellation
        )
    assert called == ["first.example"]


def test_gateway_parses_openai_compatible_function_call_response() -> None:
    tool_definition = {
        "type": "function",
        "function": {
            "name": "quanta_safe",
            "description": "A safe test tool.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.read().decode())
        assert payload["tools"] == [tool_definition]
        assert payload["tool_choice"] == "auto"
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call-safe",
                                    "type": "function",
                                    "function": {"name": "quanta_safe", "arguments": "{}"},
                                }
                            ],
                        }
                    }
                ]
            },
        )

    gateway = LLMGateway(
        [ProviderConfig("test", "https://llm.example/v1", "model", "key")],
        transport=httpx.MockTransport(handler),
    )
    response = gateway.chat([ChatMessage("user", "use the tool")], tools=[tool_definition])
    assert response.content == ""
    assert len(response.tool_calls) == 1
    assert response.tool_calls[0].call_id == "call-safe"
    assert response.tool_calls[0].name == "quanta_safe"
    assert response.tool_calls[0].arguments == {}


@pytest.mark.parametrize(
    "tool_name",
    ["dotted.tool", "x" * 65, "unsafe name"],
)
def test_gateway_rejects_provider_invalid_tool_identifiers(tool_name: str) -> None:
    gateway = LLMGateway(
        [ProviderConfig("test", "https://llm.example/v1", "model", "key")],
        transport=httpx.MockTransport(
            lambda request: httpx.Response(500)
        ),
    )
    tool = {
        "type": "function",
        "function": {
            "name": tool_name,
            "description": "invalid tool",
            "parameters": {"type": "object", "properties": {}},
        },
    }
    with pytest.raises(ValueError, match="provider-safe"):
        gateway.chat([ChatMessage("user", "test")], tools=[tool])
