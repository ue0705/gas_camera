"""本地 OCR 交叉檢查：前處理、對位、和樣本比對的四種結論。"""

import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

from gas_meter.config import DigitLayout, OcrSettings, load_config
from gas_meter.decimals import DecimalReading
from gas_meter.digits import DigitMatch, Reading
from gas_meter.ocr import (
    OcrDigit,
    OcrSymbol,
    apply_integer_rescue,
    assign_symbols,
    cross_check_decimals,
    cross_check_integers,
    integer_band,
    preprocess_counter,
    recognize_counter,
    recognize_one,
    reconcile_decimals,
    reconcile_integer,
    tessdata_dir,
)

FIXTURES = Path(__file__).parent / "fixtures"
MIN_SCORE, MIN_MARGIN = 0.95, 0.04
RELAXED_SCORE, RELAXED_MARGIN = 0.85, 0.20


def _reading(matches) -> Reading:
    return Reading(matches, False)


def _confident(digit, score=0.99, second=0.40) -> DigitMatch:
    return DigitMatch(digit, score, second, (digit + 3) % 10)


def _unsure(digit=5, score=0.50, second=0.48) -> DigitMatch:
    return DigitMatch(digit, score, second, (digit + 1) % 10)


class PreprocessTests(unittest.TestCase):
    def test_white_glyph_on_black_becomes_black_ink_with_white_border(self):
        img = np.zeros((40, 80), np.uint8)
        img[10:30, 20:40] = 230
        prepared = preprocess_counter(img, scale=4, border=16)
        self.assertGreater(prepared.image.shape[0], img.shape[0])
        self.assertEqual(int(prepared.image[0, 0]), 255)
        self.assertEqual(int(prepared.image[-1, -1]), 255)
        # 放大後筆畫落在邊框內側，應該是黑的
        y = 16 + 20 * 4
        x = 16 + 30 * 4
        self.assertLess(int(prepared.image[y, x]), 128)

    def test_empty_image_is_blank_white(self):
        prepared = preprocess_counter(np.zeros((0, 0), np.uint8))
        self.assertEqual(int(prepared.image[0, 0]), 255)
        self.assertGreater(float(prepared.image.mean()), 250)


class AssignTests(unittest.TestCase):
    def test_four_confident_symbols_keep_left_to_right_order(self):
        symbols = [
            OcrSymbol("6", 90, 90, 110),
            OcrSymbol("1", 99, 0, 10),
            OcrSymbol("5", 95, 30, 50),
            OcrSymbol("3", 93, 60, 80),
        ]
        digits = assign_symbols(symbols, 4, 0, 120, 70)
        self.assertEqual([d.digit for d in digits], [1, 5, 3, 6])

    def test_low_confidence_extra_is_ignored_when_four_remain(self):
        symbols = [
            OcrSymbol("1", 98, 0, 20),
            OcrSymbol("5", 90, 30, 50),
            OcrSymbol("3", 96, 60, 80),
            OcrSymbol("6", 88, 90, 110),
            OcrSymbol("0", 41, 130, 200),
        ]
        digits = assign_symbols(symbols, 4, 0, 220, 70)
        self.assertEqual([d.digit for d in digits], [1, 5, 3, 6])

    def test_two_symbols_in_one_slot_are_uncertain(self):
        symbols = [
            OcrSymbol("1", 99, 0, 20),
            OcrSymbol("5", 99, 22, 40),
        ]
        digits = assign_symbols(symbols, 4, 0, 160, 70)
        self.assertIsNone(digits[0].digit)
        self.assertTrue(all(d.digit is None for d in digits[1:]))

    def test_symbols_below_threshold_do_not_count(self):
        symbols = [OcrSymbol(str(d), 50, i * 30, i * 30 + 20) for i, d in enumerate((1, 5, 3, 6))]
        digits = assign_symbols(symbols, 4, 0, 120, 70)
        self.assertTrue(all(d.digit is None for d in digits))


