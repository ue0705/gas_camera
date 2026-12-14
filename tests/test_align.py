"""對齊：合成位移要量準，分數不夠或貼著搜尋邊界時不平移。"""

import sqlite3
import tempfile
import time
import unittest
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

from gas_meter.align import (
    AlignSettings, alert_misaligned, align_frame, load_align, save_reference, shift_layout,
)
from gas_meter.config import DigitLayout, load_config
from gas_meter.dashboard import create_dashboard
from gas_meter.storage import Record, all_records, append_record, latest_slot_reading



def _pattern(h: int, w: int, seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    img = np.full((h, w), 30, np.uint8)
    for _ in range(120):
        x = int(rng.integers(0, w - 40))
        y = int(rng.integers(0, h - 24))
        bw = int(rng.integers(10, 36))
        bh = int(rng.integers(8, 22))
        img[y:y + bh, x:x + bw] = int(rng.integers(70, 250))
    return img


def _shift(img: np.ndarray, dx: int, dy: int) -> np.ndarray:
    h, w = img.shape[:2]
    matrix = np.float32([[1, 0, dx], [0, 1, dy]])
    return cv2.warpAffine(img, matrix, (w, h), flags=cv2.INTER_NEAREST, borderMode=cv2.BORDER_REPLICATE)


def _layout() -> DigitLayout:
    return DigitLayout(centers_x=(500, 532, 564, 596), top=300, bottom=340, half_width=14, search_margin=4)


class LocateTests(unittest.TestCase):
    def test_detects_synthetic_shift_within_one_pixel(self):
        frame = _pattern(720, 1280)
        with tempfile.TemporaryDirectory() as tmp:
            templates = Path(tmp)
            save_reference(frame, templates, _layout(), None, AlignSettings())
            shifted = _shift(frame, 12, -7)
            started = time.perf_counter()
            found = align_frame(shifted, templates, AlignSettings())
            elapsed = time.perf_counter() - started
        self.assertTrue(found.applied, found)
        self.assertLessEqual(abs((found.dx or 0) - 12), 1)
        self.assertLessEqual(abs((found.dy or 0) - (-7)), 1)
        self.assertGreater(found.score or 0, 0.9)
        self.assertLess(elapsed, 0.1, f"對齊花了 {elapsed:.3f}s")

    def test_no_reference_skips(self):
        frame = _pattern(720, 1280, seed=2)
        with tempfile.TemporaryDirectory() as tmp:
            found = align_frame(frame, Path(tmp), AlignSettings())
        self.assertFalse(found.applied)
        self.assertEqual(found.reason, "no_ref")
        self.assertIsNone(found.dx)
        self.assertIsNone(found.score)

    def test_disabled_skips(self):
        frame = _pattern(720, 1280, seed=3)
        with tempfile.TemporaryDirectory() as tmp:
            templates = Path(tmp)
            save_reference(frame, templates, _layout(), None, AlignSettings())
            found = align_frame(frame, templates, AlignSettings(enabled=False))
        self.assertFalse(found.applied)
        self.assertEqual(found.reason, "disabled")
        self.assertIsNone(found.dx)

    def test_low_score_does_not_shift(self):
        frame = _pattern(720, 1280, seed=4)
        blank = np.full_like(frame, 20)
        with tempfile.TemporaryDirectory() as tmp:
            templates = Path(tmp)
            save_reference(frame, templates, _layout(), None, AlignSettings())
            found = align_frame(blank, templates, AlignSettings(min_score=0.5))
        self.assertFalse(found.applied)
        self.assertEqual(found.reason, "low_score")
        self.assertIsNotNone(found.score)
        self.assertLess(found.score, 0.5)

    def test_shift_at_search_edge_is_not_applied(self):
        frame = _pattern(720, 1280, seed=5)
        settings = AlignSettings(max_shift_px=40, min_score=0.5)
        with tempfile.TemporaryDirectory() as tmp:
            templates = Path(tmp)
            save_reference(frame, templates, _layout(), None, settings)
            shifted = _shift(frame, 40, 0)
            found = align_frame(shifted, templates, settings)
        self.assertFalse(found.applied)
        self.assertEqual(found.reason, "max_shift")
        self.assertGreaterEqual(abs(found.dx or 0), 39)

    def test_shift_layout_moves_centers(self):
        moved = shift_layout(_layout(), 12, -7)
        self.assertEqual(moved.centers_x[0], 512)
        self.assertEqual(moved.top, 293)
        self.assertEqual(moved.bottom, 333)

    def test_defaults_when_section_present_match_documented_values(self):
        settings = load_align()
        self.assertTrue(settings.enabled)
        self.assertEqual(settings.max_shift_px, 40)
        self.assertEqual(settings.min_score, 0.5)


class GuardStorageTests(unittest.TestCase):
    def test_old_database_gains_align_columns(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            con = sqlite3.connect(data / "gas.db")
            con.execute(
                "CREATE TABLE readings (id INTEGER PRIMARY KEY, time TEXT NOT NULL, reading INTEGER, "
                "status TEXT NOT NULL, source TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '', "
                "image TEXT NOT NULL DEFAULT '')")
            con.commit()
            con.close()
            rec = Record("2026-12-14T23:00:00", 1533, "ok", source="schedule")
            rec.align_dx, rec.align_dy, rec.align_score = 12, -7, 0.91
            append_record(data, rec)
            got = all_records(data)[-1]
            self.assertEqual((got.align_dx, got.align_dy), (12, -7))
            self.assertAlmostEqual(got.align_score or 0, 0.91, places=2)

    def test_misaligned_does_not_finish_the_slot(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            append_record(data, Record("2026-12-14T23:20:00", None, "misaligned", source="schedule"))
            start, end = datetime(2026, 12, 14, 23, 0), datetime(2026, 12, 15, 0, 0)
            self.assertIsNone(latest_slot_reading(data, start, end, "schedule"))

    def test_alert_is_sent_once_per_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            when = datetime(2026, 12, 14, 23, 20)
            with patch("gas_meter.weekly.send_discord") as send:
                alert_misaligned(data, when)
                alert_misaligned(data, when.replace(minute=25))
            con = sqlite3.connect(data / "gas.db")
            n = con.execute("SELECT COUNT(*) FROM notices WHERE key = 'misaligned-2026-12-14'").fetchone()[0]
            con.close()
            self.assertEqual(n, 1)
            self.assertLessEqual(send.call_count, 1)

    def test_dashboard_shows_align_numbers(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            cfg = replace(load_config(need_camera=False), data_dir=data, templates_dir=data / "templates")
            append_record(data, Record("2026-12-14T23:00:00", 1533, "ok", source="schedule",
                                       note="min score 0.97"))
            rows = all_records(data)
            rows[-1].align_dx, rows[-1].align_dy, rows[-1].align_score = 12, -7, 0.82
            # 直接改資料庫，模擬讀數當下寫入的三個欄位
            con = sqlite3.connect(data / "gas.db")
            con.execute("UPDATE readings SET align_dx=12, align_dy=-7, align_score=0.82")
            con.commit()
            con.close()
            client = create_dashboard(cfg).test_client()
            body = client.get("/api/data").get_json()
            rec = body["records"][0]
            self.assertEqual(rec["align_dx"], 12)
            self.assertEqual(rec["align_dy"], -7)
            self.assertAlmostEqual(rec["align_score"], 0.82, places=2)
            page = client.get("/").get_data(as_text=True)
            self.assertIn("沒對齊", page)
            self.assertIn("alignText", page)


if __name__ == "__main__":
    unittest.main()
