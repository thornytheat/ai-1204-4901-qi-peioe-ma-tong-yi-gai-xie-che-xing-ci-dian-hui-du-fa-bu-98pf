"""Offset-preserving automotive query lexer engine (TRAP-45)."""

from __future__ import annotations

import re
import unicodedata

from auto_oe_rewriter.vin_query_lexer.contracts import (
    LexerConfig,
    LexToken,
    ParsedVehicleQuery,
    TokenKind,
    YearSpan,
)


ZERO_WIDTH_CHARS = frozenset({"\u200b", "\u200c", "\u200d", "\ufeff", "\u2060"})
HYPHEN_VARIANTS = frozenset({"-", "－", "—", "–", "‐", "‑", "−"})

YEAR_RANGE_RE = re.compile(r"(?<!\d)(20\d{2})\s*[-~/]\s*(20\d{2})(?:款|年)?(?!\d)")
YEAR_FOUR_RE = re.compile(r"(?<!\d)(20\d{2})(?:款|年)?(?!\d)")
YEAR_TWO_RE = re.compile(r"(?<!\d)([0-2]\d)(?:款|年)")
OE_CODE_RE = re.compile(
    r"(?<![A-Z0-9])(?:[A-Z0-9]{2,5}(?:[-/][A-Z0-9]{2,5}){1,3}|[0-9][A-Z0-9]{7,13})(?![A-Z0-9])"
)
ASCII_WORD_RE = re.compile(r"[A-Z0-9]+(?:-[A-Z0-9]+)*")
CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")


def _is_emoji_or_symbol_noise(ch: str) -> bool:
    """Detect emoji or decorative symbol codepoints that do not belong to query semantics."""
    cp = ord(ch)
    if 0x1F300 <= cp <= 0x1FAFF or 0x2600 <= cp <= 0x27BF:
        return True
    cat = unicodedata.category(ch)
    return cat in {"So", "Cf", "Cc"} and ch not in {"\t", "\n", "\r"}


def build_aligned_stream(raw_query: str) -> tuple[str, list[int], int]:
    """Normalize fullwidth/hyphens/noise while keeping 1:1 codepoint offset map (TRAP-45)."""
    norm_chars: list[str] = []
    orig_indices: list[int] = []
    dropped_noise = 0

    for idx, ch in enumerate(raw_query):
        if ch in ZERO_WIDTH_CHARS or _is_emoji_or_symbol_noise(ch):
            # Replace noise with separator space mapped to the current raw index so adjacent tokens split cleanly.
            if norm_chars and norm_chars[-1] != " ":
                norm_chars.append(" ")
                orig_indices.append(idx)
            dropped_noise += 1
            continue

        if ch in HYPHEN_VARIANTS:
            norm_chars.append("-")
            orig_indices.append(idx)
            continue

        if ch == "\u3000" or ch.isspace():
            norm_chars.append(" ")
            orig_indices.append(idx)
            continue

        # Apply single-char NFKC folding while mapping every emitted char back to idx.
        folded = unicodedata.normalize("NFKC", ch)
        for fch in folded:
            if fch in HYPHEN_VARIANTS:
                norm_chars.append("-")
                orig_indices.append(idx)
            else:
                norm_chars.append(fch.upper() if fch.isascii() else fch)
                orig_indices.append(idx)

    return "".join(norm_chars), orig_indices, dropped_noise


def _project_span(raw_query: str, orig_indices: list[int], start: int, end: int) -> tuple[int, int, str]:
    """Project a normalized-stream half-open span [start, end) back to exact raw_query offsets."""
    if start >= end or not orig_indices:
        return 0, 0, ""
    raw_start = orig_indices[start]
    raw_end = orig_indices[end - 1] + 1
    return raw_start, raw_end, raw_query[raw_start:raw_end]


def _claim_span(occupied: list[bool], start: int, end: int) -> bool:
    """Return True and mark [start, end) occupied if completely free."""
    if start < 0 or end > len(occupied) or start >= end:
        return False
    if any(occupied[pos] for pos in range(start, end)):
        return False
    for pos in range(start, end):
        occupied[pos] = True
    return True


