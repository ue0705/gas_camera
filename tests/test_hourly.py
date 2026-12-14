"""每小時排程、副作用不要重複、短間隔的合理性檢查、每日用量。"""

import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from gas_meter.check import SHORT_SPIKE_M3, Caps, allowed, daily_rates, judge
from gas_meter.config import CheckSettings, load_config
from gas_meter.dashboard import daily_points, trend_series, usage_series, validate_settings
from gas_meter.scheduler import (
    CAPTURE_BUDGET_SEC,
    ScheduledRun,
    anchor_hm,
    attempts_that_fit,
    daily_slot,
    execute_slot,
    plan_side_effects,
    retry_would_overlap,
    slot_reaches_anchor,
    slot_start,
    streak_for_windows,
)
from gas_meter.storage import Record, append_record, latest_slot_reading
from gas_meter.weekly import failure_text


def _ns(**kw):
    return SimpleNamespace(**kw)


class SlotTests(unittest.TestCase):
    def test_hourly_slots_align_to_the_hour(self):
        self.assertEqual(slot_start(datetime(2026, 12, 14, 12, 34, 5), 60), datetime(2026, 12, 14, 12, 0))
        self.assertEqual(slot_start(datetime(2026, 12, 14, 0, 0), 60), datetime(2026, 12, 14, 0, 0))
        self.assertEqual(slot_start(datetime(2026, 12, 14, 23, 59), 60), datetime(2026, 12, 14, 23, 0))

    def test_anchor_is_the_time_closest_to_noon(self):
        self.assertEqual(anchor_hm([(0, 0), (12, 0)]), (12, 0))
        self.assertEqual(anchor_hm([(8, 0)]), (8, 0))

    def test_midnight_slot_is_not_after_noon(self):
        self.assertFalse(slot_reaches_anchor(datetime(2026, 12, 14, 0, 0), 12, 0))
        self.assertFalse(slot_reaches_anchor(datetime(2026, 12, 14, 11, 0), 12, 0))
        self.assertTrue(slot_reaches_anchor(datetime(2026, 12, 14, 12, 0), 12, 0))
        self.assertTrue(slot_reaches_anchor(datetime(2026, 12, 14, 15, 0), 12, 0))

    def test_daily_slots_do_not_share_one_gate_for_the_whole_day(self):
        noon = datetime(2026, 12, 14, 15, 0)
        start, end = daily_slot(noon, [(0, 0), (12, 0)])
        self.assertEqual((start, end), (datetime(2026, 12, 14, 12, 0), datetime(2026, 12, 15, 0, 0)))
        start, end = daily_slot(datetime(2026, 12, 14, 1, 0), [(0, 0), (12, 0)])
        self.assertEqual((start, end), (datetime(2026, 12, 14, 0, 0), datetime(2026, 12, 14, 12, 0)))


class RetryBudgetTests(unittest.TestCase):
    def test_retries_stay_inside_the_slot(self):
        # 60 分鐘、5 分鐘一試、截圖預算 70 秒：預設 4 次都放得下
        self.assertEqual(attempts_that_fit(60 * 60, 5 * 60, 4, CAPTURE_BUDGET_SEC), 4)
        # 15 分鐘只夠 3 次（含第一次）
        self.assertEqual(attempts_that_fit(15 * 60, 5 * 60, 7, CAPTURE_BUDGET_SEC), 3)
        # 5 分鐘只夠試一次
        self.assertEqual(attempts_that_fit(5 * 60, 5 * 60, 7, CAPTURE_BUDGET_SEC), 1)

    def test_execute_slot_stops_before_the_next_hour(self):
        clock = _ns(t=datetime(2026, 12, 14, 12, 0))

        def now():
            return clock.t

        def sleep(sec):
            clock.t += timedelta(seconds=sec)

        calls = []

        def take():
            calls.append(clock.t)
            return _ns(ok=False, status="capture_failed", display="", problem="逾時")

        end = datetime(2026, 12, 14, 13, 0)
        # 要求遠多於一個小時能容納的次數：做到再試會跨過 13:00 就停
        execute_slot(attempts=30, retry_interval_sec=5 * 60, slot_end=end, take=take, sleep=sleep,
                     now=now, capture_sec=CAPTURE_BUDGET_SEC)
        self.assertGreaterEqual(len(calls), 8)
        self.assertLessEqual(len(calls), 13)
        self.assertLess(clock.t, end)
        for t in calls:
            self.assertLess(t, end)
        self.assertTrue(retry_would_overlap(datetime(2026, 12, 14, 12, 55), end, 5 * 60, CAPTURE_BUDGET_SEC))
        self.assertFalse(retry_would_overlap(datetime(2026, 12, 14, 12, 40), end, 5 * 60, CAPTURE_BUDGET_SEC))