class ReconcileTests(unittest.TestCase):
    def test_both_confident_and_equal_agrees(self):
        template = [(1, True), (5, True), (3, True), (6, True)]
        ocr = [OcrDigit(1, 99), OcrDigit(5, 98), OcrDigit(3, 97), OcrDigit(6, 90)]
        got = reconcile_integer(template, ocr)
        self.assertEqual(got.action, "agree")
        self.assertIn("模板與 OCR 一致", got.note)
        self.assertEqual(got.digits, (1, 5, 3, 6))
        self.assertFalse(any(got.filled))

    def test_template_confident_ocr_uncertain_keeps_template(self):
        template = [(1, True), (5, True), (3, True), (6, True)]
        ocr = [OcrDigit(1, 99), OcrDigit(None, 0), OcrDigit(None, 0), OcrDigit(None, 0)]
        got = reconcile_integer(template, ocr)
        self.assertEqual(got.action, "template")
        self.assertEqual(got.note, "")
        self.assertEqual(got.digits, (1, 5, 3, 6))

    def test_ocr_rescues_uncertain_digits_without_overriding_template(self):
        template = [(1, True), (5, True), (None, False), (None, False)]
        ocr = [OcrDigit(1, 99), OcrDigit(5, 98), OcrDigit(3, 96), OcrDigit(6, 91)]
        got = reconcile_integer(template, ocr)
        self.assertEqual(got.action, "rescue")
        self.assertEqual(got.digits, (1, 5, 3, 6))
        self.assertEqual(got.filled, (False, False, True, True))
        self.assertIn("OCR 協助", got.note)
        self.assertIn("15??", got.note)
        self.assertIn("1536", got.note)

    def test_confident_disagreement_is_a_conflict(self):
        template = [(1, True), (5, True), (3, True), (6, True)]
        ocr = [OcrDigit(1, 99), OcrDigit(5, 98), OcrDigit(8, 96), OcrDigit(6, 91)]
        got = reconcile_integer(template, ocr)
        self.assertEqual(got.action, "conflict")
        self.assertIn("不一致", got.note)
        self.assertIn("第 3 位", got.note)
        self.assertIn("不採用", got.note)
        self.assertFalse(any(got.filled))

    def test_conflict_blocks_rescue_of_other_digits(self):
        template = [(1, True), (5, True), (3, True), (None, False)]
        ocr = [OcrDigit(1, 99), OcrDigit(9, 98), OcrDigit(3, 96), OcrDigit(6, 91)]
        got = reconcile_integer(template, ocr)
        self.assertEqual(got.action, "conflict")
        self.assertIn("第 2 位", got.note)

    def test_partial_ocr_does_not_veto_template(self):
        """夜視實測：模板 1536，OCR 只讀到 1?56 / 18?6，不能把整筆丟掉。"""
        template = [(1, True), (5, True), (3, True), (6, True)]
        cases = (
            [OcrDigit(1, 94), OcrDigit(None, 0), OcrDigit(5, 96), OcrDigit(6, 91)],
            [OcrDigit(1, 99), OcrDigit(8, 94), OcrDigit(None, 0), OcrDigit(6, 90)],
        )
        for ocr in cases:
            got = reconcile_integer(template, ocr)
            shown = "".join(str(d.digit) if d.digit is not None else "?" for d in ocr)
            self.assertEqual(got.action, "template", shown)
            self.assertEqual(got.digits, (1, 5, 3, 6), shown)
            self.assertFalse(any(got.filled), shown)
            self.assertIn(shown, got.note, shown)
            self.assertIn("沒讀完整", got.note, shown)
            self.assertIn("不否決", got.note, shown)
            self.assertNotIn("不採用", got.note, shown)

    def test_partial_ocr_does_not_fill_a_template_gap(self):
        # 缺一格時對位會漂（5 落到 3 的位置）。有 ? 就不補，也不否決。
        template = [(1, True), (5, True), (None, False), (6, True)]
        ocr = [OcrDigit(1, 99), OcrDigit(None, 0), OcrDigit(5, 96), OcrDigit(6, 91)]
        got = reconcile_integer(template, ocr)
        self.assertEqual(got.action, "template")
        self.assertEqual(got.digits, (1, 5, None, 6))
        self.assertFalse(any(got.filled))
        self.assertNotIn("不採用", got.note)

    def test_low_confidence_disagreement_keeps_template(self):
        template = [(1, True), (5, True), (3, True), (6, True)]
        ocr = [OcrDigit(1, 99), OcrDigit(8, 94), OcrDigit(3, 96), OcrDigit(6, 85)]
        got = reconcile_integer(template, ocr, veto_confidence=90)
        self.assertEqual(got.action, "template")
        self.assertEqual(got.digits, (1, 5, 3, 6))
        self.assertIn("1836", got.note)
        self.assertIn("第 2 位", got.note)
        self.assertIn("信心不足", got.note)
        self.assertIn("維持模板", got.note)
        self.assertNotIn("不採用", got.note)
        self.assertFalse(any(got.filled))

    def test_disagreement_at_veto_confidence_still_rejects(self):
        template = [(1, True), (5, True), (3, True), (6, True)]
        ocr = [OcrDigit(1, 90), OcrDigit(8, 90), OcrDigit(3, 90), OcrDigit(6, 90)]
        got = reconcile_integer(template, ocr, veto_confidence=90)
        self.assertEqual(got.action, "conflict")
        self.assertIn("不採用", got.note)

    def test_agreement_and_rescue_do_not_need_veto_confidence(self):
        template = [(1, True), (5, True), (3, True), (6, True)]
        ocr = [OcrDigit(1, 99), OcrDigit(5, 75), OcrDigit(3, 75), OcrDigit(6, 75)]
        got = reconcile_integer(template, ocr, veto_confidence=90)
        self.assertEqual(got.action, "agree")
        self.assertIn("模板與 OCR 一致", got.note)

        gaps = [(1, True), (5, True), (None, False), (None, False)]
        got = reconcile_integer(gaps, ocr, veto_confidence=90)
        self.assertEqual(got.action, "rescue")
        self.assertEqual(got.digits, (1, 5, 3, 6))

    def test_cross_check_uses_settings_veto_confidence(self):
        reading = _reading([_confident(1), _confident(5), _confident(3), _confident(6)])

        def fake(_band, n, _settings):
            from gas_meter.ocr import OcrLine
            return OcrLine((OcrDigit(1, 99), OcrDigit(8, 99), OcrDigit(3, 99), OcrDigit(6, 80)), "1836")

        kept = cross_check_integers(
            reading, np.zeros((20, 80), np.uint8), OcrSettings(veto_confidence=90),
            MIN_SCORE, MIN_MARGIN, RELAXED_SCORE, RELAXED_MARGIN, recognize=fake)
        self.assertEqual(kept.action, "template")
        self.assertNotIn("不採用", kept.note)
        rejected = cross_check_integers(
            reading, np.zeros((20, 80), np.uint8), OcrSettings(veto_confidence=70),
            MIN_SCORE, MIN_MARGIN, RELAXED_SCORE, RELAXED_MARGIN, recognize=fake)
        self.assertEqual(rejected.action, "conflict")

    def test_incomplete_ocr_does_not_guess_the_gap(self):
        template = [(1, True), (None, False), (3, True), (None, False)]
        ocr = [OcrDigit(1, 99), OcrDigit(None, 0), OcrDigit(3, 96), OcrDigit(6, 91)]
        got = reconcile_integer(template, ocr)
        self.assertEqual(got.action, "template")

    def test_disabled_ocr_does_not_call_the_engine(self):
        def boom(*_a, **_k):
            raise AssertionError("不該呼叫 OCR")

        reading = _reading([_confident(1), _confident(5), _unsure(), _unsure(6)])
        got = cross_check_integers(
            reading, np.zeros((20, 40), np.uint8), OcrSettings(enabled=False),
            MIN_SCORE, MIN_MARGIN, RELAXED_SCORE, RELAXED_MARGIN, recognize=boom)
        self.assertEqual(got.action, "skip")

    def test_rescue_makes_the_reading_confident_and_marks_the_source(self):
        reading = _reading([_confident(1), _confident(5), _unsure(3), DigitMatch(None, 0.0, 0.0)])
        ocr = [OcrDigit(1, 99), OcrDigit(5, 98), OcrDigit(3, 96), OcrDigit(6, 91)]

        def fake(_band, n, _settings):
            from gas_meter.ocr import OcrLine
            return OcrLine(tuple(ocr), "1536")

        got = cross_check_integers(
            reading, np.zeros((20, 80), np.uint8), OcrSettings(),
            MIN_SCORE, MIN_MARGIN, RELAXED_SCORE, RELAXED_MARGIN, recognize=fake)
        self.assertEqual(got.action, "rescue")
        updated = apply_integer_rescue(reading, got)
        self.assertEqual(updated.value(MIN_SCORE, MIN_MARGIN, RELAXED_SCORE, RELAXED_MARGIN), 1536)
        self.assertEqual(updated.text(MIN_SCORE, MIN_MARGIN, RELAXED_SCORE, RELAXED_MARGIN), "1536")
        self.assertEqual(updated.matches[2].source, "ocr")
        self.assertEqual(updated.matches[3].source, "ocr")
        self.assertEqual(updated.matches[0].source, "")
        self.assertIn("OCR", updated.detail())

    def test_apply_leaves_template_and_agree_untouched(self):
        reading = _reading([_confident(1)])
        agree = reconcile_integer([(1, True)], [OcrDigit(1, 99)])
        self.assertIs(apply_integer_rescue(reading, agree), reading)


