# Quanta OS Architecture and Trust Boundaries

## Runtime path

QuantaKernelRuntime owns QBus lifecycle and hardware discovery. Each configured HAL driver discovers provider devices and registers signed QuantaDeviceManifest objects with QuantaHardwareRegistry. Dispatch requires a valid signature, matching registration binding, and an owning driver. Runtime emits workload-started, completed, and failed events.

States are STOPPED, STARTING, RUNNING, DEGRADED, and STOPPING. Provider discovery failures preserve successful discoveries and report sanitized error types. Dispatch and health probes are bounded by timeouts.

## Core services

- **QBus:** bounded async queue, exact/prefix routing, serialized shutdown admission, lifecycle and handler counters.
- **Q-VHR:** HMAC signature over canonical manifest data; mutable telemetry is excluded. Duplicate identical discovery is idempotent; serial collisions with differing configuration fail.
- **Q-AIRM:** signed identity validation before secure directory registration; directory indexes are lock-protected.
- **Q-MEM:** process-local working/semantic buffers and optional SQLite persistence for episodic records and peer-approved skills.
- **LLM gateway:** ordered Gemini, Groq, OpenRouter and local Ollama endpoints; missing keys are skipped and errors sanitized. Cloud endpoints require HTTPS; plaintext HTTP is restricted to local loopback Ollama endpoints.
- **Federated engine:** round-checked sample-weighted FedAvg over validated parameter deltas. Secure aggregation, differential privacy and authenticated participant enrollment are not implemented.
- **Quantum IR/compiler:** typed circuit description compiled into Qiskit QuantumCircuit. Validates qubit references, gate parameters, supported basis gates and two-qubit coupling before producing a circuit. It does not claim to optimize or transpile for a live backend.

## HAL and external trust

### IBM Quantum

The IBM driver uses the ibm_quantum_platform channel and requires IBM_QUANTUM_TOKEN, optionally IBM_QUANTUM_INSTANCE. Live discovery and execution require provider credentials/connectivity.

### Remote classical workers

RemoteComputeNodeDriver accepts endpoint objects with url, auth_token, optional region and cluster. HTTPS is required except loopback development. URL userinfo, query strings and fragments are rejected before bearer-token use. Inventory class, slot identifiers, metrics and generations are validated. Workload payloads must be finite JSON objects no larger than 1 MB. Idempotent inventory/health GETs retry transient failures once; execution POSTs are not retried to avoid duplicate jobs.

The stdlib reference daemon implements inventory, execute and health routes, constant-time bearer-token comparison, strict inventory shape/slot validation, bounded request/response JSON, non-finite value rejection, a 32-handler concurrency cap (configurable up to 128), and pluggable callbacks. It binds no TLS itself; use a trusted HTTPS reverse proxy or private tunnel. It does not emulate hardware or bundle a GPU/TPU engine. Deploy behind trusted HTTPS or a private tunnel with a real executor.

## Deployment baseline

The Docker image is multi-stage built and runs the MCP process as a non-root user. It uses stdio and publishes no network port. Provider credentials are injected through environment variables; production orchestration should use a managed secret store, restrict filesystem access, and apply organization-specific egress policy. The reference image does not include a GPU runtime, quantum hardware SDK credentials, or a persistent job database.

## Current gaps

- MCP stdio server exposes configured LLM chat, hardware inventory, bounded live runtime health probes, validated OpenQASM compilation, Qiskit optimization with optional backend basis/coupling maps (100 qubit/5,000 operation limit), local Qiskit statevector simulation up to 20 qubits and 2,048 operations, and explicit live QPU execution via the kernel runtime. QPU workloads can be submitted asynchronously, polled, and cancelled through a SQLite-backed job ledger; jobs active at process restart are marked INTERRUPTED and are not automatically replayed. Chat only uses explicitly configured gateway providers and enforces request limits, 1 MiB input and 5 MiB response caps, and strict JSON output. MCP client integration, network transports, and distributed job persistence are not implemented.
- Quantum IR is a validated circuit front end, not hardware-aware optimization, scheduling, routing or a provider-specific transpiler.
- Memory persistence is local SQLite. Optional Fernet encryption protects serialized episode and skill payload bodies; index fields (episode/skill IDs, QBus URI, timestamps, guild) remain plaintext. The key is caller-supplied, and a key fingerprint in local config prevents accidental wrong-key/plaintext opens. Key rotation atomically decrypts/re-encrypts episode and skill payloads in one SQLite transaction. Distributed replication and metadata encryption are not implemented.
- Federated aggregation is not secure aggregation and does not provide differential privacy.
- CLI bootstrap device/agent listings are examples, not live hardware or running agents.
- CI tests software behavior against isolated doubles; passing tests do not prove physical QPU or remote-worker availability.
- No scheduled autonomous patch generation or repair workflow is present. Repository changes are made and reviewed directly.
