"""小數辨識卡：放大圖要跟最新截圖同一次。"""

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

import cv2
import numpy as np

from gas_meter.config import load_config
from gas_meter.dashboard import decimal_payload
from gas_meter.reading import take_reading
from gas_meter.storage import Record, append_record


class StripSyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name)
        self.cfg = replace(load_config(need_camera=False), data_dir=self.data,
                           templates_dir=self.data / "templates")
        append_record(self.data, Record("2026-12-26T21:00:00", 1536, "ok", value=1536.99, decimals="99",
                                        cells="20261226_210000"))

    def test_unknown_integer_still_saves_the_strip(self):
        image = self.data / "latest.jpg"
        noise = np.random.default_rng(1).integers(0, 255, (720, 1280), np.uint8)
        cv2.imwrite(str(image), noise)
        out = take_reading(self.cfg, image)  # 沒有任何樣本，整數一定讀不出來
        self.assertEqual(out.status, "unknown_digit")
        p = decimal_payload(self.cfg)
        self.assertEqual(p["latest"]["status"], "unknown_digit")
        self.assertEqual(p["latest"]["time"], p["shot_time"])
        self.assertTrue((self.data / "decimal_cells" / f"{p['latest']['cells']}.png").is_file())

    def test_misaligned_shot_is_newer_than_the_strip(self):
        append_record(self.data, Record("2026-12-26T21:58:00", None, "misaligned"))
        append_record(self.data, Record("2026-12-26T21:59:00", None, "capture_failed"))
        p = decimal_payload(self.cfg)
        self.assertEqual(p["latest"]["time"], "2026-12-26T21:00:00")
        self.assertEqual(p["shot_time"], "2026-12-26T21:58:00")
