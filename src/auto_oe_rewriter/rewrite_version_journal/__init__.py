"""Public facade for M7: rewrite version journal, canary reconciliation, and audit replay."""

from __future__ import annotations

from auto_oe_rewriter.rewrite_version_journal.contracts import (
    CoverageGap,
    EpochReconciliationDiff,
    EpochReconciliationReport,
    JournalExportResult,
    ReconciliationCoverage,
    RewriteJournalReceipt,
)
from auto_oe_rewriter.rewrite_version_journal.journal_engine import DEFAULT_MIN_DUAL_COVERAGE_RATE
from auto_oe_rewriter.rewrite_version_journal.service import RewriteVersionJournalService

__all__ = [
    "CoverageGap",
    "DEFAULT_MIN_DUAL_COVERAGE_RATE",
    "EpochReconciliationDiff",
    "EpochReconciliationReport",
    "JournalExportResult",
    "ReconciliationCoverage",
    "RewriteJournalReceipt",
    "RewriteVersionJournalService",
]
