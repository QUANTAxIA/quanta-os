# Quanta OS

**Quanta OS** is an AI-first, hybrid quantum–classical software-defined operating system framework. This repository is the development foundation for a modular runtime that connects autonomous agents, classical services, and quantum compute backends through explicit interfaces.

> Research and engineering project. Quantum hardware access, provider credentials, and production deployment require separate configuration. No hardware execution is implied by local simulation or interface availability.

## Current architecture

- **Core runtime** — asynchronous message bus with bounded backpressure, wildcard routing, lifecycle health, and handler-error counters; concurrent-safe component registry, typed runtime exceptions, and a kernel runtime coordinating discovery, lifecycle, signed-manifest HAL dispatch, and bounded live hardware health probes with safe degraded-state reporting.
- **Hardware abstraction layer (HAL)** — backend contracts and driver boundaries for IBM Quantum and remote workers, including an authenticated stdlib reference daemon with pluggable compute execution.
- **Agent services** — HMAC-verifiable identity manifests, guild directory with concurrent-safe updates, federated coordination, and multi-tier memory fabric with optional local SQLite persistence for episodic records and peer-approved skills.
- **Swarm kernel** — coordination primitives for multi-agent execution.
- **LLM gateway** — vendor-neutral free-first provider routing, failover, and local Ollama support.
- **MCP gateway** — planned; no MCP server/client integration is implemented in this repository yet.
- **Quantum IR and transpilation** — planned; no executable quantum IR/compiler pipeline is implemented yet.
- **Developer interface** — command-line entry point, provider configuration inspection (`quanta-sh llm-health`), and unit test suite.

## Autonomous engineering

The scheduled GitHub Actions workflow attempts one bounded backlog task every 15 minutes. A model-generated diff is applied only in the runner workspace, then Ruff, strict mypy, pytest, wheel/sdist build, and pip-audit gates run. Passing candidates are pushed to a run-specific branch and opened as a pull request; the workflow does not push autonomous changes directly to `main`. Provider-free runs safely skip generation and still validate the repository.

Configure one or more GitHub Actions secrets: `GEMINI_API_KEY`, `GROQ_API_KEY`, or `OPENROUTER_API_KEY`. The gateway tries providers in order and skips missing credentials. Free quotas and model availability are provider-controlled; all cloud inference may still exhaust or rate-limit. No paid provider is enabled.

For keyless local inference, install Ollama and pull a suitable model on a persistent self-hosted GitHub runner. Set repository variable `QUANTA_RUNNER` to that runner's label, plus optional `OLLAMA_BASE_URL` and `OLLAMA_MODEL`. Secure the runner and endpoint; do not expose local inference publicly. A GitHub-hosted runner's localhost is ephemeral and cannot access your personal computer.

See [autonomous LLM setup](docs/llm-autonomy.md), [engineering backlog](AUTONOMOUS_BACKLOG.md), and [autonomous progress](AUTONOMOUS_PROGRESS.md). The remote worker daemon is a protocol reference server, not a production GPU/TPU runtime; place it behind a trusted HTTPS reverse proxy or private tunnel and supply a real executor callback. Distributed memory replication, MCP integration, and quantum IR/compiler execution are not shipped in v0.1.0; see the backlog for implementation status.

## Project policies

- License: [MIT](LICENSE)
- Security vulnerability reporting: [SECURITY.md](SECURITY.md)
- This is an experimental research framework, not a production operating system or a guarantee of quantum hardware access.



## Live runtime health CLI

`quanta-sh runtime-health` loads configured provider drivers, discovers real hardware, verifies registry signatures, and runs bounded health probes. It requires a hex-encoded kernel signing secret (`QUANTA_KERNEL_SECRET`). IBM Quantum discovery is enabled when `IBM_QUANTUM_TOKEN` is set. Remote worker endpoints can be supplied as a JSON array in `QUANTA_REMOTE_WORKERS`, with each object containing `url` and `auth_token` plus optional `region`/`cluster`. Provider secrets are never printed. A no-provider run reports `NO_DEVICES` and exits nonzero rather than showing bootstrap samples as live resources.

## Durable agent memory

The memory fabric can persist episodic records and peer-approved skill capsules to a local SQLite database while keeping working context and semantic-edge buffers process-local:

```python
from quanta.agents.memory.fabric import QuantaMemoryFabric

memory = QuantaMemoryFabric(qvm_serial="QVM-LOCAL", database_path="./quanta-memory.db")
```

The database is created on first use. Episode IDs are unique and duplicate writes fail rather than silently overwrite history. Skill capsules require at least one peer approval before persistence. This is local persistence; distributed replication and encryption-at-rest are not yet implemented.

The CLI's `lsqdev` and `qswarm` commands render seeded example manifests/identities for inspection. They are explicitly labeled as bootstrap samples, not live hardware or running agents; live discovery requires provider setup and driver execution.

## Development

Python 3.11+ is intended.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
ruff check src tests scripts
mypy --strict src
pytest -q
python -m build --no-isolation
```

On Windows, activate the virtual environment with `.venv\\Scripts\\activate`.

## Principles

- Real backend integrations should fail clearly when unavailable; do not silently substitute fake hardware.
- Keep provider-specific behavior behind HAL and service interfaces.
- Make execution, credentials, and external side effects explicit.
- Validate changes with linting, type checking, and tests before merge or autonomous commit.

## Roadmap

1. Stabilize the core runtime, registry, and message bus.
2. Complete HAL contracts and backend diagnostics.
3. Expand agent identity, directory, memory, and federated coordination.
4. Integrate swarm scheduling, LLM routing, MCP tools, and quantum workflow compilation.
5. Add end-to-end tests and documented real-backend execution paths.

See [CI workflow](.github/workflows/ci.yml) for automated checks.
