import os
import stat
from datetime import UTC, datetime

import pytest
from cryptography.fernet import Fernet

from quanta.agents.memory.fabric import EpisodicRecord, QuantaMemoryFabric, SkillCapsule


def episode(index: int) -> EpisodicRecord:
    return EpisodicRecord(
        episode_id=f"episode-{index}",
        agent_serial="agent-1",
        qbus_uri="qbus://test",
        task_summary=f"task {index}",
        action_taken="completed",
        fidelity_outcome=1.0,
        latency_ms=10.0,
        timestamp=datetime.now(UTC),
    )


def test_episode_query_limit_zero_or_negative_is_empty() -> None:
    fabric = QuantaMemoryFabric(qvm_serial="QVM-TEST")
    fabric.record_episode(episode(1))
    assert fabric.query_episodes(limit=0) == []
    assert fabric.query_episodes(limit=-1) == []


def test_episode_query_returns_latest_records() -> None:
    fabric = QuantaMemoryFabric(qvm_serial="QVM-TEST")
    for index in range(5):
        fabric.record_episode(episode(index))
    assert [item.episode_id for item in fabric.query_episodes(limit=2)] == [
        "episode-3",
        "episode-4",
    ]


def test_sqlite_memory_survives_fabric_reconstruction(tmp_path) -> None:
    database = tmp_path / "nested" / "state" / "quanta-memory.db"
    first = QuantaMemoryFabric(qvm_serial="QVM-TEST", database_path=str(database))
    first.record_episode(episode(10))
    capsule = SkillCapsule(
        skill_id="skill-1",
        author_agent_serial="agent-1",
        guild="QOPS",
        name="bounded-retry",
        trigger_pattern="transient provider failure",
        executable_procedure="retry once with backoff",
        verified_fidelity_gain=0.1,
        peer_approvals=2,
    )
    first.commit_skill_capsule(capsule)

    restarted = QuantaMemoryFabric(qvm_serial="QVM-TEST", database_path=str(database))
    assert [item.episode_id for item in restarted.query_episodes()] == ["episode-10"]
    assert restarted.list_skills(guild="QOPS")[0].skill_id == "skill-1"


def test_sqlite_memory_rejects_duplicate_episode_id(tmp_path) -> None:
    fabric = QuantaMemoryFabric(qvm_serial="QVM-TEST", database_path=str(tmp_path / "memory.db"))
    fabric.record_episode(episode(1))
    with pytest.raises(ValueError, match="already exists"):
        fabric.record_episode(episode(1))


def test_sqlite_memory_requires_peer_approval_for_skill(tmp_path) -> None:
    fabric = QuantaMemoryFabric(qvm_serial="QVM-TEST", database_path=str(tmp_path / "memory.db"))
    capsule = SkillCapsule(
        skill_id="unverified",
        author_agent_serial="agent-1",
        guild="QOPS",
        name="unverified",
        trigger_pattern="",
        executable_procedure="",
        verified_fidelity_gain=0.0,
        peer_approvals=0,
    )
    import pytest

    with pytest.raises(ValueError, match="peer verification"):
        fabric.commit_skill_capsule(capsule)


def test_sqlite_memory_rejects_ephemeral_memory_database() -> None:
    with pytest.raises(ValueError, match="file path"):
        QuantaMemoryFabric(qvm_serial="QVM-TEST", database_path=":memory:")


def test_sqlite_memory_encrypts_record_bodies_and_reopens_with_same_key(tmp_path) -> None:
    database = tmp_path / "encrypted-memory.db"
    key = Fernet.generate_key()
    fabric = QuantaMemoryFabric(
        qvm_serial="QVM-TEST", database_path=str(database), encryption_key=key
    )
    private_episode = episode(77)
    private_episode.task_summary = "secret task summary 77"
    private_episode.action_taken = "sensitive internal result"
    fabric.record_episode(private_episode)
    capsule = SkillCapsule(
        skill_id="encrypted-skill",
        author_agent_serial="agent-1",
        guild="QOPS",
        name="private-skill-name",
        trigger_pattern="private trigger",
        executable_procedure="private procedure",
        verified_fidelity_gain=0.2,
        peer_approvals=2,
    )
    fabric.commit_skill_capsule(capsule)

    raw = database.read_bytes()
    assert b"secret task summary 77" not in raw
    assert b"sensitive internal result" not in raw
    assert b"private procedure" not in raw

    restored = QuantaMemoryFabric(
        qvm_serial="QVM-TEST", database_path=str(database), encryption_key=key
    )
    assert restored.query_episodes()[0].task_summary == "secret task summary 77"
    assert restored.list_skills()[0].executable_procedure == "private procedure"


