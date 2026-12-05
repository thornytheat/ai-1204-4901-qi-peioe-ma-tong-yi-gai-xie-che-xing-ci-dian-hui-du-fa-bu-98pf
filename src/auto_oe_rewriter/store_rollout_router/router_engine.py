"""Deterministic store bucketing and two-version rollout routing engine (M8)."""

from __future__ import annotations

import hashlib

from auto_oe_rewriter.dict_epoch_gate.contracts import ActiveLexiconSnapshot
from auto_oe_rewriter.store_rollout_router.contracts import (
    RouteDecision,
    StoreRoute,
    StoreRouteError,
)

BUCKET_COUNT = 100


def compute_store_bucket(
    *,
    brand_scope: str,
    channel: str,
    canary_epoch_id: str,
    store_id: str,
) -> int:
    """Map a store to a stable bucket in [0, 100) via salted SHA-256.

    The salt embeds the canary epoch identity so distinct canary releases re-balance stores
    independently, while a single canary's bucket assignments stay fixed for its whole life.
    Query text is deliberately absent: routing keys on the store, never on the query.
    """
    salt = f"rollout|{brand_scope.strip().upper()}|{channel.strip()}|{canary_epoch_id.strip()}"
    material = f"{salt}|store={store_id.strip()}"
    digest = hashlib.sha256(material.encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % BUCKET_COUNT


class StoreRolloutRouter:
    """Pure, side-effect-free router choosing baseline vs canary for a store under a rollout pair."""

    def route_store(
        self,
        *,
        store_id: str | None,
        baseline: ActiveLexiconSnapshot,
        canary: ActiveLexiconSnapshot,
    ) -> StoreRoute:
        if store_id is None or not str(store_id).strip():
            raise StoreRouteError(
                "store_id is required for store-level gray rollout; the routing unit is the store"
            )
        if not canary.paired_epoch_id or canary.paired_epoch_id != baseline.epoch_id:
            raise StoreRouteError(
                f"canary {canary.epoch_id} is not paired to baseline {baseline.epoch_id}"
            )
        if baseline.brand_scope != canary.brand_scope or baseline.channel != canary.channel:
            raise StoreRouteError("rollout pair must share brand_scope and channel")

        store_key = str(store_id).strip()
        bucket = compute_store_bucket(
            brand_scope=canary.brand_scope,
            channel=canary.channel,
            canary_epoch_id=canary.epoch_id,
            store_id=store_key,
        )
        # Buckets [0, pct) take canary. Raising pct only adds buckets; existing canary buckets
        # keep deciding CANARY, which is what keeps already-routed stores on the new version.
        decision = RouteDecision.CANARY if bucket < canary.rollout_percent else RouteDecision.BASELINE
        selected = canary.epoch_id if decision is RouteDecision.CANARY else baseline.epoch_id
        routing_salt = (
            f"rollout|{canary.brand_scope.strip()}|{canary.channel.strip()}|{canary.epoch_id.strip()}"
        )
        return StoreRoute(
            store_id=store_key,
            brand_scope=canary.brand_scope,
            channel=canary.channel,
            bucket=bucket,
            canary_rollout_percent=canary.rollout_percent,
            decision=decision,
            baseline_epoch_id=baseline.epoch_id,
            canary_epoch_id=canary.epoch_id,
            selected_epoch_id=selected,
            routing_salt=routing_salt,
        )
