"""Unit tests for M7: rewrite_version_journal (SQLite WAL persistence, reconciliation, atomic JSON export)."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from auto_oe_rewriter.core import LedgerConfig, OeLedgerDB
from auto_oe_rewriter.recall_query_compiler import (
    CacheTelemetry,
    CompiledRewriteTree,
    RecallMetricSnapshot,
    RewriteClause,
)
from auto_oe_rewriter.rewrite_version_journal import RewriteVersionJournalService
from auto_oe_rewriter.store_rollout_router import RouteDecision, StoreRoute


def _fake_compiled(
    *,
    query_id: str,
    epoch_id: str,
    epoch_fp: str,
    canonical_oes: tuple[str, ...],
    recall: float = 1.0,
    cache_hit: bool = False,
    empty_hit: bool = False,
    status: str = "QUALIFIED",
) -> CompiledRewriteTree:
    return CompiledRewriteTree(
        query_id=query_id,
        normalized_query=f"NORM {query_id}",
        brand_scope="VAG",
        channel="garage_b2b",
        epoch_id=epoch_id,
        epoch_fingerprint=epoch_fp,
        policy_digest="pol-test-01",
        decision_status=status,
        canonical_oe_list=canonical_oes,
        should_clauses=(RewriteClause("SHOULD", "oe_code", canonical_oes[0], 0.9),) if canonical_oes else (),
        must_not_clauses=(),
        filter_tags={"epoch_id": epoch_id},
        metrics=RecallMetricSnapshot(
            top_k=5,
            retrieved_count=len(canonical_oes),
            relevant_count=1 if not empty_hit else 0,
            hit_count=1 if recall > 0 else 0,
            recall_at_k=recall,
            precision_at_k=recall,
            mrr=recall,
            ndcg_at_k=recall,
            empty_hit_degraded=empty_hit,
        ),
        cache=CacheTelemetry(
            cache_hit=cache_hit,
            cache_key=f"VAG:{epoch_fp}:{query_id}",
            active_entries=1,
            total_hits=1 if cache_hit else 0,
            total_misses=0 if cache_hit else 1,
            stale_evictions=0,
        ),
    )


class TestRewriteVersionJournal(unittest.TestCase):
    """Verify receipt persistence, replay, baseline-vs-canary reconciliation, and atomic JSON exports."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory(prefix="test_journal_")
        self.db_path = Path(self._tmpdir.name) / "journal.sqlite3"
        self.db = OeLedgerDB(LedgerConfig(db_path=str(self.db_path)))
        self.journal = RewriteVersionJournalService(self.db)

    def tearDown(self) -> None:
        self.db.close()
        self._tmpdir.cleanup()

    def test_record_and_fetch_receipt_by_id(self) -> None:
        compiled = _fake_compiled(
            query_id="Q-001",
            epoch_id="EP-V1",
            epoch_fp="fp-v1",
            canonical_oes=("06J115403Q",),
        )
        receipt = self.journal.record(raw_query="大众 帕萨特 06H-115-561B", compiled=compiled)
        self.assertTrue(receipt.receipt_id.startswith("RCP-"))
        fetched = self.journal.get_receipt(receipt.receipt_id)
        self.assertIsNotNone(fetched)
        assert fetched is not None
        self.assertEqual(fetched.epoch_fingerprint, "fp-v1")
        self.assertEqual(fetched.canonical_oe_list, ("06J115403Q",))

    def test_replay_filters_by_epoch_and_query_id(self) -> None:
        self.journal.record(
            raw_query="Q1 v1",
            compiled=_fake_compiled(query_id="Q-1", epoch_id="EP-V1", epoch_fp="fp1", canonical_oes=("OE1",)),
        )
        self.journal.record(
            raw_query="Q2 v1",
            compiled=_fake_compiled(query_id="Q-2", epoch_id="EP-V1", epoch_fp="fp1", canonical_oes=("OE2",)),
        )
        self.journal.record(
            raw_query="Q1 v2",
            compiled=_fake_compiled(query_id="Q-1", epoch_id="EP-V2", epoch_fp="fp2", canonical_oes=("OE1_NEW",)),
        )
        v1_rows = self.journal.replay(epoch_id="EP-V1")
        q1_rows = self.journal.replay(query_id="Q-1")
        self.assertEqual(len(v1_rows), 2)
        self.assertEqual(len(q1_rows), 2)

    def test_reconcile_baseline_vs_canary_detects_oe_changes_and_recall_delta(self) -> None:
        self.journal.record(
            raw_query="帕萨特机滤",
            compiled=_fake_compiled(
                query_id="Q-100",
                epoch_id="EP-BASE",
                epoch_fp="fp-b",
                canonical_oes=("06J115403Q",),
                recall=0.5,
            ),
        )
        self.journal.record(
            raw_query="帕萨特机滤",
            compiled=_fake_compiled(
                query_id="Q-100",
                epoch_id="EP-CANARY",
                epoch_fp="fp-c",
                canonical_oes=("06J115403T",),
                recall=1.0,
            ),
        )
        report = self.journal.reconcile("EP-BASE", "EP-CANARY")
        self.assertEqual(report.shared_query_count, 1)
        self.assertEqual(report.changed_oe_count, 1)
        self.assertEqual(report.avg_recall_delta, 0.5)
        self.assertTrue(report.diffs[0].oe_changed)

    def test_reconcile_with_no_shared_queries_is_safe(self) -> None:
        self.journal.record(
            raw_query="A",
            compiled=_fake_compiled(query_id="Q-A", epoch_id="EP-1", epoch_fp="fp1", canonical_oes=("OE-A",)),
        )
        report = self.journal.reconcile("EP-1", "EP-MISSING")
        self.assertEqual(report.shared_query_count, 0)
        self.assertEqual(report.avg_recall_delta, 0.0)

    def _route(self, decision: RouteDecision) -> StoreRoute:
        return StoreRoute(
            store_id="SH-0001",
            brand_scope="VAG",
            channel="garage_b2b",
            bucket=12 if decision == RouteDecision.CANARY else 77,
            canary_rollout_percent=30,
            decision=decision,
            baseline_epoch_id="EP-BASE",
            canary_epoch_id="EP-CANARY",
            selected_epoch_id="EP-CANARY" if decision == RouteDecision.CANARY else "EP-BASE",
            routing_salt="rollout|VAG|garage_b2b|EP-CANARY",
        )

    def test_receipt_freezes_store_route_evidence(self) -> None:
        compiled = _fake_compiled(
            query_id="Q-R1", epoch_id="EP-CANARY", epoch_fp="fp-c", canonical_oes=("OE-NEW",)
        )
        receipt = self.journal.record(
            raw_query="帕萨特机滤", compiled=compiled, route=self._route(RouteDecision.CANARY)
        )
        self.assertEqual(receipt.store_id, "SH-0001")
        self.assertEqual(receipt.route_decision, "CANARY")
        self.assertEqual(receipt.route_bucket, 12)
        self.assertEqual(receipt.rollout_percent_at_route, 30)
        # Replay surfaces the routing columns for audit.
        replayed = self.journal.replay(epoch_id="EP-CANARY")[0]
        self.assertEqual(replayed["route_decision"], "CANARY")
        self.assertEqual(replayed["store_id"], "SH-0001")
        self.assertEqual(replayed["epoch_id"], "EP-CANARY")

    def test_trap58_single_side_queries_are_coverage_gaps_not_zero_diff(self) -> None:
        # Q-SHARED runs on both epochs; Q-GAP only on canary.
        self.journal.record(
            raw_query="shared term",
            compiled=_fake_compiled(
                query_id="Q-SHARED", epoch_id="EP-BASE", epoch_fp="fp-b", canonical_oes=("OE-1",), recall=0.5
            ),
            route=self._route(RouteDecision.BASELINE),
        )
        self.journal.record(
            raw_query="shared term",
            compiled=_fake_compiled(
                query_id="Q-SHARED", epoch_id="EP-CANARY", epoch_fp="fp-c", canonical_oes=("OE-2",), recall=1.0
            ),
            route=self._route(RouteDecision.CANARY),
        )
        self.journal.record(
            raw_query="canary only term",
            compiled=_fake_compiled(
                query_id="Q-GAP", epoch_id="EP-CANARY", epoch_fp="fp-c", canonical_oes=("OE-9",), recall=1.0
            ),
            route=self._route(RouteDecision.CANARY),
        )

        report = self.journal.reconcile("EP-BASE", "EP-CANARY", min_dual_coverage_rate=0.8)
        # Only the dual-run normalized query enters the diff ledger.
        self.assertEqual(report.shared_query_count, 1)
        self.assertEqual(report.changed_oe_count, 1)
        coverage = report.coverage
        self.assertEqual(coverage.total_observed_queries, 2)
        self.assertEqual(coverage.comparable_query_count, 1)
        self.assertEqual(coverage.canary_only_count, 1)
        self.assertEqual(coverage.baseline_only_count, 0)
        self.assertEqual(coverage.dual_coverage_rate, 0.5)
        self.assertFalse(coverage.coverage_sufficient)
        self.assertTrue(coverage.notice.startswith("COVERAGE_INSUFFICIENT"))
        gap = coverage.uncovered_queries[0]
        self.assertEqual(gap.present_side, "CANARY")
        self.assertEqual(gap.missing_epoch_id, "EP-BASE")
        self.assertEqual(gap.normalized_query, "NORM Q-GAP")

    def test_coverage_sufficient_when_dual_rate_meets_threshold(self) -> None:
        for qid in ("Q-1", "Q-2", "Q-3", "Q-4", "Q-5"):
            self.journal.record(
                raw_query=qid,
                compiled=_fake_compiled(query_id=qid, epoch_id="EP-BASE", epoch_fp="fp-b", canonical_oes=("OE-1",)),
            )
            self.journal.record(
                raw_query=qid,
                compiled=_fake_compiled(query_id=qid, epoch_id="EP-CANARY", epoch_fp="fp-c", canonical_oes=("OE-1",)),
            )
        report = self.journal.reconcile("EP-BASE", "EP-CANARY", min_dual_coverage_rate=0.8)
        self.assertEqual(report.coverage.dual_coverage_rate, 1.0)
        self.assertTrue(report.coverage.coverage_sufficient)
        self.assertEqual(report.coverage.uncovered_queries, ())
        self.assertEqual(report.changed_oe_count, 0)

    def test_health_summary_computes_cache_and_degraded_rates(self) -> None:
        self.journal.record(
            raw_query="hit",
            compiled=_fake_compiled(
                query_id="Q-H1",
                epoch_id="EP-H",
                epoch_fp="fp-h",
                canonical_oes=("OE-1",),
                recall=1.0,
                cache_hit=True,
                empty_hit=False,
            ),
        )
        self.journal.record(
            raw_query="empty",
            compiled=_fake_compiled(
                query_id="Q-H2",
                epoch_id="EP-H",
                epoch_fp="fp-h",
                canonical_oes=(),
                recall=0.0,
                cache_hit=False,
                empty_hit=True,
                status="ABSTAIN_OOD",
            ),
        )
        summary = self.journal.health_summary(epoch_id="EP-H")
        self.assertEqual(summary["receipt_count"], 2)
        self.assertEqual(summary["cache_hit_rate"], 0.5)
        self.assertEqual(summary["degraded_empty_rate"], 0.5)
        self.assertEqual(summary["status_breakdown"]["ABSTAIN_OOD"], 1)

    def test_atomic_json_audit_bundle_export_and_digest(self) -> None:
        self.journal.record(
            raw_query="export-case",
            compiled=_fake_compiled(query_id="Q-EXP", epoch_id="EP-EXP", epoch_fp="fp-exp", canonical_oes=("OE-9",)),
        )
        out_path = Path(self._tmpdir.name) / "exports" / "audit_bundle.json"
        meta = self.journal.export_json(out_path, epoch_id="EP-EXP")
        self.assertEqual(meta.receipt_count, 1)
        self.assertTrue(out_path.is_file())
        loaded = json.loads(out_path.read_text(encoding="utf-8"))
        self.assertEqual(loaded["bundle_digest"], meta.bundle_digest)
        self.assertEqual(len(loaded["receipts"]), 1)

    def test_ledger_overview_reports_wal_and_table_counts(self) -> None:
        overview = self.journal.ledger_overview()
        self.assertEqual(overview["journal_mode"], "wal")
        self.assertIn("rewrite_journal", overview["table_counts"])
        self.assertIsNone(self.journal.get_receipt("RCP-NONEXISTENT"))


if __name__ == "__main__":
    unittest.main()
