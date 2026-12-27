"""Federated Learning & Cross-Swarm Skill Distillation Engine."""

from __future__ import annotations

import numpy as np
from pydantic import BaseModel, Field


class FederatedAdapterDelta(BaseModel):
    """Encrypted/serialized LoRA or routing policy gradient delta from a worker node."""

    agent_serial: str
    guild: str
    base_round: int
    sample_count: int = Field(..., ge=1)
    parameter_deltas: dict[str, list[float]]
    validation_score: float


class FederatedSwarmAggregator:
    """Performs weighted FedAvg aggregation across distributed QVG/QVT worker nodes."""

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
        self._pending_deltas.append(delta)

    def aggregate_round(self, min_participants: int = 2) -> int:
        if len(self._pending_deltas) < min_participants:
            raise RuntimeError(
                f"Insufficient federated participants ({len(self._pending_deltas)} < {min_participants})."
            )

        total_samples = sum(d.sample_count for d in self._pending_deltas)
        param_keys = self._pending_deltas[0].parameter_deltas.keys()

        for key in param_keys:
            weighted_sum = sum(
                np.asarray(d.parameter_deltas[key], dtype=np.float64) * (d.sample_count / total_samples)
                for d in self._pending_deltas
            )
            if key in self._global_weights:
                self._global_weights[key] = self._global_weights[key] + weighted_sum
            else:
                self._global_weights[key] = np.asarray(weighted_sum, dtype=np.float64)

        self._pending_deltas.clear()
        self.current_round += 1
        return self.current_round

    def get_global_weights(self) -> dict[str, list[float]]:
        return {k: v.tolist() for k, v in self._global_weights.items()}
