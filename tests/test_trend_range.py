"""走勢圖範圍：伺服器端篩選與抽點。"""

import tempfile
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path

from gas_meter.config import load_config
from gas_meter.dashboard import TREND_HOURLY_CAP, create_dashboard, trend_for_range
from gas_meter.storage import Record, append_record


TODAY = date(2026, 12, 14)


def reading(ts, value, status="ok", reading_int=None):
    if reading_int is None and value is not None:
        reading_int = int(value)
    return Record(ts, reading_int, status, source="schedule", value=value,
                  decimals="" if value is None or value == reading_int else "00")


class TrendRangeTests(unittest.TestCase):
    def test_two_weeks_keeps_every_ok_reading_and_skips_bad_status(self):
        records = [
            reading("2026-11-01T12:00:00", 90.0),
            reading("2026-12-11T12:00:00", 100.0),
            reading("2026-12-11T13:00:00", 100.1),
            reading("2026-12-11T14:00:00", 99.0, status="suspect"),
            reading("2026-12-11T15:00:00", 50.0, status="rejected"),
            Record("2026-12-11T16:00:00", 1533, "ok", source="schedule", value=None, decimals="??"),
        ]
        series, caption = trend_for_range(records, "14d", TODAY)
        times = [p["time"] for p in series]
        self.assertNotIn("2026-11-01T12:00:00", times)
        self.assertEqual(times, ["2026-12-11T12:00:00", "2026-12-11T13:00:00", "2026-12-11T16:00:00"])
        self.assertEqual(series[-1]["reading"], 1533.0)
        self.assertEqual(series[-1]["display"], "1533.??")
        self.assertIn("兩週", caption)

    def test_month_keeps_points_until_the_cap_then_buckets_three_hours(self):
        few = [reading(f"2026-12-{day:02d}T{hour:02d}:00:00", 100 + hour / 100)
               for day in range(1, 15) for hour in (0, 12)]
        series, caption = trend_for_range(few, "30d", TODAY)
        self.assertEqual(len(series), len(few))
        self.assertIn("一個月", caption)
        self.assertNotIn("3 小時", caption)

        many = []
        start = datetime(2026, 11, 15, 0, 0, 0)
        for i in range(TREND_HOURLY_CAP + 40):
            t = start + timedelta(minutes=30 * i)
            if t.date() > TODAY:
                break
            many.append(reading(t.isoformat(timespec="seconds"), 100.0))
        self.assertGreater(len(many), TREND_HOURLY_CAP)
        packed, packed_caption = trend_for_range(many, "30d", TODAY)
        self.assertLess(len(packed), len(many))
        self.assertIn("3 小時", packed_caption)
        # 同一個 3 小時區間只留最後一筆
        buckets = {}
        for p in packed:
            t = datetime.fromisoformat(p["time"])
            key = (t.date(), t.hour // 3)
            self.assertNotIn(key, buckets)
            buckets[key] = p

    def test_half_year_and_year_are_one_point_per_day(self):
        records = [
            reading("2026-06-01T08:00:00", 10.0),
            reading("2026-12-01T08:00:00", 20.0),
            reading("2026-12-01T21:00:00", 21.5),
            reading("2026-12-14T09:00:00", 30.0),
        ]
        half, half_caption = trend_for_range(records, "182d", TODAY)
        self.assertEqual([p["time"] for p in half], ["2026-12-01T21:00:00", "2026-12-14T09:00:00"])
        self.assertEqual(half[0]["reading"], 21.5)
        self.assertIn("半年", half_caption)
        year, year_caption = trend_for_range(records, "365d", TODAY)
        self.assertEqual([p["time"] for p in year],
                         ["2026-06-01T08:00:00", "2026-12-01T21:00:00", "2026-12-14T09:00:00"])
        self.assertIn("一年", year_caption)


class TrendEndpointTests(unittest.TestCase):
    def test_endpoint_filters_and_rejects_unknown_range(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            cfg = replace(load_config(need_camera=False), data_dir=data, templates_dir=data / "templates")
            append_record(data, reading("2026-12-14T12:00:00", 100.0))
            append_record(data, reading("2026-12-14T13:00:00", 90.0, status="suspect"))
            client = create_dashboard(cfg).test_client()
            ok = client.get("/api/trend?range=14d")
            self.assertEqual(ok.status_code, 200)
            body = ok.get_json()
            self.assertEqual(body["range"], "14d")
            self.assertEqual(len(body["trend"]), 1)
            self.assertIn("兩週", body["caption"])
            bad = client.get("/api/trend?range=2y")
            self.assertEqual(bad.status_code, 400)


if __name__ == "__main__":
    unittest.main()
