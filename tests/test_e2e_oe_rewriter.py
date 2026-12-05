"""End-to-end integration tests covering full M1..M8 pipeline, CLI commands, and HTTP dispatch."""

from __future__ import annotations

import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from auto_oe_rewriter.api import OeRewriterApp
from auto_oe_rewriter.cli import (
    SAMPLE_DATA_DIR,
    main as cli_main,
    run_degraded_scenario,
    run_demo_scenario,
    run_rollout_scenario,
)


class TestE2eOeRewriter(unittest.TestCase):
    """Verify full cross-module state propagation, CLI entrypoints, and HTTP API dispatch."""

    def test_e2e_demo_pipeline_canary_overlap_and_cache_invalidation(self) -> None:
        result = run_demo_scenario()
        self.assertEqual(result["mode"], "demo")
        self.assertTrue(result["overlap_conflict_guard"]["blocked"])
        self.assertEqual(
            [c["conflicting_epoch_id"] for c in result["overlap_conflict_guard"]["conflicts"]],
            ["EPOCH-VAG-2026Q1", "EPOCH-VAG-2026Q3-CANARY"],
        )
        # Repeat query on v1 hits cache; switching to v2 canary misses and evicts stale v1 entries.
        self.assertTrue(any(item["repeat_cache_hit"] for item in result["baseline_rewrites"]))
        self.assertTrue(all(not item["cache_hit_after_epoch_switch"] for item in result["canary_rewrites"]))
        self.assertGreaterEqual(result["cache_stats"]["stale_evictions"], 1)
        # Canonical OE updates from 06J115403Q (v1) to 06J115403T (v2 canary) in reconciliation diff.
        self.assertGreaterEqual(result["reconciliation"]["changed_oe_count"], 1)

    def test_e2e_degraded_pipeline_all_fault_modes_handled(self) -> None:
        result = run_degraded_scenario()
        self.assertEqual(result["mode"], "degraded")
        by_tag = {item["fault_tag"]: item for item in result["cases"]}

        # Fullwidth + emoji + ZWSP offsets stay verified and still resolve OE code.
        self.assertTrue(by_tag["fullwidth_emoji_zwsp_offset"]["offsets_verified"])
        self.assertIn("06J115403Q", by_tag["fullwidth_emoji_zwsp_offset"]["canonical_oe_list"])

        # OOD non-automotive query abstains cleanly.
        self.assertEqual(by_tag["ood_unknown_vehicle"]["decision_status"], "ABSTAIN_OOD")
        self.assertEqual(by_tag["ood_unknown_vehicle"]["canonical_oe_list"], [])

        # Empty catalog hit returns safe finite degraded metrics.
        self.assertTrue(by_tag["empty_catalog_hit"]["metrics"]["empty_hit_degraded"])
        self.assertEqual(by_tag["empty_catalog_hit"]["metrics"]["recall_at_k"], 0.0)

        # Extreme logits clamped cleanly.
        self.assertTrue(by_tag["extreme_logits_and_duplicate_term"]["extreme_logits_clamped"])

        # Blank/punctuation-only query abstains safely.
        self.assertEqual(by_tag["blank_punctuation_only"]["decision_status"], "ABSTAIN_EMPTY")

    def test_e2e_rollout_store_routing_monotonic_ramp_and_coverage_gaps(self) -> None:
        result = run_rollout_scenario(store_count=40)
        self.assertEqual(result["mode"], "rollout")
        # Deterministic 30% band: stores partition into exactly one version each.
        self.assertEqual(
            result["store_preview_30pct"]["canary_store_count"]
            + result["store_preview_30pct"]["baseline_store_count"],
            40,
        )
        # Ramp 30 -> 60 holds every previously canary store on the new version.
        self.assertTrue(result["monotonic_hold_after_ramp"])
        self.assertTrue(result["downward_ramp_guard"]["blocked"])
        # Repeated and concurrent queries from one store hit one single epoch.
        self.assertTrue(result["single_version_repeat"]["stable"])
        self.assertTrue(result["concurrent_single_version"])
        self.assertEqual(len(result["concurrent_query_epochs"]), 1)
        # Each routed receipt carries explicit BASELINE/CANARY version evidence.
        decisions = {item["decision"] for item in result["routed_receipts"]}
        self.assertEqual(decisions, {"BASELINE", "CANARY"})
        # Reconciliation only counts dual-run queries; the canary-only query is a flagged gap.
        coverage = result["reconciliation"]["coverage"]
        self.assertGreaterEqual(coverage["comparable_query_count"], 1)
        self.assertEqual(coverage["canary_only_count"], 1)
        self.assertFalse(coverage["coverage_sufficient"])
        self.assertGreaterEqual(result["reconciliation"]["changed_oe_count"], 1)

    def test_http_rollout_preview_rewrite_and_reconcile_coverage(self) -> None:
        with tempfile.TemporaryDirectory(prefix="api_rollout_") as tmpdir:
            app = OeRewriterApp(db_path=Path(tmpdir) / "rollout.sqlite3")
            try:
                v1 = json.loads((SAMPLE_DATA_DIR / "oe_lexicon_v1_baseline.json").read_text(encoding="utf-8"))
                co = json.loads(
                    (SAMPLE_DATA_DIR / "oe_lexicon_v2_coexist_canary.json").read_text(encoding="utf-8")
                )
                self.assertEqual(app.dispatch("POST", "/api/epochs/publish", v1)[0], 201)
                self.assertEqual(app.dispatch("POST", "/api/epochs/publish", co)[0], 201)

                stores = [f"SH-{idx:04d}" for idx in range(1, 21)]
                s_prev, b_prev = app.dispatch(
                    "POST",
                    "/api/rollout/preview",
                    {"store_ids": stores, "brand_scope": "VAG"},
                )
                self.assertEqual(s_prev, 200)
                self.assertEqual(len(b_prev["routes"]), 20)
                canary_store = next(r["store_id"] for r in b_prev["routes"] if r["decision"] == "CANARY")
                baseline_store = next(r["store_id"] for r in b_prev["routes"] if r["decision"] == "BASELINE")

                query = "大众 帕萨特 2020款 EA888 06H-115-561B 机滤"
                s_c, b_c = app.dispatch(
                    "POST",
                    "/api/rewrite",
                    {"query_id": "Q-HTTP-C", "raw_query": query, "brand_scope": "VAG", "store_id": canary_store},
                )
                s_b, b_b = app.dispatch(
                    "POST",
                    "/api/rewrite",
                    {"query_id": "Q-HTTP-B", "raw_query": query, "brand_scope": "VAG", "store_id": baseline_store},
                )
                self.assertEqual(s_c, 200)
                self.assertEqual(s_b, 200)
                self.assertEqual(b_c["route"]["decision"], "CANARY")
                self.assertEqual(b_b["route"]["decision"], "BASELINE")
                self.assertNotEqual(b_c["epoch"]["epoch_id"], b_b["epoch"]["epoch_id"])

                # Missing store_id while a pair is live is rejected rather than silently defaulting.
                s_bad, b_bad = app.dispatch(
                    "POST", "/api/rewrite", {"query_id": "Q-HTTP-X", "raw_query": query, "brand_scope": "VAG"}
                )
                self.assertEqual(s_bad, 409)
                self.assertIn("store_id", b_bad["error"])

                s_rec, b_rec = app.dispatch(
                    "POST",
                    "/api/journal/reconcile",
                    {
                        "baseline_epoch_id": "EPOCH-VAG-2026Q1",
                        "canary_epoch_id": "EPOCH-VAG-2026Q2-COEXIST",
                        "min_dual_coverage_rate": 0.5,
                    },
                )
                self.assertEqual(s_rec, 200)
                recon = b_rec["reconciliation"]
                self.assertEqual(recon["coverage"]["comparable_query_count"], 1)
                self.assertEqual(recon["coverage"]["coverage_sufficient"], True)

                # Downward ramp is a 400 with monotonicity explanation.
                s_prom, b_prom = app.dispatch(
                    "POST",
                    "/api/epochs/promote",
                    {"epoch_id": "EPOCH-VAG-2026Q2-COEXIST", "rollout_percent": 10},
                )
                self.assertEqual(s_prom, 400)
                self.assertIn("monotonicity", b_prom["error"].lower())
            finally:
                app.close()

    def test_cli_rollout_demo_emits_valid_json(self) -> None:
        buf = io.StringIO()
        with patch("sys.stdout", buf):
            code = cli_main(["rollout-demo"])
        self.assertEqual(code, 0)
        parsed = json.loads(buf.getvalue())
        self.assertEqual(parsed["mode"], "rollout")
        self.assertIn("coverage", parsed["reconciliation"])

    def test_cli_demo_and_degraded_emit_valid_json(self) -> None:
        for subcmd in ("demo", "degraded"):
            buf = io.StringIO()
            with patch("sys.stdout", buf):
                code = cli_main([subcmd])
            self.assertEqual(code, 0)
            parsed = json.loads(buf.getvalue())
            self.assertEqual(parsed["mode"], subcmd)

    def test_cli_publish_rewrite_inspect_persisted_sqlite_wal(self) -> None:
        with tempfile.TemporaryDirectory(prefix="cli_wal_") as tmpdir:
            db_file = str(Path(tmpdir) / "cli.sqlite3")
            export_file = str(Path(tmpdir) / "audit.json")

            buf1 = io.StringIO()
            with patch("sys.stdout", buf1):
                rc1 = cli_main(
                    ["--db", db_file, "publish", "--file", str(SAMPLE_DATA_DIR / "oe_lexicon_v1_baseline.json")]
                )
            self.assertEqual(rc1, 0)
            self.assertTrue(json.loads(buf1.getvalue())["ok"])

            buf2 = io.StringIO()
            with patch("sys.stdout", buf2):
                rc2 = cli_main(
                    [
                        "--db",
                        db_file,
                        "rewrite",
                        "--query",
                        "大众 帕萨特 2019款 EA888 06H-115-561B 机滤",
                        "--as-of",
                        "2026-04-10T00:00:00Z",
                    ]
                )
            self.assertEqual(rc2, 0)
            rw_data = json.loads(buf2.getvalue())
            self.assertIn("06J115403Q", rw_data["compiled_tree"]["canonical_oe_list"])

            buf3 = io.StringIO()
            with patch("sys.stdout", buf3):
                rc3 = cli_main(["--db", db_file, "inspect", "--export-json", export_file])
            self.assertEqual(rc3, 0)
            ins_data = json.loads(buf3.getvalue())
            self.assertEqual(ins_data["ledger"]["journal_mode"], "wal")
            self.assertTrue(Path(export_file).is_file())

    def test_http_dispatch_healthz_routes_publish_conflict_rewrite_rollback(self) -> None:
        with tempfile.TemporaryDirectory(prefix="api_wal_") as tmpdir:
            app = OeRewriterApp(db_path=Path(tmpdir) / "api.sqlite3")
            try:
                s_health, b_health = app.dispatch("GET", "/healthz")
                self.assertEqual(s_health, 200)
                self.assertEqual(b_health["status"], "ok")
                self.assertEqual(b_health["journal_mode"], "wal")

                s_routes, b_routes = app.dispatch("GET", "/routes")
                self.assertEqual(s_routes, 200)
                self.assertGreaterEqual(len(b_routes["routes"]), 6)

                v1 = json.loads((SAMPLE_DATA_DIR / "oe_lexicon_v1_baseline.json").read_text(encoding="utf-8"))
                v2 = json.loads((SAMPLE_DATA_DIR / "oe_lexicon_v2_canary.json").read_text(encoding="utf-8"))
                conflict = json.loads((SAMPLE_DATA_DIR / "oe_lexicon_overlap_conflict.json").read_text(encoding="utf-8"))

                s_p1, _ = app.dispatch("POST", "/api/epochs/publish", v1)
                self.assertEqual(s_p1, 201)
                s_p2, _ = app.dispatch("POST", "/api/epochs/publish", v2)
                self.assertEqual(s_p2, 201)
                s_pc, b_pc = app.dispatch("POST", "/api/epochs/publish", conflict)
                self.assertEqual(s_pc, 409)
                self.assertEqual(b_pc["error"], "EPOCH_WINDOW_OVERLAP")

                s_rw1, b_rw1 = app.dispatch(
                    "POST",
                    "/api/rewrite",
                    {
                        "query_id": "API-Q1",
                        "raw_query": "大众 帕萨特 2020款 EA888 06H-115-561B 机滤",
                        "brand_scope": "VAG",
                        "as_of": "2026-04-01T00:00:00Z",
                        "relevant_oe_codes": ["06J115403Q"],
                    },
                )
                self.assertEqual(s_rw1, 200)
                self.assertIn("06J115403Q", b_rw1["compiled_tree"]["canonical_oe_list"])

                s_rw2, b_rw2 = app.dispatch(
                    "POST",
                    "/api/rewrite",
                    {
                        "query_id": "API-Q1",
                        "raw_query": "大众 帕萨特 2020款 EA888 06H-115-561B 机滤",
                        "brand_scope": "VAG",
                        "as_of": "2026-08-01T00:00:00Z",
                        "relevant_oe_codes": ["06J115403T"],
                    },
                )
                self.assertEqual(s_rw2, 200)
                self.assertIn("06J115403T", b_rw2["compiled_tree"]["canonical_oe_list"])

                s_rec, b_rec = app.dispatch(
                    "POST",
                    "/api/journal/reconcile",
                    {
                        "baseline_epoch_id": "EPOCH-VAG-2026Q1",
                        "canary_epoch_id": "EPOCH-VAG-2026Q3-CANARY",
                    },
                )
                self.assertEqual(s_rec, 200)
                self.assertEqual(b_rec["reconciliation"]["changed_oe_count"], 1)

                s_rb, b_rb = app.dispatch(
                    "POST",
                    "/api/epochs/rollback",
                    {"epoch_id": "EPOCH-VAG-2026Q3-CANARY", "reason": "e2e_test_rollback"},
                )
                self.assertEqual(s_rb, 200)
                self.assertEqual(b_rb["rolled_back"]["status"], "ROLLED_BACK")

                s_j, b_j = app.dispatch("GET", "/api/journal?limit=10")
                self.assertEqual(s_j, 200)
                self.assertEqual(b_j["summary"]["receipt_count"], 2)
            finally:
                app.close()

    def test_http_dispatch_validation_and_404_errors(self) -> None:
        app = OeRewriterApp(db_path=":memory:")
        try:
            s_404, _ = app.dispatch("GET", "/api/nonexistent")
            self.assertEqual(s_404, 404)
            s_400, _ = app.dispatch("POST", "/api/rewrite", {"query_id": "MISSING_RAW"})
            self.assertEqual(s_400, 400)
            s_400_pub, _ = app.dispatch("POST", "/api/epochs/publish", {"epoch_id": "ONLY_ID"})
            self.assertEqual(s_400_pub, 400)
        finally:
            app.close()


if __name__ == "__main__":
    unittest.main()
