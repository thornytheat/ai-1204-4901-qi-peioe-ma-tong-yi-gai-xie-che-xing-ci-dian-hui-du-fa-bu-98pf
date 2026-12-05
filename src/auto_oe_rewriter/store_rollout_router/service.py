"""Public service facade for M8: deterministic store-level gray rollout routing."""

from __future__ import annotations

from auto_oe_rewriter.dict_epoch_gate.contracts import ActiveLexiconSnapshot
from auto_oe_rewriter.store_rollout_router.contracts import StoreRoute
from auto_oe_rewriter.store_rollout_router.router_engine import StoreRolloutRouter


class StoreRolloutRouterService:
    """Service deciding which single lexicon version serves each store and previewing assignments."""

    def __init__(self) -> None:
        self._engine = StoreRolloutRouter()

    def route(
        self,
        *,
        store_id: str | None,
        baseline: ActiveLexiconSnapshot,
        canary: ActiveLexiconSnapshot,
    ) -> StoreRoute:
        return self._engine.route_store(
            store_id=store_id,
            baseline=baseline,
            canary=canary,
        )

    def preview_assignment(
        self,
        *,
        store_ids: tuple[str, ...] | list[str],
        baseline: ActiveLexiconSnapshot,
        canary: ActiveLexiconSnapshot,
    ) -> list[StoreRoute]:
        """Preview the deterministic assignment for a batch of stores without executing rewrites."""
        return [
            self._engine.route_store(store_id=store_id, baseline=baseline, canary=canary)
            for store_id in store_ids
        ]
