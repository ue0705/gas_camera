"""截圖暖機：同一條 ffmpeg 連線先丟掉前幾張，再取後面的畫面合成。"""

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

from gas_meter.capture import CaptureError, grab_frame
from gas_meter.config import load_config


def _write_frame(path: Path, value: int) -> None:
    img = np.full((16, 16, 3), value, dtype=np.uint8)
    cv2.imwrite(str(path), img, [cv2.IMWRITE_JPEG_QUALITY, 95])


class FakeFFmpeg:
    """依 -frames:v 寫出假畫面。前 warmup 張用壞圖亮度，後面用好圖亮度。"""

    def __init__(self, writes: list[int] | None = None, warmup: int = 9,
                 bad: int = 10, good: int = 200):
        self.cmds: list[list[str]] = []
        self.timeouts: list[float | None] = []
        self.writes = list(writes) if writes is not None else None
        self.warmup = warmup
        self.bad = bad
        self.good = good
        self.calls = 0

    def __call__(self, cmd, capture_output=True, text=True, timeout=None):
        self.cmds.append(list(cmd))
        self.timeouts.append(timeout)
        asked = int(cmd[cmd.index("-frames:v") + 1])
        n = asked if self.writes is None else self.writes[min(self.calls, len(self.writes) - 1)]
        self.calls += 1
        folder = Path(cmd[-1]).parent
        for i in range(1, n + 1):
            _write_frame(folder / f"f{i:02d}.jpg", self.bad if i <= self.warmup else self.good)
        return subprocess.CompletedProcess(cmd, 0, "", "")


def _frames_arg(cmd: list[str]) -> int:
    return int(cmd[cmd.index("-frames:v") + 1])


class CaptureWarmupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name) / "latest.jpg"

    def test_command_asks_for_frames_plus_warmup(self):
        fake = FakeFFmpeg()
        with patch("gas_meter.capture.subprocess.run", fake):
            grab_frame("rtsp://cam/stream1", self.out, timeout_sec=20, retries=0,
                       frames=8, warmup_frames=9)
        self.assertEqual(len(fake.cmds), 1)
        cmd = fake.cmds[0]
        self.assertEqual(cmd[0], "ffmpeg")
        self.assertIn("-rtsp_transport", cmd)
        self.assertEqual(_frames_arg(cmd), 17)
        self.assertEqual(fake.timeouts[0], 20 + 5 + 9)

    def test_first_nine_frames_are_not_composed(self):
        fake = FakeFFmpeg(warmup=9, bad=10, good=200)
        with patch("gas_meter.capture.subprocess.run", fake):
            grab_frame("rtsp://cam/stream1", self.out, timeout_sec=10, retries=0,
                       frames=8, warmup_frames=9)
        merged = cv2.imread(str(self.out))
        self.assertIsNotNone(merged)
        # 若前 9 張（亮度 10）進了 17 張的中位數，結果會靠近 10；只取後 8 張應靠近 200
        self.assertGreater(float(merged.mean()), 150)

    def test_short_capture_retries_instead_of_using_early_frames(self):
        fake = FakeFFmpeg(writes=[12, 17], warmup=9)
        with patch("gas_meter.capture.subprocess.run", fake):
            grab_frame(["rtsp://cam/stream1"], self.out, timeout_sec=10, retries=1,
                       frames=8, warmup_frames=9)
        self.assertEqual(fake.calls, 2)
        self.assertEqual(_frames_arg(fake.cmds[0]), 17)
        merged = cv2.imread(str(self.out))
        self.assertGreater(float(merged.mean()), 150)

    def test_short_capture_without_retry_fails(self):
        fake = FakeFFmpeg(writes=[12], warmup=9)
        with patch("gas_meter.capture.subprocess.run", fake):
            with self.assertRaises(CaptureError) as ctx:
                grab_frame("rtsp://cam/stream1", self.out, timeout_sec=10, retries=0,
                           frames=8, warmup_frames=9)
        self.assertIn("只拿到 12 張", str(ctx.exception))
        self.assertFalse(self.out.exists())

    def test_warmup_zero_keeps_old_frame_count(self):
        fake = FakeFFmpeg(warmup=0, good=180)
        with patch("gas_meter.capture.subprocess.run", fake):
            grab_frame("rtsp://cam/stream1", self.out, timeout_sec=10, retries=0,
                       frames=8, warmup_frames=0)
        self.assertEqual(_frames_arg(fake.cmds[0]), 8)
        self.assertEqual(fake.timeouts[0], 10 + 5)
        merged = cv2.imread(str(self.out))
        self.assertGreater(float(merged.mean()), 150)

    def test_default_warmup_is_nine(self):
        fake = FakeFFmpeg()
        with patch("gas_meter.capture.subprocess.run", fake):
            grab_frame("rtsp://cam/stream1", self.out, timeout_sec=10, retries=0, frames=8)
        self.assertEqual(_frames_arg(fake.cmds[0]), 17)

    def test_success_log_mentions_discarded_frames(self):
        fake = FakeFFmpeg()
        with patch("gas_meter.capture.subprocess.run", fake), \
                patch("gas_meter.capture._say") as say:
            grab_frame("rtsp://cam/stream1", self.out, timeout_sec=10, retries=0,
                       frames=8, warmup_frames=9)
        text = " ".join(str(c.args[0]) for c in say.call_args_list)
        self.assertIn("捨棄前 9 張", text)
        self.assertIn("8 張合成", text)


class WarmupConfigTests(unittest.TestCase):
    def _write(self, extra_camera: str = "") -> Path:
        body = f"""
[camera]
stream = "stream1"
timeout_sec = 5
retries = 0
frames = 8
{extra_camera}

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
"""
        tmp = Path(tempfile.mkdtemp()) / "config.toml"
        tmp.write_text(body, encoding="utf-8")
        self.addCleanup(lambda: tmp.parent.exists() and __import__("shutil").rmtree(tmp.parent))
        return tmp

    def test_missing_key_defaults_to_nine(self):
        cfg = load_config(self._write(""), need_camera=False)
        self.assertEqual(cfg.warmup_frames, 9)

    def test_zero_is_kept(self):
        cfg = load_config(self._write("warmup_frames = 0\n"), need_camera=False)
        self.assertEqual(cfg.warmup_frames, 0)

    def test_project_config_has_nine(self):
        cfg = load_config(need_camera=False)
        self.assertEqual(cfg.warmup_frames, 9)
        self.assertEqual(cfg.frames, 8)