class GateTests(unittest.TestCase):
    def test_second_hour_is_not_blocked_by_the_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            append_record(data, Record("2026-12-14T12:05:00", 1533, "ok", source="schedule", value=1533.46,
                                       decimals="46"))
            noon = latest_slot_reading(data, datetime(2026, 12, 14, 12, 0), datetime(2026, 12, 14, 13, 0), "schedule")
            later = latest_slot_reading(data, datetime(2026, 12, 14, 13, 0), datetime(2026, 12, 14, 14, 0), "schedule")
            self.assertIsNotNone(noon)
            self.assertIsNone(later)
            append_record(data, Record("2026-12-14T13:02:00", 1533, "ok", source="schedule", value=1533.50,
                                       decimals="50"))
            later = latest_slot_reading(data, datetime(2026, 12, 14, 13, 0), datetime(2026, 12, 14, 14, 0), "schedule")
            self.assertEqual(later.display, "1533.50")

    def test_streak_counts_only_trailing_empty_slots(self):
        windows = [(datetime(2026, 12, 14, h, 0), datetime(2026, 12, 14, h + 1, 0)) for h in (10, 11, 12)]
        self.assertEqual(streak_for_windows(windows, [datetime(2026, 12, 14, 10, 5)]), 2)
        self.assertEqual(streak_for_windows(windows, [datetime(2026, 12, 14, 12, 1)]), 0)


