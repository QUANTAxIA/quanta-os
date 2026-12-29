"""Live Swarm Topology Graph & Mutual Agent Discovery Service."""

from __future__ import annotations

from collections import defaultdict
from threading import RLock

from quanta.agents.identity import AgentGuild, AgentIdentityManifest, verify_agent_identity
from quanta.core.exceptions import QuantaSwarmSecurityError


class SwarmDirectory:
    """Real-time capability registry allowing 1,000+ agents to discover peers and coordinate."""

    def __init__(self, kernel_secret: bytes | None = None) -> None:
        if kernel_secret is not None and len(kernel_secret) < 16:
            raise ValueError("Swarm identity verification secret must be at least 16 bytes.")
        self._kernel_secret = kernel_secret
        self._agents: dict[str, AgentIdentityManifest] = {}
        self._by_guild: dict[AgentGuild, set[str]] = defaultdict(set)
        self._lock = RLock()

    def register(self, manifest: AgentIdentityManifest) -> None:
        if self._kernel_secret is not None and not verify_agent_identity(manifest, self._kernel_secret):
            raise QuantaSwarmSecurityError(
                f"Agent identity manifest failed verification: {manifest.agent_serial}."
            )
        with self._lock:
            previous = self._agents.get(manifest.agent_serial)
            if previous is not None and previous.guild != manifest.guild:
                self._by_guild[previous.guild].discard(manifest.agent_serial)
            self._agents[manifest.agent_serial] = manifest
            self._by_guild[manifest.guild].add(manifest.agent_serial)

    def deregister(self, agent_serial: str) -> None:
        with self._lock:
            manifest = self._agents.pop(agent_serial, None)
            if manifest is not None:
                self._by_guild[manifest.guild].discard(agent_serial)

    def get(self, agent_serial: str) -> AgentIdentityManifest:
        with self._lock:
            return self._agents[agent_serial]

    def find_peers(
        self,
        *,
        guild: AgentGuild | None = None,
        domain_keyword: str | None = None,
        qbus_uri: str | None = None,
        max_queue_depth: int | None = None,
    ) -> list[AgentIdentityManifest]:
        """Discover active peer agents matching guild, specialization, hardware binding, and load."""
        with self._lock:
            candidates = (
                [self._agents[s] for s in self._by_guild[guild] if s in self._agents]
                if guild is not None
                else list(self._agents.values())
            )
        results: list[AgentIdentityManifest] = []
        for agent in candidates:
            if domain_keyword and domain_keyword.lower() not in agent.specialization_domain.lower():
                continue
            if qbus_uri and agent.authorized_qbus_uris and qbus_uri not in agent.authorized_qbus_uris:
                continue
            if max_queue_depth is not None and agent.metrics.current_queue_depth > max_queue_depth:
                continue
            results.append(agent)

        results.sort(key=lambda a: (a.metrics.current_queue_depth, a.metrics.mean_latency_ms))
        return results

    def summarize_topology(self, exclude_serial: str | None = None) -> str:
        """Generate a compact topological overview of peer guilds and active worker counts."""
        with self._lock:
            lines: list[str] = [f"Total Active Cognitive Agents: {len(self._agents)}"]
            for guild in AgentGuild:
                serials = [
                    s for s in self._by_guild[guild]
                    if s in self._agents and self._agents[s].guild == guild and s != exclude_serial
                ]
                if not serials:
                    continue
                sample_roles = sorted({self._agents[s].role_name for s in serials})[:4]
                lines.append(
                    f"- Guild {guild.value} ({len(serials)} workers): {', '.join(sample_roles)}"
                )
            return "\n".join(lines)

    @property
    def total_agents(self) -> int:
        with self._lock:
            return len(self._agents)
