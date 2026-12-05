"""Typed contracts and error types for lexicon canary epoch governance."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class EpochStatus(str, Enum):
    """Lifecycle states of a vehicle OE lexicon release epoch."""

    STAGED = "STAGED"
    CANARY = "CANARY"
    ACTIVE = "ACTIVE"
    SUPERSEDED = "SUPERSEDED"
    ROLLED_BACK = "ROLLED_BACK"


@dataclass(frozen=True)
class OverlapConflictDetail:
    """Describes an overlapping effective window between candidate and existing epochs."""

    conflicting_epoch_id: str
    conflicting_status: str
    existing_from: str
    existing_to: str | None
    overlap_start: str
    overlap_end: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "conflicting_epoch_id": self.conflicting_epoch_id,
            "conflicting_status": self.conflicting_status,
            "existing_from": self.existing_from,
            "existing_to": self.existing_to,
            "overlap_start": self.overlap_start,
            "overlap_end": self.overlap_end,
        }


class EpochValidationError(ValueError):
    """Raised when a lexicon epoch payload or time window is malformed."""


class RolloutMonotonicityError(EpochValidationError):
    """Raised when a canary rollout percentage is lowered (TRAP-56); rollback is the only path down."""


class EpochPairingError(EpochValidationError):
    """Raised when a canary declares a baseline pairing that cannot be honored for coexistence."""


class EpochOverlapError(EpochValidationError):
    """Raised when a candidate epoch window overlaps an active or canary window (TRAP-25)."""

    def __init__(self, message: str, conflicts: tuple[OverlapConflictDetail, ...]) -> None:
        super().__init__(message)
        self.conflicts = conflicts

    def to_dict(self) -> dict[str, Any]:
        return {
            "error": "EPOCH_WINDOW_OVERLAP",
            "message": str(self),
            "conflicts": [item.to_dict() for item in self.conflicts],
        }


@dataclass(frozen=True)
class LexiconEpochDraft:
    """Inbound draft submitted for lexicon canary or baseline publication."""

    epoch_id: str
    brand_scope: str
    channel: str
    effective_from: str
    effective_to: str | None
    rollout_percent: int
    description: str
    paired_epoch_id: str | None = None
    oe_nodes: tuple[dict[str, Any], ...] = ()
    alias_edges: tuple[dict[str, Any], ...] = ()
    fitment_rules: tuple[dict[str, Any], ...] = ()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "LexiconEpochDraft":
        paired = data.get("paired_epoch_id")
        return cls(
            epoch_id=str(data["epoch_id"]).strip(),
            brand_scope=str(data["brand_scope"]).strip().upper(),
            channel=str(data.get("channel", "garage_b2b")).strip(),
            effective_from=str(data["effective_from"]).strip(),
            effective_to=(str(data["effective_to"]).strip() if data.get("effective_to") else None),
            rollout_percent=int(data.get("rollout_percent", 100)),
            description=str(data.get("description", "")).strip(),
            paired_epoch_id=(str(paired).strip() if paired else None),
            oe_nodes=tuple(data.get("oe_nodes") or ()),
            alias_edges=tuple(data.get("alias_edges") or ()),
            fitment_rules=tuple(data.get("fitment_rules") or ()),
        )

    def canonical_payload(self) -> dict[str, Any]:
        return {
            "oe_nodes": list(self.oe_nodes),
            "alias_edges": list(self.alias_edges),
            "fitment_rules": list(self.fitment_rules),
        }


@dataclass(frozen=True)
class LexiconEpochRecord:
    """Persisted lexicon epoch row stored in SQLite WAL."""

    epoch_id: str
    brand_scope: str
    channel: str
    effective_from: str
    effective_to: str | None
    rollout_percent: int
    status: EpochStatus
    epoch_fingerprint: str
    description: str
    paired_epoch_id: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "epoch_id": self.epoch_id,
            "brand_scope": self.brand_scope,
            "channel": self.channel,
            "effective_from": self.effective_from,
            "effective_to": self.effective_to,
            "rollout_percent": self.rollout_percent,
            "status": self.status.value,
            "epoch_fingerprint": self.epoch_fingerprint,
            "description": self.description,
            "paired_epoch_id": self.paired_epoch_id,
            "oe_node_count": len(self.payload.get("oe_nodes") or ()),
            "alias_edge_count": len(self.payload.get("alias_edges") or ()),
            "fitment_rule_count": len(self.payload.get("fitment_rules") or ()),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class ActiveLexiconSnapshot:
    """Immutable snapshot propagated downstream to alias graph, qualifier, compiler, and journal."""

    epoch_id: str
    brand_scope: str
    channel: str
    status: EpochStatus
    epoch_fingerprint: str
    effective_from: str
    effective_to: str | None
    rollout_percent: int
    oe_nodes: tuple[dict[str, Any], ...]
    alias_edges: tuple[dict[str, Any], ...]
    fitment_rules: tuple[dict[str, Any], ...]
    paired_epoch_id: str | None = None

    def to_header_dict(self) -> dict[str, Any]:
        return {
            "epoch_id": self.epoch_id,
            "brand_scope": self.brand_scope,
            "channel": self.channel,
            "status": self.status.value,
            "epoch_fingerprint": self.epoch_fingerprint,
            "effective_from": self.effective_from,
            "effective_to": self.effective_to,
            "rollout_percent": self.rollout_percent,
            "paired_epoch_id": self.paired_epoch_id,
        }


@dataclass(frozen=True)
class EpochTransitionRecord:
    """Audit row capturing publish, activate, and rollback transitions."""

    transition_id: int
    epoch_id: str
    brand_scope: str
    channel: str
    action: str
    from_status: str
    to_status: str
    previous_fingerprint: str
    new_fingerprint: str
    reason: str
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "transition_id": self.transition_id,
            "epoch_id": self.epoch_id,
            "brand_scope": self.brand_scope,
            "channel": self.channel,
            "action": self.action,
            "from_status": self.from_status,
            "to_status": self.to_status,
            "previous_fingerprint": self.previous_fingerprint,
            "new_fingerprint": self.new_fingerprint,
            "reason": self.reason,
            "created_at": self.created_at,
        }