class DecimalReconcileTests(unittest.TestCase):
    def test_agreement(self):
        text, note, filled = reconcile_decimals("06", [OcrDigit(0, 90), OcrDigit(6, 92)])
        self.assertEqual(text, "06")
        self.assertIn("小數模板與 OCR 一致", note)
        self.assertFalse(any(filled))

    def test_rescue_only_fills_from_the_left(self):
        text, note, filled = reconcile_decimals("??", [OcrDigit(0, 90), OcrDigit(6, 92)])
        self.assertEqual(text, "06")
        self.assertEqual(filled, (True, True))
        self.assertIn("小數 OCR 協助", note)

        text, note, filled = reconcile_decimals("??", [OcrDigit(None, 0), OcrDigit(6, 92)])
        self.assertEqual(text, "??")
        self.assertFalse(any(filled))
        self.assertEqual(note, "")

    def test_conflict_keeps_template_decimals(self):
        text, note, filled = reconcile_decimals("46", [OcrDigit(4, 90), OcrDigit(0, 93)])
        self.assertEqual(text, "46")
        self.assertIn("不採用 OCR", note)
        self.assertFalse(any(filled))

    def test_disabled_decimals_do_not_call_the_engine(self):
        dec = DecimalReading(
            [_unsure(4), _unsure(6)],
            [np.zeros((8, 8), np.uint8), np.zeros((8, 8), np.uint8)],
            [],
            _decimal_layout(),
        )

        def boom(*_a, **_k):
            raise AssertionError("不該呼叫小數 OCR")

        out, note = cross_check_decimals(dec, OcrSettings(decimals=False), recognize=boom)
        self.assertIs(out, dec)
        self.assertEqual(note, "")

    def test_rescue_marks_decimal_cells(self):
        layout = _decimal_layout()
        dec = DecimalReading(
            [_unsure(0), _unsure(6)],
            [np.zeros((8, 8), np.uint8), np.zeros((8, 8), np.uint8)],
            [],
            layout,
        )
        seen = {"n": 0}

        def fake(_cell, _settings):
            seen["n"] += 1
            return OcrDigit(0 if seen["n"] == 1 else 6, 95)

        out, note = cross_check_decimals(dec, OcrSettings(decimals=True), recognize=fake)
        self.assertEqual(out.text, "06")
        self.assertEqual(out.matches[0].source, "ocr")
        self.assertIn("小數 OCR 協助", note)


