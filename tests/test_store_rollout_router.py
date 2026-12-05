"""Unit tests for M8: store_rollout_router (deterministic store bucketing and single-version routing)."""

from __future__ import annotations

import unittest

from auto_oe_rewriter.dict_epoch_gate.contracts import ActiveLexiconSnapshot, EpochStatus
from auto_oe_rewriter.store_rollout_router import (
    RouteDecision,
    StoreRolloutRouter,
    StoreRolloutRouterService,
    StoreRouteError,
    compute_store_bucket,
)


def _snapshot(
    *,
    epoch_id: str,
    status: EpochStatus,
    rollout_percent: int,
    paired_epoch_id: str | None = None,
) -> ActiveLexiconSnapshot:
    return ActiveLexiconSnapshot(
        epoch_id=epoch_id,
        brand_scope="VAG",
        channel="garage_b2b",
        status=status,
        epoch_fingerprint=f"fp-{epoch_id}",
        effective_from="2026-01-01T00:00:00Z",
        effective_to=None,
        rollout_percent=rollout_percent,
        oe_nodes=(),
        alias_edges=(),
        fitment_rules=(),
        paired_epoch_id=paired_epoch_id,
    )


class TestStoreRolloutRouter(unittest.TestCase):
    """Verify deterministic bucketing, single-version routing, monotonic ramps, and input guards."""

    def setUp(self) -> None:
        self.router = StoreRolloutRouter()
        self.baseline = _snapshot(epoch_id="EP-BASE", status=EpochStatus.ACTIVE, rollout_percent=100)
        self.canary_30 = _snapshot(
            epoch_id="EP-CANARY",
            status=EpochStatus.CANARY,
            rollout_percent=30,
            paired_epoch_id="EP-BASE",
        )

    def test_bucket_is_stable_and_in_range(self) -> None:
        bucket_a = compute_store_bucket(
            brand_scope="VAG", channel="garage_b2b", canary_epoch_id="EP-CANARY", store_id="SH-0001"
        )
        bucket_b = compute_store_bucket(
            brand_scope="VAG", channel="garage_b2b", canary_epoch_id="EP-CANARY", store_id="SH-0001"
        )
        self.assertEqual(bucket_a, bucket_b)
        self.assertIsInstance(bucket_a, int)
        self.assertGreaterEqual(bucket_a, 0)
        self.assertLess(bucket_a, 100)

    def test_routing_is_query_independent_and_store_keyed(self) -> None:
        # Same store always resolves identically; query text never participates in the decision.
        route = self.router.route_store(
            store_id="SH-0007", baseline=self.baseline, canary=self.canary_30
        )
        again = self.router.route_store(
            store_id="SH-0007", baseline=self.baseline, canary=self.canary_30
        )
        self.assertEqual(route, again)
        self.assertIn(route.decision, (RouteDecision.BASELINE, RouteDecision.CANARY))
        self.assertEqual(
            route.selected_epoch_id,
            "EP-CANARY" if route.decision == RouteDecision.CANARY else "EP-BASE",
        )

    def test_rollout_band_matches_configured_percentage_over_many_stores(self) -> None:
        canary_hits = 0
        total = 1000
        for idx in range(total):
            route = self.router.route_store(
                store_id=f"SH-{idx:06d}", baseline=self.baseline, canary=self.canary_30
            )
            if route.decision == RouteDecision.CANARY:
                canary_hits += 1
                self.assertLess(route.bucket, 30)
            else:
                self.assertGreaterEqual(route.bucket, 30)
        # Uniform hash over 100 buckets at 30% should land close to the configured ratio.
        self.assertAlmostEqual(canary_hits / total, 0.30, delta=0.06)

    def test_ramp_up_only_adds_canary_stores_never_revokes(self) -> None:
        canary_60 = _snapshot(
            epoch_id="EP-CANARY",
            status=EpochStatus.CANARY,
            rollout_percent=60,
            paired_epoch_id="EP-BASE",
        )
        early_canary = {
            f"SH-{idx:05d}"
            for idx in range(500)
            if self.router.route_store(
                store_id=f"SH-{idx:05d}", baseline=self.baseline, canary=self.canary_30
            ).decision
            == RouteDecision.CANARY
        }
        later_canary = {
            f"SH-{idx:05d}"
            for idx in range(500)
            if self.router.route_store(
                store_id=f"SH-{idx:05d}", baseline=self.baseline, canary=canary_60
            ).decision
            == RouteDecision.CANARY
        }
        # Every store already on the new version stays on it after the percentage is raised.
        self.assertTrue(early_canary.issubset(later_canary))
        self.assertGreater(len(later_canary), len(early_canary))

    def test_distinct_canary_epochs_rebalance_independently(self) -> None:
        other_canary = _snapshot(
            epoch_id="EP-CANARY-NEXT",
            status=EpochStatus.CANARY,
            rollout_percent=30,
            paired_epoch_id="EP-BASE",
        )
        bucket_first = compute_store_bucket(
            brand_scope="VAG", channel="garage_b2b", canary_epoch_id="EP-CANARY", store_id="SH-0021"
        )
        bucket_next = compute_store_bucket(
            brand_scope="VAG", channel="garage_b2b", canary_epoch_id="EP-CANARY-NEXT", store_id="SH-0021"
        )
        self.assertNotEqual(bucket_first, bucket_next)

    def test_missing_store_id_rejected(self) -> None:
        with self.assertRaises(StoreRouteError):
            self.router.route_store(store_id=None, baseline=self.baseline, canary=self.canary_30)
        with self.assertRaises(StoreRouteError):
            self.router.route_store(store_id="   ", baseline=self.baseline, canary=self.canary_30)

    def test_unpaired_or_mismatched_pair_rejected(self) -> None:
        unpaired = _snapshot(
            epoch_id="EP-STRANGE", status=EpochStatus.CANARY, rollout_percent=30, paired_epoch_id=None
        )
        with self.assertRaises(StoreRouteError):
            self.router.route_store(store_id="SH-1", baseline=self.baseline, canary=unpaired)
        wrong_pair = _snapshot(
            epoch_id="EP-STRANGE",
            status=EpochStatus.CANARY,
            rollout_percent=30,
            paired_epoch_id="EP-OTHER",
        )
        with self.assertRaises(StoreRouteError):
            self.router.route_store(store_id="SH-1", baseline=self.baseline, canary=wrong_pair)

    def test_service_preview_returns_one_route_per_store(self) -> None:
        service = StoreRolloutRouterService()
        routes = service.preview_assignment(
            store_ids=("SH-A", "SH-B", "SH-C"), baseline=self.baseline, canary=self.canary_30
        )
        self.assertEqual(len(routes), 3)
        self.assertEqual({route.store_id for route in routes}, {"SH-A", "SH-B", "SH-C"})
        self.assertTrue(all(route.canary_rollout_percent == 30 for route in routes))


if __name__ == "__main__":
    unittest.main()
