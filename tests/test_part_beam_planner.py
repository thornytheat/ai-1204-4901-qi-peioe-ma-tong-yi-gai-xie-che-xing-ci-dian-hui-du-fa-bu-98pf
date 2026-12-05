"""Unit tests for M5: part_beam_planner (TRAP-49 length normalization & repetition blocking)."""

from __future__ import annotations

import math
import unittest

from auto_oe_rewriter.core import load_policy_config
from auto_oe_rewriter.fitment_qualifier import (
    FitmentDecision,
    QualifiedOeCandidate,
    QualifierStatus,
)
from auto_oe_rewriter.oe_alias_graph import AliasResolutionResult
from auto_oe_rewriter.part_beam_planner import (
    BeamPlannerConfig,
    ExpansionOption,
    PartBeamPlannerService,
)
from auto_oe_rewriter.vin_query_lexer import VinQueryLexerService


class TestPartBeamPlanner(unittest.TestCase):
    """Verify Wu length normalization, duplicate/n-gram blocking, determinism, and abstention."""

    def setUp(self) -> None:
        self.policy = load_policy_config()
        self.lexer = VinQueryLexerService.from_policy(self.policy)
        self.planner = PartBeamPlannerService.from_policy(self.policy)

    def test_trap49_length_normalization_reduces_short_beam_bias(self) -> None:
        """TRAP-49: positive length_penalty_alpha improves multi-token rewrite score vs unnormalized decoding."""
        lattice = [
            [ExpansionOption("06J115403Q", "OE", math.log(0.70), "G1", is_oe=True)],
            [ExpansionOption("OIL_FILTER", "CAT", math.log(0.92), "G2", is_oe=False)],
            [ExpansionOption("EA888", "ENG", math.log(0.95), "G3", is_oe=False)],
        ]
        no_norm = PartBeamPlannerService(BeamPlannerConfig(beam_width=4, length_penalty_alpha=0.0, max_candidates=6))
        with_norm = PartBeamPlannerService(BeamPlannerConfig(beam_width=4, length_penalty_alpha=1.2, max_candidates=6))

        res_raw = no_norm.decode_custom_lattice(lattice, epoch_id="EP-1", epoch_fingerprint="fp-1")
        res_norm = with_norm.decode_custom_lattice(lattice, epoch_id="EP-1", epoch_fingerprint="fp-1")

        # Without length normalization, raw cumulative log-prob always puts the 1-token stub first.
        self.assertEqual(res_raw.candidates[0].token_count, 1)
        # With length normalization alpha=1.2, the informative 3-token rewrite outranks the 1-token stub.
        self.assertGreater(res_norm.candidates[0].token_count, 1)
        self.assertGreater(res_norm.candidates[0].length_penalty, 1.0)

    def test_trap49_repetition_blocking_prevents_duplicate_tokens_and_groups(self) -> None:
        """TRAP-49: repeated tokens or duplicate canonical groups in subsequent steps are strictly blocked."""
        lattice = [
            [ExpansionOption("06J115403Q", "OE", math.log(0.9), "OE_CLUSTER:06J115403Q", is_oe=True)],
            [
                ExpansionOption("06J115403Q", "OE_DUP", math.log(0.99), "DUP", is_oe=True),
                ExpansionOption("06H115561B", "OE_SAME_GROUP", math.log(0.98), "OE_CLUSTER:06J115403Q", is_oe=True),
                ExpansionOption("OIL_FILTER", "CAT", math.log(0.85), "CAT:OIL_FILTER", is_oe=False),
            ],
        ]
        plan = self.planner.decode_custom_lattice(lattice, epoch_id="EP-DUP", epoch_fingerprint="fp-dup")
        self.assertGreaterEqual(plan.blocked_repetitions, 2)
        for cand in plan.candidates:
            self.assertEqual(len(cand.tokens), len(set(cand.tokens)))

    def test_deterministic_tie_breaking_across_repeated_runs(self) -> None:
        lattice = [
            [
                ExpansionOption("OE_B", "OE", math.log(0.8), "G_B", is_oe=True),
                ExpansionOption("OE_A", "OE", math.log(0.8), "G_A", is_oe=True),
            ],
            [
                ExpansionOption("CAT_2", "CAT", math.log(0.8), "C2"),
                ExpansionOption("CAT_1", "CAT", math.log(0.8), "C1"),
            ],
        ]
        run_one = self.planner.decode_custom_lattice(lattice, epoch_id="EP-DET", epoch_fingerprint="fp-det")
        run_two = self.planner.decode_custom_lattice(lattice, epoch_id="EP-DET", epoch_fingerprint="fp-det")
        self.assertEqual([c.tokens for c in run_one.candidates], [c.tokens for c in run_two.candidates])
        self.assertEqual(run_one.candidates[0].tokens[0], "OE_A")

    def test_abstained_fitment_decision_produces_empty_plan(self) -> None:
        parsed = self.lexer.parse("火星探测车 ZZZ999")
        abstained = FitmentDecision(
            status=QualifierStatus.ABSTAIN_OOD,
            epoch_id="EP-OOD",
            epoch_fingerprint="fp-ood",
            allowed_candidates=(),
            denied_oe_codes=(),
            conflicts=(),
            raw_confidence=0.1,
            calibrated_confidence=0.1,
            ood_score=0.95,
            abstain_reason="ood_score_exceeded",
        )
        plan = self.planner.plan_rewrites(parsed=parsed, alias_results=[], decision=abstained)
        self.assertTrue(plan.abstained)
        self.assertEqual(plan.candidates, ())
        self.assertEqual(plan.abstain_reason, "ood_score_exceeded")

    def test_denied_oe_codes_are_excluded_from_synonym_expansion(self) -> None:
        parsed = self.lexer.parse("大众 帕萨特 2020款 EA888 06H-115-561 机油滤芯")
        decision = FitmentDecision(
            status=QualifierStatus.QUALIFIED,
            epoch_id="EP-DENY",
            epoch_fingerprint="fp-deny",
            allowed_candidates=(
                QualifiedOeCandidate(
                    oe_code="06J115403Q",
                    canonical_oe="06J115403Q",
                    winning_rule_id="FIT-GEN3",
                    specificity=9,
                    priority=40,
                    raw_confidence=0.95,
                    calibrated_confidence=0.82,
                ),
            ),
            denied_oe_codes=("06H115561",),
            conflicts=(),
            raw_confidence=0.95,
            calibrated_confidence=0.82,
            ood_score=0.0,
            abstain_reason=None,
        )
        alias = AliasResolutionResult(
            queried_oe="06H115561",
            canonical_oe="06J115403Q",
            cluster_id="CLU-06J115403Q",
            synonyms=("06H115561", "06H115561B", "06J115403Q"),
            part_category="OIL_FILTER",
            resolved=True,
            hop_distance=2,
            epoch_id="EP-DENY",
            epoch_fingerprint="fp-deny",
        )
        plan = self.planner.plan_rewrites(parsed=parsed, alias_results=[alias], decision=decision)
        self.assertFalse(plan.abstained)
        for cand in plan.candidates:
            self.assertNotIn("06H115561", cand.tokens)
            self.assertNotIn("06H115561", cand.oe_codes)

    def test_beam_width_pruning_records_pruned_count(self) -> None:
        narrow = PartBeamPlannerService(BeamPlannerConfig(beam_width=2, max_steps=3, max_candidates=4))
        lattice = [
            [ExpansionOption(f"OE{i}", "OE", math.log(0.9 - 0.05 * i), f"G{i}", is_oe=True) for i in range(5)],
            [ExpansionOption(f"CAT{i}", "CAT", math.log(0.85 - 0.05 * i), f"C{i}") for i in range(4)],
        ]
        plan = narrow.decode_custom_lattice(lattice, epoch_id="EP-PRUNE", epoch_fingerprint="fp-prune")
        self.assertGreater(plan.pruned_hypotheses, 0)
        self.assertLessEqual(len(plan.candidates), 4)

    def test_empty_lattice_and_summary_helper(self) -> None:
        plan = self.planner.decode_custom_lattice([], epoch_id="EP-E", epoch_fingerprint="fp-e")
        self.assertTrue(plan.abstained)
        summary = self.planner.summarize_plan(plan)
        self.assertEqual(summary["candidate_count"], 0)
        self.assertEqual(summary["top_rewrite"], "")


if __name__ == "__main__":
    unittest.main()
