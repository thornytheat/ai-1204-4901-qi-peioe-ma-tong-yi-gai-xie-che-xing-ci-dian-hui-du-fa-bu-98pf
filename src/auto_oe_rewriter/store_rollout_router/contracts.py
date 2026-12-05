"""Typed contracts for deterministic store-level gray rollout routing (M8)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any


class RouteDecision(str, Enum):
    """Single-version routing outcome for one store query."""

    BASELINE = "BASELINE"
    CANARY = "CANARY"


class StoreRouteError(ValueError):
    """Raised when routing cannot be performed (e.g. missing store_id or malformed rollout pair)."""


@dataclass(frozen=True)
class StoreRoute:
    """Deterministic, receipt-ready routing decision binding one store to exactly one epoch.

    The decision is a pure function of (brand_scope, channel, canary_epoch_id, store_id) and the
    canary rollout percentage; it never reads query content and never uses randomness, so every
    concurrent query from the same store resolves to the same version without coordination.
    """

    store_id: str
    brand_scope: str
    channel: str
    bucket: int
    canary_rollout_percent: int
    decision: RouteDecision
    baseline_epoch_id: str
    canary_epoch_id: str
    selected_epoch_id: str
    routing_salt: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "store_id": self.store_id,
            "brand_scope": self.brand_scope,
            "channel": self.channel,
            "bucket": self.bucket,
            "canary_rollout_percent": self.canary_rollout_percent,
            "decision": self.decision.value,
            "baseline_epoch_id": self.baseline_epoch_id,
            "canary_epoch_id": self.canary_epoch_id,
            "selected_epoch_id": self.selected_epoch_id,
            "routing_salt": self.routing_salt,
        }
