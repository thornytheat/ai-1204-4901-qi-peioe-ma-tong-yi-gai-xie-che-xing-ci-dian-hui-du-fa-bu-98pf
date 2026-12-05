"""Public facade for M2: OE part-number synonym equivalence graph."""

from __future__ import annotations

from auto_oe_rewriter.oe_alias_graph.contracts import (
    AliasEdgeSpec,
    AliasResolutionResult,
    EpochFingerprintMismatchError,
    EquivalenceCluster,
    OeNodeSpec,
    OeTier,
)
from auto_oe_rewriter.oe_alias_graph.service import OeAliasGraphService

__all__ = [
    "AliasEdgeSpec",
    "AliasResolutionResult",
    "EpochFingerprintMismatchError",
    "EquivalenceCluster",
    "OeAliasGraphService",
    "OeNodeSpec",
    "OeTier",
]
