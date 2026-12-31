"""沿用對齊參數、數字窗健全性、受限解碼。"""

import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from gas_meter.align import (
    AlignResult, bump_fail_streak, load_align_state, result_from_state, save_align_state, window_sanity,
)
from gas_meter.config import DigitLayout
from gas_meter.digits import constrained_decode


LAYOUT = DigitLayout((565, 591, 617, 643), 426, 449, 10, 6)


class WindowSanityTests(unittest.TestCase):
    def test_dark_integer_wheels_pass(self):
        img = np.full((720, 1280), 180, np.uint8)
        img[420:455, 550:655] = 30
        img[426:449, 560:570] = 220
        ok, score = window_sanity(img, LAYOUT)
        self.assertTrue(ok, score)

    def test_gray_wall_and_screw_fail(self):
        img = np.full((720, 1280), 170, np.uint8)
        img[430:450, 620:640] = 90
        ok, _ = window_sanity(img, LAYOUT)
        self.assertFalse(ok)


class ConstrainedDecodeTests(unittest.TestCase):
    def test_picks_last_when_image_matches(self):
        table = [
            {1: 0.99, 5: 0.70},
            {5: 0.98, 3: 0.80},
            {4: 0.96, 5: 0.90},
            {2: 0.97, 3: 0.80},
        ]
        value, _ = constrained_decode(table, 1542, 2)
        self.assertEqual(value, 1542)

    def test_rejects_when_digit_two_has_no_evidence(self):
        table = [
            {1: 0.99},
            {5: 0.98},
            {4: 0.90, 5: 0.92},
            {2: 0.62, 3: 0.88, 5: 0.91},
        ]
        value, why = constrained_decode(table, 1542, 2)
        self.assertIsNone(value)
        self.assertTrue(why)

    def test_keeps_last_when_next_is_only_slightly_better(self):
        table = [
            {1: 0.956, 5: 0.814},
            {5: 0.948, 3: 0.862},
            {3: 0.957, 5: 0.932},
            {5: 0.967, 4: 0.943},
        ]
        value, why = constrained_decode(table, 1534, 2)
        self.assertEqual(value, 1534)
        self.assertIn("維持", why)

    def test_keeps_last_when_four_trails_five_by_about_005(self):
        table = [
            {1: 0.961, 8: 0.814},
            {5: 0.951, 3: 0.873},
            {3: 0.958, 5: 0.935},
            {5: 0.973, 4: 0.929},
        ]
        value, _ = constrained_decode(table, 1534, 2)
        self.assertEqual(value, 1534)


class AlignStateTests(unittest.TestCase):
    def test_fail_streak_survives_reload(self):
        result = AlignResult(True, -82, -227, 1.30, 0.95, "", "homography", 44,
                             np.eye(3), None, (475, 345, 817, 530))
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            save_align_state(data, result, 0, "重新對齊")
            bump_fail_streak(data, load_align_state(data))
            bump_fail_streak(data, load_align_state(data))
            again = load_align_state(data)
            self.assertEqual(again["fail_streak"], 2)
            restored = result_from_state(again)
            self.assertEqual(restored.dx, -82)
            self.assertEqual(json.loads((data / "align_state.json").read_text())["fail_streak"], 2)


if __name__ == "__main__":
    unittest.main()
