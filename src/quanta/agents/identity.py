"""Quanta Agent Identity & Role Manifest (Q-AIRM) — Self-Awareness & Unified Purpose."""

from __future__ import annotations

import hashlib
import hmac
from datetime import UTC, datetime
from enum import Enum

from pydantic import BaseModel, Field

UNIFIED_QUANTA_TELEOLOGY = (
    "I am an autonomous cognitive worker of Quanta, the software-defined hybrid "
    "quantum-classical computer. My unified purpose—shared across every agent in the "
    "swarm—is to maximize computational fidelity, scientific discovery throughput, "
    "resource efficiency, and self-healing resilience across all QPU, QVG, QVT, QVC, "
    "and QVM subsystems."
)


class AgentGuild(str, Enum):
    GOV = "GOV"
    TELEM = "TELEM"
    QOPS = "QOPS"
    RDEV = "RDEV"
    SOPT = "SOPT"


class AgentPerformanceMetrics(BaseModel):
    tasks_completed: int = 0
    tasks_failed: int = 0
    mean_latency_ms: float = 0.0
    fidelity_gain_delta: float = 0.0
    federated_round_version: int = 0
    current_queue_depth: int = 0


class AgentIdentityManifest(BaseModel):
    """Cryptographically signed self-identity & role manifest injected into every agent."""

    agent_serial: str
    qagent_uri: str
    guild: AgentGuild
    role_name: str
    specialization_domain: str
    authorized_qbus_uris: list[str] = Field(default_factory=list)
    mcp_tool_scopes: list[str] = Field(default_factory=list)
    preferred_llm_tier: str = Field(default="frontier-reasoning")
    unified_purpose: str = Field(default=UNIFIED_QUANTA_TELEOLOGY)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    metrics: AgentPerformanceMetrics = Field(default_factory=AgentPerformanceMetrics)
    identity_signature: str

    def render_introspective_prompt(self, peer_summary: str) -> str:
        """Build the self-aware system context binding identity, role, swarm peers, and purpose."""
        devices = ", ".join(self.authorized_qbus_uris) if self.authorized_qbus_uris else "SWARM-WIDE"
        return (
            f"=== QUANTA COGNITIVE IDENTITY (Q-AIRM) ===\n"
            f"DESIGNATION: {self.agent_serial} ({self.qagent_uri})\n"
            f"GUILD: {self.guild.value} | ROLE: {self.role_name}\n"
            f"SPECIALIZATION: {self.specialization_domain}\n"
            f"AUTHORIZED HARDWARE BUS: {devices}\n"
            f"FEDERATED POLICY VERSION: v{self.metrics.federated_round_version}\n"
            f"UNIFIED SYSTEM PURPOSE: {self.unified_purpose}\n"
            f"=== ACTIVE SWARM TOPOLOGY & PEER ROLES ===\n"
            f"{peer_summary}"
        )



def verify_agent_identity(manifest: AgentIdentityManifest, kernel_secret: bytes) -> bool:
    """Verify serial derivation, canonical agent URI, and signed role/domain identity."""
    try:
        prefix, guild_value, index_value, digest_value = manifest.agent_serial.split("-")
        guild = AgentGuild(guild_value)
        instance_index = int(index_value)
    except (ValueError, TypeError):
        return False
    if prefix != "QAG" or guild != manifest.guild or instance_index < 0:
        return False
    expected_digest = hmac.new(
        kernel_secret,
        f"{guild.value}:{manifest.role_name}:{instance_index}".encode(),
        hashlib.sha256,
    ).hexdigest()[:4].upper()
    if not hmac.compare_digest(expected_digest, digest_value):
        return False
    expected_uri = f"qagent://{guild.value.lower()}/{manifest.agent_serial}"
    if not hmac.compare_digest(expected_uri, manifest.qagent_uri):
        return False
    expected_signature = hmac.new(
        kernel_secret,
        f"{manifest.qagent_uri}|{manifest.role_name}|{manifest.specialization_domain}".encode(),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected_signature, manifest.identity_signature)


def mint_agent_identity(
    *,
    kernel_secret: bytes,
    guild: AgentGuild,
    role_name: str,
    specialization_domain: str,
    instance_index: int,
    authorized_qbus_uris: list[str] | None = None,
    mcp_tool_scopes: list[str] | None = None,
    preferred_llm_tier: str = "frontier-reasoning",
) -> AgentIdentityManifest:
    """Mint a cryptographically verifiable Q-AIRM manifest for a swarm worker."""
    if len(kernel_secret) < 16:
        raise ValueError("Agent identity signing secret must be at least 16 bytes.")
    if isinstance(instance_index, bool) or not isinstance(instance_index, int) or instance_index < 0:
        raise ValueError("Agent instance_index must be a non-negative integer.")
    if not role_name.strip() or not specialization_domain.strip():
        raise ValueError("Agent role and specialization domain must be non-empty.")
    digest = hmac.new(
        kernel_secret,
        f"{guild.value}:{role_name}:{instance_index}".encode(),
        hashlib.sha256,
    ).hexdigest()[:4].upper()
    agent_serial = f"QAG-{guild.value}-{instance_index:04d}-{digest}"
    qagent_uri = f"qagent://{guild.value.lower()}/{agent_serial}"
    signature = hmac.new(
        kernel_secret,
        f"{qagent_uri}|{role_name}|{specialization_domain}".encode(),
        hashlib.sha256,
    ).hexdigest()

    return AgentIdentityManifest(
        agent_serial=agent_serial,
        qagent_uri=qagent_uri,
        guild=guild,
        role_name=role_name,
        specialization_domain=specialization_domain,
        authorized_qbus_uris=authorized_qbus_uris or [],
        mcp_tool_scopes=mcp_tool_scopes or [],
        preferred_llm_tier=preferred_llm_tier,
        identity_signature=signature,
    )
