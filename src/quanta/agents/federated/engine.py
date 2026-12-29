"""Federated Learning & Cross-Swarm Skill Distillation Engine."""

from __future__ import annotations

import numpy as np
from pydantic import BaseModel, Field


class FederatedAdapterDelta(BaseModel):
    """Serialized LoRA or routing policy gradient delta from a worker node."""

    agent_serial: str
    guild: str
    base_round: int
    sample_count: int = Field(..., ge=1, strict=True)
    parameter_deltas: dict[str, list[float]]
    validation_score: float = Field(..., ge=0.0, le=1.0)


class FederatedSwarmAggregator:
    """Per-round weighted FedAvg aggregation across distributed worker nodes."""

    def __init__(self) -> None:
        self.current_round: int = 0
        self._pending_deltas: list[FederatedAdapterDelta] = []
        self._global_weights: dict[str, np.ndarray] = {}

    def submit_delta(self, delta: FederatedAdapterDelta) -> None:
        if delta.base_round != self.current_round:
            raise ValueError(
                f"Stale federated delta from {delta.agent_serial}: "
                f"expected round {self.current_round}, got {delta.base_round}."
            )
        if not delta.parameter_deltas or any(not values for values in delta.parameter_deltas.values()):
            raise ValueError(f"Empty parameter delta from {delta.agent_serial}.")
        arrays = {
            key: np.asarray(values, dtype=np.float64)
            for key, values in delta.parameter_deltas.items()
        }
        if any(not np.all(np.isfinite(values)) for values in arrays.values()):
            raise ValueError(f"Non-finite parameter delta from {delta.agent_serial}.")
        if self._pending_deltas:
            reference = self._pending_deltas[0].parameter_deltas
            if set(delta.parameter_deltas) != set(reference):
                raise ValueError("Federated participants must submit matching parameter keys.")
            for key, values in arrays.items():
                if values.shape != np.asarray(reference[key]).shape:
                    raise ValueError(f"Parameter shape mismatch for {key!r}.")
        self._pending_deltas.append(delta)

    def aggregate_round(self, min_participants: int = 2) -> int:
        if min_participants < 1:
            raise ValueError("min_participants must be at least 1.")
        if len(self._pending_deltas) < min_participants:
            raise RuntimeError(
                f"Insufficient federated participants ({len(self._pending_deltas)} < {min_participants})."
            )

        total_samples = sum(delta.sample_count for delta in self._pending_deltas)
        keys = self._pending_deltas[0].parameter_deltas
        next_weights = dict(self._global_weights)
        for key in keys:
            weighted_sum = np.zeros_like(
                np.asarray(self._pending_deltas[0].parameter_deltas[key], dtype=np.float64)
            )
            for delta in self._pending_deltas:
                weighted_sum += (
                    np.asarray(delta.parameter_deltas[key], dtype=np.float64)
                    * (delta.sample_count / total_samples)
                )
            if key in next_weights:
                if next_weights[key].shape != weighted_sum.shape:
                    raise ValueError(f"Global parameter shape mismatch for {key!r}.")
                next_weights[key] = next_weights[key] + weighted_sum
            else:
                next_weights[key] = np.asarray(weighted_sum, dtype=np.float64)

        self._global_weights = next_weights
        self._pending_deltas.clear()
        self.current_round += 1
        return self.current_round

    def get_global_weights(self) -> dict[str, list[float]]:
        return {key: values.tolist() for key, values in self._global_weights.items()}
