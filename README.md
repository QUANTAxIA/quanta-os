# Quanta OS

**Quanta OS** is an AI-first, hybrid quantum–classical software-defined operating system framework. This repository is the development foundation for a modular runtime that connects autonomous agents, classical services, and quantum compute backends through explicit interfaces.

> Research and engineering project. Quantum hardware access, provider credentials, and production deployment require separate configuration. No hardware execution is implied by local simulation or interface availability.

## Current architecture

- **Core runtime** — asynchronous message bus, component registry, and typed runtime exceptions.
- **Hardware abstraction layer (HAL)** — backend contracts and driver boundaries for IBM Quantum and remote workers.
- **Agent services** — agent identity and directory, federated coordination, and multi-tier memory fabric.
- **Swarm kernel** — coordination primitives for multi-agent execution.
- **LLM routing** — provider abstraction and routing layer for language-model services.
- **MCP gateway** — integration boundary for Model Context Protocol tools and plugins.
- **Quantum IR and transpilation** — intermediate representation and compiler pathway for quantum workflows.
- **Developer interface** — command-line entry point and unit test suite.

## Repository status

The source package is organized under `src/quanta/`. Work is staged in phases, with interfaces and integrations being developed incrementally. Treat functionality as experimental until the associated tests, backend credentials, and end-to-end checks have been run.

## Development

Python 3.11+ is intended.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
ruff check .
mypy src
pytest
```

On Windows, activate the virtual environment with `.venv\\Scripts\\activate`.

## Principles

- Real backend integrations should fail clearly when unavailable; do not silently substitute fake hardware.
- Keep provider-specific behavior behind HAL and service interfaces.
- Make execution, credentials, and external side effects explicit.
- Validate changes with linting, type checking, and tests before merging.

## Roadmap

1. Stabilize the core runtime, registry, and message bus.
2. Complete HAL contracts and backend diagnostics.
3. Expand agent identity, directory, memory, and federated coordination.
4. Integrate swarm scheduling, LLM routing, MCP tools, and quantum workflow compilation.
5. Add end-to-end tests and documented real-backend execution paths.

See [CI workflow](.github/workflows/ci.yml) for automated checks.
