"""Public facade for M4: vehicle fitment rule arbitration and OOD confidence calibration."""

from __future__ import annotations

from auto_oe_rewriter.fitment_qualifier.contracts import (
    FitmentAction,
    FitmentConflictRecord,
    FitmentDecision,
    FitmentRuleSpec,
    QualifiedOeCandidate,
    QualifierConfig,
    QualifierStatus,
)
from auto_oe_rewriter.fitment_qualifier.service import FitmentQualifierService

__all__ = [
    "FitmentAction",
    "FitmentConflictRecord",
    "FitmentDecision",
    "FitmentQualifierService",
    "FitmentRuleSpec",
    "QualifiedOeCandidate",
    "QualifierConfig",
    "QualifierStatus",
]