def test_encrypted_memory_rejects_wrong_key_and_plaintext_mode(tmp_path) -> None:
    database = tmp_path / "encrypted-memory.db"
    key = Fernet.generate_key()
    QuantaMemoryFabric(qvm_serial="QVM-TEST", database_path=str(database), encryption_key=key)
    with pytest.raises(ValueError, match="key does not match"):
        QuantaMemoryFabric(
            qvm_serial="QVM-TEST", database_path=str(database), encryption_key=Fernet.generate_key()
        )
    with pytest.raises(ValueError, match="key does not match"):
        QuantaMemoryFabric(qvm_serial="QVM-TEST", database_path=str(database))


def test_memory_encryption_requires_persistent_database(tmp_path) -> None:
    with pytest.raises(ValueError, match="persistent database_path"):
        QuantaMemoryFabric(qvm_serial="QVM-TEST", encryption_key=Fernet.generate_key())


@pytest.mark.skipif(os.name != "posix", reason="POSIX file mode assertion")
def test_sqlite_memory_database_is_owner_only(tmp_path) -> None:
    database = tmp_path / "private-memory.db"
    QuantaMemoryFabric(qvm_serial="QVM-TEST", database_path=str(database))
    assert stat.S_IMODE(database.stat().st_mode) == 0o600


def test_in_memory_memory_rejects_duplicate_episode_id() -> None:
    fabric = QuantaMemoryFabric(qvm_serial="QVM-TEST")
    fabric.record_episode(episode(1))
    with pytest.raises(ValueError, match="already exists"):
        fabric.record_episode(episode(1))


def test_sqlite_memory_key_rotation_preserves_payloads_and_rejects_old_key(tmp_path) -> None:
    database = tmp_path / "rotate-memory.db"
    old_key = Fernet.generate_key()
    new_key = Fernet.generate_key()
    memory = QuantaMemoryFabric(
        qvm_serial="QVM-TEST", database_path=str(database), encryption_key=old_key
    )
    record = episode(501)
    record.task_summary = "rotation-secret-task"
    memory.record_episode(record)
    memory.commit_skill_capsule(
        SkillCapsule(
            skill_id="rotation-skill",
            author_agent_serial="agent-1",
            guild="QOPS",
            name="rotation-skill-name",
            trigger_pattern="rotation-trigger",
            executable_procedure="rotation-procedure-secret",
            verified_fidelity_gain=0.2,
            peer_approvals=2,
        )
    )
    assert b"rotation-secret-task" not in database.read_bytes()
    assert b"rotation-procedure-secret" not in database.read_bytes()

    memory.rotate_encryption_key(old_key, new_key)
    restored = QuantaMemoryFabric(
        qvm_serial="QVM-TEST", database_path=str(database), encryption_key=new_key
    )
    assert restored.query_episodes()[0].task_summary == "rotation-secret-task"
    assert restored.list_skills()[0].executable_procedure == "rotation-procedure-secret"
    with pytest.raises(ValueError, match="key does not match"):
        QuantaMemoryFabric(
            qvm_serial="QVM-TEST", database_path=str(database), encryption_key=old_key
        )
    with pytest.raises(ValueError, match="rotation source"):
        restored.rotate_encryption_key(old_key, Fernet.generate_key())


def test_memory_key_rotation_requires_persistent_database() -> None:
    memory = QuantaMemoryFabric(qvm_serial="QVM-TEST")
    with pytest.raises(ValueError, match="persistent SQLite"):
        memory.rotate_encryption_key(Fernet.generate_key(), Fernet.generate_key())


def test_rotating_plaintext_memory_to_fernet_removes_old_plaintext_pages(tmp_path) -> None:
    database = tmp_path / "plaintext-to-encrypted.db"
    memory = QuantaMemoryFabric(qvm_serial="QVM-TEST", database_path=str(database))
    record = episode(502)
    record.task_summary = "plaintext-page-secret"
    memory.record_episode(record)
    assert b"plaintext-page-secret" in database.read_bytes()

    key = Fernet.generate_key()
    memory.rotate_encryption_key(None, key)
    assert b"plaintext-page-secret" not in database.read_bytes()
    restored = QuantaMemoryFabric(
        qvm_serial="QVM-TEST", database_path=str(database), encryption_key=key
    )
    assert restored.query_episodes()[0].task_summary == "plaintext-page-secret"
