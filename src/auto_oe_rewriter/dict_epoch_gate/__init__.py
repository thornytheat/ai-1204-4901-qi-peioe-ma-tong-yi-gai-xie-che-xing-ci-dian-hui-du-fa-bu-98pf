"""Public facade for M3: vehicle lexicon canary epoch gate and interval conflict guard."""

from __future__ import annotations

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
from auto_oe_rewriter.dict_epoch_gate.service import DictEpochGateService

__all__ = [
    "ActiveLexiconSnapshot",
    "DictEpochGateService",
    "EpochOverlapError",
    "EpochPairingError",
    "EpochStatus",
    "EpochTransitionRecord",
    "EpochValidationError",
    "LexiconEpochDraft",
    "LexiconEpochRecord",
    "OverlapConflictDetail",
    "RolloutMonotonicityError",
]
