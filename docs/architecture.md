# Quanta OS Architecture and Trust Boundaries

## Runtime path

`QuantaKernelRuntime` owns the QBus lifecycle and hardware discovery. Each configured HAL driver discovers provider devices and registers a signed `QuantaDeviceManifest` with `QuantaHardwareRegistry`. Dispatch is accepted only when the manifest signature verifies, its registration binding matches, and a configured driver owns its `internal_driver_id`. The runtime emits QBus workload-started, completed, and failed events.

The runtime has `STOPPED`, `STARTING`, `RUNNING`, `DEGRADED`, and `STOPPING` states. A provider discovery failure does not discard successfully discovered devices; the runtime reports degraded status and sanitized error types. Workload dispatch and device health probes have configurable/bounded timeouts. Health output exposes telemetry field names, not provider telemetry values.

## Core services

- **QBus:** bounded asynchronous event queue, exact/prefix routing, serialized publish admission during shutdown, lifecycle state and handler-error counters.
- **Q-VHR registry:** HMAC signature over canonical manifest data, excluding only mutable telemetry and signature field. Duplicate identical discovery is idempotent; same-serial configuration changes are rejected.
- **Q-AIRM agent identity:** serial derivation and full identity signature are checked before secure directory registration. Directory indexes are updated under a lock.
- **Q-MEM memory fabric:** process-local working/semantic buffers plus optional SQLite persistence for episodic records and peer-approved skill capsules. Episode IDs are append-once.
- **LLM gateway:** ordered configured endpoints for Gemini, Groq, OpenRouter, and local Ollama; missing cloud keys are skipped, provider errors are sanitized, and no OpenAI-only dependency is required.
- **Federated engine:** round-checked, sample-weighted FedAvg over submitted parameter deltas. It enforces matching parameter keys/shapes and finite vectors, validates sample counts and score bounds, and clears pending deltas after a successful round. Secure aggregation, differential privacy, authenticated participant enrollment, and score-based weighting are not yet implemented.


## HAL and external trust

### IBM Quantum
The IBM driver uses the `ibm_quantum_platform` channel and requires `IBM_QUANTUM_TOKEN` (an IBM Quantum Platform API key), optionally `IBM_QUANTUM_INSTANCE`. Provider calls use Qiskit IBM Runtime. Hardware discovery is live only when credentials and provider connectivity are available.

### Remote classical workers
`RemoteComputeNodeDriver` accepts endpoint objects containing `url` and `auth_token`, plus optional `region` and `cluster`. HTTPS is required except loopback development addresses. URL userinfo, query strings, and fragments are rejected before bearer-token use. Inventory device classes are restricted to QVG/QVT/QVC; slot identifiers, metrics, and generations are validated. Workload payloads must be finite JSON objects up to 1 MB. Inventory and health GETs retry transient network, 429, and 5xx failures once; authentication failures and execution POSTs are not retried to avoid duplicate jobs.

The repository includes a stdlib reference daemon in `src/quanta/hal/remote_worker_server.py` implementing the inventory, execute, and health routes expected by the client. It uses constant-time bearer-token comparison, bounded JSON requests/responses, and a pluggable executor/health callback; it does not emulate hardware or ship a GPU/TPU execution engine. Deploy it only behind a trusted HTTPS reverse proxy or private tunnel. The client does not claim a successful remote execution without a provider response.

## Autonomous engineering loop

The GitHub workflow selects one unchecked backlog task, builds a bounded whole-file context, asks the configured gateway for a unified diff, validates paths through the patch guard, and applies the patch in the runner workspace. Ruff, strict mypy, and pytest must pass before commit. A single bounded LLM repair attempt is permitted after a failed quality gate; all gates are rerun, and a failed repair is never committed. Temporary patch and CI logs are ignored by Git.

A provider-driven autonomous repair cycle has not yet been observed end-to-end. Cloud API keys or a registered self-hosted Ollama runner remain external prerequisites.

## Current non-goals and gaps

- SQLite memory persistence is local; distributed replication and encryption-at-rest are not implemented.
- The live runtime health CLI reports provider discovery and device status; `lsqdev` and `qswarm` are explicitly labeled bootstrap examples, not live hardware/agent state.
- Provider retries, cancellation of IBM Quantum jobs, and capability-aware workload scheduling remain backlog items.
- A successful test run validates software behavior against isolated test doubles; it is not proof of physical QPU or remote worker availability.
