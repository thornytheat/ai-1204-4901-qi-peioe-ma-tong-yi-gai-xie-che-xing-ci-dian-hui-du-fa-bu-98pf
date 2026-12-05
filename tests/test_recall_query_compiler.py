"""Unit tests for M6: recall_query_compiler (TRAP-43 empty-hit safe metrics & TRAP-54 epoch cache invalidation)."""

from __future__ import annotations

import math
import unittest

from auto_oe_rewriter.core import load_policy_config
from auto_oe_rewriter.dict_epoch_gate import ActiveLexiconSnapshot, EpochStatus
from auto_oe_rewriter.fitment_qualifier import FitmentDecision, QualifierStatus
from auto_oe_rewriter.part_beam_planner import BeamCandidate, BeamPlanResult
from auto_oe_rewriter.recall_query_compiler import (
    CompilerConfig,
    RecallQueryCompilerService,
)


def _snapshot(epoch_id: str, fp: str) -> ActiveLexiconSnapshot:
    return ActiveLexiconSnapshot(
        epoch_id=epoch_id,
        brand_scope="VAG",
        channel="garage_b2b",
        status=EpochStatus.ACTIVE,
        epoch_fingerprint=fp,
        effective_from="2026-01-01T00:00:00Z",
        effective_to="2026-07-01T00:00:00Z",
        rollout_percent=100,
        oe_nodes=(),
        alias_edges=(),
        fitment_rules=(),
    )


def _plan(epoch_id: str, fp: str, oe_code: str) -> BeamPlanResult:
    cand = BeamCandidate(
        rank=1,
        tokens=(oe_code, "OIL_FILTER", "EA888"),
        rewrite_text=f"{oe_code} OIL_FILTER EA888",
        oe_codes=(oe_code,),
        raw_log_prob=-0.6,
        length_penalty=1.18,
        normalized_score=-0.51,
        token_count=3,
    )
    return BeamPlanResult(
        epoch_id=epoch_id,
        epoch_fingerprint=fp,
        abstained=False,
        abstain_reason=None,
        candidates=(cand,),
        blocked_repetitions=0,
        pruned_hypotheses=0,
        length_penalty_alpha=0.72,
    )


def _decision(epoch_id: str, fp: str, denied: tuple[str, ...] = ()) -> FitmentDecision:
    return FitmentDecision(
        status=QualifierStatus.QUALIFIED,
        epoch_id=epoch_id,
        epoch_fingerprint=fp,
        allowed_candidates=(),
        denied_oe_codes=denied,
        conflicts=(),
        raw_confidence=0.92,
        calibrated_confidence=0.81,
        ood_score=0.05,
        abstain_reason=None,
    )


