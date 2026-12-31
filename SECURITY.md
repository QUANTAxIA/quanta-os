# Security Policy

## Supported versions

Security fixes are currently accepted for the latest version on the `main` branch. This is an experimental research framework; no production support or service-level guarantee is provided.

## Reporting a vulnerability

Please do not disclose exploitable vulnerabilities in public issues. Report them privately to the repository owner through GitHub's **Report a vulnerability** feature, if enabled, or contact the maintainers through a private GitHub communication channel.

Include the affected component and version/commit, impact, reproduction steps, and any suggested mitigation. Avoid including live API keys, quantum-provider credentials, worker bearer tokens, or other secrets.

## Scope

Potentially sensitive areas include provider credential handling, remote worker authentication and URL validation, signed device manifests, agent identity verification, MCP stdio execution boundaries, quantum job result databases, memory encryption/key rotation, and GitHub Actions permissions.

Agent tasks can call allowlisted MCP tools in a bounded loop (five rounds/ten calls). Hardware submission/execution tools are unavailable to the model unless the MCP caller explicitly sets `allow_hardware_execution=true`; the handlers still validate circuit, backend, and shot limits.

The job ledger is stored in an owner-only SQLite file and records job state/results, not the original circuit prompt or provider credentials. Job results may still be sensitive. Q-MEM can encrypt episode and skill payloads with Fernet; indexes and metadata remain plaintext. Keep database files and keys in protected storage, and back up them together only through a trusted encrypted backup process.

We will acknowledge reports as practical and assess remediation on a best-effort basis. No coordinated disclosure timeline is guaranteed for this pre-release project.
