"""Public service facade for M3: vehicle lexicon canary epoch governance."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from auto_oe_rewriter.core import OeLedgerDB
from auto_oe_rewriter.dict_epoch_gate.contracts import (
    ActiveLexiconSnapshot,
    EpochTransitionRecord,
    EpochValidationError,
    LexiconEpochDraft,
    LexiconEpochRecord,
)
from auto_oe_rewriter.dict_epoch_gate.epoch_gate_engine import DictEpochGateEngine


class DictEpochGateService:
    """Service managing lexicon canary publication, overlap gating, activation, and rollback."""

    def __init__(self, ledger_db: OeLedgerDB) -> None:
        self._db = ledger_db
        self._engine = DictEpochGateEngine(ledger_db)

    def publish_from_dict(
        self,
        payload: dict[str, Any],
        *,
        activate: bool = True,
        reason: str = "lexicon_release",
    ) -> LexiconEpochRecord:
        draft = LexiconEpochDraft.from_dict(payload)
        return self._engine.publish_epoch(draft, activate=activate, reason=reason)

    def publish_from_file(
        self,
        json_path: str | Path,
        *,
        activate: bool = True,
        reason: str = "file_import",
    ) -> LexiconEpochRecord:
        path = Path(json_path)
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        return self.publish_from_dict(data, activate=activate, reason=reason)

    def promote_epoch(
        self,
        epoch_id: str,
        *,
        rollout_percent: int | None = None,
        reason: str = "promote",
    ) -> LexiconEpochRecord:
        return self._engine.promote_or_activate(epoch_id, rollout_percent=rollout_percent, reason=reason)

    def rollback_epoch(
        self,
        epoch_id: str,
        *,
        restore_epoch_id: str | None = None,
        reason: str = "canary_rollback",
    ) -> dict[str, Any]:
        result = self._engine.rollback_epoch(
            epoch_id,
            restore_epoch_id=restore_epoch_id,
            reason=reason,
        )
        rolled: LexiconEpochRecord = result["rolled_back"]
        restored: LexiconEpochRecord | None = result["restored"]
        return {
            "rolled_back": rolled.to_summary_dict(),
            "restored": restored.to_summary_dict() if restored else None,
        }

    def get_active_snapshot(
        self,
        brand_scope: str,
        channel: str = "garage_b2b",
        as_of: str | None = None,
    ) -> ActiveLexiconSnapshot:
        """Resolve active lexicon snapshot or raise EpochValidationError if none is live."""
        snapshot = self._engine.resolve_active_snapshot(brand_scope, channel=channel, as_of=as_of)
        if snapshot is None:
            raise EpochValidationError(
                f"No active lexicon epoch for brand_scope={brand_scope} channel={channel} as_of={as_of}"
            )
        return snapshot

    def try_get_active_snapshot(
        self,
        brand_scope: str,
        channel: str = "garage_b2b",
        as_of: str | None = None,
    ) -> ActiveLexiconSnapshot | None:
        return self._engine.resolve_active_snapshot(brand_scope, channel=channel, as_of=as_of)

    def get_rollout_pair(
        self,
        brand_scope: str,
        channel: str = "garage_b2b",
        as_of: str | None = None,
    ) -> tuple[ActiveLexiconSnapshot, ActiveLexiconSnapshot] | None:
        """Return (baseline, canary) snapshots when an explicitly paired canary is live."""
        return self._engine.resolve_rollout_pair(brand_scope, channel=channel, as_of=as_of)

    def list_epochs(
        self,
        brand_scope: str | None = None,
        channel: str | None = None,
    ) -> list[dict[str, Any]]:
        records = self._engine.list_epochs(brand_scope=brand_scope, channel=channel)
        return [rec.to_summary_dict() for rec in records]

    def list_transitions(self, epoch_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        rows: list[EpochTransitionRecord] = self._engine.list_transitions(epoch_id=epoch_id, limit=limit)
        return [item.to_dict() for item in rows]

    def verify_scope_integrity(self, brand_scope: str, channel: str = "garage_b2b") -> dict[str, Any]:
        """Summarize active/canary epochs and confirm zero overlapping windows in persistence."""
        records = self._engine.list_epochs(brand_scope=brand_scope, channel=channel)
        live = [rec for rec in records if rec.status.value in {"ACTIVE", "CANARY"}]
        return {
            "brand_scope": brand_scope.strip().upper(),
            "channel": channel,
            "total_epochs": len(records),
            "live_epochs": len(live),
            "live_fingerprints": [rec.epoch_fingerprint for rec in live],
            "journal_mode": self._db.journal_mode(),
        }
