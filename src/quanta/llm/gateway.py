"""Free-first, provider-neutral chat gateway with bounded failover.

Provider/model availability and free quotas are controlled upstream. This module
never silently routes to a paid provider: only configured endpoints are eligible.
"""

from __future__ import annotations

import ipaddress
import json
import math
import os
import re
import threading
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx


@dataclass(frozen=True, slots=True)
class ChatMessage:
    role: str
    content: str
    tool_calls: list[dict[str, Any]] | None = None
    tool_call_id: str | None = None
    name: str | None = None


@dataclass(frozen=True, slots=True)
class LLMToolCall:
    call_id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ProviderConfig:
    name: str
    base_url: str
    model: str
    api_key: str
    enabled: bool = True
    local: bool = False


@dataclass(frozen=True, slots=True)
class LLMResponse:
    content: str
    provider: str
    model: str
    attempts: int
    tool_calls: tuple[LLMToolCall, ...] = ()


class LLMUnavailable(RuntimeError):
    """Raised when no configured provider can complete a request."""


class LLMCancelled(RuntimeError):
    """Raised when a caller cancels a provider request at a failover boundary."""


def providers_from_env() -> list[ProviderConfig]:
    """Build an ordered provider pool; absent credentials are skipped."""
    providers: list[ProviderConfig] = []
    definitions = {
        "gemini": (
            "https://generativelanguage.googleapis.com/v1beta/openai/",
            "GEMINI_API_KEY",
            os.getenv("GEMINI_MODEL") or "gemini-3.8-flash",
            False,
        ),
        "groq": (
            "https://api.groq.com/openai/v1/",
            "GROQ_API_KEY",
            os.getenv("GROQ_MODEL") or "openai/gpt-oss-120b",
            False,
        ),
        "openrouter": (
            "https://openrouter.ai/api/v1/",
            "OPENROUTER_API_KEY",
            os.getenv("OPENROUTER_MODEL") or "openrouter/free",
            False,
        ),
        "ollama": (
            os.getenv("OLLAMA_BASE_URL") or "http://127.0.0.1:11434/v1/",
            "OLLAMA_API_KEY",
            os.getenv("OLLAMA_MODEL") or "qwen2.5-coder:7b",
            True,
        ),
    }
    order = [
        name.strip().lower()
        for name in (os.getenv("QUANTA_LLM_PROVIDER_ORDER") or "openrouter,groq,gemini,ollama").split(",")
        if name.strip()
    ]
    if len(order) != len(set(order)) or set(order) - set(definitions):
        raise ValueError("QUANTA_LLM_PROVIDER_ORDER contains duplicate or unknown provider names.")
    for name in order:
        base_url, key_env, model, local = definitions[name]
        key = os.getenv(key_env, "")
        if local and not key:
            key = "local"
        if key:
            providers.append(ProviderConfig(name, base_url, model, key, True, local))
    return providers