class SideEffectTests(unittest.TestCase):
    def _plan(self, **kw):
        base = dict(slot_start_at=datetime(2026, 12, 20, 12, 0), anchor=(12, 0),
                    weekday_is_report_day=False, weekly_already_sent=False, bill_checked_today=False,
                    is_submit_day=True, already_submitted=False, reading_int=1533, skipped=False, pending=False,
                    failure_streak=0, alert_after=3, failure_alert_sent=False, submit_warning_sent=False)
        base.update(kw)
        return plan_side_effects(**base)

    def test_submit_uses_the_noon_reading_once(self):
        plan = self._plan()
        self.assertEqual(plan.submit_reading, 1533)
        self.assertFalse(plan.submit_warning)
        again = self._plan(already_submitted=True, reading_int=1534)
        self.assertIsNone(again.submit_reading)

    def test_skipped_slot_is_not_a_reading_failure(self):
        # 舊 bug：同一天第二個時刻回 None（今天已經有紀錄），自報路徑把它當成讀表失敗。
        plan = self._plan(slot_start_at=datetime(2026, 12, 20, 18, 0), skipped=True, reading_int=None,
                          failure_streak=5)
        self.assertIsNone(plan.submit_reading)
        self.assertFalse(plan.submit_warning)
        self.assertFalse(plan.failure_alert)

    def test_later_hour_can_submit_after_noon_failed(self):
        plan = self._plan(slot_start_at=datetime(2026, 12, 20, 13, 0), reading_int=1533, failure_streak=0)
        self.assertEqual(plan.submit_reading, 1533)

    def test_before_noon_does_not_submit_or_sync(self):
        plan = self._plan(slot_start_at=datetime(2026, 12, 20, 11, 0), reading_int=1533)
        self.assertIsNone(plan.submit_reading)
        self.assertFalse(plan.bill_sync)
        self.assertFalse(plan.weekly)

    def test_failure_alert_once_per_day_and_not_on_the_weekly(self):
        plan = self._plan(is_submit_day=False, reading_int=None, failure_streak=3, bill_checked_today=True)
        self.assertTrue(plan.failure_alert)
        again = self._plan(is_submit_day=False, reading_int=None, failure_streak=4,
                           failure_alert_sent=True, bill_checked_today=True)
        self.assertFalse(again.failure_alert)
        # 週報那天改由週報帶失敗說明，不另發一則
        monday = self._plan(is_submit_day=False, reading_int=None, failure_streak=3,
                            weekday_is_report_day=True, bill_checked_today=True)
        self.assertTrue(monday.weekly)
        self.assertFalse(monday.failure_alert)

    def test_submit_warning_waits_for_several_failures(self):
        early = self._plan(reading_int=None, failure_streak=1, bill_checked_today=True)
        self.assertFalse(early.submit_warning)
        later = self._plan(reading_int=None, failure_streak=3, bill_checked_today=True)
        self.assertTrue(later.submit_warning)
        self.assertFalse(later.failure_alert)
        done = self._plan(reading_int=None, failure_streak=4, submit_warning_sent=True, bill_checked_today=True)
        self.assertFalse(done.submit_warning)

    def test_weekly_only_after_anchor_and_only_once(self):
        morning = self._plan(slot_start_at=datetime(2026, 12, 14, 8, 0), is_submit_day=False,
                             weekday_is_report_day=True, bill_checked_today=True)
        self.assertFalse(morning.weekly)
        noon = self._plan(slot_start_at=datetime(2026, 12, 14, 12, 0), is_submit_day=False,
                          weekday_is_report_day=True, bill_checked_today=True)
        self.assertTrue(noon.weekly)
        sent = self._plan(slot_start_at=datetime(2026, 12, 14, 13, 0), is_submit_day=False,
                          weekday_is_report_day=True, weekly_already_sent=True, bill_checked_today=True)
        self.assertFalse(sent.weekly)

    def test_bill_sync_once(self):
        self.assertTrue(self._plan(is_submit_day=False, bill_checked_today=False).bill_sync)
        self.assertFalse(self._plan(is_submit_day=False, bill_checked_today=True).bill_sync)


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.cs = CheckSettings()
        self.caps = Caps(5.0, 5.0, 0, True)

    def _rec(self, ts, number, decimals=""):
        reading = int(number)
        return Record(ts, reading, "ok", value=number, decimals=decimals)

    def test_zero_and_small_hourly_deltas_are_ok(self):
        base = self._rec("2026-12-14T12:00:00", 1533.46, "46")
        same = self._rec("2026-12-14T13:00:00", 1533.46, "46")
        small = self._rec("2026-12-14T13:00:00", 1533.51, "51")
        self.assertEqual(judge(same, base, self.caps, self.cs, 50).status, "ok")
        self.assertEqual(judge(small, base, self.caps, self.cs, 50).status, "ok")
        # 整數完全沒動
        base_i = self._rec("2026-12-14T12:00:00", 1533.0)
        same_i = self._rec("2026-12-14T13:00:00", 1533.0)
        self.assertEqual(judge(same_i, base_i, self.caps, self.cs, 50).status, "ok")

    def test_hourly_jump_of_several_cubic_metres_is_pending(self):
        base = self._rec("2026-12-14T12:00:00", 100.0)
        jumped = self._rec("2026-12-14T13:00:00", 103.0)
        limit = allowed(datetime(2026, 12, 14, 12), datetime(2026, 12, 14, 13), self.caps, self.cs)
        self.assertLessEqual(limit, SHORT_SPIKE_M3 + self.cs.slack + 0.01)
        self.assertEqual(judge(jumped, base, self.caps, self.cs, 50).status, "pending")

    def test_a_full_day_still_uses_the_daily_cap(self):
        t0 = datetime(2026, 12, 14, 12)
        t1 = datetime(2026, 12, 15, 12)
        limit = allowed(t0, t1, self.caps, self.cs)
        self.assertAlmostEqual(limit, 5.0 + self.cs.slack)
        base = self._rec("2026-12-14T12:00:00", 100.0)
        nxt = self._rec("2026-12-15T12:00:00", 104.0)
        self.assertEqual(judge(nxt, base, self.caps, self.cs, 50).status, "ok")

    def test_hourly_points_do_not_turn_the_daily_cap_into_an_hourly_one(self):
        history = [
            self._rec("2026-12-01T12:00:00", 100.0),
            self._rec("2026-12-01T13:00:00", 100.02),
            self._rec("2026-12-02T12:00:00", 101.0),
            self._rec("2026-12-02T13:00:00", 101.01),
        ]
        weekday, weekend = daily_rates(history)
        self.assertEqual(weekend, [])
        self.assertEqual(len(weekday), 1)
        self.assertAlmostEqual(weekday[0], 1.0, places=2)


