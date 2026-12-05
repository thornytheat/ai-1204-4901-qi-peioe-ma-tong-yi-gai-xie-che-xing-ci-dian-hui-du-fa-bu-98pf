"""Public facade for M8: deterministic store-level gray rollout routing and version receipts."""

from __future__ import annotations

from auto_oe_rewriter.store_rollout_router.contracts import (
    RouteDecision,
    StoreRoute,
    StoreRouteError,
)
from auto_oe_rewriter.store_rollout_router.router_engine import StoreRolloutRouter, compute_store_bucket
from auto_oe_rewriter.store_rollout_router.service import StoreRolloutRouterService

__all__ = [
    "RouteDecision",
    "StoreRolloutRouter",
    "StoreRolloutRouterService",
    "StoreRoute",
    "StoreRouteError",
    "compute_store_bucket",
]