class LLMGateway:
    """Ordered OpenAI-compatible endpoint pool with timeout/error failover."""

    def __init__(
        self,
        providers: list[ProviderConfig] | None = None,
        timeout: float | None = None,
        max_attempts_per_provider: int = 1,
        cooldown_seconds: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if timeout is None:
            try:
                timeout = float(os.getenv("QUANTA_LLM_TIMEOUT_SECONDS") or "30")
            except ValueError as exc:
                raise ValueError("QUANTA_LLM_TIMEOUT_SECONDS must be a positive number.") from exc
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be a finite positive number")
        if (
            isinstance(max_attempts_per_provider, bool)
            or not isinstance(max_attempts_per_provider, int)
            or max_attempts_per_provider < 1
        ):
            raise ValueError("max_attempts_per_provider must be a positive integer")
        if isinstance(cooldown_seconds, bool) or not isinstance(cooldown_seconds, (int, float)) or not math.isfinite(cooldown_seconds) or cooldown_seconds < 0:
            raise ValueError("cooldown_seconds must be finite and non-negative")
        configured = providers if providers is not None else providers_from_env()
        for provider in configured:
            if not isinstance(provider, ProviderConfig):
                raise TypeError("providers must contain ProviderConfig instances")
            if any(
                not isinstance(value, str) or not value.strip()
                for value in (provider.name, provider.base_url, provider.model, provider.api_key)
            ):
                raise ValueError("provider name, base_url, model, and api_key must be non-empty strings")
            try:
                parsed_url = urlsplit(provider.base_url)
                port = parsed_url.port
                if port is not None and not 1 <= port <= 65535:
                    raise ValueError("provider base_url port is out of range")
            except ValueError as exc:
                raise ValueError("provider base_url must be a valid HTTP(S) URL") from exc
            if (
                parsed_url.scheme not in {"http", "https"}
                or not parsed_url.hostname
                or parsed_url.username is not None
                or parsed_url.password is not None
                or parsed_url.query
                or parsed_url.fragment
            ):
                raise ValueError("provider base_url must be a valid HTTP(S) URL without userinfo, query, or fragment")
            if not isinstance(provider.enabled, bool) or not isinstance(provider.local, bool):
                raise TypeError("provider enabled and local flags must be booleans")
            hostname = parsed_url.hostname.lower()
            loopback = hostname == "localhost" or hostname.endswith(".localhost")
            try:
                loopback = loopback or ipaddress.ip_address(hostname).is_loopback
            except ValueError:
                pass
            if parsed_url.scheme != "https" and not (provider.local and loopback):
                raise ValueError("provider endpoints require HTTPS; HTTP is allowed only for local loopback providers")
        self.providers = configured
        self.timeout = timeout
        self.max_attempts_per_provider = max_attempts_per_provider
        self.cooldown_seconds = cooldown_seconds
        self._cooldown: dict[str, float] = {}
        self._transport = transport

    def health(self) -> dict[str, Any]:
        """Report configured providers without exposing secrets."""
        now = time.monotonic()
        cloud_key_names = ("GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY")
        missing_credentials = [name for name in cloud_key_names if not os.getenv(name)]
        return {
            "configured": len(self.providers),
            "missing_credentials": missing_credentials,
            "providers": [
                {"name": p.name, "model": p.model, "local": p.local,
                 "cooling_down": self._cooldown.get(p.name, 0) > now}
                for p in self.providers
            ],
        }

    @staticmethod
    def _reject_nonfinite_json(value: str) -> None:
        raise ValueError(f"Non-finite JSON numeric constant: {value}")

    def chat(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float = 0.2,
        max_tokens: int = 4096,
        cancellation_event: threading.Event | None = None,
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        if not isinstance(messages, list):
            raise TypeError("messages must be a list of ChatMessage instances")
        if not messages:
            raise ValueError("messages must not be empty")
        if len(messages) > 128:
            raise ValueError("messages must contain at most 128 entries")
        if isinstance(temperature, bool) or not isinstance(temperature, (int, float)) or not math.isfinite(temperature) or not 0 <= temperature <= 2:
            raise ValueError("temperature must be finite and between 0 and 2")
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or not 1 <= max_tokens <= 32768:
            raise ValueError("max_tokens must be an integer from 1 to 32768")
        valid_roles = {"system", "developer", "user", "assistant", "tool"}
        total_content_chars = 0
        for message in messages:
            if not isinstance(message, ChatMessage):
                raise TypeError("messages must contain ChatMessage instances")
            if not isinstance(message.role, str) or message.role not in valid_roles:
                raise ValueError("unsupported message role: expected a supported role string")
            if (
                not isinstance(message.content, str)
                or (
                    not message.content.strip()
                    and not (message.role == "assistant" and message.tool_calls)
                )
            ):
                raise ValueError("message content must be non-empty except for assistant tool-call messages")
            if len(message.content) > 100_000:
                raise ValueError("message content exceeds the 100000 character limit")
            total_content_chars += len(message.content)
        if total_content_chars > 500_000:
            raise ValueError("total message content exceeds the 500000 character limit")
        if tools is not None:
            if not isinstance(tools, list) or not 1 <= len(tools) <= 20:
                raise ValueError("tools must contain 1-20 OpenAI-compatible tool definitions")
            names: set[str] = set()
            for tool in tools:
                function = tool.get("function") if isinstance(tool, dict) else None
                if not isinstance(function, dict):
                    raise TypeError("tool definitions require a function object")
                name = function.get("name")
                if (
                    not isinstance(name, str)
                    or not name
                    or len(name) > 64
                    or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name)
                    or name in names
                    or not isinstance(function.get("parameters"), dict)
                    or function.get("parameters", {}).get("type") != "object"
                    or not isinstance(function.get("parameters", {}).get("properties"), dict)
                    or not isinstance(function.get("description", ""), str)
                    or len(function.get("description", "")) > 2_000
                ):
                    raise ValueError("tool definitions require unique provider-safe names and JSON object schemas")
                names.add(name)
        failures: list[str] = []
        attempts = 0
        now = time.monotonic()
        eligible = [p for p in self.providers if p.enabled and self._cooldown.get(p.name, 0) <= now]
        # If every configured endpoint is cooling down, probe in priority order
        # rather than stalling until a later workflow run.
        if not eligible:
            eligible = [p for p in self.providers if p.enabled]
        if cancellation_event is not None and cancellation_event.is_set():
            raise LLMCancelled("LLM request cancelled by caller.")
        for provider in eligible:
            if cancellation_event is not None and cancellation_event.is_set():
                raise LLMCancelled("LLM request cancelled by caller.")
            for attempts_per_provider in range(1, self.max_attempts_per_provider + 1):
                if cancellation_event is not None and cancellation_event.is_set():
                    raise LLMCancelled("LLM request cancelled by caller.")
                attempts += 1
                try:
                    with httpx.Client(timeout=self.timeout, transport=self._transport) as client:
                        response = client.post(
                            provider.base_url.rstrip("/") + "/chat/completions",
                            headers={"Authorization": f"Bearer {provider.api_key}", "Content-Type": "application/json"},
                            json={
                                "model": provider.model,
                                "messages": [
                                    {
                                        "role": message.role,
                                        "content": message.content,
                                        **({"tool_calls": message.tool_calls} if message.tool_calls else {}),
                                        **({"tool_call_id": message.tool_call_id} if message.tool_call_id else {}),
                                        **({"name": message.name} if message.name else {}),
                                    }
                                    for message in messages
                                ],
                                "temperature": temperature,
                                "max_tokens": max_tokens,
                                **({"tools": tools, "tool_choice": "auto"} if tools else {}),
                            },
                        )
                    if cancellation_event is not None and cancellation_event.is_set():
                        raise LLMCancelled("LLM request cancelled by caller.")
                    status = response.status_code
                    retryable_status = status in (408, 425, 429) or 500 <= status <= 599
                    if retryable_status:
                        failures.append(f"{provider.name}: HTTP {status}")
                        if attempts_per_provider < self.max_attempts_per_provider:
                            continue
                        self._cooldown[provider.name] = time.monotonic() + self.cooldown_seconds
                        break
                    if status in (401, 403, 404):
                        self._cooldown[provider.name] = time.monotonic() + self.cooldown_seconds
                        failures.append(f"{provider.name}: HTTP {status}")
                        break
                    response.raise_for_status()
                    if len(response.content) > 5_000_000:
                        failures.append(f"{provider.name}: response body exceeds 5000000 byte limit")
                        self._cooldown[provider.name] = time.monotonic() + self.cooldown_seconds
                        break
                    data = response.json()
                    message = data["choices"][0]["message"]
                    content = message.get("content") or ""
                    raw_tool_calls = message.get("tool_calls") or []
                    if not isinstance(content, str):
                        failures.append(f"{provider.name}: invalid response content")
                        self._cooldown[provider.name] = time.monotonic() + self.cooldown_seconds
                        break
                    if len(content) > 1_000_000:
                        failures.append(
                            f"{provider.name}: response exceeds 1000000 character limit"
                        )
                        self._cooldown[provider.name] = time.monotonic() + self.cooldown_seconds
                        break
                    if not isinstance(raw_tool_calls, list) or len(raw_tool_calls) > 10:
                        failures.append(f"{provider.name}: invalid or excessive tool calls")
                        self._cooldown[provider.name] = time.monotonic() + self.cooldown_seconds
                        break
                    parsed_tool_calls: list[LLMToolCall] = []
                    call_ids: set[str] = set()
                    for raw_call in raw_tool_calls:
                        if not isinstance(raw_call, dict):
                            raise TypeError("invalid tool call")
                        function = raw_call.get("function")
                        call_id = raw_call.get("id")
                        name = function.get("name") if isinstance(function, dict) else None
                        raw_arguments = function.get("arguments") if isinstance(function, dict) else None
                        if isinstance(raw_arguments, str):
                            arguments = json.loads(raw_arguments, parse_constant=self._reject_nonfinite_json)
                        else:
                            arguments = raw_arguments
                        if (
                            not isinstance(call_id, str)
                            or not call_id
                            or len(call_id) > 128
                            or call_id in call_ids
                            or not isinstance(name, str)
                            or not name
                            or not isinstance(arguments, dict)
                        ):
                            raise ValueError("invalid tool call fields")
                        call_ids.add(call_id)
                        parsed_tool_calls.append(LLMToolCall(call_id, name, arguments))
                    if not content.strip() and not parsed_tool_calls:
                        failures.append(f"{provider.name}: empty response")
                        self._cooldown[provider.name] = time.monotonic() + self.cooldown_seconds
                        break
                    if parsed_tool_calls and tools is None:
                        failures.append(f"{provider.name}: unsolicited tool call")
                        self._cooldown[provider.name] = time.monotonic() + self.cooldown_seconds
                        break
                    return LLMResponse(
                        content, provider.name, provider.model, attempts, tuple(parsed_tool_calls)
                    )

                except httpx.HTTPStatusError as exc:
                    self._cooldown[provider.name] = time.monotonic() + self.cooldown_seconds
                    failures.append(f"{provider.name}: HTTP {exc.response.status_code}")
                    break
                except httpx.HTTPError as exc:
                    failures.append(f"{provider.name}: {type(exc).__name__}")
                    if attempts_per_provider < self.max_attempts_per_provider:
                        continue
                    self._cooldown[provider.name] = time.monotonic() + self.cooldown_seconds
                    break
                except (KeyError, IndexError, TypeError, ValueError) as exc:
                    self._cooldown[provider.name] = time.monotonic() + self.cooldown_seconds
                    failures.append(f"{provider.name}: {type(exc).__name__}")
                    break
        if cancellation_event is not None and cancellation_event.is_set():
            raise LLMCancelled("LLM request cancelled by caller.")
        detail = "; ".join(failures) if failures else "no providers configured"
        raise LLMUnavailable(f"All LLM providers failed ({detail})")