class UsageTests(unittest.TestCase):
    def test_daily_usage_is_last_of_day_minus_previous_last(self):
        records = [
            Record("2026-12-13T10:00:00", 100, "ok", source="schedule", value=100.0),
            Record("2026-12-13T23:00:00", 100, "ok", source="schedule", value=100.4),
            Record("2026-12-14T01:00:00", 100, "ok", source="schedule", value=100.5),
            Record("2026-12-14T23:00:00", 101, "ok", source="schedule", value=101.2),
        ]
        points = daily_points(records)
        self.assertEqual([p.reading for p in points], [100.4, 101.2])
        usage = usage_series(points)
        self.assertEqual(usage[0]["total"], 0.8)
        self.assertEqual(usage[0]["gap_days"], 1)
        self.assertEqual(usage[0]["per_day"], 0.8)

    def test_one_reading_a_day_matches_the_old_series(self):
        records = [
            Record("2026-12-13T12:00:00", 100, "ok", source="schedule", value=100.0),
            Record("2026-12-14T12:00:05", 101, "ok", source="schedule", value=101.25, decimals="25"),
        ]
        points = daily_points(records)
        self.assertEqual(usage_series(points)[0]["total"], 1.25)

    def test_recent_trend_keeps_hourly_points(self):
        records = [
            Record("2026-11-01T12:00:00", 90, "ok", source="schedule", value=90.0),
            Record("2026-12-14T12:00:00", 100, "ok", source="schedule", value=100.0),
            Record("2026-12-14T13:00:00", 100, "ok", source="schedule", value=100.1),
        ]
        points = daily_points(records)
        trend = trend_series(records, points, today=datetime(2026, 12, 14).date())
        times = [p["time"] for p in trend]
        self.assertNotIn("2026-11-01T12:00:00", times)
        self.assertIn("2026-12-14T12:00:00", times)
        self.assertIn("2026-12-14T13:00:00", times)

    def test_settings_keep_interval(self):
        changes, err = validate_settings({"daily_time": "12:00", "interval_min": 60})
        self.assertIsNone(err)
        self.assertEqual(changes["schedule"]["interval_min"], 60)
        self.assertEqual(changes["schedule"]["daily_times"], ["12:00"])
        _, err = validate_settings({"daily_time": "12:00", "interval_min": 5})
        self.assertIsNotNone(err)
        changes, err = validate_settings({"daily_time": "08:30", "interval_min": 0})
        self.assertIsNone(err)
        self.assertEqual(changes["schedule"]["interval_min"], 0)


class FailureTextTests(unittest.TestCase):
    def test_existing_ok_reading_suppresses_the_warning(self):
        records = [Record("2026-12-14T11:00:00", 1533, "ok", source="schedule", value=1533.0)]
        failed = _ns(ok=False, status="capture_failed", problem="逾時", text="", display="")
        today = datetime(2026, 12, 14).date()
        self.assertEqual(failure_text(failed, records, today), "")
        self.assertEqual(failure_text(None, records, today), "")
        self.assertNotEqual(failure_text(failed, [], today), "")


class HandleTests(unittest.TestCase):
    def test_skipped_submit_day_does_not_warn(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = replace(load_config(need_camera=False), data_dir=Path(tmp), templates_dir=Path(tmp))
            weekly = _ns(ws=_ns(enabled=True, weekday=1, webhook="https://example.invalid/hook"),
                         on_scheduled_reading=lambda out: None)
            run = ScheduledRun(outcome=None, slot_start=datetime(2026, 12, 20, 18, 0),
                               slot_end=datetime(2026, 12, 20, 19, 0), skipped=True, failure_streak=6)
            from gas_meter.app import handle_scheduled_run
            with patch("gas_meter.app._run_htgas_sync") as sync, \
                    patch("gas_meter.app._run_htgas_submit") as submit, \
                    patch("gas_meter.app._notify_once") as notify:
                handle_scheduled_run(cfg, weekly, run)
                submit.assert_not_called()
                notify.assert_not_called()
                sync.assert_called_once()


if __name__ == "__main__":
    unittest.main()
