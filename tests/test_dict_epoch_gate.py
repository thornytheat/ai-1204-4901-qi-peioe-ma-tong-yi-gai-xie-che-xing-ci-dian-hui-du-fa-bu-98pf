"""Unit tests for M3: dict_epoch_gate (TRAP-25 half-open effective windows & SQLite WAL)."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from auto_oe_rewriter.core import LedgerConfig, OeLedgerDB
from auto_oe_rewriter.dict_epoch_gate import (
    DictEpochGateService,
    EpochOverlapError,
    EpochStatus,
    EpochValidationError,
)


def _epoch_payload(
    epoch_id: str,
    effective_from: str,
    effective_to: str | None,
    *,
    brand_scope: str = "VAG",
    rollout_percent: int = 100,
    channel: str = "garage_b2b",
) -> dict:
    return {
        "epoch_id": epoch_id,
        "brand_scope": brand_scope,
        "channel": channel,
        "effective_from": effective_from,
        "effective_to": effective_to,
        "rollout_percent": rollout_percent,
        "description": f"Test epoch {epoch_id}",
        "oe_nodes": [
            {"oe_code": "06J115403Q", "tier": "OEM_CURRENT", "revision_date": "2023-09-01", "part_category": "OIL_FILTER"}
        ],
        "alias_edges": [],
        "fitment_rules": [],
    }


class TestDictEpochGate(unittest.TestCase):
    """Verify half-open effective window overlap gating, abutment, promotion, rollback, and WAL persistence."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory(prefix="test_epoch_gate_")
        self.db_path = Path(self._tmpdir.name) / "epochs.sqlite3"
        self.db = OeLedgerDB(LedgerConfig(db_path=str(self.db_path)))
        self.gate = DictEpochGateService(self.db)

    def tearDown(self) -> None:
        self.db.close()
        self._tmpdir.cleanup()

    def test_trap25_adjacent_half_open_windows_allowed_and_overlap_rejected(self) -> None:
        """TRAP-25: [T1, T2) and [T2, T3) abut cleanly without conflict, while [T1.5, T2.5) is rejected."""
        r1 = self.gate.publish_from_dict(
            _epoch_payload("EP-Q1", "2026-01-01T00:00:00Z", "2026-07-01T00:00:00Z")
        )
        r2 = self.gate.publish_from_dict(
            _epoch_payload("EP-Q3", "2026-07-01T00:00:00Z", "2027-01-01T00:00:00Z", rollout_percent=30)
        )
        self.assertEqual(r1.status, EpochStatus.ACTIVE)
        self.assertEqual(r2.status, EpochStatus.CANARY)

        with self.assertRaises(EpochOverlapError) as ctx:
            self.gate.publish_from_dict(
                _epoch_payload("EP-CONFLICT", "2026-05-15T00:00:00Z", "2026-08-15T00:00:00Z", rollout_percent=50)
            )
        conflict_ids = [c.conflicting_epoch_id for c in ctx.exception.conflicts]
        self.assertEqual(conflict_ids, ["EP-Q1", "EP-Q3"])

    def test_half_open_as_of_boundary_resolution(self) -> None:
        self.gate.publish_from_dict(_epoch_payload("EP-H1", "2026-01-01T00:00:00Z", "2026-07-01T00:00:00Z"))
        self.gate.publish_from_dict(
            _epoch_payload("EP-H2", "2026-07-01T00:00:00Z", "2027-01-01T00:00:00Z", rollout_percent=40)
        )
        # Exactly at 2026-07-01T00:00:00Z belongs to H2, not H1 (half-open [start, end)).
        snap_before = self.gate.get_active_snapshot("VAG", as_of="2026-06-30T23:59:59Z")
        snap_boundary = self.gate.get_active_snapshot("VAG", as_of="2026-07-01T00:00:00Z")
        self.assertEqual(snap_before.epoch_id, "EP-H1")
        self.assertEqual(snap_boundary.epoch_id, "EP-H2")
        self.assertNotEqual(snap_before.epoch_fingerprint, snap_boundary.epoch_fingerprint)

    def test_unbounded_open_ended_window_blocks_later_overlapping_epoch(self) -> None:
        self.gate.publish_from_dict(_epoch_payload("EP-OPEN", "2026-01-01T00:00:00Z", None))
        with self.assertRaises(EpochOverlapError):
            self.gate.publish_from_dict(_epoch_payload("EP-LATER", "2026-09-01T00:00:00Z", "2027-01-01T00:00:00Z"))

    def test_different_brand_scopes_do_not_conflict(self) -> None:
        self.gate.publish_from_dict(
            _epoch_payload("EP-VAG", "2026-01-01T00:00:00Z", "2026-12-31T00:00:00Z", brand_scope="VAG")
        )
        rec_bmw = self.gate.publish_from_dict(
            _epoch_payload("EP-BMW", "2026-01-01T00:00:00Z", "2026-12-31T00:00:00Z", brand_scope="BMW")
        )
        self.assertEqual(rec_bmw.brand_scope, "BMW")
        self.assertEqual(len(self.gate.list_epochs()), 2)

    def test_staged_publish_promote_and_rollback_with_restore(self) -> None:
        self.gate.publish_from_dict(
            _epoch_payload("EP-BASE", "2026-01-01T00:00:00Z", "2026-07-01T00:00:00Z"),
            activate=False,
        )
        promoted = self.gate.promote_epoch("EP-BASE", rollout_percent=100, reason="go_live")
        self.assertEqual(promoted.status, EpochStatus.ACTIVE)

        self.gate.publish_from_dict(
            _epoch_payload("EP-CANARY", "2026-07-01T00:00:00Z", "2026-12-01T00:00:00Z", rollout_percent=20),
            activate=True,
        )
        rolled = self.gate.rollback_epoch("EP-CANARY", reason="metric_drop")
        self.assertEqual(rolled["rolled_back"]["status"], "ROLLED_BACK")
        self.assertIsNone(self.gate.try_get_active_snapshot("VAG", as_of="2026-08-01T00:00:00Z"))
        self.assertGreaterEqual(len(self.gate.list_transitions()), 3)

    def test_invalid_window_and_rollout_rejected(self) -> None:
        with self.assertRaises(EpochValidationError):
            self.gate.publish_from_dict(
                _epoch_payload("EP-BAD-WIN", "2026-07-01T00:00:00Z", "2026-07-01T00:00:00Z")
            )
        with self.assertRaises(EpochValidationError):
            self.gate.publish_from_dict(
                _epoch_payload("EP-BAD-PCT", "2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z", rollout_percent=0)
            )

    def test_sqlite_wal_persistence_across_reopen(self) -> None:
        self.gate.publish_from_dict(_epoch_payload("EP-PERSIST", "2026-01-01T00:00:00Z", "2026-12-31T00:00:00Z"))
        integrity = self.gate.verify_scope_integrity("VAG")
        self.assertEqual(integrity["journal_mode"], "wal")
        self.assertEqual(integrity["live_epochs"], 1)

        reopened_db = OeLedgerDB(LedgerConfig(db_path=str(self.db_path)))
        try:
            reopened_gate = DictEpochGateService(reopened_db)
            snap = reopened_gate.get_active_snapshot("VAG", as_of="2026-03-15T00:00:00Z")
            self.assertEqual(snap.epoch_id, "EP-PERSIST")
        finally:
            reopened_db.close()


if __name__ == "__main__":
    unittest.main()
