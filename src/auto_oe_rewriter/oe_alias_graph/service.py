"""Public service facade for M2: OE synonym equivalence closure bound to lexicon epochs."""

from __future__ import annotations

from typing import Any

from auto_oe_rewriter.dict_epoch_gate.contracts import ActiveLexiconSnapshot
from auto_oe_rewriter.oe_alias_graph.contracts import (
    AliasEdgeSpec,
    AliasResolutionResult,
    EpochFingerprintMismatchError,
    EquivalenceCluster,
    OeNodeSpec,
)
from auto_oe_rewriter.oe_alias_graph.equivalence_engine import OeEquivalenceEngine


class OeAliasGraphService:
    """Builds and queries deterministic OE equivalence clusters bound to a verified epoch."""

    def __init__(self, snapshot: ActiveLexiconSnapshot) -> None:
        self._snapshot = snapshot
        nodes = tuple(OeNodeSpec.from_dict(item) for item in snapshot.oe_nodes)
        edges = tuple(AliasEdgeSpec.from_dict(item) for item in snapshot.alias_edges)
        self._engine = OeEquivalenceEngine(
            epoch_id=snapshot.epoch_id,
            epoch_fingerprint=snapshot.epoch_fingerprint,
            nodes=nodes,
            edges=edges,
        )

    @property
    def epoch_id(self) -> str:
        return self._snapshot.epoch_id

    @property
    def epoch_fingerprint(self) -> str:
        return self._snapshot.epoch_fingerprint

    def verify_epoch_fingerprint(self, expected_fingerprint: str) -> None:
        """Guard against stale graph lookups when upstream lexicon epoch has changed."""
        if expected_fingerprint != self._snapshot.epoch_fingerprint:
            raise EpochFingerprintMismatchError(
                f"Alias graph bound to {self._snapshot.epoch_fingerprint}, expected {expected_fingerprint}"
            )

    def resolve(
        self,
        oe_code: str,
        *,
        expected_epoch_fingerprint: str | None = None,
    ) -> AliasResolutionResult:
        """Resolve one OE code to its canonical representative and full equivalence class."""
        if expected_epoch_fingerprint is not None:
            self.verify_epoch_fingerprint(expected_epoch_fingerprint)
        return self._engine.resolve_oe(oe_code)

    def resolve_many(
        self,
        oe_codes: tuple[str, ...] | list[str],
        *,
        expected_epoch_fingerprint: str | None = None,
    ) -> list[AliasResolutionResult]:
        if expected_epoch_fingerprint is not None:
            self.verify_epoch_fingerprint(expected_epoch_fingerprint)
        return [self._engine.resolve_oe(code) for code in oe_codes]

    def list_clusters(self) -> tuple[EquivalenceCluster, ...]:
        return self._engine.list_clusters()

    def clusters_for_category(self, part_category: str) -> tuple[EquivalenceCluster, ...]:
        return self._engine.clusters_for_category(part_category)

    def summary(self) -> dict[str, Any]:
        clusters = self._engine.list_clusters()
        return {
            "epoch_id": self._snapshot.epoch_id,
            "epoch_fingerprint": self._snapshot.epoch_fingerprint,
            "cluster_count": len(clusters),
            "total_oe_codes": sum(len(c.members) for c in clusters),
            "cyclic_clusters": [c.cluster_id for c in clusters if c.has_cycle],
            "canonical_representatives": [c.canonical_oe for c in clusters],
        }
