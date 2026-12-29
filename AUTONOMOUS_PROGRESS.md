# Autonomous Engineering Progress

Persistent handoff between autonomous runs. Append newest verified work at the top.

## Current state
- Core CI quality gates are Ruff, strict mypy, and pytest.
- Autonomous workflow now routes model requests through Quanta's provider gateway, not an OpenAI-only Codex Action.
- Engineering tasks are proposed as unified diffs; git apply checks applicability and quality gates must pass before commit.
- Gateway supports Gemini, Groq, OpenRouter, and local Ollama endpoints; missing credentials are skipped and failures fall through.
- Free API keys and a persistent Ollama runner are infrastructure prerequisites. No keys are stored in source.
- The workflow gracefully skips agent execution if no cloud credentials or self-hosted runner are configured.

## Run log
- 2026-12-29: Extended security/resilience CI passed at commit `60ca3109`: Ruff clean, strict mypy clean across 22 source files, pytest 82 passed. Verified remote worker inventory slot/path safety and finite metrics, 1 MB JSON payload cap, federated sample/score/vector checks, HMAC identity validation on directory registration, and invalid key/index rejection. Newest CLI-label/docs cleanup is running in subsequent CI.
- 2026-12-29: Manual build baseline passed GitHub CI at commit `6b83ae36`: Ruff clean, strict mypy clean across 22 source files, pytest 70 passed. This validates the initial remote worker security audit, registry collision/concurrency handling, swarm index correction, SQLite memory persistence, provider CLI diagnostics, and autonomous diff normalization/context-budget fix. Additional federated score validation, request-size checks, identity verification wired into secure directory registration, and CLI non-live labels are newer commits still in CI.
- 2026-12-29: Manual build advancement outside the stalled agent loop: tightened remote worker endpoint security (HTTPS except loopback, no URL userinfo/query/fragment, mandatory bearer token), validates inventory schema/class/specs, sanitizes handshake diagnostics, and validates JSON response shape; added security regression tests. Registry now serializes registration and rejects deterministic serial collisions instead of overwriting; added concurrent-registration tests. Swarm directory now protects updates with a lock and removes stale guild index entries on re-registration; added replacement/deregister tests. Added CLI `quanta-sh llm-health` provider configuration inspection without secret exposure. Added optional SQLite-backed episodic and peer-approved skill persistence to Q-MEM, duplicate episode protection, restart/load tests, and durable path handling. CI quality gates are being run against these commits; no hardware backend or distributed replication is claimed.
- 2026-12-28: Improved LLM failover diagnostics: provider HTTP failures now report sanitized status codes (e.g. HTTP 400/429/503) rather than generic HTTPStatusError, without exposing response bodies or credentials. Added regression coverage. The last autonomous run still cannot infer because configured endpoints returned Gemini 503 and Groq HTTP failure; Ollama is not installed on GitHub-hosted runner. CI pending.
- 2026-12-28: Closed QBus shutdown/publish race by serializing publish admission with shutdown under an asyncio lock; shutdown now waits for any backpressured publish before draining accepted events. Added blocked-producer, stop-before-start, and repeated lifecycle regression tests. CI pending.
- 2026-12-28: Hardware registry now HMAC-signs deterministic canonical JSON of the full manifest, covering identity, location, device/driver/endpoint metadata, status, and specs while excluding mutable telemetry and the signature field. Added tamper tests for each protected field group and telemetry-exclusion coverage. CI pending.
- 2026-12-28: Added provider-neutral LLM gateway, ordered failover/cooldown, secret-safe health reporting, unit tests, and setup documentation.
- 2026-12-28: Replaced OpenAI Codex Action dependency in autonomous workflow with a bounded diff-based engineering runner using the gateway; added pre-commit quality gates and optional self-hosted runner support.
- Next: run CI, configure at least one free-tier provider secret or a self-hosted Ollama runner, then verify a complete autonomous cycle.