def _normalize_oe_code(raw_oe: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", raw_oe.upper())


class VinQueryLexerEngine:
    """Deterministic character-offset-aligned lexer for mixed CJK/ASCII OE queries."""

    def __init__(self, config: LexerConfig) -> None:
        self.config = config
        self._brands = sorted(config.known_brands, key=len, reverse=True)
        self._series = sorted((s.upper() if s.isascii() else s for s in config.known_series), key=len, reverse=True)
        self._engines = sorted((e.upper() for e in config.known_engines), key=len, reverse=True)
        self._positions = sorted(config.known_positions, key=len, reverse=True)
        self._part_terms = sorted(config.known_part_categories.keys(), key=len, reverse=True)

    def _scan_dictionary_terms(
        self,
        stream: str,
        raw_query: str,
        orig_indices: list[int],
        occupied: list[bool],
        terms: list[str],
        kind: TokenKind,
        canonical_map: dict[str, str] | None = None,
        ascii_boundary: bool = False,
    ) -> list[LexToken]:
        found: list[LexToken] = []
        for term in terms:
            if not term:
                continue
            search_from = 0
            tlen = len(term)
            while True:
                pos = stream.find(term, search_from)
                if pos == -1:
                    break
                end = pos + tlen
                search_from = pos + 1
                if ascii_boundary and term.isascii():
                    left_ok = pos == 0 or not stream[pos - 1].isalnum()
                    right_ok = end == len(stream) or not stream[end].isalnum()
                    if not (left_ok and right_ok):
                        continue
                if _claim_span(occupied, pos, end):
                    raw_s, raw_e, surface = _project_span(raw_query, orig_indices, pos, end)
                    canonical = canonical_map.get(term) if canonical_map else term
                    found.append(
                        LexToken(
                            kind=kind,
                            normalized=canonical or term,
                            raw_surface=surface,
                            raw_start=raw_s,
                            raw_end=raw_e,
                            canonical_hint=canonical,
                        )
                    )
        return found

    def lex(self, raw_query: str) -> ParsedVehicleQuery:
        """Lex raw garage query into structured vehicle/OE tokens with verified raw spans."""
        stream, orig_indices, dropped_noise = build_aligned_stream(raw_query)
        occupied = [False] * len(stream)
        tokens: list[LexToken] = []
        year_span: YearSpan | None = None

        # 1. Extract model year intervals before OE numbers so "2020-2022" is not misread as OE code.
        for match in YEAR_RANGE_RE.finditer(stream):
            y1, y2 = int(match.group(1)), int(match.group(2))
            if 1995 <= y1 <= y2 <= 2035 and _claim_span(occupied, match.start(), match.end()):
                raw_s, raw_e, surface = _project_span(raw_query, orig_indices, match.start(), match.end())
                year_span = YearSpan(year_start=y1, year_end=y2)
                tokens.append(LexToken(TokenKind.YEAR, f"{y1}-{y2}", surface, raw_s, raw_e))

        for match in YEAR_FOUR_RE.finditer(stream):
            y = int(match.group(1))
            if 1995 <= y <= 2035 and _claim_span(occupied, match.start(), match.end()):
                raw_s, raw_e, surface = _project_span(raw_query, orig_indices, match.start(), match.end())
                if year_span is None:
                    year_span = YearSpan(year_start=y, year_end=y)
                tokens.append(LexToken(TokenKind.YEAR, str(y), surface, raw_s, raw_e))

        for match in YEAR_TWO_RE.finditer(stream):
            y = 2000 + int(match.group(1))
            if 2000 <= y <= 2035 and _claim_span(occupied, match.start(), match.end()):
                raw_s, raw_e, surface = _project_span(raw_query, orig_indices, match.start(), match.end())
                if year_span is None:
                    year_span = YearSpan(year_start=y, year_end=y)
                tokens.append(LexToken(TokenKind.YEAR, str(y), surface, raw_s, raw_e))

        # 2. Extract engine codes & OE part codes.
        tokens.extend(
            self._scan_dictionary_terms(
                stream, raw_query, orig_indices, occupied, self._engines, TokenKind.ENGINE, ascii_boundary=True
            )
        )

        for match in OE_CODE_RE.finditer(stream):
            compact = _normalize_oe_code(match.group(0))
            if len(compact) >= 7 and any(ch.isdigit() for ch in compact):
                if _claim_span(occupied, match.start(), match.end()):
                    raw_s, raw_e, surface = _project_span(raw_query, orig_indices, match.start(), match.end())
                    tokens.append(LexToken(TokenKind.OE_CODE, compact, surface, raw_s, raw_e, canonical_hint=compact))

        # 3. Extract brands, series, part categories, and mounting positions.
        tokens.extend(
            self._scan_dictionary_terms(
                stream, raw_query, orig_indices, occupied, self._brands, TokenKind.BRAND
            )
        )
        tokens.extend(
            self._scan_dictionary_terms(
                stream, raw_query, orig_indices, occupied, self._series, TokenKind.SERIES, ascii_boundary=True
            )
        )
        tokens.extend(
            self._scan_dictionary_terms(
                stream,
                raw_query,
                orig_indices,
                occupied,
                self._part_terms,
                TokenKind.PART_CATEGORY,
                canonical_map=self.config.known_part_categories,
            )
        )
        tokens.extend(
            self._scan_dictionary_terms(
                stream, raw_query, orig_indices, occupied, self._positions, TokenKind.POSITION
            )
        )

        # 4. Collect residual unclaimed CJK or ASCII runs as UNKNOWN tokens for OOD analysis.
        for pattern in (ASCII_WORD_RE, CJK_RUN_RE):
            for match in pattern.finditer(stream):
                seg_start = None
                for pos in range(match.start(), match.end() + 1):
                    is_free = pos < match.end() and not occupied[pos]
                    if is_free and seg_start is None:
                        seg_start = pos
                    elif not is_free and seg_start is not None:
                        seg_text = stream[seg_start:pos].strip("-")
                        if seg_text and _claim_span(occupied, seg_start, pos):
                            raw_s, raw_e, surface = _project_span(raw_query, orig_indices, seg_start, pos)
                            tokens.append(LexToken(TokenKind.UNKNOWN, seg_text, surface, raw_s, raw_e))
                        seg_start = None

        tokens.sort(key=lambda item: (item.raw_start, item.raw_end))
        offsets_verified = all(tok.verify_alignment(raw_query) for tok in tokens)

        brand = next((t.normalized for t in tokens if t.kind is TokenKind.BRAND), None)
        series = next((t.normalized for t in tokens if t.kind is TokenKind.SERIES), None)
        engine = next((t.normalized for t in tokens if t.kind is TokenKind.ENGINE), None)
        part_categories = tuple(dict.fromkeys(t.normalized for t in tokens if t.kind is TokenKind.PART_CATEGORY))
        positions = tuple(dict.fromkeys(t.normalized for t in tokens if t.kind is TokenKind.POSITION))
        oe_codes = tuple(dict.fromkeys(t.normalized for t in tokens if t.kind is TokenKind.OE_CODE))
        unknown_tokens = tuple(t.normalized for t in tokens if t.kind is TokenKind.UNKNOWN)
        normalized_query = " ".join(t.normalized for t in tokens)

        return ParsedVehicleQuery(
            raw_query=raw_query,
            normalized_query=normalized_query,
            tokens=tuple(tokens),
            brand=brand,
            series=series,
            engine=engine,
            year_span=year_span,
            part_categories=part_categories,
            positions=positions,
            oe_codes=oe_codes,
            unknown_tokens=unknown_tokens,
            dropped_noise_chars=dropped_noise,
            offsets_verified=offsets_verified,
        )
