"""自報度數：code 00001 是尚未開放；試送窗口是抄表日前 3 天到後 2 天。"""

import json
import unittest
from datetime import date, datetime
from io import StringIO
from unittest.mock import patch
from contextlib import redirect_stdout

from gas_meter.htgas import (
    NOT_OPEN_MESSAGE, HtgasSettings, SubmitDaySettings, _check_and_insert, _classify_check,
    in_submit_window, is_submit_day, submit_period_key,
)
from gas_meter.scheduler import plan_side_effects


def _settings():
    return HtgasSettings(enabled=True, user_no="012345678", user_name="測試",
                         user_phone="0912000111", addr_contains="")


class _Resp:
    def __init__(self, payload):
        self._payload = payload
        self.text = json.dumps(payload)

    def json(self):
        return self._payload


class _Sess:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def post(self, url, data=None, headers=None, timeout=None):
        self.calls.append({"url": url, "data": data, "headers": headers})
        return _Resp(self.payload)


class CheckTests(unittest.TestCase):
    def test_code_00001_is_not_open_and_does_not_insert(self):
        kind, _addr = _classify_check({
            "code": "00001", "msg": "提供資料錯誤!，[帳密驗證失敗！]",
        })
        self.assertEqual(kind, "not_open")
        sess = _Sess({"code": "00001", "msg": "提供資料錯誤!，[帳密驗證失敗！]"})
        result = _check_and_insert(sess, _settings(), "1535", 2, True)
        self.assertEqual(result.error, "not_open")
        self.assertEqual(result.message, NOT_OPEN_MESSAGE)
        self.assertIn("非抄表期間", result.message)
        self.assertEqual(result.captcha_tries, 2)
        self.assertEqual(len(sess.calls), 1)
        body = json.loads(sess.calls[0]["data"]["data"])
        self.assertEqual(body["action"], "MntGrcsUserInputACheck_new")
        self.assertEqual(body["UCE_APPL_NOX"], "012345678")
        self.assertNotIn("txtUSE_PHONE", body)
        self.assertEqual(sess.calls[0]["headers"]["Content-Type"],
                         "application/x-www-form-urlencoded")
        self.assertNotIn("OFFICIAL_INSERT", sess.calls[0]["data"]["data"])

    def test_empty_datalist_is_the_page_alert(self):
        kind, _addr = _classify_check({
            "code": "00000",
            "data": [{"Exists": True, "dataList": []}],
        })
        self.assertEqual(kind, "not_open")

    def test_open_window_stops_before_insert_on_dry_run(self):
        sess = _Sess({
            "code": "00000",
            "data": [{"Exists": True, "dataList": [{"UCE_ADDR": "新北市林口區文化路1號"}]}],
        })
        result = _check_and_insert(sess, _settings(), "1535", 1, True)
        self.assertTrue(result.ok)
        self.assertTrue(result.dry_run)
        self.assertEqual(result.captcha_tries, 1)
        self.assertEqual(len(sess.calls), 1)


class WindowTests(unittest.TestCase):
    def setUp(self):
        self.s = SubmitDaySettings()

    def test_default_window_is_17_through_22_and_billing_day_stays_the_20th(self):
        for d in (17, 18, 19, 20, 21, 22):
            self.assertTrue(in_submit_window(date(2026, 12, d), self.s), d)
        self.assertFalse(in_submit_window(date(2026, 12, 16), self.s))
        self.assertFalse(in_submit_window(date(2026, 12, 23), self.s))
        self.assertFalse(in_submit_window(date(2026, 11, 20), self.s))
        self.assertTrue(is_submit_day(date(2026, 12, 20), self.s))
        self.assertFalse(is_submit_day(date(2026, 12, 17), self.s))
        self.assertEqual(submit_period_key(date(2026, 12, 17), self.s), "2026-12")
        self.assertEqual(submit_period_key(date(2026, 12, 22), self.s), "2026-12")

    def test_closed_today_does_not_try_again_and_is_not_a_reading_failure(self):
        plan = plan_side_effects(
            slot_start_at=datetime(2026, 12, 17, 13, 0), anchor=(12, 0),
            weekday_is_report_day=False, weekly_already_sent=False, bill_checked_today=True,
            is_submit_day=True, already_submitted=False, reading_int=1535, skipped=False,
            pending=False, failure_streak=0, alert_after=3, failure_alert_sent=False,
            submit_warning_sent=False, submit_closed_today=True,
        )
        self.assertIsNone(plan.submit_reading)
        self.assertFalse(plan.submit_warning)
        self.assertFalse(plan.failure_alert)


class CliTests(unittest.TestCase):
    def test_dry_run_prints_captcha_tries(self):
        from gas_meter.htgas import SubmitResult
        from gas_meter.__main__ import cmd_submit

        result = SubmitResult(ok=False, error="not_open", message=NOT_OPEN_MESSAGE,
                              captcha_tries=3, reading="1535", dry_run=True)
        buf = StringIO()
        with patch("gas_meter.htgas.run_submit", return_value=result), \
             patch("gas_meter.htgas.load_settings", return_value=_settings()), \
             redirect_stdout(buf):
            code = cmd_submit(object(), "1535", True)
        self.assertEqual(code, 1)
        self.assertIn("非抄表期間", buf.getvalue())
        self.assertIn("驗證碼第 3 次", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