class TestRecallQueryCompiler(unittest.TestCase):
    """Verify safe zero-hit metrics, numerically stable softmax, and fingerprint-bound cache invalidation."""

    def setUp(self) -> None:
        self.policy = load_policy_config()
        self.compiler = RecallQueryCompilerService.from_policy(self.policy)

    def test_trap43_empty_hit_metrics_never_divide_by_zero_or_emit_nan(self) -> None:
        """TRAP-43: empty relevant set or empty retrieved set must return finite 0.0 metrics with degraded flag."""
        m_empty_rel = self.compiler.evaluate_metrics(["06J115403Q"], [], top_k=5)
        m_empty_ret = self.compiler.evaluate_metrics([], ["06J115403Q"], top_k=5)
        m_no_overlap = self.compiler.evaluate_metrics(["06L999888Z"], ["06J115403Q"], top_k=5)

        for snap in (m_empty_rel, m_empty_ret, m_no_overlap):
            self.assertTrue(snap.empty_hit_degraded)
            self.assertEqual(snap.recall_at_k, 0.0)
            self.assertEqual(snap.precision_at_k, 0.0)
            self.assertEqual(snap.mrr, 0.0)
            self.assertEqual(snap.ndcg_at_k, 0.0)
            self.assertTrue(math.isfinite(snap.ndcg_at_k))

    def test_trap43_extreme_and_nonfinite_logits_normalize_safely(self) -> None:
        """TRAP-43: extreme logits (+1250, -980, NaN, Inf) must clamp and normalize without OverflowError."""
        weights, clamped = self.compiler.normalize_logits([1250.0, -980.0, float("nan"), float("inf"), 420.0])
        self.assertTrue(clamped)
        self.assertEqual(len(weights), 5)
        for w in weights:
            self.assertTrue(math.isfinite(w))
            self.assertGreaterEqual(w, 0.0)
        self.assertAlmostEqual(sum(weights), 1.0, places=4)

    def test_trap54_epoch_fingerprint_change_evicts_stale_cache_entries(self) -> None:
        """TRAP-54: switching upstream lexicon fingerprint must invalidate cached v1 rewrite trees."""
        snap_v1 = _snapshot("EP-V1", "fp-v1-aaaa")
        snap_v2 = _snapshot("EP-V2", "fp-v2-bbbb")

        first = self.compiler.compile_tree(
            query_id="Q1",
            normalized_query="大众 帕萨特 EA888 OIL_FILTER",
            snapshot=snap_v1,
            decision=_decision("EP-V1", "fp-v1-aaaa"),
            plan=_plan("EP-V1", "fp-v1-aaaa", "06J115403Q"),
            relevant_oe_codes=["06J115403Q"],
        )
        second = self.compiler.compile_tree(
            query_id="Q1",
            normalized_query="大众 帕萨特 EA888 OIL_FILTER",
            snapshot=snap_v1,
            decision=_decision("EP-V1", "fp-v1-aaaa"),
            plan=_plan("EP-V1", "fp-v1-aaaa", "06J115403Q"),
            relevant_oe_codes=["06J115403Q"],
        )
        self.assertFalse(first.cache.cache_hit)
        self.assertTrue(second.cache.cache_hit)
        self.assertEqual(second.canonical_oe_list, ("06J115403Q",))

        # Now upstream lexicon advances to v2 with a new fingerprint.
        third = self.compiler.compile_tree(
            query_id="Q1",
            normalized_query="大众 帕萨特 EA888 OIL_FILTER",
            snapshot=snap_v2,
            decision=_decision("EP-V2", "fp-v2-bbbb"),
            plan=_plan("EP-V2", "fp-v2-bbbb", "06J115403T"),
            relevant_oe_codes=["06J115403T"],
        )
        self.assertFalse(third.cache.cache_hit)
        self.assertEqual(third.canonical_oe_list, ("06J115403T",))
        self.assertGreaterEqual(third.cache.stale_evictions, 1)

    def test_explicit_scope_and_fingerprint_invalidation(self) -> None:
        snap = _snapshot("EP-V1", "fp-explicit")
        self.compiler.compile_tree(
            query_id="Q-INV",
            normalized_query="大众 迈腾 SPARK_PLUG",
            snapshot=snap,
            decision=_decision("EP-V1", "fp-explicit"),
            plan=_plan("EP-V1", "fp-explicit", "04E905612C"),
        )
        evicted = self.compiler.invalidate_fingerprint("fp-explicit")
        self.assertEqual(evicted, 1)
        self.assertEqual(self.compiler.cache_stats()["active_entries"], 0)

    def test_must_not_clauses_include_denied_oe_codes(self) -> None:
        snap = _snapshot("EP-DENY", "fp-deny")
        tree = self.compiler.compile_tree(
            query_id="Q-DENY",
            normalized_query="大众 帕萨特 EA888 OIL_FILTER",
            snapshot=snap,
            decision=_decision("EP-DENY", "fp-deny", denied=("06H115561",)),
            plan=_plan("EP-DENY", "fp-deny", "06J115403Q"),
            relevant_oe_codes=["06J115403Q"],
        )
        self.assertEqual(len(tree.must_not_clauses), 1)
        self.assertEqual(tree.must_not_clauses[0].term, "06H115561")
        self.assertEqual(tree.must_not_clauses[0].clause_type, "MUST_NOT")

    def test_positive_hit_metrics_computation(self) -> None:
        snap = self.compiler.evaluate_metrics(
            ["06J115403Q", "06H115561B", "06L999888Z"],
            ["06J115403Q", "06H115561B"],
            top_k=3,
        )
        self.assertFalse(snap.empty_hit_degraded)
        self.assertEqual(snap.hit_count, 2)
        self.assertEqual(snap.recall_at_k, 1.0)
        self.assertEqual(snap.mrr, 1.0)
        self.assertEqual(snap.ndcg_at_k, 1.0)

    def test_lru_cache_capacity_eviction(self) -> None:
        tiny = RecallQueryCompilerService(CompilerConfig(cache_max_entries=4), policy_digest="pol-tiny")
        snap = _snapshot("EP-LRU", "fp-lru")
        for idx in range(6):
            tiny.compile_tree(
                query_id=f"Q-{idx}",
                normalized_query=f"QUERY_{idx}",
                snapshot=snap,
                decision=_decision("EP-LRU", "fp-lru"),
                plan=_plan("EP-LRU", "fp-lru", f"06J11540{idx}Q"),
            )
        self.assertLessEqual(tiny.cache_stats()["active_entries"], 4)

    def test_extreme_extra_logits_flagged_in_compiled_tree(self) -> None:
        snap = _snapshot("EP-EXT", "fp-ext")
        tree = self.compiler.compile_tree(
            query_id="Q-EXT",
            normalized_query="奥迪 A6L OIL_FILTER",
            snapshot=snap,
            decision=_decision("EP-EXT", "fp-ext"),
            plan=_plan("EP-EXT", "fp-ext", "06J115403Q"),
            extra_raw_logits=[1250.0, -980.0, 420.0],
        )
        self.assertTrue(tree.extreme_logits_clamped)
        self.assertTrue(all(math.isfinite(c.boost) for c in tree.should_clauses))


if __name__ == "__main__":
    unittest.main()
