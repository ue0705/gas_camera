"""倒退／超速檢查、掃描、儀表板修正與刪除。"""

import tempfile
import unittest
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from gas_meter.config import load_config
from gas_meter.dashboard import create_dashboard, daily_points, parse_edit, usage_series
from gas_meter.reading import digits_detail_json
from gas_meter.sanity import SanitySettings, find_anomalies, guard, reason_for
from gas_meter.storage import (Record, append_record, edit_record, get_record, last_ok_record,
                              latest_slot_reading, set_status)


def rec(ts, value, status="ok", reading=None, decimals=""):
    if reading is None and value is not None:
        reading = int(value)
    return Record(ts, reading, status, value=value, decimals=decimals)


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.settings = SanitySettings()

    def test_backwards_value_and_integer_are_suspect(self):
        prior = rec("2026-12-11T12:00:00", 1535.94, decimals="94")
        dropped = rec("2026-12-11T18:18:00", 1535.80, decimals="80")
        self.assertEqual(reason_for(dropped, prior, self.settings), "倒退：上一筆 1535.94")
        self.assertEqual(guard(dropped, prior, self.settings), "倒退：上一筆 1535.94")
        self.assertEqual(dropped.status, "suspect")
        self.assertIn("倒退：上一筆 1535.94", dropped.note)

        lower_int = rec("2026-12-11T18:18:00", 1534.10, decimals="10")
        self.assertTrue(reason_for(lower_int, prior, self.settings).startswith("倒退"))

    def test_tiny_drop_is_allowed(self):
        prior = rec("2026-12-11T12:00:00", 1535.94, decimals="94")
        jitter = rec("2026-12-11T13:00:00", 1535.90, decimals="90")
        self.assertIsNone(reason_for(jitter, prior, self.settings))
        self.assertIsNone(guard(jitter, prior, self.settings))
        self.assertEqual(jitter.status, "ok")

    def test_rate_uses_elapsed_hours_and_a_minimum(self):
        prior = rec("2026-12-14T12:00:00", 100.0)
        fast = rec("2026-12-14T13:00:00", 103.0)
        self.assertIn("增加過快", reason_for(fast, prior, self.settings))
        slow = rec("2026-12-14T13:00:00", 101.5)
        self.assertIsNone(reason_for(slow, prior, self.settings))
        # 6 分鐘增加 0.4：按時速只有 0.2，但最低額度 0.5，所以放行
        spike = rec("2026-12-14T12:06:00", 100.4)
        self.assertIsNone(reason_for(spike, prior, self.settings))
        too_much = rec("2026-12-14T12:06:00", 100.8)
        self.assertIn("增加過快", reason_for(too_much, prior, self.settings))

    def test_pending_is_not_rewritten(self):
        prior = rec("2026-12-14T12:00:00", 100.0)
        pending = rec("2026-12-14T13:00:00", 90.0, status="pending")
        self.assertIsNone(guard(pending, prior, self.settings))
        self.assertEqual(pending.status, "pending")

    def test_no_prior_is_ok(self):
        self.assertIsNone(reason_for(rec("2026-12-14T12:00:00", 100.0), None, self.settings))


class ScanTests(unittest.TestCase):
    def test_scan_skips_a_bad_row_when_judging_the_next(self):
        rows = [
            rec("2026-12-11T12:00:00", 1535.94, decimals="94"),
            rec("2026-12-11T18:18:00", 1534.10, decimals="10"),
            rec("2026-12-11T19:00:00", 1536.00, decimals="00"),
        ]
        found = find_anomalies(rows, SanitySettings())
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0][0].time, "2026-12-11T18:18:00")

    def test_apply_marks_suspect_and_dry_run_does_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            append_record(data, rec("2026-12-11T12:00:00", 1535.94, decimals="94"))
            bad = append_record(data, rec("2026-12-11T18:18:00", 1534.20, decimals="20"))
            from gas_meter.sanity import find_anomalies, load_sanity
            from gas_meter.storage import all_records
            self.assertEqual(len(find_anomalies(all_records(data), SanitySettings())), 1)
            self.assertEqual(get_record(data, bad).status, "ok")
            set_status(data, bad, "suspect", "倒退：上一筆 1535.94")
            self.assertEqual(get_record(data, bad).status, "suspect")
            self.assertIn("倒退", get_record(data, bad).note)
            self.assertEqual(find_anomalies(all_records(data), load_sanity()), [])


