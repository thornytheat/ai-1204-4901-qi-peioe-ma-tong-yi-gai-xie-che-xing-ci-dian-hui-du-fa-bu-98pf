"""Typed contracts for persistent rewrite receipts, canary reconciliation, and audit exports."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class RewriteJournalReceipt:
    """Persisted audit receipt tracing one query rewrite back to its exact lexicon epoch."""

    receipt_id: str
    query_id: str
    raw_query: str
    normalized_query: str
    brand_scope: str
    channel: str
    epoch_id: str
    epoch_fingerprint: str
    policy_digest: str
    decision_status: str
    canonical_oe_list: tuple[str, ...]
    cache_hit: bool
    degraded_empty_hit: bool
    metrics: dict[str, Any]
    created_at: str
    store_id: str | None = None
    route_bucket: int | None = None
    route_decision: str | None = None
    rollout_percent_at_route: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "receipt_id": self.receipt_id,
            "query_id": self.query_id,
            "raw_query": self.raw_query,
            "normalized_query": self.normalized_query,
            "brand_scope": self.brand_scope,
            "channel": self.channel,
            "epoch_id": self.epoch_id,
            "epoch_fingerprint": self.epoch_fingerprint,
            "policy_digest": self.policy_digest,
            "decision_status": self.decision_status,
            "canonical_oe_list": list(self.canonical_oe_list),
            "cache_hit": self.cache_hit,
            "degraded_empty_hit": self.degraded_empty_hit,
            "store_id": self.store_id,
            "route_bucket": self.route_bucket,
            "route_decision": self.route_decision,
            "rollout_percent_at_route": self.rollout_percent_at_route,
            "metrics": dict(self.metrics),
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class EpochReconciliationDiff:
    """Per-query diff comparing baseline and canary epoch rewrite outputs."""

    query_id: str
    normalized_query: str
    baseline_status: str
    canary_status: str
    baseline_oe_list: tuple[str, ...]
    canary_oe_list: tuple[str, ...]
    oe_changed: bool
    recall_delta: float
    baseline_receipt_id: str
    canary_receipt_id: str
    baseline_store_id: str | None
    canary_store_id: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "normalized_query": self.normalized_query,
            "baseline_status": self.baseline_status,
            "canary_status": self.canary_status,
            "baseline_oe_list": list(self.baseline_oe_list),
            "canary_oe_list": list(self.canary_oe_list),
            "oe_changed": self.oe_changed,
            "recall_delta": self.recall_delta,
            "baseline_receipt_id": self.baseline_receipt_id,
            "canary_receipt_id": self.canary_receipt_id,
            "baseline_store_id": self.baseline_store_id,
            "canary_store_id": self.canary_store_id,
        }


@dataclass(frozen=True)
class CoverageGap:
    """A normalized query observed on only one side of the rollout pair (TRAP-58)."""

    normalized_query: str
    observed_query_ids: tuple[str, ...]
    present_side: str
    present_epoch_id: str
    missing_epoch_id: str
    present_receipt_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "normalized_query": self.normalized_query,
            "observed_query_ids": list(self.observed_query_ids),
            "present_side": self.present_side,
            "present_epoch_id": self.present_epoch_id,
            "missing_epoch_id": self.missing_epoch_id,
            "present_receipt_count": self.present_receipt_count,
        }


@dataclass(frozen=True)
class ReconciliationCoverage:
    """Explicit coverage ledger: only dual-run queries enter the diff; gaps are never zero-diff."""

    total_observed_queries: int
    comparable_query_count: int
    baseline_only_count: int
    canary_only_count: int
    dual_coverage_rate: float
    min_dual_coverage_rate: float
    coverage_sufficient: bool
    notice: str
    uncovered_queries: tuple[CoverageGap, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_observed_queries": self.total_observed_queries,
            "comparable_query_count": self.comparable_query_count,
            "baseline_only_count": self.baseline_only_count,
            "canary_only_count": self.canary_only_count,
            "dual_coverage_rate": self.dual_coverage_rate,
            "min_dual_coverage_rate": self.min_dual_coverage_rate,
            "coverage_sufficient": self.coverage_sufficient,
            "notice": self.notice,
            "uncovered_queries": [item.to_dict() for item in self.uncovered_queries],
        }


@dataclass(frozen=True)
class EpochReconciliationReport:
    """Aggregate reconciliation summary between baseline and canary lexicon epochs."""

    baseline_epoch_id: str
    canary_epoch_id: str
    shared_query_count: int
    changed_oe_count: int
    avg_baseline_recall: float
    avg_canary_recall: float
    avg_recall_delta: float
    diffs: tuple[EpochReconciliationDiff, ...]
    coverage: ReconciliationCoverage
    reconciliation_unit: str = "normalized_query"

    def to_dict(self) -> dict[str, Any]:
        return {
            "baseline_epoch_id": self.baseline_epoch_id,
            "canary_epoch_id": self.canary_epoch_id,
            "reconciliation_unit": self.reconciliation_unit,
            "shared_query_count": self.shared_query_count,
            "changed_oe_count": self.changed_oe_count,
            "avg_baseline_recall": self.avg_baseline_recall,
            "avg_canary_recall": self.avg_canary_recall,
            "avg_recall_delta": self.avg_recall_delta,
            "coverage": self.coverage.to_dict(),
            "diffs": [item.to_dict() for item in self.diffs],
        }


@dataclass(frozen=True)
class JournalExportResult:
    """Metadata emitted after an atomic JSON audit bundle export."""

    export_path: str
    receipt_count: int
    bundle_digest: str
    epoch_filter: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "export_path": self.export_path,
            "receipt_count": self.receipt_count,
            "bundle_digest": self.bundle_digest,
            "epoch_filter": self.epoch_filter,
        }
