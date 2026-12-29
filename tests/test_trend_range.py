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
        # 小數沒讀全（16:00 的 decimals="??"）不進走勢圖：拿整數 1533.0 和 100 一起畫
        # 會變倒退鋸齒，hero 也會出現「?」。
        self.assertEqual(times, ["2026-12-11T12:00:00", "2026-12-11T13:00:00"])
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

    def test_two_years_and_all(self):
        records = [
            reading("2019-03-01T08:00:00", 1.0),
            reading("2025-06-01T08:00:00", 10.0),
            reading("2026-12-14T08:00:00", 29.0),
            reading("2026-12-14T09:00:00", 30.0),
        ]
        two, two_caption = trend_for_range(records, "730d", TODAY)
        self.assertEqual([p["reading"] for p in two], [10.0, 30.0])
        self.assertIn("兩年", two_caption)
        every, all_caption = trend_for_range(records, "all", TODAY)
        self.assertEqual([p["reading"] for p in every], [1.0, 10.0, 30.0])
        self.assertIn("全部", all_caption)


class TrendEndpointTests(unittest.TestCase):
    def test_endpoint_filters_and_rejects_unknown_range(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            cfg = replace(load_config(need_camera=False), data_dir=data, templates_dir=data / "templates")
            today = date.today().isoformat()  # API 用真的今天算範圍，日期寫死過兩週就會壞
            append_record(data, reading(f"{today}T00:00:00", 100.0))
            append_record(data, reading(f"{today}T00:00:01", 90.0, status="suspect"))
            client = create_dashboard(cfg).test_client()
            ok = client.get("/api/trend?range=14d")
            self.assertEqual(ok.status_code, 200)
            body = ok.get_json()
            self.assertEqual(body["range"], "14d")
            self.assertEqual(len(body["trend"]), 1)
            self.assertIn("兩週", body["caption"])
            bad = client.get("/api/trend?range=2y")
            self.assertEqual(bad.status_code, 400)
            for key in ("730d", "all"):
                self.assertEqual(client.get(f"/api/trend?range={key}").get_json()["range"], key)


class BillSeriesTests(unittest.TestCase):
    def test_receipt_month_maps_to_the_previous_read_day(self):
        from gas_meter.dashboard import bill_read_date, bill_series
        self.assertEqual(bill_read_date("202611"), date(2026, 10, 20))
        self.assertEqual(bill_read_date("202501"), date(2024, 12, 20))
        bills = [{"ym": "202611", "pointer": 1514, "usage": 16, "amount": 383, "status": "已繳"},
                 {"ym": "202001", "pointer": 900, "usage": 10, "amount": 100, "status": "已繳"}]
        manual_same = Record("2026-10-25T12:00:00", 1514, "ok", source="manual", value=1514.0, note="10 月帳單")
        manual_other = Record("2026-08-20T12:00:00", 1400, "ok", source="manual", value=1400.0)
        points = bill_series(bills, [manual_same, manual_other], "365d", TODAY)
        days = [p["day"] for p in points]
        self.assertIn("2026-10-20", days)
        self.assertNotIn("2020-12-20", days)  # 202001 → 2019-12-20，超出一年
        sources = [p["source"] for p in points]
        self.assertEqual(sources.count("bill"), 1)
        self.assertEqual(sources.count("manual"), 1)
        bill = next(p for p in points if p["source"] == "bill")
        self.assertEqual(bill["day"], "2026-10-20")
        self.assertEqual(bill["usage"], 16)
        self.assertEqual(bill["amount"], 383)
        camera, _ = trend_for_range([manual_same, reading("2026-12-14T12:00:00", 1533.0)], "365d", TODAY)
        self.assertEqual([p["source"] for p in camera], ["schedule"])
        self.assertIn("2019-12-20", [p["day"] for p in bill_series(bills, [], "all", TODAY)])

    def test_endpoint_returns_bill_series(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            cfg = replace(load_config(need_camera=False), data_dir=data, templates_dir=data / "templates")
            from gas_meter.storage import upsert_htgas_bills
            bill = type("B", (), {"ym": "202611", "pointer": 1514, "usage": 16, "amount": 383, "status": "已繳"})()
            upsert_htgas_bills(data, [bill])
            client = create_dashboard(cfg).test_client()
            body = client.get("/api/trend?range=365d").get_json()
            self.assertEqual(len(body["bills"]), 1)
            self.assertEqual(body["bills"][0]["day"], "2026-10-20")
            self.assertEqual(body["bills"][0]["reading"], 1514)
            self.assertIn("帳單抄表", body["caption"])
            self.assertIn("雙月 20 日", body["caption"])

    def test_read_day_wording_spells_out_the_dates(self):
        from gas_meter.htgas import SubmitDaySettings, read_day_text, submit_window_text
        even = SubmitDaySettings(enabled=True, months=(2, 4, 6, 8, 10, 12), day=20)
        self.assertEqual(read_day_text(even), "雙月 20 日")
        self.assertEqual(submit_window_text(even), "雙月 17–22 日")
        odd = SubmitDaySettings(enabled=True, months=(1, 3), day=1)
        self.assertEqual(submit_window_text(odd), "1、3 月 1 日的前 3 天到後 2 天")


if __name__ == "__main__":
    unittest.main()
