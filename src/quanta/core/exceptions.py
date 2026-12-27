"""Typed exceptions used throughout the Quanta OS runtime."""


class QuantaError(Exception):
    """Base exception for Quanta OS."""


class QuantaSerializationError(QuantaError):
    """Raised when hardware manifest serialization or validation fails."""


class QuantaBackendUnavailable(QuantaError):
    """Raised when a configured compute backend cannot be reached."""


class QuantaConfigurationError(QuantaError):
    """Raised for invalid or incomplete runtime configuration."""
