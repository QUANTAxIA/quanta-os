# Quanta OS autonomous LLM pool

Quanta's engineering and agent code should target the provider-neutral `LLMGateway`, not a vendor SDK. It tries configured providers in priority order and advances on HTTP errors, quota/rate limits, timeouts, malformed responses, or empty output. Provider cooldowns prevent repeated calls to a failing endpoint within one process. No credential is printed in health output or errors.

## Provider order and environment

| Provider | Environment | Default model | Notes |
|---|---|---|---|
| Google Gemini | `GEMINI_API_KEY` | `gemini-2.5-flash` | Google AI Studio free quota, subject to account/model limits |
| Groq | `GROQ_API_KEY` | `llama-3.3-70b-versatile` | Free tier limits vary by model/account |
| OpenRouter | `OPENROUTER_API_KEY` | `openrouter/free` | Free-model router; catalog and quota vary |
| Ollama | none for local | `qwen2.5-coder:7b` | Local endpoint, hardware/model download required; override with `OLLAMA_BASE_URL`, `OLLAMA_MODEL` |

Only providers with credentials are included, except local Ollama is configured as a candidate by default. Cloud providers require keys created in their own consoles; set them as GitHub Actions repository secrets, never in source or chat. No paid provider is configured. Free tiers are finite and may change. See provider terms before use.

## Local quickstart

```bash
python -m pip install -e '.[dev]'
export GEMINI_API_KEY=... # optional; configure any provider keys
export GROQ_API_KEY=...
export OPENROUTER_API_KEY=...
export OLLAMA_BASE_URL=http://127.0.0.1:11434/v1
export OLLAMA_MODEL=qwen2.5-coder:7b
python -c 'from quanta.llm import LLMGateway, ChatMessage; print(LLMGateway().chat([ChatMessage("user", "ping")]))'
```

Install Ollama and pull the model on the machine hosting the gateway. A GitHub-hosted runner cannot reach a developer's localhost. For continuous keyless inference, use a persistent self-hosted runner with Ollama and restrict it to trusted workflows; do not expose an unauthenticated model endpoint publicly.

## Resilience contract

- Provider pool is ordered; missing credentials are skipped.
- HTTP 401/403/404/429, 5xx, network/timeouts, malformed payloads and empty completions cause failover.
- Failure cooldown is in-memory per process; it does not promise quota resets or unlimited inference.
- If all providers fail, the caller receives `LLMUnavailable` and should checkpoint/retry later rather than mark a task complete.
- Streaming, tools, vision, and multi-provider distributed quota accounting are not implemented in this initial gateway.
