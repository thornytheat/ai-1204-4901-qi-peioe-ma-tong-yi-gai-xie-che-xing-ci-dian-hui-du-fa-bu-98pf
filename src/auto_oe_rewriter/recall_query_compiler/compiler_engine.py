"""Recall rewrite tree compiler with safe empty-hit metrics (TRAP-43) and epoch cache invalidation (TRAP-54)."""

from __future__ import annotations

from collections import OrderedDict
import math
from typing import Sequence

from auto_oe_rewriter.fitment_qualifier.contracts import FitmentDecision
from auto_oe_rewriter.part_beam_planner.contracts import BeamPlanResult
from auto_oe_rewriter.recall_query_compiler.contracts import (
    CacheTelemetry,
    CompiledRewriteTree,
    CompilerConfig,
    RecallMetricSnapshot,
    RewriteClause,
)


def stable_softmax_weights(
    raw_scores: Sequence[float],
    *,
    min_clamp: float = -50.0,
    max_clamp: float = 50.0,
) -> tuple[tuple[float, ...], bool]:
    """Max-shifted numerically stable softmax resilient to NaN/Inf and extreme logits (TRAP-43)."""
    if not raw_scores:
        return (), False

    sanitized: list[float] = []
    clamped = False
    for val in raw_scores:
        if not isinstance(val, (int, float)) or not math.isfinite(val):
            sanitized.append(0.0)
            clamped = True
            continue
        if val < min_clamp:
            sanitized.append(min_clamp)
            clamped = True
        elif val > max_clamp:
            sanitized.append(max_clamp)
            clamped = True
        else:
            sanitized.append(float(val))

    peak = max(sanitized)
    shifted_exp = [math.exp(val - peak) for val in sanitized]
    denom = sum(shifted_exp)
    if denom <= 0.0 or not math.isfinite(denom):
        uniform = round(1.0 / len(sanitized), 6)
        return tuple(uniform for _ in sanitized), True

    weights = tuple(round(item / denom, 6) for item in shifted_exp)
    return weights, clamped


def compute_safe_retrieval_metrics(
    retrieved_oe_codes: Sequence[str],
    relevant_oe_codes: Sequence[str],
    *,
    top_k: int = 5,
) -> RecallMetricSnapshot:
    """Compute Recall@k, Precision@k, MRR, and NDCG@k with strict zero-denominator guards (TRAP-43)."""
    k = max(1, int(top_k))
    retrieved_top = list(dict.fromkeys(code.strip().upper() for code in retrieved_oe_codes if code))[:k]
    relevant_set = {code.strip().upper() for code in relevant_oe_codes if code}

    if not retrieved_top or not relevant_set:
        return RecallMetricSnapshot(
            top_k=k,
            retrieved_count=len(retrieved_top),
            relevant_count=len(relevant_set),
            hit_count=0,
            recall_at_k=0.0,
            precision_at_k=0.0,
            mrr=0.0,
            ndcg_at_k=0.0,
            empty_hit_degraded=True,
        )

    hits = 0
    first_hit_rank = 0
    dcg = 0.0
    for idx, code in enumerate(retrieved_top, start=1):
        if code in relevant_set:
            hits += 1
            if first_hit_rank == 0:
                first_hit_rank = idx
            dcg += 1.0 / math.log2(idx + 1.0)

    ideal_hits = min(len(relevant_set), k)
    idcg = sum(1.0 / math.log2(pos + 1.0) for pos in range(1, ideal_hits + 1))

    recall = round(hits / len(relevant_set), 4) if relevant_set else 0.0
    precision = round(hits / len(retrieved_top), 4) if retrieved_top else 0.0
    mrr = round(1.0 / first_hit_rank, 4) if first_hit_rank > 0 else 0.0
    ndcg = round(dcg / idcg, 4) if idcg > 0.0 else 0.0

    return RecallMetricSnapshot(
        top_k=k,
        retrieved_count=len(retrieved_top),
        relevant_count=len(relevant_set),
        hit_count=hits,
        recall_at_k=recall,
        precision_at_k=precision,
        mrr=mrr,
        ndcg_at_k=ndcg,
        empty_hit_degraded=(hits == 0),
    )


