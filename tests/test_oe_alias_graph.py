"""Unit tests for M2: oe_alias_graph (TRAP-22 transitive closure and deterministic canonical OE)."""

from __future__ import annotations

import unittest

from auto_oe_rewriter.dict_epoch_gate import ActiveLexiconSnapshot, EpochStatus
from auto_oe_rewriter.oe_alias_graph import (
    EpochFingerprintMismatchError,
    OeAliasGraphService,
)


def _make_snapshot(
    *,
    nodes: list[dict],
    edges: list[dict],
    epoch_id: str = "EPOCH-TEST-1",
    fingerprint: str = "fp-test-0001",
) -> ActiveLexiconSnapshot:
    return ActiveLexiconSnapshot(
        epoch_id=epoch_id,
        brand_scope="VAG",
        channel="garage_b2b",
        status=EpochStatus.ACTIVE,
        epoch_fingerprint=fingerprint,
        effective_from="2026-01-01T00:00:00Z",
        effective_to="2026-07-01T00:00:00Z",
        rollout_percent=100,
        oe_nodes=tuple(nodes),
        alias_edges=tuple(edges),
        fitment_rules=(),
    )


class TestOeAliasGraph(unittest.TestCase):
    """Verify multi-hop OE equivalence closure, order invariance, cycle safety, and fingerprint checks."""

    def test_trap22_multihop_transitive_closure_and_order_invariance(self) -> None:
        """TRAP-22: shuffled/reversed edges must produce identical clusters and canonical representative."""
        nodes = [
            {"oe_code": "06H115561", "tier": "LEGACY", "revision_date": "2018-03-10", "part_category": "OIL_FILTER"},
            {"oe_code": "06H115561B", "tier": "OES", "revision_date": "2020-06-15", "part_category": "OIL_FILTER"},
            {"oe_code": "06J115403C", "tier": "OES", "revision_date": "2021-11-20", "part_category": "OIL_FILTER"},
            {"oe_code": "06J115403Q", "tier": "OEM_CURRENT", "revision_date": "2023-09-01", "part_category": "OIL_FILTER"},
        ]
        edges_forward = [
            {"source_oe": "06H115561", "target_oe": "06H115561B", "relation": "SUPERSEDED_BY", "confidence": 0.96},
            {"source_oe": "06H115561B", "target_oe": "06J115403C", "relation": "INTERCHANGE", "confidence": 0.94},
            {"source_oe": "06J115403C", "target_oe": "06J115403Q", "relation": "SUPERSEDED_BY", "confidence": 0.98},
        ]
        edges_reversed = list(reversed(edges_forward))

        svc_a = OeAliasGraphService(_make_snapshot(nodes=nodes, edges=edges_forward))
        svc_b = OeAliasGraphService(_make_snapshot(nodes=list(reversed(nodes)), edges=edges_reversed))

        res_a = svc_a.resolve("06H-115-561")
        res_b = svc_b.resolve("06H115561")

        self.assertTrue(res_a.resolved)
        self.assertEqual(res_a.canonical_oe, "06J115403Q")
        self.assertEqual(res_a.canonical_oe, res_b.canonical_oe)
        self.assertEqual(res_a.synonyms, res_b.synonyms)
        self.assertEqual(res_a.hop_distance, 3)
        self.assertEqual(len(res_a.synonyms), 4)

    def test_deterministic_tiebreak_by_revision_date_then_lexical(self) -> None:
        nodes = [
            {"oe_code": "8W0698151AB", "tier": "OEM_CURRENT", "revision_date": "2024-01-01", "part_category": "BRAKE_PAD"},
            {"oe_code": "8W0698151AA", "tier": "OEM_CURRENT", "revision_date": "2024-01-01", "part_category": "BRAKE_PAD"},
            {"oe_code": "8W0698151Z", "tier": "OEM_CURRENT", "revision_date": "2022-05-01", "part_category": "BRAKE_PAD"},
        ]
        edges = [
            {"source_oe": "8W0698151Z", "target_oe": "8W0698151AB", "relation": "INTERCHANGE", "confidence": 0.95},
            {"source_oe": "8W0698151AB", "target_oe": "8W0698151AA", "relation": "INTERCHANGE", "confidence": 0.95},
        ]
        svc = OeAliasGraphService(_make_snapshot(nodes=nodes, edges=edges))
        res = svc.resolve("8W0698151Z")
        self.assertEqual(res.canonical_oe, "8W0698151AA")

    def test_supersession_cycle_is_detected_without_infinite_loop(self) -> None:
        nodes = [
            {"oe_code": "AA100001", "tier": "OES", "revision_date": "2021-01-01", "part_category": "WATER_PUMP"},
            {"oe_code": "AA100002", "tier": "OEM_CURRENT", "revision_date": "2023-05-01", "part_category": "WATER_PUMP"},
            {"oe_code": "AA100003", "tier": "OES", "revision_date": "2022-01-01", "part_category": "WATER_PUMP"},
        ]
        edges = [
            {"source_oe": "AA100001", "target_oe": "AA100002", "relation": "SUPERSEDED_BY", "confidence": 0.9},
            {"source_oe": "AA100002", "target_oe": "AA100003", "relation": "SUPERSEDED_BY", "confidence": 0.9},
            {"source_oe": "AA100003", "target_oe": "AA100001", "relation": "SUPERSEDED_BY", "confidence": 0.9},
        ]
        svc = OeAliasGraphService(_make_snapshot(nodes=nodes, edges=edges))
        clusters = svc.list_clusters()
        self.assertEqual(len(clusters), 1)
        self.assertTrue(clusters[0].has_cycle)
        self.assertEqual(clusters[0].canonical_oe, "AA100002")
        self.assertIn("AA100002", clusters[0].supersession_chain)

    def test_epoch_fingerprint_mismatch_raises(self) -> None:
        svc = OeAliasGraphService(_make_snapshot(nodes=[], edges=[], fingerprint="fp-v1"))
        svc.verify_epoch_fingerprint("fp-v1")
        with self.assertRaises(EpochFingerprintMismatchError):
            svc.resolve("06H115561", expected_epoch_fingerprint="fp-v2-stale")

    def test_unknown_oe_returns_unresolved_identity_result(self) -> None:
        svc = OeAliasGraphService(_make_snapshot(nodes=[], edges=[]))
        res = svc.resolve("999-XXX-000")
        self.assertFalse(res.resolved)
        self.assertEqual(res.canonical_oe, "999XXX000")
        self.assertIsNone(res.cluster_id)
        self.assertEqual(res.part_category, "UNKNOWN")

    def test_category_filtering_and_summary(self) -> None:
        nodes = [
            {"oe_code": "06J115403Q", "tier": "OEM_CURRENT", "revision_date": "2023-09-01", "part_category": "OIL_FILTER"},
            {"oe_code": "8W0698151AC", "tier": "OEM_CURRENT", "revision_date": "2024-02-18", "part_category": "BRAKE_PAD"},
        ]
        svc = OeAliasGraphService(_make_snapshot(nodes=nodes, edges=[]))
        oil_clusters = svc.clusters_for_category("OIL_FILTER")
        self.assertEqual(len(oil_clusters), 1)
        self.assertEqual(oil_clusters[0].canonical_oe, "06J115403Q")
        summary = svc.summary()
        self.assertEqual(summary["cluster_count"], 2)
        self.assertEqual(summary["total_oe_codes"], 2)

    def test_edge_only_endpoints_auto_register_nodes(self) -> None:
        edges = [
            {"source_oe": "04E905601B", "target_oe": "04E905612C", "relation": "INTERCHANGE", "confidence": 0.91},
        ]
        svc = OeAliasGraphService(_make_snapshot(nodes=[], edges=edges))
        results = svc.resolve_many(["04E905601B", "04E905612C"])
        self.assertEqual(len(results), 2)
        self.assertTrue(all(item.resolved for item in results))
        self.assertEqual(results[0].canonical_oe, results[1].canonical_oe)


if __name__ == "__main__":
    unittest.main()
