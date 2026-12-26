"""整數看不清楚時，用上一筆度數和這次的小數推。數字取自 2026-12-27 凌晨的真實讀數。"""

import tempfile
import unittest
from pathlib import Path

import numpy as np

from gas_meter.config import DigitLayout
from gas_meter.digits import DigitMatch, Reading, Templates
from gas_meter.learn import from_previous

LAYOUT = DigitLayout((565, 591, 617, 643), 426, 449, 10, 6)


class FromPreviousTests(unittest.TestCase):
    def infer(self, digits, dec, last, hours, limit=1.3):
        """digits：每一位 (數字, 分數, 第二名分數)。"""
        with tempfile.TemporaryDirectory() as tmp:
            r = Reading([DigitMatch(*d) for d in digits], False)
            inf = from_previous(np.zeros((720, 1280), np.uint8), r, LAYOUT, Templates(Path(tmp)),
                                0.85, 0.02, 0.85, 0.20, dec, last, hours, limit)
        return None if inf is None else inf.value

    OK = [(1, 0.99, 0.6), (5, 0.98, 0.95), (3, 0.99, 0.95)]
    NO_8 = (3, 0.849, 0.848)      # 8 沒有樣本，跟誰都不像
    MIN = 1 / 60

    def test_rollover_to_a_digit_without_samples(self):
        self.assertEqual(self.infer([*self.OK, self.NO_8], "01", 1537.99, self.MIN), 1538)
        self.assertEqual(self.infer([*self.OK, self.NO_8], "01", 1537.99, 1), 1538)

    def test_weak_wrong_digit_is_replaced(self):
        self.assertEqual(self.infer([*self.OK, (6, 0.8676, 0.84)], "04", 1538.01, self.MIN), 1538)

    def test_five_or_three(self):
        blurry = [(1, 0.99, 0.6), (5, 0.9713, 0.953), (3, 0.98, 0.95), (7, 0.99, 0.83)]
        self.assertEqual(self.infer(blurry, "80", 1537.80, self.MIN), 1537)

    def test_two_wheels_turn_together(self):
        d = [(1, 0.99, 0.6), (5, 0.98, 0.95), (3, 0.86, 0.85), (6, 0.86, 0.85)]
        self.assertEqual(self.infer(d, "02", 1539.98, self.MIN), 1540)

    def test_does_not_touch_good_readings(self):
        self.assertIsNone(self.infer([*self.OK, (7, 0.99, 0.83)], "81", 1537.80, self.MIN))
        self.assertIsNone(self.infer([*self.OK, (7, 0.87, 0.80)], "81", 1537.80, self.MIN))

    def test_does_not_overrule_clear_digits(self):
        self.assertIsNone(self.infer([(1, 0.99, 0.6), (5, 0.98, 0.95), (4, 0.99, 0.7), self.NO_8], "01", 1537.99, 1))

    def test_does_not_guess_when_it_could_be_either(self):
        self.assertIsNone(self.infer([*self.OK, self.NO_8], "??", 1537.99, self.MIN))
        self.assertIsNone(self.infer([*self.OK, self.NO_8], "", 1537.99, self.MIN))
        self.assertIsNone(self.infer([*self.OK, self.NO_8], "10", 1537.99, 10, limit=3))


if __name__ == "__main__":
    unittest.main()