class RecallQueryCompilerEngine:
    """Compiles ranked beam rewrites into weighted boolean ASTs with fingerprint-aware caching."""

    def __init__(self, config: CompilerConfig) -> None:
        self.config = config
        self._cache: OrderedDict[tuple[str, str, str, str, str], CompiledRewriteTree] = OrderedDict()
        self._scope_fingerprints: dict[tuple[str, str], str] = {}
        self._total_hits = 0
        self._total_misses = 0
        self._stale_evictions = 0

    def _sweep_stale_scope_entries(self, brand_scope: str, channel: str, current_fingerprint: str) -> int:
        """Evict cached trees bound to outdated fingerprints when scope epoch advances or rolls back (TRAP-54)."""
        scope_key = (brand_scope, channel)
        previous_fp = self._scope_fingerprints.get(scope_key)
        evicted = 0
        if previous_fp is not None and previous_fp != current_fingerprint:
            stale_keys = [
                key
                for key in list(self._cache.keys())
                if key[1] == brand_scope and key[2] == channel and key[3] != current_fingerprint
            ]
            for key in stale_keys:
                self._cache.pop(key, None)
                evicted += 1
            self._stale_evictions += evicted
        self._scope_fingerprints[scope_key] = current_fingerprint
        return evicted

    def invalidate_scope(self, brand_scope: str, channel: str | None = None) -> int:
        """Explicitly evict all cached rewrite plans for a vehicle brand scope."""
        scope = brand_scope.strip().upper()
        stale_keys = [
            key
            for key in list(self._cache.keys())
            if key[1] == scope and (channel is None or key[2] == channel)
        ]
        for key in stale_keys:
            self._cache.pop(key, None)
        self._stale_evictions += len(stale_keys)
        return len(stale_keys)

    def invalidate_fingerprint(self, epoch_fingerprint: str) -> int:
        """Explicitly evict all cached rewrite plans bound to a retired epoch fingerprint."""
        stale_keys = [key for key in list(self._cache.keys()) if key[3] == epoch_fingerprint]
        for key in stale_keys:
            self._cache.pop(key, None)
        self._stale_evictions += len(stale_keys)
        return len(stale_keys)

    def cache_stats(self) -> dict[str, int]:
        return {
            "active_entries": len(self._cache),
            "total_hits": self._total_hits,
            "total_misses": self._total_misses,
            "stale_evictions": self._stale_evictions,
        }

    def compile(
        self,
        *,
        query_id: str,
        normalized_query: str,
        brand_scope: str,
        channel: str,
        epoch_id: str,
        epoch_fingerprint: str,
        policy_digest: str,
        decision: FitmentDecision,
        plan: BeamPlanResult,
        relevant_oe_codes: Sequence[str] = (),
        extra_raw_logits: Sequence[float] | None = None,
    ) -> CompiledRewriteTree:
        """Compile rewrite AST or serve verified cache hit bound to current epoch_fingerprint."""
        scope = brand_scope.strip().upper()
        self._sweep_stale_scope_entries(scope, channel, epoch_fingerprint)

        cache_tuple = (normalized_query, scope, channel, epoch_fingerprint, policy_digest)
        cache_key_str = f"{scope}:{channel}:{epoch_fingerprint[:8]}:{policy_digest[:8]}:{normalized_query}"

        cached = self._cache.get(cache_tuple)
        if cached is not None:
            self._cache.move_to_end(cache_tuple)
            self._total_hits += 1
            recomputed_metrics = compute_safe_retrieval_metrics(
                cached.canonical_oe_list,
                relevant_oe_codes,
                top_k=self.config.default_top_k,
            )
            return CompiledRewriteTree(
                query_id=query_id,
                normalized_query=cached.normalized_query,
                brand_scope=cached.brand_scope,
                channel=cached.channel,
                epoch_id=cached.epoch_id,
                epoch_fingerprint=cached.epoch_fingerprint,
                policy_digest=cached.policy_digest,
                decision_status=cached.decision_status,
                canonical_oe_list=cached.canonical_oe_list,
                should_clauses=cached.should_clauses,
                must_not_clauses=cached.must_not_clauses,
                filter_tags=cached.filter_tags,
                metrics=recomputed_metrics,
                cache=CacheTelemetry(
                    cache_hit=True,
                    cache_key=cache_key_str,
                    active_entries=len(self._cache),
                    total_hits=self._total_hits,
                    total_misses=self._total_misses,
                    stale_evictions=self._stale_evictions,
                ),
                extreme_logits_clamped=cached.extreme_logits_clamped,
            )

        self._total_misses += 1

        # Assemble canonical OE list & clause terms from qualified beams.
        ordered_oes: list[str] = []
        raw_scores: list[float] = []
        should_terms: list[tuple[str, str]] = []

        for cand in plan.candidates:
            for oe_code in cand.oe_codes:
                if oe_code not in ordered_oes:
                    ordered_oes.append(oe_code)
                    should_terms.append(("oe_code", oe_code))
                    raw_scores.append(cand.normalized_score)
            if cand.rewrite_text and len(should_terms) < self.config.max_clause_terms:
                should_terms.append(("rewrite_phrase", cand.rewrite_text))
                raw_scores.append(cand.normalized_score - 0.15)

        if extra_raw_logits:
            extra_weights, extra_clamped = stable_softmax_weights(
                extra_raw_logits,
                min_clamp=self.config.min_score_clamp,
                max_clamp=self.config.max_score_clamp,
            )
        else:
            extra_weights, extra_clamped = (), False

        limited_terms = should_terms[: self.config.max_clause_terms]
        limited_scores = raw_scores[: len(limited_terms)]
        weights, main_clamped = stable_softmax_weights(
            limited_scores,
            min_clamp=self.config.min_score_clamp,
            max_clamp=self.config.max_score_clamp,
        )

        # Blend stabilized extra logit factor if provided (keeps finite bounded boosts).
        should_clauses: list[RewriteClause] = []
        for idx, ((field_name, term), base_w) in enumerate(zip(limited_terms, weights)):
            extra_boost = extra_weights[idx] if idx < len(extra_weights) else 0.0
            boost = round(max(0.01, base_w + 0.1 * extra_boost), 6)
            should_clauses.append(
                RewriteClause(
                    clause_type="SHOULD",
                    field=field_name,
                    term=term,
                    boost=boost,
                )
            )

        must_not_clauses = tuple(
            RewriteClause(clause_type="MUST_NOT", field="oe_code", term=denied_oe, boost=1.0)
            for denied_oe in decision.denied_oe_codes
        )

        canonical_oe_tuple = tuple(ordered_oes)
        metrics = compute_safe_retrieval_metrics(
            canonical_oe_tuple,
            relevant_oe_codes,
            top_k=self.config.default_top_k,
        )
        filter_tags = {
            "brand_scope": scope,
            "channel": channel,
            "epoch_id": epoch_id,
            "epoch_fingerprint": epoch_fingerprint,
        }

        compiled = CompiledRewriteTree(
            query_id=query_id,
            normalized_query=normalized_query,
            brand_scope=scope,
            channel=channel,
            epoch_id=epoch_id,
            epoch_fingerprint=epoch_fingerprint,
            policy_digest=policy_digest,
            decision_status=decision.status.value,
            canonical_oe_list=canonical_oe_tuple,
            should_clauses=tuple(should_clauses),
            must_not_clauses=must_not_clauses,
            filter_tags=filter_tags,
            metrics=metrics,
            cache=CacheTelemetry(
                cache_hit=False,
                cache_key=cache_key_str,
                active_entries=min(len(self._cache) + 1, self.config.cache_max_entries),
                total_hits=self._total_hits,
                total_misses=self._total_misses,
                stale_evictions=self._stale_evictions,
            ),
            extreme_logits_clamped=(main_clamped or extra_clamped),
        )

        self._cache[cache_tuple] = compiled
        while len(self._cache) > self.config.cache_max_entries:
            self._cache.popitem(last=False)

        return compiled
