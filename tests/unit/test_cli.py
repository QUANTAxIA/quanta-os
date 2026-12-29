"""Command-line diagnostics tests."""

from typer.testing import CliRunner

from quanta.interfaces.cli import app

runner = CliRunner()


def test_llm_health_reports_no_providers_without_secrets(monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("OLLAMA_API_KEY", raising=False)
    class EmptyGateway:
        def health(self):
            return {"configured": 0, "providers": []}

    monkeypatch.setattr("quanta.interfaces.cli.LLMGateway", EmptyGateway)
    result = runner.invoke(app, ["llm-health"])
    assert result.exit_code == 0
    assert "No inference providers configured" in result.output


def test_llm_health_reports_configured_provider_without_token(monkeypatch) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "test-secret-token")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("OLLAMA_API_KEY", raising=False)
    result = runner.invoke(app, ["llm-health"])
    assert result.exit_code == 0
    assert "groq" in result.output
    assert "openai/gpt-oss-120b" in result.output
    assert "test-secret-token" not in result.output


def test_bootstrap_hardware_listing_is_explicitly_non_live() -> None:
    result = runner.invoke(app, ["lsqdev"])
    assert result.exit_code == 0
    assert "NOT LIVE" in result.output
    assert "UNREACHABLE" in result.output


def test_bootstrap_swarm_listing_is_explicitly_non_running() -> None:
    result = runner.invoke(app, ["qswarm"])
    assert result.exit_code == 0
    assert "NOT RUNNING" in result.output
    assert "sample identities" in result.output


def test_cli_rejects_malformed_kernel_secret(monkeypatch) -> None:
    monkeypatch.setenv("QUANTA_KERNEL_SECRET", "not-hex")
    result = runner.invoke(app, ["lsqdev"])
    assert result.exit_code == 2
    assert "must be hexadecimal" in result.output


def test_cli_rejects_short_kernel_secret(monkeypatch) -> None:
    monkeypatch.setenv("QUANTA_KERNEL_SECRET", "abcd")
    result = runner.invoke(app, ["qswarm"])
    assert result.exit_code == 2
    assert "at least 16 bytes" in result.output


def test_runtime_health_requires_kernel_signing_secret(monkeypatch) -> None:
    monkeypatch.delenv("QUANTA_KERNEL_SECRET", raising=False)
    monkeypatch.delenv("IBM_QUANTUM_TOKEN", raising=False)
    monkeypatch.delenv("QUANTA_REMOTE_WORKERS", raising=False)
    result = runner.invoke(app, ["runtime-health"])
    assert result.exit_code == 2
    assert "QUANTA_KERNEL_SECRET is required" in result.output


def test_runtime_health_reports_no_live_devices_without_provider_config(monkeypatch) -> None:
    monkeypatch.setenv("QUANTA_KERNEL_SECRET", "0123456789abcdef0123456789abcdef")
    monkeypatch.delenv("IBM_QUANTUM_TOKEN", raising=False)
    monkeypatch.delenv("QUANTA_REMOTE_WORKERS", raising=False)
    result = runner.invoke(app, ["runtime-health"])
    assert result.exit_code == 1
    assert "Runtime state: RUNNING" in result.output
    assert "Hardware state: NO_DEVICES" in result.output
    assert "Configured drivers: none" in result.output


def test_runtime_health_rejects_invalid_remote_worker_schema(monkeypatch) -> None:
    monkeypatch.setenv("QUANTA_KERNEL_SECRET", "0123456789abcdef0123456789abcdef")
    monkeypatch.delenv("IBM_QUANTUM_TOKEN", raising=False)
    monkeypatch.setenv("QUANTA_REMOTE_WORKERS", '[{"url":123,"auth_token":"secret"}]')
    result = runner.invoke(app, ["runtime-health"])
    assert result.exit_code == 2
    assert "requires string url and auth_token" in result.output
