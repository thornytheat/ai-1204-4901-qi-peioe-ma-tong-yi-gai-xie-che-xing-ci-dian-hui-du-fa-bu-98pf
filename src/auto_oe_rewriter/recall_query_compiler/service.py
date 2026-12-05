"""Public service facade for M6: recall rewrite tree compilation and cache lifecycle."""

from __future__ import annotations

from typing import Any, Sequence

from auto_oe_rewriter.dict_epoch_gate.contracts import ActiveLexiconSnapshot
from auto_oe_rewriter.fitment_qualifier.contracts import FitmentDecision
from auto_oe_rewriter.part_beam_planner.contracts import BeamPlanResult
from auto_oe_rewriter.recall_query_compiler.compiler_engine import (
    RecallQueryCompilerEngine,
    compute_safe_retrieval_metrics,
    stable_softmax_weights,
)
from auto_oe_rewriter.recall_query_compiler.contracts import (
    CompiledRewriteTree,
    CompilerConfig,
    RecallMetricSnapshot,
)


class RecallQueryCompilerService:
    """Service compiling beam plans into weighted boolean recall trees with fingerprint caching."""

    def __init__(self, config: CompilerConfig, *, policy_digest: str = "default") -> None:
        self._config = config
        self._policy_digest = policy_digest
        self._engine = RecallQueryCompilerEngine(config)

    @classmethod
    def from_policy(cls, policy: dict[str, Any]) -> "RecallQueryCompilerService":
        return cls(
            CompilerConfig.from_policy(policy),
            policy_digest=str(policy.get("_policy_digest", "default")),
        )

    @property
    def policy_digest(self) -> str:
        return self._policy_digest

    def compile_tree(
        self,
        *,
        query_id: str,
        normalized_query: str,
        snapshot: ActiveLexiconSnapshot,
        decision: FitmentDecision,
        plan: BeamPlanResult,
        relevant_oe_codes: Sequence[str] = (),
        extra_raw_logits: Sequence[float] | None = None,
    ) -> CompiledRewriteTree:
        """Compile a rewrite AST bound to the active lexicon epoch snapshot."""
        return self._engine.compile(
            query_id=query_id,
            normalized_query=normalized_query,
            brand_scope=snapshot.brand_scope,
            channel=snapshot.channel,
            epoch_id=snapshot.epoch_id,
            epoch_fingerprint=snapshot.epoch_fingerprint,
            policy_digest=self._policy_digest,
            decision=decision,
            plan=plan,
            relevant_oe_codes=relevant_oe_codes,
            extra_raw_logits=extra_raw_logits,
        )

    def invalidate_scope(self, brand_scope: str, channel: str | None = None) -> int:
        return self._engine.invalidate_scope(brand_scope, channel=channel)

    def invalidate_fingerprint(self, epoch_fingerprint: str) -> int:
        return self._engine.invalidate_fingerprint(epoch_fingerprint)

    def cache_stats(self) -> dict[str, int]:
        return self._engine.cache_stats()

    def evaluate_metrics(
        self,
        retrieved_oe_codes: Sequence[str],
        relevant_oe_codes: Sequence[str],
        *,
        top_k: int | None = None,
    ) -> RecallMetricSnapshot:
        return compute_safe_retrieval_metrics(
            retrieved_oe_codes,
            relevant_oe_codes,
            top_k=top_k or self._config.default_top_k,
        )

    def normalize_logits(self, raw_scores: Sequence[float]) -> tuple[tuple[float, ...], bool]:
        return stable_softmax_weights(
            raw_scores,
            min_clamp=self._config.min_score_clamp,
            max_clamp=self._config.max_score_clamp,
        )
