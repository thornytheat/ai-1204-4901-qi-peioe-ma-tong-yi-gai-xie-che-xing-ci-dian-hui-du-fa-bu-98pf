"""Public service facade for M5: query rewrite beam search planner."""

from __future__ import annotations

from typing import Any

from auto_oe_rewriter.fitment_qualifier.contracts import FitmentDecision
from auto_oe_rewriter.oe_alias_graph.contracts import AliasResolutionResult
from auto_oe_rewriter.part_beam_planner.beam_engine import PartBeamPlannerEngine
from auto_oe_rewriter.part_beam_planner.contracts import (
    BeamPlanResult,
    BeamPlannerConfig,
    ExpansionOption,
)
from auto_oe_rewriter.vin_query_lexer.contracts import ParsedVehicleQuery


class PartBeamPlannerService:
    """Service coordinating length-normalized, repetition-safe OE rewrite beam search."""

    def __init__(self, config: BeamPlannerConfig) -> None:
        self._config = config
        self._engine = PartBeamPlannerEngine(config)

    @classmethod
    def from_policy(cls, policy: dict[str, Any]) -> "PartBeamPlannerService":
        return cls(BeamPlannerConfig.from_policy(policy))

    @property
    def config(self) -> BeamPlannerConfig:
        return self._config

    def plan_rewrites(
        self,
        *,
        parsed: ParsedVehicleQuery,
        alias_results: tuple[AliasResolutionResult, ...] | list[AliasResolutionResult],
        decision: FitmentDecision,
    ) -> BeamPlanResult:
        """Generate ranked OE rewrite hypotheses for a qualified vehicle query."""
        return self._engine.plan(
            parsed=parsed,
            alias_results=tuple(alias_results),
            decision=decision,
        )

    def decode_custom_lattice(
        self,
        lattice: list[list[ExpansionOption]],
        *,
        epoch_id: str,
        epoch_fingerprint: str,
    ) -> BeamPlanResult:
        """Decode an explicit expansion lattice directly (used in deterministic scoring audits)."""
        return self._engine.decode_lattice(
            lattice,
            epoch_id=epoch_id,
            epoch_fingerprint=epoch_fingerprint,
        )

    def summarize_plan(self, plan: BeamPlanResult) -> dict[str, Any]:
        top = plan.candidates[0] if plan.candidates else None
        return {
            "epoch_id": plan.epoch_id,
            "epoch_fingerprint": plan.epoch_fingerprint,
            "abstained": plan.abstained,
            "abstain_reason": plan.abstain_reason,
            "candidate_count": len(plan.candidates),
            "top_rewrite": top.rewrite_text if top else "",
            "top_score": round(top.normalized_score, 6) if top else None,
            "blocked_repetitions": plan.blocked_repetitions,
            "pruned_hypotheses": plan.pruned_hypotheses,
        }
