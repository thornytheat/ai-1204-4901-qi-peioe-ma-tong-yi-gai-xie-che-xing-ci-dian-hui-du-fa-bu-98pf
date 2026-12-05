"""Typed contracts for persistent rewrite receipts, canary reconciliation, and audit exports."""

from __future__ import annotations

from dataclasses import dataclass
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
            "metrics": dict(self.metrics),
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class EpochReconciliationDiff:
    """Per-query diff comparing baseline and canary epoch rewrite outputs."""

    query_id: str
    baseline_status: str
    canary_status: str
    baseline_oe_list: tuple[str, ...]
    canary_oe_list: tuple[str, ...]
    oe_changed: bool
    recall_delta: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "baseline_status": self.baseline_status,
            "canary_status": self.canary_status,
            "baseline_oe_list": list(self.baseline_oe_list),
            "canary_oe_list": list(self.canary_oe_list),
            "oe_changed": self.oe_changed,
            "recall_delta": self.recall_delta,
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

    def to_dict(self) -> dict[str, Any]:
        return {
            "baseline_epoch_id": self.baseline_epoch_id,
            "canary_epoch_id": self.canary_epoch_id,
            "shared_query_count": self.shared_query_count,
            "changed_oe_count": self.changed_oe_count,
            "avg_baseline_recall": self.avg_baseline_recall,
            "avg_canary_recall": self.avg_canary_recall,
            "avg_recall_delta": self.avg_recall_delta,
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
