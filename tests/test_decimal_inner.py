"""小數比對只看窗內的字：3、5、8 要分得開（2026-12-27 換角度後的真實格子）。"""

import unittest
from pathlib import Path

import cv2

from gas_meter.decimals import _score_inner
from gas_meter.digits import Templates, _match_cell

CELLS = Path(__file__).parent / "fixtures" / "decimal_cells"


def cell(name):
    return cv2.imread(str(CELLS / f"{name}.png"), cv2.IMREAD_GRAYSCALE)


class DecimalInnerTests(unittest.TestCase):
    def check(self, sample, target, shift=0):
        templates = Templates(CELLS / "none")
        templates.samples = {d: [cell(f"{d}_{sample}")] for d in (3, 5, 8)}
        for digit in (3, 5, 8):
            search = cv2.copyMakeBorder(cell(f"{digit}_{target}"), 6 + shift, 6 - shift, 6, 6, cv2.BORDER_REPLICATE)
            m = _match_cell(search, templates, _score_inner)
            self.assertEqual(m.digit, digit)
            self.assertGreaterEqual(m.score, 0.80)
            self.assertGreaterEqual(m.margin, 0.05)

    def test_similar_digits_are_told_apart(self):
        self.check("a", "b")
        self.check("b", "a")

    def test_small_vertical_shift_is_tolerated(self):
        self.check("a", "b", shift=1)


if __name__ == "__main__":
    unittest.main()
