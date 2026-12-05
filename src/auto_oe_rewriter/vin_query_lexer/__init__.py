"""Public facade for M1: VIN/OE query lexer and offset-preserving normalizer."""

from __future__ import annotations

from auto_oe_rewriter.vin_query_lexer.contracts import (
    LexerConfig,
    LexToken,
    ParsedVehicleQuery,
    TokenKind,
    YearSpan,
)
from auto_oe_rewriter.vin_query_lexer.service import VinQueryLexerService

__all__ = [
    "LexerConfig",
    "LexToken",
    "ParsedVehicleQuery",
    "TokenKind",
    "VinQueryLexerService",
    "YearSpan",
]
