"""SQLite persistence adapter for Quanta episodic and procedural memory."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from collections.abc import Iterator
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from quanta.agents.memory.fabric import EpisodicRecord, SkillCapsule


class SQLiteMemoryStore:
    """Durable local store for validated memory records; no network or model access."""

    def __init__(self, database_path: str | Path) -> None:
        self.database_path = str(database_path)
        if self.database_path == ":memory:":
            raise ValueError("SQLiteMemoryStore requires a file path for durable storage.")
        Path(self.database_path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        with self._connection() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS episodes (
                    episode_id TEXT PRIMARY KEY,
                    qbus_uri TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    record_json TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS episodes_qbus_timestamp
                ON episodes (qbus_uri, timestamp)
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS skills (
                    skill_id TEXT PRIMARY KEY,
                    guild TEXT NOT NULL,
                    capsule_json TEXT NOT NULL
                )
                """
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=10.0)
        connection.row_factory = sqlite3.Row
        return connection

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def record_episode(self, record: EpisodicRecord) -> None:
        """Append an episode once; duplicate IDs are rejected rather than overwritten."""
        payload = record.model_dump_json()
        with self._lock, self._connection() as connection:
            try:
                connection.execute(
                    "INSERT INTO episodes (episode_id, qbus_uri, timestamp, record_json) "
                    "VALUES (?, ?, ?, ?)",
                    (record.episode_id, record.qbus_uri, record.timestamp.isoformat(), payload),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"Episode ID already exists: {record.episode_id}") from exc

    def query_episodes(
        self, qbus_uri: str | None = None, limit: int = 20
    ) -> list[EpisodicRecord]:
        if limit <= 0:
            return []
        with self._lock, self._connection() as connection:
            if qbus_uri is None:
                rows = connection.execute(
                    "SELECT record_json FROM episodes ORDER BY rowid DESC LIMIT ?", (limit,)
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT record_json FROM episodes WHERE qbus_uri = ? "
                    "ORDER BY rowid DESC LIMIT ?",
                    (qbus_uri, limit),
                ).fetchall()
        from quanta.agents.memory.fabric import EpisodicRecord

        return [EpisodicRecord.model_validate_json(row["record_json"]) for row in reversed(rows)]

    def commit_skill(self, capsule: SkillCapsule) -> None:
        """Persist a skill only after at least one peer approval."""
        if capsule.peer_approvals < 1:
            raise ValueError("SkillCapsule requires at least 1 peer verification before Tier 4 commit.")
        with self._lock, self._connection() as connection:
            connection.execute(
                "INSERT INTO skills (skill_id, guild, capsule_json) VALUES (?, ?, ?) "
                "ON CONFLICT(skill_id) DO UPDATE SET guild=excluded.guild, "
                "capsule_json=excluded.capsule_json",
                (capsule.skill_id, capsule.guild, capsule.model_dump_json()),
            )

    def list_skills(self, guild: str | None = None) -> list[SkillCapsule]:
        with self._lock, self._connection() as connection:
            if guild is None:
                rows = connection.execute(
                    "SELECT capsule_json FROM skills ORDER BY skill_id"
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT capsule_json FROM skills WHERE guild = ? ORDER BY skill_id",
                    (guild,),
                ).fetchall()
        from quanta.agents.memory.fabric import SkillCapsule

        return [SkillCapsule.model_validate_json(row["capsule_json"]) for row in rows]
