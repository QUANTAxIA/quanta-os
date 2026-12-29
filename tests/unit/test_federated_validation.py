from __future__ import annotations

import pytest

from quanta.agents.federated.engine import (
    FederatedAdapterDelta,
    FederatedSwarmAggregator,
)


def delta(serial: str, params: dict[str, list[float]], round_id: int = 0) -> FederatedAdapterDelta:
    return FederatedAdapterDelta(
        agent_serial=serial,
        guild="QOPS",
        base_round=round_id,
        sample_count=10,
        parameter_deltas=params,
        validation_score=0.9,
    )


def test_rejects_mismatched_parameter_keys_without_mutating_pending_round() -> None:
    aggregator = FederatedSwarmAggregator()
    aggregator.submit_delta(delta("worker-a", {"weights": [1.0, 2.0]}))
    with pytest.raises(ValueError, match="matching parameter keys"):
        aggregator.submit_delta(delta("worker-b", {"bias": [3.0]}))
    assert aggregator.aggregate_round(min_participants=1) == 1
    assert aggregator.get_global_weights()["weights"] == [1.0, 2.0]


def test_rejects_parameter_shape_mismatch() -> None:
    aggregator = FederatedSwarmAggregator()
    aggregator.submit_delta(delta("worker-a", {"weights": [1.0, 2.0]}))
    with pytest.raises(ValueError, match="shape mismatch"):
        aggregator.submit_delta(delta("worker-b", {"weights": [3.0]}))


def test_rejects_non_finite_values_and_invalid_minimum() -> None:
    aggregator = FederatedSwarmAggregator()
    with pytest.raises(ValueError, match="Non-finite"):
        aggregator.submit_delta(delta("worker-a", {"weights": [float("nan")]}))
    with pytest.raises(ValueError, match="at least 1"):
        aggregator.aggregate_round(min_participants=0)


def test_rejects_stale_round_delta() -> None:
    aggregator = FederatedSwarmAggregator()
    with pytest.raises(ValueError, match="Stale federated delta"):
        aggregator.submit_delta(delta("worker-a", {"weights": [1.0]}, round_id=1))


def test_rejects_invalid_federated_sample_count_and_score() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        FederatedAdapterDelta(
            agent_serial="worker-bool",
            guild="QOPS",
            base_round=0,
            sample_count=True,
            parameter_deltas={"weights": [1.0]},
            validation_score=0.9,
        )
    with pytest.raises(ValidationError):
        FederatedAdapterDelta(
            agent_serial="worker-score",
            guild="QOPS",
            base_round=0,
            sample_count=10,
            parameter_deltas={"weights": [1.0]},
            validation_score=1.1,
        )


def test_rejects_empty_parameter_vectors() -> None:
    aggregator = FederatedSwarmAggregator()
    with pytest.raises(ValueError, match="Empty parameter delta"):
        aggregator.submit_delta(delta("worker-empty", {"weights": []}))
