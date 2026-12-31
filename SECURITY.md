# Security Policy

## Supported versions

Security fixes are currently accepted for the latest version on the `main` branch. This is an experimental research framework; no production support or service-level guarantee is provided.

## Reporting a vulnerability

Please do not disclose exploitable vulnerabilities in public issues. Report them privately to the repository owner through GitHub's **Report a vulnerability** feature, if enabled, or contact the maintainers through a private GitHub communication channel.

Include the affected component and version/commit, impact, reproduction steps, and any suggested mitigation. Avoid including live API keys, quantum-provider credentials, worker bearer tokens, or other secrets.

## Scope

Potentially sensitive areas include provider credential handling, remote worker authentication and URL validation, signed device manifests, agent identity verification, MCP stdio execution boundaries, provider credential handling, and GitHub Actions permissions.

We will acknowledge reports as practical and assess remediation on a best-effort basis. No coordinated disclosure timeline is guaranteed for this pre-release project.
