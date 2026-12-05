"""Unit tests for M1: vin_query_lexer (TRAP-45 character-level offset alignment)."""

from __future__ import annotations

import unittest

from auto_oe_rewriter.core import load_policy_config
from auto_oe_rewriter.vin_query_lexer import (
    LexerConfig,
    TokenKind,
    VinQueryLexerService,
)


class TestVinQueryLexer(unittest.TestCase):
    """Verify mixed CJK/ASCII/fullwidth/emoji lexing and raw codepoint span preservation."""

    def setUp(self) -> None:
        self.policy = load_policy_config()
        self.service = VinQueryLexerService.from_policy(self.policy)

    def test_standard_garage_query_tokenization(self) -> None:
        raw = "大众 帕萨特 2019款 EA888 06H-115-561B 机油滤芯"
        parsed = self.service.parse(raw)
        self.assertEqual(parsed.brand, "大众")
        self.assertEqual(parsed.series, "帕萨特")
        self.assertEqual(parsed.engine, "EA888")
        self.assertIsNotNone(parsed.year_span)
        assert parsed.year_span is not None
        self.assertEqual((parsed.year_span.year_start, parsed.year_span.year_end), (2019, 2019))
        self.assertIn("06H115561B", parsed.oe_codes)
        self.assertIn("OIL_FILTER", parsed.part_categories)
        self.assertTrue(parsed.offsets_verified)

    def test_trap45_fullwidth_emoji_zwsp_exact_offsets(self) -> None:
        """TRAP-45: fullwidth digits/letters, emojis, and ZWSP must not drift raw_start/raw_end spans."""
        raw = "大众🚗帕萨特　２０１９款\u200b ０６Ｈ－１１５－５６１Ｂ 机油格"
        parsed = self.service.parse(raw)
        self.assertTrue(parsed.offsets_verified)
        self.assertGreaterEqual(parsed.dropped_noise_chars, 2)
        self.assertIn("06H115561B", parsed.oe_codes)
        self.assertEqual(parsed.brand, "大众")
        self.assertEqual(parsed.series, "帕萨特")

        audit = self.service.verify_raw_highlights(parsed)
        self.assertTrue(audit["all_matched"])
        self.assertEqual(audit["mismatches"], [])

        oe_tokens = self.service.extract_tokens_by_kind(parsed, TokenKind.OE_CODE)
        self.assertEqual(len(oe_tokens), 1)
        oe_tok = oe_tokens[0]
        self.assertEqual(raw[oe_tok.raw_start : oe_tok.raw_end], "０６Ｈ－１１５－５６１Ｂ")
        self.assertEqual(oe_tok.normalized, "06H115561B")

    def test_year_range_not_misclassified_as_oe_code(self) -> None:
        raw = "奥迪 A4L 2020-2022 前刹车片 8W0-698-151-AC"
        parsed = self.service.parse(raw)
        self.assertIsNotNone(parsed.year_span)
        assert parsed.year_span is not None
        self.assertEqual((parsed.year_span.year_start, parsed.year_span.year_end), (2020, 2022))
        self.assertEqual(parsed.oe_codes, ("8W0698151AC",))
        self.assertIn("前", parsed.positions)
        self.assertIn("BRAKE_PAD", parsed.part_categories)
        self.assertTrue(parsed.offsets_verified)

    def test_two_digit_model_year_normalization(self) -> None:
        raw = "大众 迈腾 18款 EA211 火花塞 04E-905-612C"
        parsed = self.service.parse(raw)
        self.assertIsNotNone(parsed.year_span)
        assert parsed.year_span is not None
        self.assertEqual((parsed.year_span.year_start, parsed.year_span.year_end), (2018, 2018))
        self.assertEqual(parsed.engine, "EA211")
        self.assertIn("SPARK_PLUG", parsed.part_categories)
        self.assertTrue(parsed.offsets_verified)

    def test_variant_em_dash_hyphens_and_duplicate_terms(self) -> None:
        raw = "奥迪 A6L 2019款 EA888 06H—115—561 机滤 机滤"
        parsed = self.service.parse(raw)
        self.assertEqual(parsed.oe_codes, ("06H115561",))
        self.assertEqual(parsed.part_categories, ("OIL_FILTER",))
        self.assertTrue(parsed.offsets_verified)
        for tok in parsed.tokens:
            self.assertTrue(tok.verify_alignment(raw))

    def test_blank_and_punctuation_only_query(self) -> None:
        raw = "   \u200b\t  ---  "
        parsed = self.service.parse(raw)
        self.assertEqual(parsed.tokens, ())
        self.assertEqual(parsed.normalized_query, "")
        self.assertTrue(parsed.offsets_verified)
        cov = self.service.summarize_coverage(parsed)
        self.assertEqual(cov["coverage_ratio"], 0.0)
        self.assertFalse(cov["has_vehicle_anchor"])

    def test_unknown_tokens_and_batch_lexing(self) -> None:
        batch = self.service.parse_batch(
            [
                "火星探测车 ZZZ999 超导磁悬浮轴承",
                "宝马 3系 2020款 B48 前制动片 3411-6889-570",
            ]
        )
        self.assertEqual(len(batch), 2)
        self.assertGreater(len(batch[0].unknown_tokens), 0)
        cov0 = self.service.summarize_coverage(batch[0])
        self.assertFalse(cov0["has_vehicle_anchor"])
        self.assertEqual(batch[1].brand, "宝马")
        self.assertIn("34116889570", batch[1].oe_codes)
        with self.assertRaises(TypeError):
            self.service.parse(12345)  # type: ignore[arg-type]

    def test_custom_lexer_config_isolation(self) -> None:
        custom = VinQueryLexerService(
            LexerConfig(
                known_brands=("沃尔沃",),
                known_series=("XC60",),
                known_engines=("B4204T",),
                known_positions=("左前",),
                known_part_categories={"减震器": "SHOCK_ABSORBER"},
            )
        )
        parsed = custom.parse("沃尔沃 XC60 B4204T 左前减震器 31429-112")
        self.assertEqual(parsed.brand, "沃尔沃")
        self.assertEqual(parsed.series, "XC60")
        self.assertEqual(parsed.engine, "B4204T")
        self.assertEqual(parsed.positions, ("左前",))
        self.assertEqual(parsed.oe_codes, ("31429112",))
        self.assertTrue(parsed.offsets_verified)


if __name__ == "__main__":
    unittest.main()
