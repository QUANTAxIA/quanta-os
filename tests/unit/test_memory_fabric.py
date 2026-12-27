from datetime import UTC, datetime

from quanta.agents.memory.fabric import EpisodicRecord, QuantaMemoryFabric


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