class BandTests(unittest.TestCase):
    def test_band_is_the_integer_cells_plus_a_small_pad(self):
        img = np.arange(80 * 200, dtype=np.uint8).reshape(80, 200)
        layout = DigitLayout(centers_x=(40, 70, 100, 130), top=20, bottom=50, half_width=10, search_margin=4)
        band = integer_band(img, layout, pad=3)
        # cell 0 左緣 30、最後一格右緣 141，再各加 3
        self.assertEqual(band.shape, (50 - 20 + 1 + 6, 141 - 30 + 6))
        self.assertEqual(int(band[0, 0]), int(img[17, 27]))


class ConfigTests(unittest.TestCase):
    def _write(self, extra: str) -> Path:
        body = """
[camera]
stream = "stream1"
timeout_sec = 5
retries = 0

[meter]
digit_centers_x = [10, 20, 30, 40]
digit_top = 1
digit_bottom = 20
digit_half_width = 4
search_margin = 2
min_score = 0.95
min_margin = 0.04
max_increase = 50

[storage]
data_dir = "data"
templates_dir = "templates"
""" + extra
        tmp = Path(tempfile.mkdtemp()) / "config.toml"
        tmp.write_text(body, encoding="utf-8")
        return tmp

    def test_missing_section_uses_defaults(self):
        cfg = load_config(self._write(""), need_camera=False)
        self.assertTrue(cfg.ocr.enabled)
        self.assertFalse(cfg.ocr.decimals)
        self.assertEqual(cfg.ocr.min_confidence, 70.0)
        self.assertEqual(cfg.ocr.veto_confidence, 90.0)
        self.assertEqual(cfg.ocr.scale, 4)

    def test_partial_section_keeps_other_defaults(self):
        cfg = load_config(self._write("\n[ocr]\nenabled = false\nmin_confidence = 80\n"), need_camera=False)
        self.assertFalse(cfg.ocr.enabled)
        self.assertFalse(cfg.ocr.decimals)
        self.assertEqual(cfg.ocr.min_confidence, 80.0)
        self.assertEqual(cfg.ocr.veto_confidence, 90.0)
        self.assertEqual(cfg.ocr.scale, 4)


