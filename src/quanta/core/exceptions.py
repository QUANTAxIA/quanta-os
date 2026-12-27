"""Explicit Quanta Kernel & Hardware Exceptions (Zero-Mock Enforcement)."""

from __future__ import annotations


class QuantaKernelError(Exception):
    """Base exception for all Quanta OS kernel faults."""


class QuantaHardwareUnreachableError(QuantaKernelError):
    """Raised when an underlying physical/cloud backend cannot be authenticated or reached."""

    def __init__(self, device_serial: str, backend_provider: str, diagnostic: str) -> None:
        self.device_serial = device_serial
        self.backend_provider = backend_provider
        self.diagnostic = diagnostic
        super().__init__(
            f"[{device_serial}] Backing provider '{backend_provider}' unreachable: {diagnostic}"
        )


class QuantaSerializationError(QuantaKernelError):
    """Raised when hardware or agent serialization invariants are violated."""


class QuantaSwarmSecurityError(QuantaKernelError):
    """Raised when an agent or device fails cryptographic manifest verification."""
