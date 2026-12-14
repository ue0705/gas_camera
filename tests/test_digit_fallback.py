"""整數缺樣本時用小數後備、滾輪殘影、放寬門檻、白天夜視參考。"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

from gas_meter.align import AlignSettings, align_frame, save_reference
from gas_meter.config import DigitLayout
from gas_meter.digits import DigitMatch, Reading, Templates, _match_cell, resolve_consecutive, score_ok


def _layout() -> DigitLayout:
    return DigitLayout(centers_x=(40,), top=10, bottom=50, half_width=12, search_margin=4)


def _glyph(kind: str, h: int = 48, w: int = 32) -> np.ndarray:
    img = np.zeros((h, w), np.uint8)
    if kind == "6":
        img[10:40, 14:18] = 240
        img[22:26, 8:24] = 240
    elif kind == "5":
        img[2:7, 4:28] = 240
        img[20:24, 6:26] = 240
    elif kind == "other":
        img[4:44, 4:8] = 220
    return img


def _write(root: Path, digit: int, img: np.ndarray, decimal: bool = False) -> None:
    folder = root / "decimal" / str(digit) if decimal else root / str(digit)
    folder.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(folder / "a.png"), img)


class FallbackTests(unittest.TestCase):
    def test_missing_integer_template_uses_decimal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, 5, _glyph("other"), decimal=False)
            _write(root, 6, _glyph("6"), decimal=True)
            templates = Templates(root)
            self.assertNotIn(6, templates.samples)
            self.assertIn(6, templates.fallback)
            crop = np.pad(_glyph("6"), 6, constant_values=0)
            found = _match_cell(crop, templates)
        self.assertEqual(found.digit, 6)
        self.assertTrue(found.fallback)

    def test_real_integer_template_is_not_replaced_by_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, 6, _glyph("6"), decimal=False)
            _write(root, 6, _glyph("other"), decimal=True)
            templates = Templates(root)
            self.assertNotIn(6, templates.fallback)
            crop = np.pad(_glyph("6"), 6, constant_values=0)
            found = _match_cell(crop, templates)
        self.assertEqual(found.digit, 6)
        self.assertFalse(found.fallback)


class RollingTests(unittest.TestCase):
    def test_top_remnant_does_not_hide_the_new_digit(self):
        cell = _glyph("6")
        cell[:6] = _glyph("5")[:6]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, 5, _glyph("5"))
            _write(root, 6, _glyph("6"))
            found = _match_cell(np.pad(cell, 4, constant_values=0), Templates(root))
        self.assertEqual(found.digit, 6)

    def test_consecutive_tie_keeps_the_reading_from_going_backwards(self):
        matches = [
            DigitMatch(1, 0.99, 0.4, 7),
            DigitMatch(5, 0.99, 0.4, 3),
            DigitMatch(3, 0.99, 0.4, 8),
            DigitMatch(5, 0.90, 0.88, 6),
        ]
        reading = resolve_consecutive(Reading(matches, False), 1536, 50, 0.95, 0.04)
        self.assertEqual(reading.matches[3].digit, 6)
        self.assertTrue(reading.matches[3].resolved)
        self.assertEqual(reading.value(0.95, 0.04), 1536)

    def test_non_consecutive_ambiguity_stays_unknown(self):
        matches = [DigitMatch(5, 0.90, 0.88, 2)]
        reading = resolve_consecutive(Reading(matches, False), 1536, 50, 0.95, 0.04)
        self.assertFalse(reading.matches[0].resolved)
        self.assertIsNone(reading.value(0.95, 0.04))


class ThresholdTests(unittest.TestCase):
    def test_large_margin_accepts_a_score_below_0_95(self):
        self.assertTrue(score_ok(0.91, 0.36, 0.95, 0.04, 0.85, 0.20))
        match = DigitMatch(1, 0.91, 0.55, 5)
        reading = Reading([match, DigitMatch(5, 0.96, 0.4, 3), DigitMatch(3, 0.96, 0.4, 8),
                           DigitMatch(6, 0.96, 0.4, 5)], False)
        self.assertEqual(reading.text(0.95, 0.04), "1536")

    def test_small_margin_still_needs_the_high_score(self):
        self.assertFalse(score_ok(0.91, 0.06, 0.95, 0.04, 0.85, 0.20))
        self.assertFalse(score_ok(0.96, 0.02, 0.95, 0.04, 0.85, 0.20))
        self.assertTrue(score_ok(0.96, 0.05, 0.95, 0.04, 0.85, 0.20))


class BrightnessTests(unittest.TestCase):
    def test_bright_low_contrast_crop_still_matches_a_dark_template(self):
        dark = _glyph("6")
        bright = np.clip(dark.astype(np.float32) * 0.25 + 190, 0, 255).astype(np.uint8)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, 6, dark)
            _write(root, 5, _glyph("5"))
            found = _match_cell(np.pad(bright, 4, constant_values=200), Templates(root))
        self.assertEqual(found.digit, 6)


def _meter(seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    img = np.full((720, 1280), 40, np.uint8)
    for y in range(180, 460, 5):
        for x in range(360, 740, 5):
            if rng.random() < 0.55:
                img[y:y + 3, x:x + 3] = int(rng.integers(0, 255))
    return img


class AlignLightTests(unittest.TestCase):
    def test_equalize_retry_runs_before_template_fallback(self):
        frame = _meter()
        settings = AlignSettings()
        with tempfile.TemporaryDirectory() as tmp:
            templates = Path(tmp)
            _, box = save_reference(frame, templates, _layout_full(), None, settings)
            shifted = np.roll(np.roll(frame, 12, axis=1), -7, axis=0)
            calls = {"n": 0}
            from gas_meter import align as align_mod
            real = align_mod._match_homography

            def wrapped(gray, template, *args, **kwargs):
                calls["n"] += 1
                if calls["n"] == 1:
                    return None
                return real(gray, template, *args, **kwargs)

            with patch.object(align_mod, "_match_homography", wrapped):
                found = align_frame(shifted, templates, settings)
        self.assertGreaterEqual(calls["n"], 2)
        self.assertTrue(found.applied, found)
        self.assertEqual(found.method, "homography")

    def test_picks_the_reference_that_matches(self):
        frame = _meter(1)
        other = _meter(9)
        settings = AlignSettings()
        layout = _layout_full()
        with tempfile.TemporaryDirectory() as tmp:
            templates = Path(tmp)
            save_reference(other, templates, layout, None, settings, label="day")
            save_reference(frame, templates, layout, None, settings, label="night")
            shifted = np.roll(np.roll(frame, 10, axis=1), -6, axis=0)
            found = align_frame(shifted, templates, settings)
        self.assertTrue(found.applied, found)
        self.assertLessEqual(abs((found.dx or 0) - 10), 3)
        self.assertLessEqual(abs((found.dy or 0) - (-6)), 3)


def _layout_full() -> DigitLayout:
    return DigitLayout(centers_x=(500, 532, 564, 596), top=300, bottom=340, half_width=14, search_margin=4)


if __name__ == "__main__":
    unittest.main()