def _decimal_layout():
    from gas_meter.config import DecimalLayout
    return DecimalLayout(2, (10, 30), 0, 20, 6, 2, 0.85, 0.05)


@unittest.skipUnless(tessdata_dir(), "這台機器沒有 tesseract 語料")
class EngineTests(unittest.TestCase):
    def test_day_zoom_and_full_frame_both_read_1536(self):
        settings = OcrSettings()
        for name in ("day_20261217_integer.png", "frame_20261217_integer.png"):
            img = cv2.imread(str(FIXTURES / name), cv2.IMREAD_GRAYSCALE)
            self.assertIsNotNone(img, name)
            line = recognize_counter(img, 4, settings)
            self.assertEqual([d.digit for d in line.digits], [1, 5, 3, 6], name)
            self.assertTrue(all(d.confidence >= settings.min_confidence for d in line.digits), line)

    def test_nas_night_ir_and_day_bands_read_1536(self):
        """NAS 格子切出的整數窗：夜視紅外與日間彩色都要讀成 1536。

        digit_centers_x = [565, 591, 617, 643]，y = 426..449，half_width = 10，再外擴 3 px。
        """
        settings = OcrSettings()
        for name in ("night_20261216_integer.png", "day_20261217_nas_integer.png"):
            img = cv2.imread(str(FIXTURES / name), cv2.IMREAD_GRAYSCALE)
            self.assertIsNotNone(img, name)
            line = recognize_counter(img, 4, settings)
            self.assertEqual([d.digit for d in line.digits], [1, 5, 3, 6], (name, line))
            self.assertTrue(all(d.confidence >= settings.min_confidence for d in line.digits), line)
            self.assertNotIn("?", "".join(str(d.digit) if d.digit is not None else "?" for d in line.digits))

    def test_blank_band_is_not_a_number(self):
        img = np.full((40, 140), 18, np.uint8)
        line = recognize_counter(img, 4, OcrSettings())
        self.assertTrue(all(d.digit is None for d in line.digits))

    def test_decimal_samples_are_not_reliable_enough(self):
        root = Path(__file__).resolve().parents[1] / "templates" / "decimal"
        total = hits = 0
        for digit in range(10):
            for path in sorted((root / str(digit)).glob("*.png")):
                total += 1
                got = recognize_one(cv2.imread(str(path), cv2.IMREAD_GRAYSCALE), OcrSettings())
                if got.digit == digit and got.confidence >= 70:
                    hits += 1
        self.assertGreater(total, 0)
        self.assertLess(hits, total)


if __name__ == "__main__":
    unittest.main()
