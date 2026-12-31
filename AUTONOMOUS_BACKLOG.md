# Quanta OS Autonomous Engineering Backlog

The autonomous engineer takes one high-value, testable task per run, prioritizes security/correctness, and continues through this queue. Add tasks as architecture and implementation mature. Completion requires implementation, tests, and all CI quality gates.

## P0 — correctness and security
- [x] Sign the complete canonical Quanta device manifest with HMAC; exclude mutable telemetry only; add tamper-detection tests for specs, status, device/driver identity, region, and endpoint metadata.
- [x] Tighten IBM workload shot validation to reject booleans, fractional floats, malformed numeric strings, and non-positive values before provider connection; add boundary tests.
- [x] Close QBus shutdown/publish race for producers blocked on a full queue; specify and test behavior for stop-before-start and repeated start/stop.
- [x] Audit remote worker authentication, endpoint routing, request validation, timeout handling, and exception leakage; implement concrete gaps with regression tests.
- [x] Audit registry serial allocation and concurrent registration for uniqueness and atomicity; add concurrency tests.

## P1 — runtime resilience
- [x] Add one bounded LLM repair pass after quality-gate failure, rerun all gates, and commit only a fully green candidate. (Implementation and CI validated; an actual provider-driven repair cycle remains to be exercised.)
- [x] Add kernel runtime coordinator for bus lifecycle, provider discovery, signed registry checks, HAL dispatch, and success/failure telemetry; test start/stop/restart/degraded paths.
- [x] Add optional SQLite durability for episodic memory and peer-approved skill capsules, with duplicate episode protection and restart tests.
- [x] Enforce HMAC Q-AIRM identity verification on secure directory registration and reject weak secrets/invalid serial indexes; add tamper tests.
- [x] Validate federated sample counts, score range, and finite/non-empty parameter vectors before aggregation.
- [x] Add structured health/status reporting for QBus, registry, hardware drivers, remote workers, and swarm directory with explicit unavailable/degraded states. (Runtime health includes bounded live probes, safe telemetry field summaries, and explicit timeout/error/no-device states.)
- [ ] Add retry/cancellation policies to provider and remote execution paths. LLM gateway now retries bounded transient HTTP (408/425/429/5xx) and transport failures per provider before failover, with regression coverage. Runtime dispatch and health probes plus remote HTTP calls have bounded timeouts; idempotent worker inventory/health GETs retry transient failures once. Discovery and IBM health probes are now time-bounded and IBM jobs are cancelled even mid-submission. IBM retry policy remains open.
- [x] Add strict LLM gateway configuration validation for provider URL schemes/userinfo/query/fragment, required provider fields, boolean flags, and integer retry bounds; regression tests cover malformed configurations. Provider credential diagnostics and device capability startup checks remain open.
- [ ] Add lifecycle tests covering start, partial failure, cleanup, restart, and resource leaks across core runtime components. (SQLite memory reload/connection lifecycle covered; cancelled/hung startup is covered; full component-wide leak testing remains open.)

## P2 — architecture and usability
- [x] Add live CLI runtime health discovery/probing with deterministic exit codes, secret-safe output, and remote endpoint schema validation.
- [x] Expand CLI into actionable inspect/health/registry/swarm/runtime diagnostics with deterministic exit codes and tests. (Provider config and live runtime health are available; bootstrap registry/swarm listings are explicitly marked non-live. A live swarm roster command remains a future refinement.)
- [x] Add end-to-end integration tests for QBus → scheduler/registry → selected driver → result/error path using isolated test doubles, without representing mocks as real hardware.
- [x] Add API and architecture docs for QVHR, Q-AIRM, federated engine, memory fabric, hardware abstraction, and security boundaries. (See `docs/architecture.md`; gaps and non-goals are explicit.)
- [x] Add dependency/security scanning in CI with `pip-audit --skip-editable` after reproducible wheel and sdist build gates; provider dependency availability and audit findings remain external/CI constraints.
- [ ] Review quantum IR/transpilation boundary and define executable interfaces plus explicit hardware/provider capability requirements before implementation.

## P3 — expansion
- [ ] Inspect project directives and phase plan; break the next unimplemented phase into small acceptance-tested backlog tasks and implement the first safe task autonomously.
- [ ] Add a roadmap review task to identify missing core features, risks, test coverage gaps, and prioritized implementation tasks.
