"""SQLite persistence adapter for Quanta episodic and procedural memory."""

from __future__ import annotations

import hashlib
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING

from cryptography.fernet import Fernet

if TYPE_CHECKING:
    from quanta.agents.memory.fabric import EpisodicRecord, SkillCapsule


class SQLiteMemoryStore:
    """Durable local store for validated memory records; no network or model access."""

    def __init__(self, database_path: str | Path, encryption_key: bytes | str | None = None) -> None:
        self.database_path = str(database_path)
        key_bytes = encryption_key.encode() if isinstance(encryption_key, str) else encryption_key
        self._cipher = Fernet(key_bytes) if key_bytes is not None else None
        key_fingerprint = hashlib.sha256(key_bytes).hexdigest() if key_bytes is not None else "plaintext"
        if self.database_path == ":memory:":
            raise ValueError("SQLiteMemoryStore requires a file path for durable storage.")
        Path(self.database_path).expanduser().resolve().parent.mkdir(
            parents=True, exist_ok=True, mode=0o700
        )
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
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS store_config (
                    config_key TEXT PRIMARY KEY,
                    config_value TEXT NOT NULL
                )
                """
            )
            current = connection.execute(
                "SELECT config_value FROM store_config WHERE config_key = 'payload_encryption'"
            ).fetchone()
            if current is None:
                existing_rows = connection.execute(
                    "SELECT (SELECT COUNT(*) FROM episodes) + (SELECT COUNT(*) FROM skills)"
                ).fetchone()[0]
                if self._cipher is not None and existing_rows:
                    raise ValueError(
                        "Cannot enable encryption on a populated legacy database without migration."
                    )
                connection.execute(
                    "INSERT INTO store_config (config_key, config_value) VALUES ('payload_encryption', ?)",
                    (key_fingerprint,),
                )
            elif current["config_value"] != key_fingerprint:
                raise ValueError("Memory database encryption mode or key does not match configuration.")
        os.chmod(self.database_path, 0o600)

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

    def _encode_payload(self, payload: str) -> str:
        """Encrypt record bodies at rest when an explicit Fernet key is configured."""
        if self._cipher is None:
            return payload
        return self._cipher.encrypt(payload.encode("utf-8")).decode("ascii")

    def _decode_payload(self, payload: str) -> str:
        """Decrypt persisted record bodies or fail closed on key/ciphertext mismatch."""
        if self._cipher is None:
            return payload
        return self._cipher.decrypt(payload.encode("ascii")).decode("utf-8")

    def record_episode(self, record: EpisodicRecord) -> None:
        """Append an episode once; duplicate IDs are rejected rather than overwritten."""
        payload = self._encode_payload(record.model_dump_json())
        with self._lock, self._connection() as connection:
            try:
                connection.execute(
                    "INSERT INTO episodes (episode_id, qbus_uri, timestamp, record_json) "
                    "VALUES (?, ?, ?, ?)",
                    (record.episode_id, record.qbus_uri, record.timestamp.isoformat(), payload),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"Episode ID already exists: {record.episode_id}") from exc

    def rotate_encryption_key(
        self, old_key: bytes | str | None, new_key: bytes | str | None
    ) -> None:
        """Atomically re-encrypt episode/skill bodies and update the key fingerprint."""
        old_bytes = old_key.encode() if isinstance(old_key, str) else old_key
        new_bytes = new_key.encode() if isinstance(new_key, str) else new_key
        old_cipher = Fernet(old_bytes) if old_bytes is not None else None
        new_cipher = Fernet(new_bytes) if new_bytes is not None else None
        old_fingerprint = hashlib.sha256(old_bytes).hexdigest() if old_bytes is not None else "plaintext"
        new_fingerprint = hashlib.sha256(new_bytes).hexdigest() if new_bytes is not None else "plaintext"

        with self._lock:
            with self._connection() as connection:
                current = connection.execute(
                    "SELECT config_value FROM store_config WHERE config_key = 'payload_encryption'"
                ).fetchone()
                if current is None or current["config_value"] != old_fingerprint:
                    raise ValueError("Current memory encryption key does not match rotation source.")
                episode_rows = connection.execute(
                    "SELECT episode_id, record_json FROM episodes"
                ).fetchall()
                skill_rows = connection.execute(
                    "SELECT skill_id, capsule_json FROM skills"
                ).fetchall()

                def transform(payload: str) -> str:
                    decoded = (
                        old_cipher.decrypt(payload.encode("ascii")).decode("utf-8")
                        if old_cipher is not None
                        else payload
                    )
                    return (
                        new_cipher.encrypt(decoded.encode("utf-8")).decode("ascii")
                        if new_cipher is not None
                        else decoded
                    )

                for row in episode_rows:
                    connection.execute(
                        "UPDATE episodes SET record_json = ? WHERE episode_id = ?",
                        (transform(row["record_json"]), row["episode_id"]),
                    )
                for row in skill_rows:
                    connection.execute(
                        "UPDATE skills SET capsule_json = ? WHERE skill_id = ?",
                        (transform(row["capsule_json"]), row["skill_id"]),
                    )
                connection.execute(
                    "UPDATE store_config SET config_value = ? WHERE config_key = 'payload_encryption'",
                    (new_fingerprint,),
                )
            self._cipher = new_cipher
            # Rewrite free pages so plaintext payload remnants are not left behind after encryption.
            with self._connection() as connection:
                connection.execute("PRAGMA secure_delete = ON")
                connection.execute("VACUUM")

    def has_episode(self, episode_id: str) -> bool:
        """Check the durable episode key without loading its payload."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT 1 FROM episodes WHERE episode_id = ?", (episode_id,)
            ).fetchone()
        return row is not None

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

        return [EpisodicRecord.model_validate_json(self._decode_payload(row["record_json"])) for row in reversed(rows)]

    def commit_skill(self, capsule: SkillCapsule) -> None:
        """Persist a skill only after at least one peer approval."""
        if capsule.peer_approvals < 1:
            raise ValueError("SkillCapsule requires at least 1 peer verification before Tier 4 commit.")
        with self._lock, self._connection() as connection:
            connection.execute(
                "INSERT INTO skills (skill_id, guild, capsule_json) VALUES (?, ?, ?) "
                "ON CONFLICT(skill_id) DO UPDATE SET guild=excluded.guild, "
                "capsule_json=excluded.capsule_json",
                (capsule.skill_id, capsule.guild, self._encode_payload(capsule.model_dump_json())),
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

        return [SkillCapsule.model_validate_json(self._decode_payload(row["capsule_json"])) for row in rows]
