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
