"""Public service facade for M4: vehicle fitment qualification and OOD gating."""

from __future__ import annotations

from typing import Any

from auto_oe_rewriter.dict_epoch_gate.contracts import ActiveLexiconSnapshot
from auto_oe_rewriter.fitment_qualifier.contracts import (
    FitmentDecision,
    FitmentRuleSpec,
    QualifierConfig,
    QualifierStatus,
)
from auto_oe_rewriter.fitment_qualifier.qualifier_engine import FitmentQualifierEngine
from auto_oe_rewriter.oe_alias_graph.contracts import AliasResolutionResult
from auto_oe_rewriter.vin_query_lexer.contracts import ParsedVehicleQuery


class FitmentQualifierService:
    """Evaluates vehicle fitment rules bound to an active lexicon epoch snapshot."""

    def __init__(self, config: QualifierConfig) -> None:
        self._config = config
        self._engine = FitmentQualifierEngine(config)

    @classmethod
    def from_policy(cls, policy: dict[str, Any]) -> "FitmentQualifierService":
        return cls(QualifierConfig.from_policy(policy))

    @property
    def config(self) -> QualifierConfig:
        return self._config

    def evaluate(
        self,
        *,
        parsed: ParsedVehicleQuery,
        snapshot: ActiveLexiconSnapshot,
        alias_results: tuple[AliasResolutionResult, ...] | list[AliasResolutionResult],
    ) -> FitmentDecision:
        """Qualify parsed vehicle query against rules in the active lexicon snapshot."""
        rules = tuple(FitmentRuleSpec.from_dict(item) for item in snapshot.fitment_rules)
        return self._engine.qualify(
            parsed=parsed,
            rules=rules,
            alias_results=tuple(alias_results),
            epoch_id=snapshot.epoch_id,
            epoch_fingerprint=snapshot.epoch_fingerprint,
        )

    def evaluate_custom_rules(
        self,
        *,
        parsed: ParsedVehicleQuery,
        rules: tuple[FitmentRuleSpec, ...] | list[FitmentRuleSpec],
        alias_results: tuple[AliasResolutionResult, ...] | list[AliasResolutionResult],
        epoch_id: str,
        epoch_fingerprint: str,
    ) -> FitmentDecision:
        """Qualify against an explicit list of FitmentRuleSpec objects."""
        return self._engine.qualify(
            parsed=parsed,
            rules=tuple(rules),
            alias_results=tuple(alias_results),
            epoch_id=epoch_id,
            epoch_fingerprint=epoch_fingerprint,
        )

    def summarize_decision(self, decision: FitmentDecision) -> dict[str, Any]:
        """Compact qualification telemetry summary for API/CLI reporting."""
        return {
            "status": decision.status.value,
            "is_qualified": decision.status is QualifierStatus.QUALIFIED,
            "epoch_id": decision.epoch_id,
            "epoch_fingerprint": decision.epoch_fingerprint,
            "allowed_count": len(decision.allowed_candidates),
            "denied_count": len(decision.denied_oe_codes),
            "conflict_count": len(decision.conflicts),
            "raw_confidence": decision.raw_confidence,
            "calibrated_confidence": decision.calibrated_confidence,
            "ood_score": decision.ood_score,
            "abstain_reason": decision.abstain_reason,
        }
