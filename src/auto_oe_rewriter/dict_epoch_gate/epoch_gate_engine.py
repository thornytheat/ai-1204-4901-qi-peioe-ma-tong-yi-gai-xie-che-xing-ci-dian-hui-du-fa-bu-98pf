"""Lexicon canary effective-window gate and SQLite WAL persistence engine (TRAP-25)."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import sqlite3
from typing import Any

from auto_oe_rewriter.core import OeLedgerDB, compute_canonical_digest
from auto_oe_rewriter.dict_epoch_gate.contracts import (
    ActiveLexiconSnapshot,
    EpochOverlapError,
    EpochPairingError,
    EpochStatus,
    EpochTransitionRecord,
    EpochValidationError,
    LexiconEpochDraft,
    LexiconEpochRecord,
    OverlapConflictDetail,
    RolloutMonotonicityError,
)


LIVE_WINDOW_STATUSES = (EpochStatus.ACTIVE.value, EpochStatus.CANARY.value)


def utc_now_iso() -> str:
    """Return canonical UTC ISO-8601 timestamp string."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_utc(raw_ts: str) -> datetime:
    """Parse ISO-8601 timestamp strictly into timezone-aware UTC datetime."""
    if not raw_ts or not isinstance(raw_ts, str):
        raise EpochValidationError("Timestamp must be a non-empty ISO-8601 string")
    normalized = raw_ts.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise EpochValidationError(f"Invalid ISO-8601 timestamp: {raw_ts}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def format_iso_utc(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def half_open_overlap(
    start_a: datetime,
    end_a: datetime | None,
    start_b: datetime,
    end_b: datetime | None,
) -> tuple[datetime, datetime | None] | None:
    """Check overlap of half-open intervals [start_a, end_a) and [start_b, end_b) (TRAP-25).

    Seamless abutment where end_a == start_b or end_b == start_a is NOT an overlap.
    None represents +infinity (unbounded upper end).
    """
    if end_a is not None and start_a >= end_a:
        raise EpochValidationError("Candidate window must satisfy effective_from < effective_to")
    if end_b is not None and start_b >= end_b:
        raise EpochValidationError("Existing window violates effective_from < effective_to")

    a_before_b_end = end_b is None or start_a < end_b
    b_before_a_end = end_a is None or start_b < end_a
    if not (a_before_b_end and b_before_a_end):
        return None

    overlap_start = max(start_a, start_b)
    if end_a is None:
        overlap_end = end_b
    elif end_b is None:
        overlap_end = end_a
    else:
        overlap_end = min(end_a, end_b)
    return overlap_start, overlap_end


def compute_epoch_fingerprint(draft: LexiconEpochDraft) -> str:
    """Compute stable cryptographic fingerprint bound to scope, window, pairing, and lexicon content."""
    material = {
        "epoch_id": draft.epoch_id,
        "brand_scope": draft.brand_scope,
        "channel": draft.channel,
        "effective_from": draft.effective_from,
        "effective_to": draft.effective_to,
        "rollout_percent": draft.rollout_percent,
        "paired_epoch_id": draft.paired_epoch_id,
        "payload": draft.canonical_payload(),
    }
    return compute_canonical_digest(material, length=20)


