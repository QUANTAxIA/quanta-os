"""4-Tier Persistent Distributed Memory Fabric (Q-MEM) backed by QVM-*."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

from quanta.agents.memory.sqlite_store import SQLiteMemoryStore


class EpisodicRecord(BaseModel):
    """Tier 2 immutable execution trace."""

    episode_id: str
    agent_serial: str
    qbus_uri: str
    task_summary: str
    action_taken: str
    fidelity_outcome: float
    latency_ms: float
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    metadata: dict[str, Any] = Field(default_factory=dict)


class SkillCapsule(BaseModel):
    """Tier 4 verified procedural skill distilled across the swarm."""

    skill_id: str
    author_agent_serial: str
    guild: str
    name: str
    trigger_pattern: str
    executable_procedure: str
    verified_fidelity_gain: float
    peer_approvals: int = 0


class QuantaMemoryFabric:
    """Coordinates Working, Episodic, Semantic Graph, and Procedural memory across agents."""

    def __init__(
        self,
        qvm_serial: str,
        database_path: str | None = None,
        encryption_key: bytes | str | None = None,
    ) -> None:
        self.qvm_serial = qvm_serial
        self._persistent_store = (
            SQLiteMemoryStore(database_path, encryption_key=encryption_key)
            if database_path
            else None
        )
        if encryption_key is not None and database_path is None:
            raise ValueError("Memory encryption requires a persistent database_path.")
        self._working_buffers: dict[str, list[dict[str, Any]]] = {}
        self._episodic_ledger: list[EpisodicRecord] = []
        self._semantic_edges: list[tuple[str, str, str, dict[str, Any]]] = []
        self._procedural_skills: dict[str, SkillCapsule] = {}

    def push_working_context(self, agent_serial: str, item: dict[str, Any], max_items: int = 32) -> None:
        buf = self._working_buffers.setdefault(agent_serial, [])
        buf.append(item)
        if len(buf) > max_items:
            del buf[0 : len(buf) - max_items]

    def get_working_context(self, agent_serial: str) -> list[dict[str, Any]]:
        return list(self._working_buffers.get(agent_serial, []))

    def record_episode(self, record: EpisodicRecord) -> None:
        if self.has_episode(record.episode_id):
            raise ValueError(f"Episode ID already exists: {record.episode_id}")
        if self._persistent_store is not None:
            self._persistent_store.record_episode(record)
        self._episodic_ledger.append(record)

    def rotate_encryption_key(
        self, old_key: bytes | str | None, new_key: bytes | str | None
    ) -> None:
        """Rotate the persistent SQLite payload encryption key atomically."""
        if self._persistent_store is None:
            raise ValueError("Encryption key rotation requires a persistent SQLite database.")
        self._persistent_store.rotate_encryption_key(old_key, new_key)

    def has_episode(self, episode_id: str) -> bool:
        """Return whether an episode/task ID is already recorded."""
        if self._persistent_store is not None:
            return self._persistent_store.has_episode(episode_id)
        return any(record.episode_id == episode_id for record in self._episodic_ledger)

    def query_episodes(self, qbus_uri: str | None = None, limit: int = 20) -> list[EpisodicRecord]:
        if limit <= 0:
            return []
        if self._persistent_store is not None:
            return self._persistent_store.query_episodes(qbus_uri=qbus_uri, limit=limit)
        items = self._episodic_ledger
        if qbus_uri is not None:
            items = [e for e in items if e.qbus_uri == qbus_uri]
        return items[-limit:]

    def upsert_knowledge_edge(
        self, subject: str, predicate: str, obj: str, attrs: dict[str, Any] | None = None
    ) -> None:
        self._semantic_edges.append((subject, predicate, obj, attrs or {}))

    def commit_skill_capsule(self, capsule: SkillCapsule) -> None:
        if capsule.peer_approvals < 1:
            raise ValueError("SkillCapsule requires at least 1 peer verification before Tier 4 commit.")
        if self._persistent_store is not None:
            self._persistent_store.commit_skill(capsule)
        self._procedural_skills[capsule.skill_id] = capsule

    def list_skills(self, guild: str | None = None) -> list[SkillCapsule]:
        if self._persistent_store is not None:
            return self._persistent_store.list_skills(guild=guild)
        skills = list(self._procedural_skills.values())
        if guild is not None:
            return [s for s in skills if s.guild == guild]
        return skills
