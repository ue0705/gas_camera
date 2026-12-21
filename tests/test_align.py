"""對齊：單應拉正透視，不行再全畫面多尺度；分數不夠就不採用。"""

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
    AlignSettings, alert_misaligned, align_frame, load_align, load_reference, locate_multiscale,
    save_reference, shift_layout,
)
from gas_meter.digits import _resize_to_template
from gas_meter.config import CONFIG_PATH, DigitLayout, load_config, load_section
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


def _meter(h: int = 720, w: int = 1280, seed: int = 1) -> np.ndarray:
    """度數窗裡有很多不重複的角點，周圍比較平，單應才不會配到別的地方。"""
    rng = np.random.default_rng(seed)
    img = np.full((h, w), 46, np.uint8)
    for y in range(190, 450, 5):
        for x in range(370, 730, 5):
            if rng.random() < 0.6:
                img[y:y + 3, x:x + 3] = int(rng.integers(0, 255))
    cv2.rectangle(img, (400, 210), (710, 430), 250, 4)
    cv2.rectangle(img, (430, 265), (680, 385), 12, 2)
    return img


def _warp(img: np.ndarray, box: tuple[int, int, int, int], dx: int, dy: int, scale: float,
          angle: float = 0.0, skew: float = 0.0):
    """以參考塊左上角為原點縮放、傾斜、旋轉，再平移。回傳 (新畫面, 原圖→新圖的單應)。"""
    x0, y0, x1, y1 = box
    src = np.float32([[x0, y0], [x1, y0], [x1, y1], [x0, y1]])
    ang = np.deg2rad(angle)
    rot = np.array([[np.cos(ang), -np.sin(ang)], [np.sin(ang), np.cos(ang)]])

    def map_pt(x: float, y: float) -> tuple[float, float]:
        lx, ly = x - x0, y - y0
        lx = lx + skew * ly
        v = rot @ (np.array([lx, ly]) * scale)
        return float(v[0] + x0 + dx), float(v[1] + y0 + dy)

    dst = np.float32([map_pt(x, y) for x, y in src])
    homography = cv2.getPerspectiveTransform(src, dst)
    out = cv2.warpPerspective(img, homography, (img.shape[1], img.shape[0]),
                              flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    return out, homography


def _project(homography: np.ndarray, x: float, y: float) -> tuple[float, float]:
    point = homography @ np.array([x, y, 1.0], dtype=np.float64)
    return float(point[0] / point[2]), float(point[1] / point[2])


def _layout() -> DigitLayout:
    return DigitLayout(centers_x=(500, 532, 564, 596), top=300, bottom=340, half_width=14, search_margin=4)


class LocateTests(unittest.TestCase):
    def test_detects_synthetic_shift_within_one_pixel(self):
        frame = _meter()
        settings = AlignSettings()
        with tempfile.TemporaryDirectory() as tmp:
            templates = Path(tmp)
            _, box = save_reference(frame, templates, _layout(), None, settings)
            shifted, _ = _warp(frame, box, 12, -7, 1.0)
            started = time.perf_counter()
            found = align_frame(shifted, templates, settings)
            elapsed = time.perf_counter() - started
        self.assertTrue(found.applied, found)
        self.assertLessEqual(abs((found.dx or 0) - 12), 2)
        self.assertLessEqual(abs((found.dy or 0) - (-7)), 2)
        self.assertGreater(found.score or 0, 0.5)
        self.assertLess(elapsed, 1.0, f"對齊花了 {elapsed:.3f}s")

    def test_large_shift_and_scale(self):
        frame = _meter(seed=7)
        settings = AlignSettings()
        with tempfile.TemporaryDirectory() as tmp:
            templates = Path(tmp)
            _, box = save_reference(frame, templates, _layout(), None, settings)
            shifted, _ = _warp(frame, box, 260, -40, 0.85)
            started = time.perf_counter()
            found = align_frame(shifted, templates, settings)
            elapsed = time.perf_counter() - started
        self.assertTrue(found.applied, found)
        self.assertLessEqual(abs((found.dx or 0) - 260), 2, found)
        self.assertLessEqual(abs((found.dy or 0) - (-40)), 2, found)
        self.assertLessEqual(abs((found.scale or 0) - 0.85), 0.02, found)
        self.assertLess(elapsed, 1.0, f"對齊花了 {elapsed:.3f}s")

    def test_perspective_recovers_digit_centers(self):
        frame = _meter(seed=9)
        settings = AlignSettings()
        layout = _layout()
        with tempfile.TemporaryDirectory() as tmp:
            templates = Path(tmp)
            _, box = save_reference(frame, templates, layout, None, settings)
            shifted, true_h = _warp(frame, box, 260, -40, 0.85, angle=8.0, skew=0.15)
            found = align_frame(shifted, templates, settings)
        self.assertTrue(found.applied, found)
        self.assertEqual(found.method, "homography", found)
        self.assertIsNotNone(found.homography)
        cy = (layout.top + layout.bottom) / 2
        for cx in layout.centers_x:
            nx, ny = _project(true_h, cx, cy)
            bx, by = _project(found.homography, nx, ny)
            self.assertLess(np.hypot(bx - cx, by - cy), 2.0, (cx, bx, by))

    def test_darkened_frame_still_matches(self):
        frame = _meter(seed=3)
        settings = AlignSettings()
        with tempfile.TemporaryDirectory() as tmp:
            templates = Path(tmp)
            _, box = save_reference(frame, templates, _layout(), None, settings)
            shifted, _ = _warp(frame, box, 260, -40, 0.85)
            dark = np.clip(shifted.astype(np.float32) * 0.35 + 20, 0, 255)
            dark = cv2.normalize(dark, None, 25, 160, cv2.NORM_MINMAX).astype(np.uint8)
            found = align_frame(dark, templates, settings)
        self.assertTrue(found.applied, found)
        self.assertLessEqual(abs((found.dx or 0) - 260), 2, found)
        self.assertLessEqual(abs((found.dy or 0) - (-40)), 2, found)
        self.assertLessEqual(abs((found.scale or 0) - 0.85), 0.02, found)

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

    def test_template_search_respects_max_shift(self):
        frame = _meter(seed=5)
        settings = AlignSettings(max_shift_px=30, min_score=0.5)
        with tempfile.TemporaryDirectory() as tmp:
            templates = Path(tmp)
            _, box = save_reference(frame, templates, _layout(), None, settings)
            shifted, _ = _warp(frame, box, 80, 0, 1.0)
            template, origin, _meta = load_reference(templates)
            found = locate_multiscale(shifted, template, (origin[0], origin[1]), settings)
        self.assertFalse(found.applied, found)
        self.assertEqual(found.reason, "max_shift")

    def test_scaled_crop_is_resized_back_to_template_size(self):
        crop = np.zeros((17, 25), np.uint8)
        restored = _resize_to_template(crop, 0.85)
        self.assertEqual(restored.shape, (round(17 / 0.85), round(25 / 0.85)))
        self.assertIs(_resize_to_template(crop, 1.0), crop)

    def test_shift_layout_moves_centers(self):
        moved = shift_layout(_layout(), 12, -7)
        self.assertEqual(moved.centers_x[0], 512)
        self.assertEqual(moved.top, 293)
        self.assertEqual(moved.bottom, 333)

    def test_defaults_when_section_present_match_documented_values(self):
        settings = load_align()
        self.assertTrue(settings.enabled)
        self.assertEqual(settings.max_shift_px, 0)
        self.assertEqual(settings.min_score, 0.5)
        self.assertEqual(settings.scale_min, 0.6)
        self.assertEqual(settings.scale_max, 1.4)
        self.assertEqual(settings.margin, 80)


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
            rec.align_scale, rec.align_method, rec.align_inliers = 0.85, "homography", 22
            append_record(data, rec)
            got = all_records(data)[-1]
            self.assertEqual((got.align_dx, got.align_dy), (12, -7))
            self.assertAlmostEqual(got.align_score or 0, 0.91, places=2)
            self.assertAlmostEqual(got.align_scale or 0, 0.85, places=2)
            self.assertEqual(got.align_method, "homography")
            self.assertEqual(got.align_inliers, 22)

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
            con.execute("UPDATE readings SET align_dx=12, align_dy=-7, align_score=0.82, "
                        "align_scale=0.85, align_method='homography', align_inliers=20")
            con.commit()
            con.close()
            client = create_dashboard(cfg).test_client()
            body = client.get("/api/data").get_json()
            rec = body["records"][0]
            self.assertEqual(rec["align_dx"], 12)
            self.assertEqual(rec["align_dy"], -7)
            self.assertAlmostEqual(rec["align_score"], 0.82, places=2)
            self.assertAlmostEqual(rec["align_scale"], 0.85, places=2)
            self.assertEqual(rec["align_method"], "homography")
            self.assertEqual(rec["align_inliers"], 20)
            page = client.get("/dashboard").get_data(as_text=True)
            self.assertIn("沒對齊", page)
            self.assertIn("alignText", page)

    def test_root_serves_portal_shell_and_links_come_from_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            cfg = replace(load_config(need_camera=False), data_dir=data, templates_dir=data / "templates")
            client = create_dashboard(cfg).test_client()
            root = client.get("/").get_data(as_text=True)
            self.assertIn("/dashboard", root)
            self.assertNotIn("目前度數", root)  # 外殼頁本身不含儀表板內容，是 iframe 載入的
            links = client.get("/api/portal").get_json()
            self.assertEqual(links, {"links": []})  # repo 預設沒設任何連結

    def test_portal_links_hide_blank_urls(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            toml_path = data / "config.toml"
            toml_path.write_text(
                CONFIG_PATH.read_text(encoding="utf-8") + '\n'
                '[[portal.links]]\nlabel = "電表"\nemoji = "⚡"\nurl = "http://127.0.0.1:8789"\n\n'
                '[[portal.links]]\nlabel = "水表"\nurl = ""\n\n'
                '[[portal.links]]\nlabel = "TeslaMate"\nurl = "http://127.0.0.1:4001"\nnew_tab = true\n',
                encoding="utf-8",
            )
            cfg = replace(load_config(toml_path, need_camera=False), data_dir=data, templates_dir=data / "templates")
            client = create_dashboard(cfg).test_client()
            with patch("gas_meter.dashboard.load_section", lambda name: load_section(name, toml_path)):
                links = client.get("/api/portal").get_json()["links"]
            self.assertEqual(links, [
                {"label": "電表", "emoji": "⚡", "url": "http://127.0.0.1:8789", "new_tab": False},
                {"label": "TeslaMate", "emoji": "", "url": "http://127.0.0.1:4001", "new_tab": True},
            ])


if __name__ == "__main__":
    unittest.main()
