# Quanta OS

**Quanta OS** is an AI-first hybrid quantum–classical software-defined runtime framework connecting agents, classical services, and quantum-compute backends through explicit interfaces.

> Research and engineering project. Hardware access, provider credentials, and deployment require separate configuration. Local software tests do not imply physical quantum execution.

## Implemented subsystems

- **Core runtime:** asynchronous QBus with bounded backpressure, wildcard routing, lifecycle health and handler-error counters; concurrent-safe hardware registry; kernel lifecycle, signed-manifest dispatch, and bounded live hardware probes.
- **HAL:** backend contracts and IBM Quantum/remote worker drivers. Includes an authenticated stdlib remote-worker reference daemon with pluggable executor and health callbacks; it is not a bundled GPU/TPU runtime.
- **Agent services:** signed agent identity, guild directory, federated coordination, a bounded LLM task runner, and episodic/procedural memory with optional encrypted SQLite persistence.
- **LLM gateway:** configurable free-first provider routing for OpenRouter free router, explicitly keyed Groq/Gemini endpoints, and local Ollama. Provider order, models, and timeouts are configurable; free-tier limits and model availability remain external.
- **Quantum workflow:** typed portable circuit IR and a Qiskit circuit compiler with gate, qubit, parameter, basis-gate and connectivity validation.
- **Developer interface:** quanta-sh diagnostics plus quanta-mcp, an MCP stdio server exposing memory-backed agent tasks, configured LLM chat, hardware inventory/health, Qiskit circuit optimization and simulation, and explicit live QPU execution through HAL.

## Current limitations

MCP client integration, provider-specific scheduling/routing beyond Qiskit transpilation, distributed memory replication, secure aggregation, differential privacy, and production GPU/TPU execution are not implemented. The federated engine is a validated local FedAvg coordinator, not a privacy-preserving distributed training system. lsqdev and qswarm show bootstrap examples, not live resources.

The project is an experimental research framework, not a production operating system or a guarantee of quantum hardware access. LLM chat only uses configured endpoints; no provider is silently added and paid/free-tier quotas remain provider-controlled.

## Live runtime health

quanta-sh runtime-health loads configured drivers, discovers provider hardware, verifies registry signatures, and performs bounded health probes. It requires a hex-encoded kernel signing secret in QUANTA_KERNEL_SECRET. IBM discovery is enabled with IBM_QUANTUM_TOKEN. Remote endpoints are configured as a JSON array in QUANTA_REMOTE_WORKERS with url, auth_token, and optional region/cluster. Secrets are never printed. No-provider runs report NO_DEVICES and exit nonzero.

## MCP server

Install the package with `python -m pip install -e .[dev]`, then configure `QUANTA_KERNEL_SECRET` as a hex-encoded secret of at least 16 bytes. Optionally set `IBM_QUANTUM_TOKEN` and `QUANTA_REMOTE_WORKERS` to discover live provider hardware. Launch `quanta-mcp` as an MCP stdio server from a compatible client configuration. It exposes `quanta.agent.run` (bounded LLM task with up to five tool rounds/ten calls, recent memory and episode persistence; QPU execution/submission tools require `allow_hardware_execution=true`), `quanta.llm.chat` (configured provider pool), `quanta.hardware.list`, `quanta.runtime.health`, `quanta.quantum.compile`, `quanta.quantum.optimize` (Qiskit transpilation with optional backend basis/coupling constraints), `quanta.quantum.simulate` (bounded local Qiskit statevector), and `quanta.quantum.execute`, `quanta.quantum.submit`, `quanta.job.status`, and `quanta.job.cancel`. Job state/results persist in the configured SQLite ledger and in-flight jobs are marked interrupted after process restart. MCP stdio inputs are capped at 1 MiB and serialized responses at 5 MiB. Tool calls run concurrently (maximum eight). Client cancellation stops LLM failover after the in-flight provider request returns, and cancels active QPU runtime work; IBM remote-job cancellation depends on provider response. Execute requires an explicit registered QPU serial, validates the circuit IR and QPU capacity, limits shots to 100,000, and submits OpenQASM through the running kernel/HAL; the IBM HAL transpiles for the selected backend. Provider execution can incur charges. The server does not expose a network listener.

## Container build

The container runs the MCP stdio process as a non-root user; it does not publish a network port. The example env config stores agent memory and quantum job state in /data; attach a named Docker volume to keep both databases across container restarts. Build with `docker build -t quanta-os:latest .`. Copy `.env.example` to `.env`, generate a new 32-byte hex kernel secret, and add only the provider credentials you actually use. Launch from an MCP client using a Docker stdio command such as:

\`\`\`json
{
  "mcpServers": {
    "quanta-os": {
      "command": "docker",
      "args": ["run", "--rm", "-i", "--env-file", "/absolute/path/to/quanta-os/.env", "-v", "quanta-memory:/data", "quanta-os:latest"]
    }
  }
}
\`\`\`

Keep `.env` out of version control and restrict file permissions. The container runs with provider credentials passed as environment variables; use your platform's secret injection for deployed environments instead of committing env files.

## Durable agent memory

\`\`\`python
import os

from quanta.agents.memory.fabric import QuantaMemoryFabric

memory = QuantaMemoryFabric(
    qvm_serial="QVM-LOCAL",
    database_path="./quanta-memory.db",
    encryption_key=os.environ["QUANTA_MEMORY_KEY"],
)
\`\`\`

The MCP agent.run tool stores completed LLM tasks as episodes, includes up to five recent task records as optional context, and rejects duplicate task IDs. Set QUANTA_MEMORY_DB to a SQLite path and QUANTA_MEMORY_KEY to a generated Fernet key for persistent encrypted payloads. Episodes are append-once and duplicate IDs fail. Skill capsules require peer approval before persistence. This is local persistence. Pass a Fernet key to encrypt episodic/skill payloads at rest; generate one with python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())' and store it in a secret manager. Indexed identifiers, QBus URI, timestamps, and guild metadata remain plaintext; key rotation is supported through an atomic SQLite payload rewrite; distributed replication and metadata encryption are not implemented.

## Development

Python 3.11+:

\`\`\`bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
ruff check src tests
mypy --strict src
pytest -q
python -m build --no-isolation
\`\`\`

CI runs lint, strict type checking, tests, package build, and dependency audit on pushes and pull requests. Engineering changes are developed and reviewed directly; there is no scheduled autonomous patch/repair loop. The quanta-mcp command uses stdio, requires QUANTA_KERNEL_SECRET, and discovers providers configured by IBM_QUANTUM_TOKEN and QUANTA_REMOTE_WORKERS.

## Policies

- License: [MIT](LICENSE)
- Security reporting: [SECURITY.md](SECURITY.md)
- Real backend integrations fail clearly when unavailable; no fake hardware is substituted.
- Provider-specific behavior remains behind HAL/service interfaces; execution, credentials, and side effects are explicit.

## Roadmap

1. Add capability-aware circuit optimization, routing, and provider-specific compilation.
2. Add provider job persistence, cancellation tracking, and runtime recovery semantics.
3. Implement distributed memory and privacy-preserving federated learning.
4. Add deployment packaging, operational observability, multi-version CI, and opt-in real-provider tests.

See [architecture](docs/architecture.md) and [CI workflow](.github/workflows/ci.yml).
