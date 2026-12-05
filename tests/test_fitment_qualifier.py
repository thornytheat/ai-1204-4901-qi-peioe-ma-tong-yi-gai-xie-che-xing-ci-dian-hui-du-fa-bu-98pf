"""Unit tests for M4: fitment_qualifier (TRAP-19 conflict arbitration & TRAP-44 OOD abstention)."""

from __future__ import annotations

import unittest

from auto_oe_rewriter.core import load_policy_config
from auto_oe_rewriter.fitment_qualifier import (
    FitmentAction,
    FitmentQualifierService,
    FitmentRuleSpec,
    QualifierConfig,
    QualifierStatus,
)
from auto_oe_rewriter.oe_alias_graph import AliasResolutionResult
from auto_oe_rewriter.vin_query_lexer import VinQueryLexerService


class TestFitmentQualifier(unittest.TestCase):
    """Verify rule specificity precedence, safety-first DENY ties, calibration, and OOD rejection."""

    def setUp(self) -> None:
        self.policy = load_policy_config()
        self.lexer = VinQueryLexerService.from_policy(self.policy)
        self.qualifier = FitmentQualifierService.from_policy(self.policy)

    def test_trap19_narrow_deny_overrides_broad_allow_and_logs_conflict(self) -> None:
        """TRAP-19: specific chassis+engine+year DENY must beat generic brand ALLOW regardless of input order."""
        parsed = self.lexer.parse("大众 帕萨特 2020款 EA888 06H-115-561 机油滤芯")
        broad_allow = FitmentRuleSpec(
            rule_id="FIT-BRAND-ALLOW",
            brand="大众",
            series=None,
            engine=None,
            year_start=2015,
            year_end=2025,
            part_category="OIL_FILTER",
            oe_code="06H115561",
            action=FitmentAction.ALLOW,
            priority=90,
            base_logit=3.0,
        )
        specific_deny = FitmentRuleSpec(
            rule_id="FIT-RECALL-DENY",
            brand="大众",
            series="帕萨特",
            engine="EA888",
            year_start=2019,
            year_end=2022,
            part_category="OIL_FILTER",
            oe_code="06H115561",
            action=FitmentAction.DENY,
            priority=20,
            base_logit=2.5,
        )
        specific_allow = FitmentRuleSpec(
            rule_id="FIT-GEN3-ALLOW",
            brand="大众",
            series="帕萨特",
            engine="EA888",
            year_start=2018,
            year_end=2023,
            part_category="OIL_FILTER",
            oe_code="06J115403Q",
            action=FitmentAction.ALLOW,
            priority=40,
            base_logit=2.9,
        )

        decision = self.qualifier.evaluate_custom_rules(
            parsed=parsed,
            rules=[broad_allow, specific_deny, specific_allow],
            alias_results=[],
            epoch_id="EP-1",
            epoch_fingerprint="fp-1",
        )
        self.assertEqual(decision.status, QualifierStatus.QUALIFIED)
        self.assertIn("06H115561", decision.denied_oe_codes)
        self.assertEqual([c.oe_code for c in decision.allowed_candidates], ["06J115403Q"])
        self.assertEqual(len(decision.conflicts), 1)
        self.assertEqual(decision.conflicts[0].winning_rule_id, "FIT-RECALL-DENY")
        self.assertIn("higher_specificity", decision.conflicts[0].resolution_reason)

    def test_trap19_equal_specificity_and_priority_tie_prefers_deny(self) -> None:
        """TRAP-19: exact specificity and priority tie between ALLOW and DENY resolves safely to DENY."""
        parsed = self.lexer.parse("大众 帕萨特 2020款 EA888 机油滤芯")
        allow_rule = FitmentRuleSpec(
            rule_id="FIT-A-ALLOW",
            brand="大众",
            series="帕萨特",
            engine="EA888",
            year_start=2019,
            year_end=2022,
            part_category="OIL_FILTER",
            oe_code="06H115561",
            action=FitmentAction.ALLOW,
            priority=50,
            base_logit=2.8,
        )
        deny_rule = FitmentRuleSpec(
            rule_id="FIT-Z-DENY",
            brand="大众",
            series="帕萨特",
            engine="EA888",
            year_start=2019,
            year_end=2022,
            part_category="OIL_FILTER",
            oe_code="06H115561",
            action=FitmentAction.DENY,
            priority=50,
            base_logit=2.8,
        )
        decision = self.qualifier.evaluate_custom_rules(
            parsed=parsed,
            rules=[allow_rule, deny_rule],
            alias_results=[],
            epoch_id="EP-TIE",
            epoch_fingerprint="fp-tie",
        )
        self.assertEqual(decision.status, QualifierStatus.DENIED_BY_RULE)
        self.assertEqual(decision.denied_oe_codes, ("06H115561",))
        self.assertEqual(decision.conflicts[0].resolution_reason, "safety_first_deny_tiebreak")

    def test_trap44_ood_non_automotive_query_abstains(self) -> None:
        """TRAP-44: unknown vehicle / non-automotive OOD query must emit ABSTAIN_OOD with zero allowed OEs."""
        parsed = self.lexer.parse("火星探测车 ZZZ999 超导磁悬浮轴承 999-XXX-000")
        decision = self.qualifier.evaluate_custom_rules(
            parsed=parsed,
            rules=[],
            alias_results=[],
            epoch_id="EP-OOD",
            epoch_fingerprint="fp-ood",
        )
        self.assertEqual(decision.status, QualifierStatus.ABSTAIN_OOD)
        self.assertEqual(decision.allowed_candidates, ())
        self.assertGreaterEqual(decision.ood_score, self.qualifier.config.ood_score_threshold)
        self.assertIsNotNone(decision.abstain_reason)

    def test_trap44_temperature_scaling_calibrates_overconfident_logit(self) -> None:
        """TRAP-44: temperature scaling + prior shrinkage reduces overconfident raw probabilities."""
        parsed = self.lexer.parse("大众 帕萨特 2020款 EA888 机油滤芯")
        rule = FitmentRuleSpec(
            rule_id="FIT-HIGH-LOGIT",
            brand="大众",
            series="帕萨特",
            engine="EA888",
            year_start=2018,
            year_end=2023,
            part_category="OIL_FILTER",
            oe_code="06J115403Q",
            action=FitmentAction.ALLOW,
            priority=40,
            base_logit=6.0,
        )
        decision = self.qualifier.evaluate_custom_rules(
            parsed=parsed,
            rules=[rule],
            alias_results=[],
            epoch_id="EP-CAL",
            epoch_fingerprint="fp-cal",
        )
        self.assertEqual(decision.status, QualifierStatus.QUALIFIED)
        self.assertGreater(decision.raw_confidence, 0.99)
        self.assertLess(decision.calibrated_confidence, decision.raw_confidence)

    def test_empty_query_emits_abstain_empty(self) -> None:
        parsed = self.lexer.parse("   ---   ")
        decision = self.qualifier.evaluate_custom_rules(
            parsed=parsed,
            rules=[],
            alias_results=[],
            epoch_id="EP-EMPTY",
            epoch_fingerprint="fp-empty",
        )
        self.assertEqual(decision.status, QualifierStatus.ABSTAIN_EMPTY)
        self.assertEqual(decision.abstain_reason, "empty_or_noise_only_query")

    def test_low_calibrated_confidence_abstains_even_with_low_ood(self) -> None:
        strict_qual = FitmentQualifierService(
            QualifierConfig(
                calibration_temperature=2.5,
                abstain_confidence_threshold=0.75,
                ood_score_threshold=0.90,
                prior_shrinkage=0.25,
            )
        )
        parsed = self.lexer.parse("大众 帕萨特 2020款 EA888 机油滤芯")
        weak_rule = FitmentRuleSpec(
            rule_id="FIT-WEAK",
            brand="大众",
            series="帕萨特",
            engine="EA888",
            year_start=2018,
            year_end=2023,
            part_category="OIL_FILTER",
            oe_code="06J115403Q",
            action=FitmentAction.ALLOW,
            priority=10,
            base_logit=0.2,
        )
        decision = strict_qual.evaluate_custom_rules(
            parsed=parsed,
            rules=[weak_rule],
            alias_results=[],
            epoch_id="EP-LOW",
            epoch_fingerprint="fp-low",
        )
        self.assertEqual(decision.status, QualifierStatus.ABSTAIN_OOD)
        self.assertIn("calibrated_confidence_below_threshold", decision.abstain_reason or "")

    def test_direct_resolved_alias_survives_when_not_denied(self) -> None:
        parsed = self.lexer.parse("大众 帕萨特 2020款 06H-115-561B 机滤")
        alias = AliasResolutionResult(
            queried_oe="06H115561B",
            canonical_oe="06J115403Q",
            cluster_id="CLU-06J115403Q",
            synonyms=("06H115561B", "06J115403Q"),
            part_category="OIL_FILTER",
            resolved=True,
            hop_distance=1,
            epoch_id="EP-DIRECT",
            epoch_fingerprint="fp-direct",
        )
        decision = self.qualifier.evaluate_custom_rules(
            parsed=parsed,
            rules=[],
            alias_results=[alias],
            epoch_id="EP-DIRECT",
            epoch_fingerprint="fp-direct",
        )
        self.assertEqual(decision.status, QualifierStatus.QUALIFIED)
        self.assertEqual(decision.allowed_candidates[0].canonical_oe, "06J115403Q")
        summary = self.qualifier.summarize_decision(decision)
        self.assertTrue(summary["is_qualified"])

    def test_model_year_out_of_rule_range_is_excluded(self) -> None:
        parsed = self.lexer.parse("大众 帕萨特 2014款 EA888 机油滤芯")
        rule = FitmentRuleSpec(
            rule_id="FIT-2019-2023",
            brand="大众",
            series="帕萨特",
            engine="EA888",
            year_start=2019,
            year_end=2023,
            part_category="OIL_FILTER",
            oe_code="06J115403Q",
            action=FitmentAction.ALLOW,
            priority=40,
            base_logit=2.8,
        )
        decision = self.qualifier.evaluate_custom_rules(
            parsed=parsed,
            rules=[rule],
            alias_results=[],
            epoch_id="EP-YEAR",
            epoch_fingerprint="fp-year",
        )
        self.assertEqual(decision.status, QualifierStatus.ABSTAIN_OOD)


if __name__ == "__main__":
    unittest.main()
