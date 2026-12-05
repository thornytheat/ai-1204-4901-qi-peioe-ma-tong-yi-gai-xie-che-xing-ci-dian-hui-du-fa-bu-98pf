"""Typed contracts for automotive OE query lexing and offset alignment."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class TokenKind(str, Enum):
    """Semantic categories assigned during garage query lexing."""

    BRAND = "BRAND"
    SERIES = "SERIES"
    ENGINE = "ENGINE"
    YEAR = "YEAR"
    OE_CODE = "OE_CODE"
    POSITION = "POSITION"
    PART_CATEGORY = "PART_CATEGORY"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class YearSpan:
    """Normalized vehicle model year interval extracted from a query."""

    year_start: int
    year_end: int

    def contains(self, year: int) -> bool:
        return self.year_start <= year <= self.year_end

    def to_dict(self) -> dict[str, int]:
        return {"year_start": self.year_start, "year_end": self.year_end}


@dataclass(frozen=True)
class LexToken:
    """Single token carrying both normalized value and exact raw codepoint offsets."""

    kind: TokenKind
    normalized: str
    raw_surface: str
    raw_start: int
    raw_end: int
    canonical_hint: str | None = None

    def verify_alignment(self, raw_query: str) -> bool:
        """Confirm raw_query[raw_start:raw_end] matches raw_surface verbatim."""
        if self.raw_start < 0 or self.raw_end > len(raw_query) or self.raw_start >= self.raw_end:
            return False
        return raw_query[self.raw_start : self.raw_end] == self.raw_surface

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "normalized": self.normalized,
            "raw_surface": self.raw_surface,
            "raw_start": self.raw_start,
            "raw_end": self.raw_end,
            "canonical_hint": self.canonical_hint,
        }


@dataclass(frozen=True)
class LexerConfig:
    """Domain vocabularies used by the automotive query lexer."""

    known_brands: tuple[str, ...] = ()
    known_series: tuple[str, ...] = ()
    known_engines: tuple[str, ...] = ()
    known_positions: tuple[str, ...] = ()
    known_part_categories: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_policy(cls, policy: dict[str, Any]) -> "LexerConfig":
        section = policy.get("lexer") or {}
        return cls(
            known_brands=tuple(section.get("known_brands") or ()),
            known_series=tuple(section.get("known_series") or ()),
            known_engines=tuple(section.get("known_engines") or ()),
            known_positions=tuple(section.get("known_positions") or ()),
            known_part_categories=dict(section.get("known_part_categories") or {}),
        )


@dataclass(frozen=True)
class ParsedVehicleQuery:
    """Structured parse output with alignment audit stats for downstream modules."""

    raw_query: str
    normalized_query: str
    tokens: tuple[LexToken, ...]
    brand: str | None
    series: str | None
    engine: str | None
    year_span: YearSpan | None
    part_categories: tuple[str, ...]
    positions: tuple[str, ...]
    oe_codes: tuple[str, ...]
    unknown_tokens: tuple[str, ...]
    dropped_noise_chars: int
    offsets_verified: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_query": self.raw_query,
            "normalized_query": self.normalized_query,
            "tokens": [tok.to_dict() for tok in self.tokens],
            "brand": self.brand,
            "series": self.series,
            "engine": self.engine,
            "year_span": self.year_span.to_dict() if self.year_span else None,
            "part_categories": list(self.part_categories),
            "positions": list(self.positions),
            "oe_codes": list(self.oe_codes),
            "unknown_tokens": list(self.unknown_tokens),
            "dropped_noise_chars": self.dropped_noise_chars,
            "offsets_verified": self.offsets_verified,
        }