class UsageTests(unittest.TestCase):
    def test_suspect_is_excluded_from_daily_usage(self):
        rows = [
            rec("2026-12-13T23:00:00", 100.0),
            rec("2026-12-14T18:00:00", 90.0, status="suspect"),
            rec("2026-12-14T23:00:00", 101.0),
        ]
        points = daily_points(rows)
        self.assertEqual([p.reading for p in points], [100.0, 101.0])
        self.assertEqual(usage_series(points)[0]["total"], 1.0)

    def test_suspect_counts_as_a_slot_reading(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            append_record(data, Record("2026-12-14T12:05:00", 1534, "suspect", source="schedule",
                                       value=1534.1, decimals="10"))
            found = latest_slot_reading(data, datetime(2026, 12, 14, 12, 0), datetime(2026, 12, 14, 13, 0), "schedule")
            self.assertIsNotNone(found)
            self.assertEqual(found.status, "suspect")

    def test_last_ok_skips_suspect(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            ok_id = append_record(data, rec("2026-12-14T12:00:00", 1535.0))
            append_record(data, Record("2026-12-14T18:00:00", 1534, "suspect", source="schedule", value=1534.0))
            self.assertEqual(last_ok_record(data).id, ok_id)


class EditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.cfg = replace(load_config(need_camera=False), data_dir=self.data, templates_dir=self.data / "templates")
        self.prior = append_record(self.data, rec("2026-12-11T12:00:00", 1535.94, decimals="94"))
        self.bad = append_record(self.data, rec("2026-12-11T18:18:00", 1534.20, decimals="20"))
        self.client = create_dashboard(self.cfg).test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def test_confirm_is_required(self):
        r = self.client.patch(f"/api/records/{self.bad}", json={"reading": 1536, "status": "ok"})
        self.assertEqual(r.status_code, 400)
        r = self.client.delete(f"/api/records/{self.bad}", json={})
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/api/sanity/scan", json={"apply": True})
        self.assertEqual(r.status_code, 400)
        _, err = parse_edit({"reading": 1536, "status": "ok"})
        self.assertIn("confirm", err)

    def test_edit_keeps_original_and_second_edit_does_not_overwrite_it(self):
        r = self.client.patch(f"/api/records/{self.bad}", json={
            "confirm": True, "reading": 1536, "decimals": "10", "status": "ok", "learn": True,
        })
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        self.assertEqual(body["display"], "1536.10")
        self.assertIn("沒有留下整張截圖", body["learn_note"])
        saved = get_record(self.data, self.bad)
        self.assertEqual(saved.status, "ok")
        self.assertEqual(saved.orig_value, 1534.20)
        self.assertTrue(saved.edited_at)
        self.assertIn("已手動修正", saved.note)
        r = self.client.patch(f"/api/records/{self.bad}", json={
            "confirm": True, "reading": 1536, "decimals": "20", "status": "ok",
        })
        self.assertEqual(r.status_code, 200)
        again = get_record(self.data, self.bad)
        self.assertEqual(again.orig_value, 1534.20)
        self.assertEqual(again.value, 1536.20)

    def test_scan_apply_and_delete(self):
        listed = self.client.post("/api/sanity/scan", json={"confirm": True, "apply": False}).get_json()
        self.assertEqual(listed["count"], 1)
        self.assertEqual(get_record(self.data, self.bad).status, "ok")
        applied = self.client.post("/api/sanity/scan", json={"confirm": True, "apply": True}).get_json()
        self.assertEqual(applied["count"], 1)
        self.assertEqual(get_record(self.data, self.bad).status, "suspect")
        payload = self.client.get("/api/data").get_json()
        days = [p["reading"] for p in payload["daily"]]
        self.assertEqual(days, [1535.94])
        gone = self.client.delete(f"/api/records/{self.bad}", json={"confirm": True})
        self.assertEqual(gone.status_code, 200)
        self.assertIsNone(get_record(self.data, self.bad))

    def test_promoting_a_backwards_row_to_ok_becomes_suspect(self):
        from unittest.mock import patch
        set_status(self.data, self.bad, "pending", "先掛起")
        with patch("gas_meter.sanity.alert_suspect") as alert:
            written = set_status(self.data, self.bad, "ok", "想標成正確")
        self.assertEqual(written, "suspect")
        self.assertEqual(get_record(self.data, self.bad).status, "suspect")
        alert.assert_called_once()

    def test_digits_detail_json(self):
        match = type("M", (), {"digit": 5, "score": 0.98})()
        reading = type("R", (), {"matches": [match]})()
        import json
        detail = json.loads(digits_detail_json(reading))
        self.assertEqual(detail, [{"pos": 1, "digit": 5, "score": 0.98}])

    def test_edit_record_direct(self):
        updated = edit_record(self.data, self.bad, reading=1536, decimals="", status="rejected")
        self.assertEqual(updated.display, "1536")
        self.assertEqual(updated.orig_reading, 1534)


if __name__ == "__main__":
    unittest.main()
