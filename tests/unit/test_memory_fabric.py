from datetime import UTC, datetime

import pytest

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