def _row_to_epoch(row: sqlite3.Row) -> LexiconEpochRecord:
    keys = row.keys()
    paired = row["paired_epoch_id"] if "paired_epoch_id" in keys else None
    return LexiconEpochRecord(
        epoch_id=str(row["epoch_id"]),
        brand_scope=str(row["brand_scope"]),
        channel=str(row["channel"]),
        effective_from=str(row["effective_from"]),
        effective_to=(str(row["effective_to"]) if row["effective_to"] is not None else None),
        rollout_percent=int(row["rollout_percent"]),
        status=EpochStatus(str(row["status"])),
        epoch_fingerprint=str(row["epoch_fingerprint"]),
        description=str(row["description"]),
        paired_epoch_id=(str(paired) if paired is not None else None),
        payload=json.loads(str(row["payload_json"])),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _row_to_transition(row: sqlite3.Row) -> EpochTransitionRecord:
    return EpochTransitionRecord(
        transition_id=int(row["transition_id"]),
        epoch_id=str(row["epoch_id"]),
        brand_scope=str(row["brand_scope"]),
        channel=str(row["channel"]),
        action=str(row["action"]),
        from_status=str(row["from_status"]),
        to_status=str(row["to_status"]),
        previous_fingerprint=str(row["previous_fingerprint"]),
        new_fingerprint=str(row["new_fingerprint"]),
        reason=str(row["reason"]),
        created_at=str(row["created_at"]),
    )


class DictEpochGateEngine:
    """Transactional SQLite WAL engine governing lexicon effective windows and rollbacks."""

    def __init__(self, ledger_db: OeLedgerDB) -> None:
        self._db = ledger_db

    def _validate_draft(self, draft: LexiconEpochDraft) -> tuple[datetime, datetime | None]:
        if not draft.epoch_id:
            raise EpochValidationError("epoch_id is required")
        if not draft.brand_scope:
            raise EpochValidationError("brand_scope is required")
        if not (1 <= draft.rollout_percent <= 100):
            raise EpochValidationError("rollout_percent must be within [1, 100]")
        start_dt = parse_iso_utc(draft.effective_from)
        end_dt = parse_iso_utc(draft.effective_to) if draft.effective_to else None
        if end_dt is not None and start_dt >= end_dt:
            raise EpochValidationError("effective_from must be strictly earlier than effective_to")
        return start_dt, end_dt

    def _find_window_conflicts(
        self,
        conn: sqlite3.Connection,
        brand_scope: str,
        channel: str,
        start_dt: datetime,
        end_dt: datetime | None,
        exclude_epoch_id: str | None = None,
        allow_overlap_epoch_ids: frozenset[str] | None = None,
    ) -> list[OverlapConflictDetail]:
        rows = conn.execute(
            """
            SELECT epoch_id, status, effective_from, effective_to
            FROM lexicon_epochs
            WHERE brand_scope = ? AND channel = ? AND status IN (?, ?)
            ORDER BY effective_from ASC, epoch_id ASC
            """,
            (brand_scope, channel, LIVE_WINDOW_STATUSES[0], LIVE_WINDOW_STATUSES[1]),
        ).fetchall()
        conflicts: list[OverlapConflictDetail] = []
        for row in rows:
            existing_id = str(row["epoch_id"])
            if exclude_epoch_id and existing_id == exclude_epoch_id:
                continue
            if allow_overlap_epoch_ids and existing_id in allow_overlap_epoch_ids:
                continue
            ex_start = parse_iso_utc(str(row["effective_from"]))
            ex_end = parse_iso_utc(str(row["effective_to"])) if row["effective_to"] else None
            overlap = half_open_overlap(start_dt, end_dt, ex_start, ex_end)
            if overlap is not None:
                ov_start, ov_end = overlap
                conflicts.append(
                    OverlapConflictDetail(
                        conflicting_epoch_id=existing_id,
                        conflicting_status=str(row["status"]),
                        existing_from=str(row["effective_from"]),
                        existing_to=(str(row["effective_to"]) if row["effective_to"] else None),
                        overlap_start=format_iso_utc(ov_start) or "",
                        overlap_end=format_iso_utc(ov_end),
                    )
                )
        return conflicts

    def _validate_canary_pairing(
        self,
        conn: sqlite3.Connection,
        draft: LexiconEpochDraft,
        start_dt: datetime,
        end_dt: datetime | None,
    ) -> None:
        """Validate the explicit baseline pairing that authorizes coexistence windows (TRAP-57).

        A canary may only overlap a single ACTIVE baseline it explicitly names; every other live
        window overlap remains a hard EpochOverlapError. Only one live canary per scope/channel
        is permitted so routing stays an unambiguous two-version decision.
        """
        if draft.rollout_percent == 100 and draft.paired_epoch_id is not None:
            raise EpochPairingError("Only CANARY epochs (rollout_percent < 100) may declare paired_epoch_id")
        if draft.paired_epoch_id is None:
            return
        if draft.paired_epoch_id == draft.epoch_id:
            raise EpochPairingError("paired_epoch_id must reference a different baseline epoch")

        baseline_row = conn.execute(
            "SELECT * FROM lexicon_epochs WHERE epoch_id = ?",
            (draft.paired_epoch_id,),
        ).fetchone()
        if baseline_row is None:
            raise EpochPairingError(f"paired_epoch_id unknown: {draft.paired_epoch_id}")
        baseline = _row_to_epoch(baseline_row)
        if baseline.brand_scope != draft.brand_scope or baseline.channel != draft.channel:
            raise EpochPairingError("paired baseline must share brand_scope and channel with the canary")
        if baseline.status != EpochStatus.ACTIVE:
            raise EpochPairingError(
                f"paired baseline {baseline.epoch_id} must be ACTIVE, found {baseline.status.value}"
            )

        existing_canary = conn.execute(
            """
            SELECT epoch_id FROM lexicon_epochs
            WHERE brand_scope = ? AND channel = ? AND status = ? AND epoch_id != ?
            """,
            (draft.brand_scope, draft.channel, EpochStatus.CANARY.value, draft.epoch_id),
        ).fetchone()
        if existing_canary is not None:
            raise EpochPairingError(
                f"scope already has live canary {str(existing_canary['epoch_id'])}; roll it back first"
            )

        base_start = parse_iso_utc(baseline.effective_from)
        base_end = parse_iso_utc(baseline.effective_to) if baseline.effective_to else None
        if half_open_overlap(start_dt, end_dt, base_start, base_end) is None:
            raise EpochPairingError(
                "paired_epoch_id must overlap the canary window; abutting time-sequenced epochs need no pairing"
            )

    def _append_transition(
        self,
        conn: sqlite3.Connection,
        *,
        epoch_id: str,
        brand_scope: str,
        channel: str,
        action: str,
        from_status: str,
        to_status: str,
        previous_fingerprint: str,
        new_fingerprint: str,
        reason: str,
        now_ts: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO epoch_transitions (
                epoch_id, brand_scope, channel, action, from_status, to_status,
                previous_fingerprint, new_fingerprint, reason, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                epoch_id,
                brand_scope,
                channel,
                action,
                from_status,
                to_status,
                previous_fingerprint,
                new_fingerprint,
                reason,
                now_ts,
            ),
        )

    def publish_epoch(
        self,
        draft: LexiconEpochDraft,
        *,
        activate: bool = True,
        reason: str = "lexicon_release",
    ) -> LexiconEpochRecord:
        """Persist and optionally activate/canary a lexicon epoch with half-open overlap guard."""
        start_dt, end_dt = self._validate_draft(draft)
        target_status = (
            EpochStatus.STAGED
            if not activate
            else (EpochStatus.ACTIVE if draft.rollout_percent == 100 else EpochStatus.CANARY)
        )
        fingerprint = compute_epoch_fingerprint(draft)
        payload_json = json.dumps(draft.canonical_payload(), ensure_ascii=False, sort_keys=True)
        now_ts = utc_now_iso()

        with self._db.transaction(immediate=True) as conn:
            existing = conn.execute(
                "SELECT epoch_id, status, epoch_fingerprint FROM lexicon_epochs WHERE epoch_id = ?",
                (draft.epoch_id,),
            ).fetchone()
            if existing is not None:
                raise EpochValidationError(f"Epoch already exists: {draft.epoch_id}")

            if activate:
                self._validate_canary_pairing(conn, draft, start_dt, end_dt)
                allow = frozenset({draft.paired_epoch_id}) if draft.paired_epoch_id else frozenset()
                conflicts = self._find_window_conflicts(
                    conn,
                    draft.brand_scope,
                    draft.channel,
                    start_dt,
                    end_dt,
                    allow_overlap_epoch_ids=allow,
                )
                if conflicts:
                    conflict_ids = ", ".join(c.conflicting_epoch_id for c in conflicts)
                    raise EpochOverlapError(
                        f"Epoch {draft.epoch_id} overlaps live window(s): {conflict_ids}",
                        tuple(conflicts),
                    )

            conn.execute(
                """
                INSERT INTO lexicon_epochs (
                    epoch_id, brand_scope, channel, effective_from, effective_to,
                    rollout_percent, status, epoch_fingerprint, description,
                    paired_epoch_id, payload_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    draft.epoch_id,
                    draft.brand_scope,
                    draft.channel,
                    format_iso_utc(start_dt),
                    format_iso_utc(end_dt),
                    draft.rollout_percent,
                    target_status.value,
                    fingerprint,
                    draft.description,
                    draft.paired_epoch_id,
                    payload_json,
                    now_ts,
                    now_ts,
                ),
            )
            self._append_transition(
                conn,
                epoch_id=draft.epoch_id,
                brand_scope=draft.brand_scope,
                channel=draft.channel,
                action="PUBLISH",
                from_status="NONE",
                to_status=target_status.value,
                previous_fingerprint="",
                new_fingerprint=fingerprint,
                reason=reason,
                now_ts=now_ts,
            )
            row = conn.execute(
                "SELECT * FROM lexicon_epochs WHERE epoch_id = ?",
                (draft.epoch_id,),
            ).fetchone()
            return _row_to_epoch(row)

    def promote_or_activate(self, epoch_id: str, rollout_percent: int | None = None, reason: str = "promote") -> LexiconEpochRecord:
        """Activate a STAGED epoch or promote a CANARY epoch to 100% ACTIVE."""
        now_ts = utc_now_iso()
        with self._db.transaction(immediate=True) as conn:
            row = conn.execute("SELECT * FROM lexicon_epochs WHERE epoch_id = ?", (epoch_id,)).fetchone()
            if row is None:
                raise EpochValidationError(f"Unknown epoch_id: {epoch_id}")
            current = _row_to_epoch(row)
            new_rollout = current.rollout_percent if rollout_percent is None else int(rollout_percent)
            if not (1 <= new_rollout <= 100):
                raise EpochValidationError("rollout_percent must be within [1, 100]")
            if current.status == EpochStatus.CANARY and new_rollout < current.rollout_percent:
                # TRAP-56: shrinking the canary band would move already-routed stores back to
                # baseline and break the version-receipt promise; the only downward path is rollback.
                raise RolloutMonotonicityError(
                    f"rollout monotonicity violated: canary rollout_percent may only increase or hold: "
                    f"current={current.rollout_percent} requested={new_rollout}; "
                    f"use rollback_epoch to abandon the canary"
                )
            start_dt = parse_iso_utc(current.effective_from)
            end_dt = parse_iso_utc(current.effective_to) if current.effective_to else None
            # Promotion never widens the granted coexistence set; the paired baseline stays allowed.
            conflicts = self._find_window_conflicts(
                conn,
                current.brand_scope,
                current.channel,
                start_dt,
                end_dt,
                exclude_epoch_id=epoch_id,
                allow_overlap_epoch_ids=(
                    frozenset({current.paired_epoch_id}) if current.paired_epoch_id else frozenset()
                ),
            )
            if conflicts:
                conflict_ids = ", ".join(c.conflicting_epoch_id for c in conflicts)
                raise EpochOverlapError(
                    f"Cannot activate {epoch_id}; overlaps live window(s): {conflict_ids}",
                    tuple(conflicts),
                )
            new_status = EpochStatus.ACTIVE if new_rollout == 100 else EpochStatus.CANARY
            # Reaching 100% completes the canary: the pairing dissolves and the epoch stands alone.
            new_paired_id = None if new_rollout == 100 else current.paired_epoch_id
            new_fp = compute_canonical_digest(
                {
                    "epoch_id": current.epoch_id,
                    "brand_scope": current.brand_scope,
                    "channel": current.channel,
                    "effective_from": current.effective_from,
                    "effective_to": current.effective_to,
                    "rollout_percent": new_rollout,
                    "paired_epoch_id": new_paired_id,
                    "payload": current.payload,
                },
                length=20,
            )
            conn.execute(
                """
                UPDATE lexicon_epochs
                SET status = ?, rollout_percent = ?, epoch_fingerprint = ?,
                    paired_epoch_id = ?, updated_at = ?
                WHERE epoch_id = ?
                """,
                (new_status.value, new_rollout, new_fp, new_paired_id, now_ts, epoch_id),
            )
            self._append_transition(
                conn,
                epoch_id=epoch_id,
                brand_scope=current.brand_scope,
                channel=current.channel,
                action="PROMOTE",
                from_status=current.status.value,
                to_status=new_status.value,
                previous_fingerprint=current.epoch_fingerprint,
                new_fingerprint=new_fp,
                reason=reason,
                now_ts=now_ts,
            )
            updated = conn.execute("SELECT * FROM lexicon_epochs WHERE epoch_id = ?", (epoch_id,)).fetchone()
            return _row_to_epoch(updated)

    def rollback_epoch(
        self,
        epoch_id: str,
        *,
        restore_epoch_id: str | None = None,
        reason: str = "canary_rollback",
    ) -> dict[str, Any]:
        """Roll back a live epoch and optionally reactivate a fallback epoch atomically."""
        now_ts = utc_now_iso()
        with self._db.transaction(immediate=True) as conn:
            row = conn.execute("SELECT * FROM lexicon_epochs WHERE epoch_id = ?", (epoch_id,)).fetchone()
            if row is None:
                raise EpochValidationError(f"Unknown epoch_id: {epoch_id}")
            target = _row_to_epoch(row)
            conn.execute(
                "UPDATE lexicon_epochs SET status = ?, updated_at = ? WHERE epoch_id = ?",
                (EpochStatus.ROLLED_BACK.value, now_ts, epoch_id),
            )
            self._append_transition(
                conn,
                epoch_id=epoch_id,
                brand_scope=target.brand_scope,
                channel=target.channel,
                action="ROLLBACK",
                from_status=target.status.value,
                to_status=EpochStatus.ROLLED_BACK.value,
                previous_fingerprint=target.epoch_fingerprint,
                new_fingerprint=target.epoch_fingerprint,
                reason=reason,
                now_ts=now_ts,
            )

            restored_record: LexiconEpochRecord | None = None
            if restore_epoch_id:
                rrow = conn.execute(
                    "SELECT * FROM lexicon_epochs WHERE epoch_id = ?",
                    (restore_epoch_id,),
                ).fetchone()
                if rrow is None:
                    raise EpochValidationError(f"Unknown restore_epoch_id: {restore_epoch_id}")
                restore_rec = _row_to_epoch(rrow)
                r_start = parse_iso_utc(restore_rec.effective_from)
                r_end = parse_iso_utc(restore_rec.effective_to) if restore_rec.effective_to else None
                conflicts = self._find_window_conflicts(
                    conn,
                    restore_rec.brand_scope,
                    restore_rec.channel,
                    r_start,
                    r_end,
                    exclude_epoch_id=restore_epoch_id,
                )
                if conflicts:
                    conflict_ids = ", ".join(c.conflicting_epoch_id for c in conflicts)
                    raise EpochOverlapError(
                        f"Restore epoch {restore_epoch_id} overlaps live window(s): {conflict_ids}",
                        tuple(conflicts),
                    )
                conn.execute(
                    "UPDATE lexicon_epochs SET status = ?, updated_at = ? WHERE epoch_id = ?",
                    (EpochStatus.ACTIVE.value, now_ts, restore_epoch_id),
                )
                self._append_transition(
                    conn,
                    epoch_id=restore_epoch_id,
                    brand_scope=restore_rec.brand_scope,
                    channel=restore_rec.channel,
                    action="RESTORE",
                    from_status=restore_rec.status.value,
                    to_status=EpochStatus.ACTIVE.value,
                    previous_fingerprint=restore_rec.epoch_fingerprint,
                    new_fingerprint=restore_rec.epoch_fingerprint,
                    reason=f"restored_after:{epoch_id}",
                    now_ts=now_ts,
                )
                updated_r = conn.execute(
                    "SELECT * FROM lexicon_epochs WHERE epoch_id = ?",
                    (restore_epoch_id,),
                ).fetchone()
                restored_record = _row_to_epoch(updated_r)

            rolled_row = conn.execute("SELECT * FROM lexicon_epochs WHERE epoch_id = ?", (epoch_id,)).fetchone()
            return {
                "rolled_back": _row_to_epoch(rolled_row),
                "restored": restored_record,
            }

    def resolve_active_snapshot(
        self,
        brand_scope: str,
        channel: str = "garage_b2b",
        as_of: str | None = None,
    ) -> ActiveLexiconSnapshot | None:
        """Resolve the single live epoch whose half-open window contains as_of (or latest live)."""
        scope = brand_scope.strip().upper()
        as_of_dt = parse_iso_utc(as_of) if as_of else None
        with self._db.readonly() as conn:
            rows = conn.execute(
                """
                SELECT * FROM lexicon_epochs
                WHERE brand_scope = ? AND channel = ? AND status IN (?, ?)
                ORDER BY effective_from DESC, epoch_id DESC
                """,
                (scope, channel, LIVE_WINDOW_STATUSES[0], LIVE_WINDOW_STATUSES[1]),
            ).fetchall()

        matched: LexiconEpochRecord | None = None
        for row in rows:
            rec = _row_to_epoch(row)
            if as_of_dt is None:
                matched = rec
                break
            start_dt = parse_iso_utc(rec.effective_from)
            end_dt = parse_iso_utc(rec.effective_to) if rec.effective_to else None
            if start_dt <= as_of_dt and (end_dt is None or as_of_dt < end_dt):
                matched = rec
                break

        if matched is None:
            return None

        return ActiveLexiconSnapshot(
            epoch_id=matched.epoch_id,
            brand_scope=matched.brand_scope,
            channel=matched.channel,
            status=matched.status,
            epoch_fingerprint=matched.epoch_fingerprint,
            effective_from=matched.effective_from,
            effective_to=matched.effective_to,
            rollout_percent=matched.rollout_percent,
            oe_nodes=tuple(matched.payload.get("oe_nodes") or ()),
            alias_edges=tuple(matched.payload.get("alias_edges") or ()),
            fitment_rules=tuple(matched.payload.get("fitment_rules") or ()),
            paired_epoch_id=matched.paired_epoch_id,
        )

    def resolve_rollout_pair(
        self,
        brand_scope: str,
        channel: str = "garage_b2b",
        as_of: str | None = None,
    ) -> tuple[ActiveLexiconSnapshot, ActiveLexiconSnapshot] | None:
        """Resolve the coexisting (baseline ACTIVE, canary CANARY) pair for store-level rollout.

        Returns None when no paired canary is live at as_of; callers then fall back to the
        single-epoch time-window resolution path.
        """
        scope = brand_scope.strip().upper()
        as_of_dt = parse_iso_utc(as_of) if as_of else None
        with self._db.readonly() as conn:
            rows = conn.execute(
                """
                SELECT * FROM lexicon_epochs
                WHERE brand_scope = ? AND channel = ? AND status IN (?, ?)
                ORDER BY effective_from ASC, epoch_id ASC
                """,
                (scope, channel, EpochStatus.ACTIVE.value, EpochStatus.CANARY.value),
            ).fetchall()

        records = [_row_to_epoch(row) for row in rows]

        def _window_contains(rec: LexiconEpochRecord) -> bool:
            if as_of_dt is None:
                return True
            start_dt = parse_iso_utc(rec.effective_from)
            end_dt = parse_iso_utc(rec.effective_to) if rec.effective_to else None
            return start_dt <= as_of_dt and (end_dt is None or as_of_dt < end_dt)

        canary = next(
            (
                rec
                for rec in records
                if rec.status == EpochStatus.CANARY
                and rec.paired_epoch_id
                and _window_contains(rec)
            ),
            None,
        )
        if canary is None or not canary.paired_epoch_id:
            return None
        baseline = next(
            (
                rec
                for rec in records
                if rec.epoch_id == canary.paired_epoch_id
                and rec.status == EpochStatus.ACTIVE
                and _window_contains(rec)
            ),
            None,
        )
        if baseline is None:
            return None

        def _to_snapshot(rec: LexiconEpochRecord) -> ActiveLexiconSnapshot:
            return ActiveLexiconSnapshot(
                epoch_id=rec.epoch_id,
                brand_scope=rec.brand_scope,
                channel=rec.channel,
                status=rec.status,
                epoch_fingerprint=rec.epoch_fingerprint,
                effective_from=rec.effective_from,
                effective_to=rec.effective_to,
                rollout_percent=rec.rollout_percent,
                oe_nodes=tuple(rec.payload.get("oe_nodes") or ()),
                alias_edges=tuple(rec.payload.get("alias_edges") or ()),
                fitment_rules=tuple(rec.payload.get("fitment_rules") or ()),
                paired_epoch_id=rec.paired_epoch_id,
            )

        return _to_snapshot(baseline), _to_snapshot(canary)

    def list_epochs(self, brand_scope: str | None = None, channel: str | None = None) -> list[LexiconEpochRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if brand_scope:
            clauses.append("brand_scope = ?")
            params.append(brand_scope.strip().upper())
        if channel:
            clauses.append("channel = ?")
            params.append(channel.strip())
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._db.readonly() as conn:
            rows = conn.execute(
                f"SELECT * FROM lexicon_epochs {where_sql} ORDER BY effective_from ASC, epoch_id ASC",
                params,
            ).fetchall()
        return [_row_to_epoch(row) for row in rows]

    def list_transitions(self, epoch_id: str | None = None, limit: int = 50) -> list[EpochTransitionRecord]:
        with self._db.readonly() as conn:
            if epoch_id:
                rows = conn.execute(
                    "SELECT * FROM epoch_transitions WHERE epoch_id = ? ORDER BY transition_id DESC LIMIT ?",
                    (epoch_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM epoch_transitions ORDER BY transition_id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [_row_to_transition(row) for row in rows]
