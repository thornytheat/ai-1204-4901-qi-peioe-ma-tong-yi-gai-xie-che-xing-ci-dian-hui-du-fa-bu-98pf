"""Typed contracts for OE part-number equivalence classes and canonical resolution."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any


class OeTier(str, Enum):
    """Authority rank of an OE part number for deterministic canonical selection."""

    OEM_CURRENT = "OEM_CURRENT"
    OES = "OES"
    AFTERMARKET = "AFTERMARKET"
    LEGACY = "LEGACY"
    UNKNOWN = "UNKNOWN"


TIER_RANK_ORDER: dict[OeTier, int] = {
    OeTier.OEM_CURRENT: 0,
    OeTier.OES: 1,
    OeTier.AFTERMARKET: 2,
    OeTier.LEGACY: 3,
    OeTier.UNKNOWN: 4,
}


class EpochFingerprintMismatchError(RuntimeError):
    """Raised when an alias graph is queried against a mismatched lexicon epoch fingerprint."""


@dataclass(frozen=True)
class OeNodeSpec:
    """Normalized OE part node metadata inside a lexicon snapshot."""

    oe_code: str
    tier: OeTier
    revision_date: str
    part_category: str

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "OeNodeSpec":
        raw_tier = str(data.get("tier", OeTier.UNKNOWN.value)).strip().upper()
        try:
            tier = OeTier(raw_tier)
        except ValueError:
            tier = OeTier.UNKNOWN
        return cls(
            oe_code=str(data["oe_code"]).strip().upper().replace("-", ""),
            tier=tier,
            revision_date=str(data.get("revision_date", "1970-01-01")).strip(),
            part_category=str(data.get("part_category", "UNKNOWN")).strip().upper(),
        )

    def to_dict(self) -> dict[str, str]:
        return {
            "oe_code": self.oe_code,
            "tier": self.tier.value,
            "revision_date": self.revision_date,
            "part_category": self.part_category,
        }


@dataclass(frozen=True)
class AliasEdgeSpec:
    """Directed or undirected synonym/supersession relation between two OE codes."""

    source_oe: str
    target_oe: str
    relation: str
    confidence: float

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AliasEdgeSpec":
        return cls(
            source_oe=str(data["source_oe"]).strip().upper().replace("-", ""),
            target_oe=str(data["target_oe"]).strip().upper().replace("-", ""),
            relation=str(data.get("relation", "INTERCHANGE")).strip().upper(),
            confidence=float(data.get("confidence", 0.9)),
        )


@dataclass(frozen=True)
class EquivalenceCluster:
    """Transitive synonym equivalence cluster with one deterministic canonical OE code."""

    cluster_id: str
    canonical_oe: str
    members: tuple[str, ...]
    part_category: str
    avg_edge_confidence: float
    has_cycle: bool
    supersession_chain: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "cluster_id": self.cluster_id,
            "canonical_oe": self.canonical_oe,
            "members": list(self.members),
            "part_category": self.part_category,
            "avg_edge_confidence": self.avg_edge_confidence,
            "has_cycle": self.has_cycle,
            "supersession_chain": list(self.supersession_chain),
        }


@dataclass(frozen=True)
class AliasResolutionResult:
    """Lookup outcome mapping a queried OE code to its canonical OE and sibling aliases."""

    queried_oe: str
    canonical_oe: str
    cluster_id: str | None
    synonyms: tuple[str, ...]
    part_category: str
    resolved: bool
    hop_distance: int
    epoch_id: str
    epoch_fingerprint: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "queried_oe": self.queried_oe,
            "canonical_oe": self.canonical_oe,
            "cluster_id": self.cluster_id,
            "synonyms": list(self.synonyms),
            "part_category": self.part_category,
            "resolved": self.resolved,
            "hop_distance": self.hop_distance,
            "epoch_id": self.epoch_id,
            "epoch_fingerprint": self.epoch_fingerprint,
        }
