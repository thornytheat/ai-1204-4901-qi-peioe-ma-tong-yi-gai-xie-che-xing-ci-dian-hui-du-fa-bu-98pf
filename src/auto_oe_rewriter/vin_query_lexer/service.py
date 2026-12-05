"""Public service facade for M1: VIN/OE query lexing and offset verification."""

from __future__ import annotations

from typing import Any

from auto_oe_rewriter.vin_query_lexer.contracts import (
    LexerConfig,
    LexToken,
    ParsedVehicleQuery,
    TokenKind,
)
from auto_oe_rewriter.vin_query_lexer.lexer_engine import VinQueryLexerEngine


class VinQueryLexerService:
    """Stateless service orchestrating vehicle/OE query normalization and alignment audits."""

    def __init__(self, config: LexerConfig) -> None:
        self._config = config
        self._engine = VinQueryLexerEngine(config)

    @classmethod
    def from_policy(cls, policy: dict[str, Any]) -> "VinQueryLexerService":
        return cls(LexerConfig.from_policy(policy))

    @property
    def config(self) -> LexerConfig:
        return self._config

    def parse(self, raw_query: str) -> ParsedVehicleQuery:
        """Parse a single raw repair-shop search query into aligned domain tokens."""
        if not isinstance(raw_query, str):
            raise TypeError("raw_query must be a str")
        return self._engine.lex(raw_query)

    def parse_batch(self, raw_queries: list[str]) -> list[ParsedVehicleQuery]:
        """Parse multiple queries deterministically while preserving input order."""
        return [self.parse(query) for query in raw_queries]

    def verify_raw_highlights(self, parsed: ParsedVehicleQuery) -> dict[str, Any]:
        """Audit that every token span slices back to the exact original substring."""
        mismatches: list[dict[str, Any]] = []
        highlights: list[dict[str, Any]] = []
        for token in parsed.tokens:
            sliced = parsed.raw_query[token.raw_start : token.raw_end]
            matched = sliced == token.raw_surface
            entry = {
                "kind": token.kind.value,
                "normalized": token.normalized,
                "raw_start": token.raw_start,
                "raw_end": token.raw_end,
                "sliced": sliced,
                "matched": matched,
            }
            highlights.append(entry)
            if not matched:
                mismatches.append(entry)
        return {
            "raw_query": parsed.raw_query,
            "token_count": len(parsed.tokens),
            "all_matched": len(mismatches) == 0,
            "mismatches": mismatches,
            "highlights": highlights,
        }

    def summarize_coverage(self, parsed: ParsedVehicleQuery) -> dict[str, Any]:
        """Compute lexical coverage metrics used by upstream quality checks and OOD diagnostics."""
        total = len(parsed.tokens)
        recognized = sum(1 for tok in parsed.tokens if tok.kind is not TokenKind.UNKNOWN)
        ratio = round(recognized / total, 4) if total > 0 else 0.0
        return {
            "total_tokens": total,
            "recognized_tokens": recognized,
            "unknown_tokens": len(parsed.unknown_tokens),
            "coverage_ratio": ratio,
            "has_vehicle_anchor": bool(parsed.brand or parsed.series or parsed.engine),
            "has_part_anchor": bool(parsed.part_categories or parsed.oe_codes),
            "dropped_noise_chars": parsed.dropped_noise_chars,
        }

    def extract_tokens_by_kind(self, parsed: ParsedVehicleQuery, kind: TokenKind) -> tuple[LexToken, ...]:
        """Return tokens filtered by a specific TokenKind in original offset order."""
        return tuple(tok for tok in parsed.tokens if tok.kind is kind)
