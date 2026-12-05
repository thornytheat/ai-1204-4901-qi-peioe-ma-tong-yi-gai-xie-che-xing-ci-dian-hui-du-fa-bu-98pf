"""SQLite WAL rewrite receipt persistence, epoch reconciliation, and atomic JSON export engine."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any
import uuid

from auto_oe_rewriter.core import OeLedgerDB, atomic_write_json, compute_canonical_digest
from auto_oe_rewriter.recall_query_compiler.contracts import CompiledRewriteTree
from auto_oe_rewriter.rewrite_version_journal.contracts import (
    EpochReconciliationDiff,
    EpochReconciliationReport,
    JournalExportResult,
    RewriteJournalReceipt,
)


def _now_utc_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _row_to_receipt(row: sqlite3.Row) -> RewriteJournalReceipt:
    return RewriteJournalReceipt(
        receipt_id=str(row["receipt_id"]),
        query_id=str(row["query_id"]),
        raw_query=str(row["raw_query"]),
        normalized_query=str(row["normalized_query"]),
        brand_scope=str(row["brand_scope"]),
        channel=str(row["channel"]),
        epoch_id=str(row["epoch_id"]),
        epoch_fingerprint=str(row["epoch_fingerprint"]),
        policy_digest=str(row["policy_digest"]),
        decision_status=str(row["decision_status"]),
        canonical_oe_list=tuple(json.loads(str(row["canonical_oe_list_json"]))),
        cache_hit=bool(row["cache_hit"]),
        degraded_empty_hit=bool(row["degraded_empty_hit"]),
        metrics=json.loads(str(row["metrics_json"])),
        created_at=str(row["created_at"]),
    )


class RewriteVersionJournalEngine:
    """Persists traceable rewrite receipts and reconciles baseline vs canary epochs."""

    def __init__(self, ledger_db: OeLedgerDB) -> None:
        self._db = ledger_db

    def append_receipt(
        self,
        *,
        raw_query: str,
        compiled: CompiledRewriteTree,
    ) -> RewriteJournalReceipt:
        """Persist one rewrite execution receipt in SQLite WAL with deterministic traceability."""
        created_at = _now_utc_iso()
        nonce = uuid.uuid4().hex[:8]
        seed = {
            "query_id": compiled.query_id,
            "epoch_fingerprint": compiled.epoch_fingerprint,
            "policy_digest": compiled.policy_digest,
            "created_at": created_at,
            "nonce": nonce,
        }
        receipt_id = f"RCP-{compute_canonical_digest(seed, length=14).upper()}"
        metrics_dict = compiled.metrics.to_dict()
        receipt_payload = {
            "receipt_id": receipt_id,
            "raw_query": raw_query,
            "compiled_tree": compiled.to_dict(),
            "created_at": created_at,
        }

        with self._db.transaction(immediate=True) as conn:
            conn.execute(
                """
                INSERT INTO rewrite_journal (
                    receipt_id, query_id, raw_query, normalized_query,
                    brand_scope, channel, epoch_id, epoch_fingerprint,
                    policy_digest, decision_status, canonical_oe_list_json,
                    cache_hit, degraded_empty_hit, metrics_json, receipt_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    receipt_id,
                    compiled.query_id,
                    raw_query,
                    compiled.normalized_query,
                    compiled.brand_scope,
                    compiled.channel,
                    compiled.epoch_id,
                    compiled.epoch_fingerprint,
                    compiled.policy_digest,
                    compiled.decision_status,
                    json.dumps(list(compiled.canonical_oe_list), ensure_ascii=False),
                    1 if compiled.cache.cache_hit else 0,
                    1 if compiled.metrics.empty_hit_degraded else 0,
                    json.dumps(metrics_dict, ensure_ascii=False, sort_keys=True),
                    json.dumps(receipt_payload, ensure_ascii=False, sort_keys=True),
                    created_at,
                ),
            )
            row = conn.execute(
                "SELECT * FROM rewrite_journal WHERE receipt_id = ?",
                (receipt_id,),
            ).fetchone()
            return _row_to_receipt(row)

    def fetch_receipt(self, receipt_id: str) -> RewriteJournalReceipt | None:
        with self._db.readonly() as conn:
            row = conn.execute(
                "SELECT * FROM rewrite_journal WHERE receipt_id = ?",
                (receipt_id,),
            ).fetchone()
        return _row_to_receipt(row) if row is not None else None

    def replay_receipts(
        self,
        *,
        epoch_id: str | None = None,
        query_id: str | None = None,
        limit: int = 100,
    ) -> list[RewriteJournalReceipt]:
        clauses: list[str] = []
        params: list[Any] = []
        if epoch_id:
            clauses.append("epoch_id = ?")
            params.append(epoch_id)
        if query_id:
            clauses.append("query_id = ?")
            params.append(query_id)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, int(limit)))
        with self._db.readonly() as conn:
            rows = conn.execute(
                f"SELECT * FROM rewrite_journal {where_sql} ORDER BY rowid ASC LIMIT ?",
                params,
            ).fetchall()
        return [_row_to_receipt(row) for row in rows]

    def reconcile_epochs(
        self,
        baseline_epoch_id: str,
        canary_epoch_id: str,
    ) -> EpochReconciliationReport:
        """Compare latest receipts for shared query_ids across baseline and canary epochs."""
        base_rows = self.replay_receipts(epoch_id=baseline_epoch_id, limit=5000)
        canary_rows = self.replay_receipts(epoch_id=canary_epoch_id, limit=5000)

        latest_base: dict[str, RewriteJournalReceipt] = {r.query_id: r for r in base_rows}
        latest_canary: dict[str, RewriteJournalReceipt] = {r.query_id: r for r in canary_rows}
        shared_ids = sorted(set(latest_base.keys()) & set(latest_canary.keys()))

        diffs: list[EpochReconciliationDiff] = []
        base_recalls: list[float] = []
        canary_recalls: list[float] = []
        changed_count = 0

        for qid in shared_ids:
            b_rec = latest_base[qid]
            c_rec = latest_canary[qid]
            b_recall = float(b_rec.metrics.get("recall_at_k", 0.0))
            c_recall = float(c_rec.metrics.get("recall_at_k", 0.0))
            base_recalls.append(b_recall)
            canary_recalls.append(c_recall)
            oe_changed = b_rec.canonical_oe_list != c_rec.canonical_oe_list
            if oe_changed:
                changed_count += 1
            diffs.append(
                EpochReconciliationDiff(
                    query_id=qid,
                    baseline_status=b_rec.decision_status,
                    canary_status=c_rec.decision_status,
                    baseline_oe_list=b_rec.canonical_oe_list,
                    canary_oe_list=c_rec.canonical_oe_list,
                    oe_changed=oe_changed,
                    recall_delta=round(c_recall - b_recall, 4),
                )
            )

        avg_base = round(sum(base_recalls) / len(base_recalls), 4) if base_recalls else 0.0
        avg_canary = round(sum(canary_recalls) / len(canary_recalls), 4) if canary_recalls else 0.0
        avg_delta = round(avg_canary - avg_base, 4)

        return EpochReconciliationReport(
            baseline_epoch_id=baseline_epoch_id,
            canary_epoch_id=canary_epoch_id,
            shared_query_count=len(shared_ids),
            changed_oe_count=changed_count,
            avg_baseline_recall=avg_base,
            avg_canary_recall=avg_canary,
            avg_recall_delta=avg_delta,
            diffs=tuple(diffs),
        )

    def summarize_epoch_health(self, epoch_id: str | None = None) -> dict[str, Any]:
        receipts = self.replay_receipts(epoch_id=epoch_id, limit=5000)
        total = len(receipts)
        if total == 0:
            return {
                "epoch_filter": epoch_id,
                "receipt_count": 0,
                "cache_hit_rate": 0.0,
                "degraded_empty_rate": 0.0,
                "status_breakdown": {},
                "avg_recall_at_k": 0.0,
            }
        cache_hits = sum(1 for r in receipts if r.cache_hit)
        degraded = sum(1 for r in receipts if r.degraded_empty_hit)
        status_counts: dict[str, int] = {}
        recalls: list[float] = []
        for rec in receipts:
            status_counts[rec.decision_status] = status_counts.get(rec.decision_status, 0) + 1
            recalls.append(float(rec.metrics.get("recall_at_k", 0.0)))
        return {
            "epoch_filter": epoch_id,
            "receipt_count": total,
            "cache_hit_rate": round(cache_hits / total, 4),
            "degraded_empty_rate": round(degraded / total, 4),
            "status_breakdown": dict(sorted(status_counts.items())),
            "avg_recall_at_k": round(sum(recalls) / total, 4),
        }

    def export_audit_bundle(
        self,
        output_path: str | Path,
        *,
        epoch_id: str | None = None,
    ) -> JournalExportResult:
        """Atomically export journal receipts and summary metrics to JSON."""
        receipts = self.replay_receipts(epoch_id=epoch_id, limit=5000)
        summary = self.summarize_epoch_health(epoch_id=epoch_id)
        bundle = {
            "exported_at": _now_utc_iso(),
            "epoch_filter": epoch_id,
            "ledger_tables": self._db.table_counts(),
            "summary": summary,
            "receipts": [rec.to_dict() for rec in receipts],
        }
        digest = compute_canonical_digest(bundle, length=16)
        bundle["bundle_digest"] = digest
        written = atomic_write_json(output_path, bundle)
        return JournalExportResult(
            export_path=str(written),
            receipt_count=len(receipts),
            bundle_digest=digest,
            epoch_filter=epoch_id,
        )
