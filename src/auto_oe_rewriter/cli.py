"""CLI entrypoint and end-to-end runtime orchestrator for auto_oe_rewriter."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import Any, Sequence

from auto_oe_rewriter.core import LedgerConfig, OeLedgerDB, load_policy_config
from auto_oe_rewriter.dict_epoch_gate import (
    ActiveLexiconSnapshot,
    DictEpochGateService,
    EpochOverlapError,
    EpochValidationError,
)
from auto_oe_rewriter.fitment_qualifier import FitmentQualifierService
from auto_oe_rewriter.oe_alias_graph import OeAliasGraphService
from auto_oe_rewriter.part_beam_planner import PartBeamPlannerService
from auto_oe_rewriter.recall_query_compiler import RecallQueryCompilerService
from auto_oe_rewriter.rewrite_version_journal import RewriteVersionJournalService
from auto_oe_rewriter.vin_query_lexer import VinQueryLexerService


PROJECT_ROOT = Path(__file__).resolve().parents[2]
SAMPLE_DATA_DIR = PROJECT_ROOT / "sample_data"


class OeRewriterRuntime:
    """End-to-end facade chaining M1..M7 with cross-module epoch fingerprint propagation."""

    def __init__(
        self,
        db_path: str | Path = ":memory:",
        policy_path: str | Path | None = None,
    ) -> None:
        self.policy = load_policy_config(policy_path)
        self.db = OeLedgerDB(LedgerConfig(db_path=str(db_path)))
        self.lexer = VinQueryLexerService.from_policy(self.policy)
        self.epoch_gate = DictEpochGateService(self.db)
        self.qualifier = FitmentQualifierService.from_policy(self.policy)
        self.planner = PartBeamPlannerService.from_policy(self.policy)
        self.compiler = RecallQueryCompilerService.from_policy(self.policy)
        self.journal = RewriteVersionJournalService(self.db)
        self._graph_cache: dict[str, OeAliasGraphService] = {}

    def _alias_graph_for_snapshot(self, snapshot: ActiveLexiconSnapshot) -> OeAliasGraphService:
        graph = self._graph_cache.get(snapshot.epoch_fingerprint)
        if graph is None:
            graph = OeAliasGraphService(snapshot)
            self._graph_cache[snapshot.epoch_fingerprint] = graph
        graph.verify_epoch_fingerprint(snapshot.epoch_fingerprint)
        return graph

    def publish_lexicon(
        self,
        payload: dict[str, Any],
        *,
        activate: bool = True,
        reason: str = "cli_publish",
    ) -> dict[str, Any]:
        record = self.epoch_gate.publish_from_dict(payload, activate=activate, reason=reason)
        evicted = self.compiler.invalidate_scope(record.brand_scope, channel=record.channel)
        return {
            "epoch": record.to_summary_dict(),
            "cache_evicted_entries": evicted,
        }

    def publish_lexicon_file(
        self,
        json_path: str | Path,
        *,
        activate: bool = True,
        reason: str = "file_publish",
    ) -> dict[str, Any]:
        record = self.epoch_gate.publish_from_file(json_path, activate=activate, reason=reason)
        evicted = self.compiler.invalidate_scope(record.brand_scope, channel=record.channel)
        return {
            "epoch": record.to_summary_dict(),
            "cache_evicted_entries": evicted,
        }

    def rollback_lexicon(
        self,
        epoch_id: str,
        *,
        restore_epoch_id: str | None = None,
        reason: str = "canary_rollback",
    ) -> dict[str, Any]:
        outcome = self.epoch_gate.rollback_epoch(
            epoch_id,
            restore_epoch_id=restore_epoch_id,
            reason=reason,
        )
        rolled = outcome["rolled_back"]
        evicted = self.compiler.invalidate_fingerprint(rolled["epoch_fingerprint"])
        outcome["cache_evicted_entries"] = evicted
        return outcome

    def rewrite_query(
        self,
        *,
        query_id: str,
        raw_query: str,
        brand_scope: str = "VAG",
        channel: str = "garage_b2b",
        as_of: str | None = None,
        relevant_oe_codes: Sequence[str] = (),
        extra_raw_logits: Sequence[float] | None = None,
    ) -> dict[str, Any]:
        """Run M1 -> M3 -> M2 -> M4 -> M5 -> M6 -> M7 pipeline and persist receipt."""
        parsed = self.lexer.parse(raw_query)
        snapshot = self.epoch_gate.get_active_snapshot(brand_scope, channel=channel, as_of=as_of)
        alias_graph = self._alias_graph_for_snapshot(snapshot)
        alias_results = alias_graph.resolve_many(
            parsed.oe_codes,
            expected_epoch_fingerprint=snapshot.epoch_fingerprint,
        )
        decision = self.qualifier.evaluate(
            parsed=parsed,
            snapshot=snapshot,
            alias_results=alias_results,
        )
        plan = self.planner.plan_rewrites(
            parsed=parsed,
            alias_results=alias_results,
            decision=decision,
        )
        compiled = self.compiler.compile_tree(
            query_id=query_id,
            normalized_query=parsed.normalized_query,
            snapshot=snapshot,
            decision=decision,
            plan=plan,
            relevant_oe_codes=relevant_oe_codes,
            extra_raw_logits=extra_raw_logits,
        )
        receipt = self.journal.record(raw_query=raw_query, compiled=compiled)
        return {
            "receipt_id": receipt.receipt_id,
            "epoch": snapshot.to_header_dict(),
            "parsed": parsed.to_dict(),
            "alias_resolutions": [res.to_dict() for res in alias_results],
            "qualification": decision.to_dict(),
            "beam_plan": plan.to_dict(),
            "compiled_tree": compiled.to_dict(),
        }

    def close(self) -> None:
        self.db.close()


def _load_sample_json(filename: str) -> dict[str, Any]:
    path = SAMPLE_DATA_DIR / filename
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def run_demo_scenario(db_path: str | None = None) -> dict[str, Any]:
    """Execute end-to-end baseline, canary abutment, overlap rejection, cache invalidation, and reconciliation."""
    cleanup_dir: tempfile.TemporaryDirectory[str] | None = None
    if db_path is None:
        cleanup_dir = tempfile.TemporaryDirectory(prefix="oe_demo_")
        resolved_db = str(Path(cleanup_dir.name) / "demo.sqlite3")
    else:
        resolved_db = db_path

    runtime = OeRewriterRuntime(db_path=resolved_db)
    try:
        v1_pub = runtime.publish_lexicon_file(SAMPLE_DATA_DIR / "oe_lexicon_v1_baseline.json", reason="demo_baseline")
        v2_pub = runtime.publish_lexicon_file(SAMPLE_DATA_DIR / "oe_lexicon_v2_canary.json", reason="demo_canary")

        conflict_blocked: dict[str, Any] = {"blocked": False}
        try:
            runtime.publish_lexicon_file(SAMPLE_DATA_DIR / "oe_lexicon_overlap_conflict.json", reason="demo_conflict")
        except EpochOverlapError as exc:
            conflict_blocked = {"blocked": True, **exc.to_dict()}

        normal_ds = _load_sample_json("garage_queries_normal.json")
        v1_results: list[dict[str, Any]] = []
        v2_results: list[dict[str, Any]] = []
        for item in normal_ds["queries"]:
            if item["brand_scope"] != "VAG":
                continue
            first = runtime.rewrite_query(
                query_id=item["query_id"],
                raw_query=item["raw_query"],
                brand_scope="VAG",
                as_of="2026-04-15T00:00:00Z",
                relevant_oe_codes=item.get("expected_relevant_oe", ()),
            )
            # Repeat once to verify cache hit on identical epoch fingerprint.
            cached = runtime.rewrite_query(
                query_id=item["query_id"],
                raw_query=item["raw_query"],
                brand_scope="VAG",
                as_of="2026-04-15T00:00:00Z",
                relevant_oe_codes=item.get("expected_relevant_oe", ()),
            )
            v1_results.append(
                {
                    "query_id": item["query_id"],
                    "epoch_id": first["epoch"]["epoch_id"],
                    "canonical_oe_list": first["compiled_tree"]["canonical_oe_list"],
                    "first_cache_hit": first["compiled_tree"]["cache"]["cache_hit"],
                    "repeat_cache_hit": cached["compiled_tree"]["cache"]["cache_hit"],
                    "metrics": first["compiled_tree"]["metrics"],
                }
            )

        for item in normal_ds["queries"]:
            if item["brand_scope"] != "VAG":
                continue
            canary_res = runtime.rewrite_query(
                query_id=item["query_id"],
                raw_query=item["raw_query"],
                brand_scope="VAG",
                as_of="2026-08-15T00:00:00Z",
                relevant_oe_codes=item.get("expected_relevant_oe", ()),
            )
            v2_results.append(
                {
                    "query_id": item["query_id"],
                    "epoch_id": canary_res["epoch"]["epoch_id"],
                    "canonical_oe_list": canary_res["compiled_tree"]["canonical_oe_list"],
                    "cache_hit_after_epoch_switch": canary_res["compiled_tree"]["cache"]["cache_hit"],
                    "stale_evictions": canary_res["compiled_tree"]["cache"]["stale_evictions"],
                }
            )

        reconcile = runtime.journal.reconcile("EPOCH-VAG-2026Q1", "EPOCH-VAG-2026Q3-CANARY")
        return {
            "mode": "demo",
            "baseline_publish": v1_pub,
            "canary_publish": v2_pub,
            "overlap_conflict_guard": conflict_blocked,
            "baseline_rewrites": v1_results,
            "canary_rewrites": v2_results,
            "reconciliation": reconcile.to_dict(),
            "cache_stats": runtime.compiler.cache_stats(),
            "ledger": runtime.journal.ledger_overview(),
        }
    finally:
        runtime.close()
        if cleanup_dir is not None:
            cleanup_dir.cleanup()


def run_degraded_scenario(db_path: str | None = None) -> dict[str, Any]:
    """Execute degraded queries testing offset preservation, OOD abstention, empty hits, and extreme logits."""
    cleanup_dir: tempfile.TemporaryDirectory[str] | None = None
    if db_path is None:
        cleanup_dir = tempfile.TemporaryDirectory(prefix="oe_degraded_")
        resolved_db = str(Path(cleanup_dir.name) / "degraded.sqlite3")
    else:
        resolved_db = db_path

    runtime = OeRewriterRuntime(db_path=resolved_db)
    try:
        runtime.publish_lexicon_file(SAMPLE_DATA_DIR / "oe_lexicon_v1_baseline.json", reason="degraded_baseline")
        degraded_ds = _load_sample_json("garage_queries_degraded.json")
        outcomes: list[dict[str, Any]] = []
        for item in degraded_ds["queries"]:
            res = runtime.rewrite_query(
                query_id=item["query_id"],
                raw_query=item["raw_query"],
                brand_scope=item.get("brand_scope", "VAG"),
                as_of="2026-04-15T00:00:00Z",
                relevant_oe_codes=item.get("expected_relevant_oe", ()),
                extra_raw_logits=item.get("extreme_raw_logits"),
            )
            outcomes.append(
                {
                    "query_id": item["query_id"],
                    "fault_tag": item.get("fault_tag", ""),
                    "offsets_verified": res["parsed"]["offsets_verified"],
                    "dropped_noise_chars": res["parsed"]["dropped_noise_chars"],
                    "decision_status": res["qualification"]["status"],
                    "ood_score": res["qualification"]["ood_score"],
                    "calibrated_confidence": res["qualification"]["calibrated_confidence"],
                    "abstain_reason": res["qualification"]["abstain_reason"],
                    "canonical_oe_list": res["compiled_tree"]["canonical_oe_list"],
                    "extreme_logits_clamped": res["compiled_tree"]["extreme_logits_clamped"],
                    "metrics": res["compiled_tree"]["metrics"],
                }
            )
        return {
            "mode": "degraded",
            "case_count": len(outcomes),
            "cases": outcomes,
            "ledger": runtime.journal.ledger_overview(),
        }
    finally:
        runtime.close()
        if cleanup_dir is not None:
            cleanup_dir.cleanup()


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="auto_oe_rewriter",
        description="Automotive OE part-number synonym rewriter and lexicon canary governance CLI",
    )
    parser.add_argument(
        "--db",
        default=os.environ.get("OE_REWRITER_DB", "./data/oe_rewriter.sqlite3"),
        help="Path to SQLite WAL ledger file",
    )
    parser.add_argument(
        "--policy",
        default=None,
        help="Optional path to oe_rewrite_policy.json",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("demo", help="Run baseline + canary + overlap guard + reconciliation demo")
    sub.add_parser("degraded", help="Run dirty/OOD/empty-hit/extreme-logit fault scenarios")

    p_pub = sub.add_parser("publish", help="Publish a lexicon epoch JSON file into SQLite WAL")
    p_pub.add_argument("--file", required=True, help="Path to lexicon JSON payload")
    p_pub.add_argument("--staged", action="store_true", help="Stage without activating")

    p_rw = sub.add_parser("rewrite", help="Rewrite one garage query against the active epoch")
    p_rw.add_argument("--query", required=True, help="Raw repair-shop search query")
    p_rw.add_argument("--query-id", default="CLI-Q-001", help="Query identifier")
    p_rw.add_argument("--brand-scope", default="VAG", help="Brand scope (e.g. VAG)")
    p_rw.add_argument("--as-of", default=None, help="Optional UTC ISO-8601 evaluation timestamp")

    p_ins = sub.add_parser("inspect", help="Inspect epochs, transitions, and journal health")
    p_ins.add_argument("--brand-scope", default=None, help="Filter by brand scope")
    p_ins.add_argument("--export-json", default=None, help="Optional path to write atomic audit JSON")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.command == "demo":
        payload = run_demo_scenario()
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if args.command == "degraded":
        payload = run_degraded_scenario()
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    runtime = OeRewriterRuntime(db_path=args.db, policy_path=args.policy)
    try:
        if args.command == "publish":
            try:
                res = runtime.publish_lexicon_file(args.file, activate=not args.staged)
                print(json.dumps({"ok": True, **res}, ensure_ascii=False, indent=2))
                return 0
            except (EpochOverlapError, EpochValidationError) as exc:
                err_body = exc.to_dict() if isinstance(exc, EpochOverlapError) else {"error": str(exc)}
                print(json.dumps({"ok": False, **err_body}, ensure_ascii=False, indent=2))
                return 2

        if args.command == "rewrite":
            try:
                res = runtime.rewrite_query(
                    query_id=args.query_id,
                    raw_query=args.query,
                    brand_scope=args.brand_scope,
                    as_of=args.as_of,
                )
                print(json.dumps({"ok": True, **res}, ensure_ascii=False, indent=2))
                return 0
            except EpochValidationError as exc:
                print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
                return 2

        if args.command == "inspect":
            export_meta = None
            if args.export_json:
                export_meta = runtime.journal.export_json(args.export_json).to_dict()
            res = {
                "ok": True,
                "epochs": runtime.epoch_gate.list_epochs(brand_scope=args.brand_scope),
                "transitions": runtime.epoch_gate.list_transitions(limit=30),
                "cache_stats": runtime.compiler.cache_stats(),
                "ledger": runtime.journal.ledger_overview(),
                "export": export_meta,
            }
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
    finally:
        runtime.close()
    return 1


if __name__ == "__main__":
    sys.exit(main())
