"""Typed contracts for recall rewrite tree compilation (TRAP-43, TRAP-54)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class CompilerConfig:
    """Cache capacity, clause budget, and numerical clamping configuration."""

    cache_max_entries: int = 256
    max_clause_terms: int = 12
    min_score_clamp: float = -50.0
    max_score_clamp: float = 50.0
    default_top_k: int = 5

    @classmethod
    def from_policy(cls, policy: dict[str, Any]) -> "CompilerConfig":
        sec = policy.get("compiler") or {}
        return cls(
            cache_max_entries=max(4, int(sec.get("cache_max_entries", 256))),
            max_clause_terms=max(1, int(sec.get("max_clause_terms", 12))),
            min_score_clamp=float(sec.get("min_score_clamp", -50.0)),
            max_score_clamp=float(sec.get("max_score_clamp", 50.0)),
            default_top_k=max(1, int(sec.get("default_top_k", 5))),
        )


@dataclass(frozen=True)
class RewriteClause:
    """Single boolean clause node inside a compiled OE recall tree."""

    clause_type: str
    field: str
    term: str
    boost: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "clause_type": self.clause_type,
            "field": self.field,
            "term": self.term,
            "boost": round(self.boost, 6),
        }


@dataclass(frozen=True)
class RecallMetricSnapshot:
    """Zero-division-safe retrieval quality metrics (TRAP-43)."""

    top_k: int
    retrieved_count: int
    relevant_count: int
    hit_count: int
    recall_at_k: float
    precision_at_k: float
    mrr: float
    ndcg_at_k: float
    empty_hit_degraded: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "top_k": self.top_k,
            "retrieved_count": self.retrieved_count,
            "relevant_count": self.relevant_count,
            "hit_count": self.hit_count,
            "recall_at_k": self.recall_at_k,
            "precision_at_k": self.precision_at_k,
            "mrr": self.mrr,
            "ndcg_at_k": self.ndcg_at_k,
            "empty_hit_degraded": self.empty_hit_degraded,
        }


@dataclass(frozen=True)
class CacheTelemetry:
    """Observability counters for fingerprint-bound rewrite tree caching (TRAP-54)."""

    cache_hit: bool
    cache_key: str
    active_entries: int
    total_hits: int
    total_misses: int
    stale_evictions: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "cache_hit": self.cache_hit,
            "cache_key": self.cache_key,
            "active_entries": self.active_entries,
            "total_hits": self.total_hits,
            "total_misses": self.total_misses,
            "stale_evictions": self.stale_evictions,
        }


@dataclass(frozen=True)
class CompiledRewriteTree:
    """Compiled OE search rewrite AST with stabilized weights, metrics, and cache metadata."""

    query_id: str
    normalized_query: str
    brand_scope: str
    channel: str
    epoch_id: str
    epoch_fingerprint: str
    policy_digest: str
    decision_status: str
    canonical_oe_list: tuple[str, ...]
    should_clauses: tuple[RewriteClause, ...]
    must_not_clauses: tuple[RewriteClause, ...]
    filter_tags: dict[str, str]
    metrics: RecallMetricSnapshot
    cache: CacheTelemetry
    extreme_logits_clamped: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "normalized_query": self.normalized_query,
            "brand_scope": self.brand_scope,
            "channel": self.channel,
            "epoch_id": self.epoch_id,
            "epoch_fingerprint": self.epoch_fingerprint,
            "policy_digest": self.policy_digest,
            "decision_status": self.decision_status,
            "canonical_oe_list": list(self.canonical_oe_list),
            "should_clauses": [c.to_dict() for c in self.should_clauses],
            "must_not_clauses": [c.to_dict() for c in self.must_not_clauses],
            "filter_tags": dict(self.filter_tags),
            "metrics": self.metrics.to_dict(),
            "cache": self.cache.to_dict(),
            "extreme_logits_clamped": self.extreme_logits_clamped,
        }
