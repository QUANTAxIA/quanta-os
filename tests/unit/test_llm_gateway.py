"""Tests for provider fallback and safe provider reporting."""

import httpx
import pytest

from quanta.llm.gateway import ChatMessage, LLMGateway, LLMResponse, LLMUnavailable, ProviderConfig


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


@pytest.mark.parametrize("max_tokens", [0, -1, 2.5, True])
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


@pytest.mark.parametrize("timeout", [True, "10", None])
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
