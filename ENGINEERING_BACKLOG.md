# Quanta OS Engineering Backlog

This backlog is a manually maintained implementation and validation plan. Work is delivered as direct repository changes with CI checks and review; no scheduled autonomous patch or repair agent operates on this repository.

## Completed foundation

- [x] Signed hardware manifests and concurrent-safe registration.
- [x] IBM workload input validation, 1 MiB circuit payload and 100,000-shot caps, and provider-driver manifest binding.
- [x] QBus lifecycle, bounded backpressure, and publish/shutdown race protection.
- [x] Remote worker request validation, authentication, timeout bounds, strict daemon inventory validation, non-finite JSON rejection, and hardened reference HTTP server lifecycle.
- [x] Kernel runtime lifecycle, discovery, signed dispatch, and bounded health checks.
- [x] Signed agent identity, concurrent directory indexes, and federated input validation.
- [x] Local SQLite persistence for episodic memory and peer-approved skill capsules, with optional Fernet payload encryption, key-mode checks, owner-only database permissions, and atomic key rotation.
- [x] Provider-neutral free-first LLM gateway with configurable endpoint order/models/timeouts, bounded failover, sanitized errors, and HTTPS enforcement for remote endpoints.
- [x] CLI diagnostics, package build, dependency audit, and CI quality gates.
- [x] Portable quantum circuit IR with Qiskit lowering and qubit/basis/connectivity validation.

## Priority 1 — core product integration

- [x] Add MCP stdio protocol server exposing memory-backed agent tasks, configured LLM chat, hardware inventory, bounded runtime health, validated circuit compilation, Qiskit optimization, bounded local statevector simulation (20 qubits/2,048 operations), and explicit QPU execution through HAL.
- [x] Add persistent asynchronous QPU job submission/status/cancellation, result-size bounds, and restart interruption state.
- [x] Validate MCP initialization/client metadata, negotiate supported protocol versions, require handshake before tools/list or tools/call, and propagate cancellation notifications to live execution.
- [x] Dispatch up to eight MCP tool calls concurrently and cancel active work on stdio shutdown.
- [x] Bound MCP stdio reads to 1 MiB and responses to 5 MiB, reject nonstandard nonfinite JSON, and limit LLM chat messages and output tokens.
- [x] Enforce HTTPS for remote LLM endpoints and restrict plaintext HTTP to local loopback provider endpoints.
- [x] Connect compiler output to the kernel/HAL execution path with capability checks and explicit QPU selection via MCP.
- [ ] Add backend-aware transpilation, routing, gate decomposition, and scheduling.
- [x] Add end-to-end test for IR → compile → runtime → HAL driver response using a controlled test driver.
- [ ] Add real-provider smoke tests that are opt-in and clearly separate from default CI.

## Priority 2 — reliability and security

- [ ] Add end-to-end lifecycle/resource leak tests across QBus, runtime, drivers, and SQLite memory.
- [ ] Implement remote execution idempotency keys and documented cancellation semantics.
- [ ] Add provider capability checks and consistent driver diagnostics.
- [ ] Add distributed memory replication with conflict policy, authentication, and encryption.
- [ ] Add authenticated federated participant enrollment, secure aggregation, and privacy accounting.

## Priority 3 — usability and deployment

- [ ] Add live agent roster and operational swarm status rather than bootstrap examples.
- [x] Provide a non-root, multi-stage MCP stdio container image, env template, secret-exclusion rules, and Docker build gate. (Managed secrets, network TLS termination, and operational observability remain deployment-owner tasks.)
- [x] Add opt-in IBM Quantum provider discovery/health smoke test (no QPU workload submission).
- [ ] Complete live execution/cancellation smoke and operational deployment checks; default CI mocks validate contracts but do not prove QPU access.
- [ ] Publish stable API docs, versioning policy, and release automation.
- [x] Expand CI to Python 3.11/3.12, verify container image builds on 3.11, and enforce 80% minimum package coverage.
- [ ] Add performance benchmarks for QBus, registry concurrency, compiler lowering, and worker throughput.

Items are complete only when code, tests, documentation, and applicable CI gates are updated. Hardware-specific claims require a successful provider run; mocked tests are not evidence of live quantum execution.
