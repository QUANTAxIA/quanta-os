# Quanta OS Autonomous Engineering Backlog

The autonomous agent takes one high-value, testable task per run, prioritizes security/correctness, and continues through this queue. Add tasks as architecture and implementation mature. Completion requires implementation, tests, and all CI quality gates.

## P0 — correctness and security
- [ ] Sign the complete canonical Quanta device manifest with HMAC; exclude mutable telemetry only; add tamper-detection tests for specs, status, device/driver identity, region, and endpoint metadata.
- [ ] Tighten IBM workload shot validation to reject booleans, fractional floats, malformed numeric strings, and non-positive values before provider connection; add boundary tests.
- [ ] Close QBus shutdown/publish race for producers blocked on a full queue; specify and test behavior for stop-before-start and repeated start/stop.
- [ ] Audit remote worker authentication, endpoint routing, request validation, timeout handling, and exception leakage; implement concrete gaps with regression tests.
- [ ] Audit registry serial allocation and concurrent registration for uniqueness and atomicity; add async/concurrency tests.

## P1 — runtime resilience
- [ ] Add structured health/status reporting for QBus, registry, hardware drivers, remote workers, and swarm directory with explicit unavailable/degraded states.
- [ ] Add timeout, retry, cancellation, and bounded-backpressure policies to provider and remote execution paths; test cancellation and timeout behavior.
- [ ] Add configuration validation and startup diagnostics for missing/invalid provider credentials and unsupported device capabilities.
- [ ] Add lifecycle tests covering start, partial failure, cleanup, restart, and resource leaks across core runtime components.

## P2 — architecture and usability
- [ ] Expand CLI into actionable inspect/health/registry/swarm/runtime diagnostics with deterministic exit codes and tests.
- [ ] Add end-to-end integration tests for QBus → scheduler/registry → selected driver → result/error path using isolated test doubles, without representing mocks as real hardware.
- [ ] Add API and architecture docs for QVHR, Q-AIRM, federated engine, memory fabric, hardware abstraction, and security boundaries.
- [ ] Establish reproducible packaging/build checks and dependency/security scanning in CI.
- [ ] Review quantum IR/transpilation boundary and define executable interfaces plus explicit hardware/provider capability requirements before implementation.

## P3 — expansion
- [ ] Inspect project directives and phase plan; break the next unimplemented phase into small acceptance-tested backlog tasks and implement the first safe task autonomously.
- [ ] Add a roadmap review task to identify missing core features, risks, test coverage gaps, and prioritized implementation tasks; persist discoveries in this backlog.
