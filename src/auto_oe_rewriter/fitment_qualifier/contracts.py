"""Typed contracts for fitment rule arbitration (TRAP-19) and OOD abstention (TRAP-44)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any


class FitmentAction(str, Enum):
    """Rule verdict controlling whether an OE part is permitted for a vehicle."""

    ALLOW = "ALLOW"
    DENY = "DENY"


class QualifierStatus(str, Enum):
    """High-level qualification verdict emitted by M4."""

    QUALIFIED = "QUALIFIED"
    ABSTAIN_OOD = "ABSTAIN_OOD"
    ABSTAIN_EMPTY = "ABSTAIN_EMPTY"
    DENIED_BY_RULE = "DENIED_BY_RULE"


@dataclass(frozen=True)
class QualifierConfig:
    """Calibration and conflict-resolution hyperparameters."""

    calibration_temperature: float = 1.65
    abstain_confidence_threshold: float = 0.42
    ood_score_threshold: float = 0.62
    prior_shrinkage: float = 0.15
    conflict_deny_wins: bool = True

    @classmethod
    def from_policy(cls, policy: dict[str, Any]) -> "QualifierConfig":
        sec = policy.get("qualifier") or {}
        return cls(
            calibration_temperature=float(sec.get("calibration_temperature", 1.65)),
            abstain_confidence_threshold=float(sec.get("abstain_confidence_threshold", 0.42)),
            ood_score_threshold=float(sec.get("ood_score_threshold", 0.62)),
            prior_shrinkage=float(sec.get("prior_shrinkage", 0.15)),
            conflict_deny_wins=bool(sec.get("conflict_deny_wins", True)),
        )


@dataclass(frozen=True)
class FitmentRuleSpec:
    """Single vehicle-to-OE fitment rule bound to an active lexicon epoch."""

    rule_id: str
    brand: str | None
    series: str | None
    engine: str | None
    year_start: int | None
    year_end: int | None
    part_category: str | None
    oe_code: str
    action: FitmentAction
    priority: int
    base_logit: float

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FitmentRuleSpec":
        return cls(
            rule_id=str(data["rule_id"]).strip(),
            brand=(str(data["brand"]).strip() if data.get("brand") else None),
            series=(str(data["series"]).strip().upper() if data.get("series") and str(data["series"]).isascii()
                    else (str(data["series"]).strip() if data.get("series") else None)),
            engine=(str(data["engine"]).strip().upper() if data.get("engine") else None),
            year_start=(int(data["year_start"]) if data.get("year_start") is not None else None),
            year_end=(int(data["year_end"]) if data.get("year_end") is not None else None),
            part_category=(str(data["part_category"]).strip().upper() if data.get("part_category") else None),
            oe_code=str(data["oe_code"]).strip().upper().replace("-", ""),
            action=FitmentAction(str(data.get("action", "ALLOW")).strip().upper()),
            priority=int(data.get("priority", 10)),
            base_logit=float(data.get("base_logit", 1.5)),
        )

    def specificity_score(self) -> int:
        """Compute deterministic rule specificity weight (narrower fitment ranks higher)."""
        score = 0
        if self.brand:
            score += 1
        if self.series:
            score += 2
        if self.engine:
            score += 4
        if self.year_start is not None and self.year_end is not None:
            span = max(0, self.year_end - self.year_start)
            score += 2 if span <= 6 else 1
        if self.part_category:
            score += 1
        return score


@dataclass(frozen=True)
class FitmentConflictRecord:
    """Audit trail emitted whenever ALLOW and DENY rules collide for an OE candidate."""

    oe_code: str
    winning_rule_id: str
    winning_action: FitmentAction
    losing_rule_id: str
    losing_action: FitmentAction
    resolution_reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "oe_code": self.oe_code,
            "winning_rule_id": self.winning_rule_id,
            "winning_action": self.winning_action.value,
            "losing_rule_id": self.losing_rule_id,
            "losing_action": self.losing_action.value,
            "resolution_reason": self.resolution_reason,
        }


@dataclass(frozen=True)
class QualifiedOeCandidate:
    """Single OE candidate surviving fitment qualification with calibrated confidence."""

    oe_code: str
    canonical_oe: str
    winning_rule_id: str | None
    specificity: int
    priority: int
    raw_confidence: float
    calibrated_confidence: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "oe_code": self.oe_code,
            "canonical_oe": self.canonical_oe,
            "winning_rule_id": self.winning_rule_id,
            "specificity": self.specificity,
            "priority": self.priority,
            "raw_confidence": self.raw_confidence,
            "calibrated_confidence": self.calibrated_confidence,
        }


@dataclass(frozen=True)
class FitmentDecision:
    """Complete qualification verdict propagated to the beam planner and compiler."""

    status: QualifierStatus
    epoch_id: str
    epoch_fingerprint: str
    allowed_candidates: tuple[QualifiedOeCandidate, ...]
    denied_oe_codes: tuple[str, ...]
    conflicts: tuple[FitmentConflictRecord, ...]
    raw_confidence: float
    calibrated_confidence: float
    ood_score: float
    abstain_reason: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "epoch_id": self.epoch_id,
            "epoch_fingerprint": self.epoch_fingerprint,
            "allowed_candidates": [c.to_dict() for c in self.allowed_candidates],
            "denied_oe_codes": list(self.denied_oe_codes),
            "conflicts": [c.to_dict() for c in self.conflicts],
            "raw_confidence": self.raw_confidence,
            "calibrated_confidence": self.calibrated_confidence,
            "ood_score": self.ood_score,
            "abstain_reason": self.abstain_reason,
        }
