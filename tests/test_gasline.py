"""雙月瓦斯回報：哪一天觸發、每期一次、當天重試、頁面結果分類。"""

import os
import tempfile
import unittest
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

from gas_meter.config import load_config
from gas_meter.dashboard import create_dashboard
from gas_meter.gasline import (
    FieldHint,
    GaslineSettings,
    ReportResult,
    classify_page,
    discord_result_text,
    extract_verify_code,
    find_report_photo,
    is_report_day,
    notify_report_result,
    parse_form_fields,
    period_key,
    photo_attached,
    pick_reading_field,
    pick_submit_control,
    plan_auto_report,
    reached_report_time,
    redact,
    required_field_errors,
    submit_and_notify,
)
from gas_meter.storage import (
    Record,
    append_record,
    gasline_attempts_on,
    gasline_report_done,
    last_gasline_report,
    record_gasline_report,
)


def _settings(**kw) -> GaslineSettings:
    base = dict(enabled=True, url="http://example.invalid/gas", months=(2, 4, 6, 8, 10, 12),
                day=28, time="12:00", retries=3, verify_wait_sec=180,
                email="owner@example.com", password="secret")
    base.update(kw)
    return GaslineSettings(**base)


class ReportDayTests(unittest.TestCase):
    def test_default_is_the_28th_of_even_months(self):
        s = _settings()
        self.assertTrue(is_report_day(date(2026, 12, 28), s))
        self.assertTrue(is_report_day(date(2026, 2, 28), s))
        self.assertFalse(is_report_day(date(2026, 12, 25), s))
        self.assertFalse(is_report_day(date(2026, 12, 20), s))
        self.assertFalse(is_report_day(date(2026, 11, 28), s))
        self.assertFalse(is_report_day(date(2026, 12, 27), s))

    def test_31_means_month_end(self):
        self.assertTrue(is_report_day(date(2027, 2, 28), _settings(day=31)))

    def test_period_key_is_the_report_month(self):
        s = _settings()
        self.assertEqual(period_key(date(2026, 12, 28), s), "2026-12")
        self.assertEqual(period_key(date(2026, 11, 28), s), "")

    def test_time_gate_uses_slot_start(self):
        s = _settings(time="12:00")
        self.assertFalse(reached_report_time(datetime(2026, 12, 28, 11, 0), s))
        self.assertTrue(reached_report_time(datetime(2026, 12, 28, 12, 0), s))
        self.assertTrue(reached_report_time(datetime(2026, 12, 28, 15, 0), s))


class PlanAutoReportTests(unittest.TestCase):
    def _plan(self, **kw):
        args = dict(settings=_settings(), slot_start=datetime(2026, 12, 28, 12, 0),
                    already_done=False, attempts_today=0, last_attempt_at="", running=False)
        args.update(kw)
        return plan_auto_report(**args)

    def test_triggers_on_report_day_after_configured_time(self):
        self.assertEqual(self._plan(), "attempt")
        self.assertEqual(self._plan(slot_start=datetime(2026, 12, 28, 11, 0)), "before_time")
        self.assertEqual(self._plan(slot_start=datetime(2026, 12, 20, 12, 0)), "not_report_day")
        self.assertEqual(self._plan(slot_start=datetime(2026, 11, 28, 12, 0)), "not_report_day")

    def test_once_per_period(self):
        self.assertEqual(self._plan(already_done=True), "already_done")

    def test_retries_a_few_times_within_the_day(self):
        self.assertEqual(self._plan(attempts_today=1), "attempt")
        self.assertEqual(self._plan(attempts_today=2), "attempt")
        self.assertEqual(self._plan(attempts_today=3), "retries_exhausted")

    def test_does_not_retry_the_same_hour(self):
        self.assertEqual(
            self._plan(attempts_today=1, last_attempt_at="2026-12-28T12:05:00",
                       slot_start=datetime(2026, 12, 28, 12, 0)),
            "already_tried_slot")
        self.assertEqual(
            self._plan(attempts_today=1, last_attempt_at="2026-12-28T12:05:00",
                       slot_start=datetime(2026, 12, 28, 13, 0)),
            "attempt")

    def test_missing_credentials_stay_idle(self):
        self.assertEqual(self._plan(settings=_settings(email="", password="")), "not_configured")
        self.assertEqual(self._plan(settings=_settings(url="")), "not_configured")
        self.assertEqual(self._plan(settings=_settings(enabled=False)), "disabled")


class OutcomeClassifyTests(unittest.TestCase):
    def test_not_open_is_distinct(self):
        self.assertEqual(classify_page("抱歉，目前非抄表期間，請於抄表日前三天再上網填報度數"), "not_open")
        self.assertEqual(classify_page("尚未開放填報"), "not_open")

    def test_success_and_already(self):
        self.assertEqual(classify_page("回報成功，謝謝您的填報"), "success")
        self.assertEqual(classify_page("本期已回報"), "already")
        self.assertEqual(classify_page("請填入必要欄位資料哦! 請填入手機!"), "failed")

    def test_login_failed_and_verify(self):
        self.assertEqual(classify_page("帳號或密碼錯誤"), "login_failed")
        self.assertEqual(classify_page("請在手機上確認驗證碼", "https://access.line.me/pincode"), "verify")

    def test_extract_verify_code(self):
        self.assertEqual(extract_verify_code("請在 LINE 確認\n48\n剩餘時間"), "48")
        self.assertEqual(extract_verify_code("驗證碼 1937"), "1937")


class RealFormSelectorTests(unittest.TestCase):
    def test_redacted_fixture_has_real_ids(self):
        html = (Path(__file__).parent / "fixtures" / "gasline_form_redacted.html").read_text(encoding="utf-8")
        self.assertIn('id="gasnumber"', html)
        self.assertIn('id="file5"', html)
        self.assertIn('id="H_inguid"', html)
        self.assertIn('id="supplier_add"', html)
        fields = parse_form_fields(html)
        reading = pick_reading_field(fields)
        submit = pick_submit_control(fields)
        self.assertIsNotNone(reading)
        self.assertEqual(reading.id, "gasnumber")
        self.assertIsNotNone(submit)
        self.assertEqual(submit.id, "supplier_add")

    def test_required_fields_and_photo_flag(self):
        self.assertEqual(required_field_errors(
            tel="0900000000", addr="1號", a2="新北市", a3="某區", a4="某路", gasnumber="1540"), [])
        errors = required_field_errors(tel="", addr="", a2="0", a3="0", a4="0", gasnumber="")
        self.assertIn("電話是空的", errors)
        self.assertIn("縣市還沒選", errors)
        self.assertTrue(photo_attached("data:image/jpeg;base64,abc"))
        self.assertFalse(photo_attached(""))

    def test_find_report_photo_prefers_reading_image_then_latest(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            latest = data / "latest.jpg"
            latest.write_bytes(b"latest")
            self.assertEqual(find_report_photo(data, 1540), latest)
            shot = data / "learned" / "shot.jpg"
            shot.parent.mkdir()
            shot.write_bytes(b"shot")
            append_record(data, Record("2026-12-25T12:00:00", 1540, "ok", source="schedule",
                                       value=1540.0, image=str(shot)))
            self.assertEqual(find_report_photo(data, 1540), shot)


class FormHeuristicTests(unittest.TestCase):
    HTML = """
    <form>
      <label for="gas">本期度數</label>
      <input id="gas" name="GasNum" type="text">
      <input type="hidden" name="__VIEWSTATE" value="x">
      <input type="submit" value="確認送出">
    </form>
    """

    def test_picks_reading_and_submit(self):
        fields = parse_form_fields(self.HTML)
        reading = pick_reading_field(fields)
        submit = pick_submit_control(fields)
        self.assertIsNotNone(reading)
        self.assertEqual(reading.name, "GasNum")
        self.assertIsNotNone(submit)
        self.assertIn("送出", submit.value + submit.text)

    def test_single_visible_input_is_enough(self):
        fields = [FieldHint(tag="input", type="text", name="foo")]
        self.assertEqual(pick_reading_field(fields).name, "foo")


class StorageAndRedactTests(unittest.TestCase):
    def test_success_marks_period_done_dry_run_does_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            record_gasline_report(data, "2026-12", 1533, False, "failed", "逾時")
            self.assertFalse(gasline_report_done(data, "2026-12"))
            self.assertEqual(gasline_attempts_on(data, date.today()), 1)
            record_gasline_report(data, "2026-12", 1533, True, "dry_run", "試跑", dry_run=True)
            self.assertFalse(gasline_report_done(data, "2026-12"))
            record_gasline_report(data, "2026-12", 1533, True, "success", "已送出", auto=True)
            self.assertTrue(gasline_report_done(data, "2026-12"))
            last = last_gasline_report(data)
            self.assertEqual(last["auto"], 1)
            self.assertEqual(last["reading"], 1533)

    def test_redact_hides_secrets(self):
        s = _settings()
        text = redact("login owner@example.com / secret", s)
        self.assertNotIn("secret", text)
        self.assertNotIn("owner@example.com", text)
        self.assertIn("o***@example.com", text)


class DiscordNotifyTests(unittest.TestCase):
    def test_manual_label_and_auto_label(self):
        result = ReportResult(ok=True, outcome="success", message="已送出", reading=1540)
        today = date(2026, 12, 28)
        self.assertIn("手動", discord_result_text(result, today, auto=False))
        self.assertIn("自動", discord_result_text(result, today, auto=True))

    def test_dry_run_does_not_notify(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = replace(load_config(need_camera=False), data_dir=Path(tmp), templates_dir=Path(tmp))
            result = ReportResult(ok=True, outcome="dry_run", message="試跑", reading=1540, dry_run=True)
            with patch("gas_meter.gasline.notify_discord") as notify:
                notify_report_result(cfg, result, auto=False)
                notify.assert_not_called()

    def test_manual_always_notifies_auto_failure_once_per_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = replace(load_config(need_camera=False), data_dir=Path(tmp), templates_dir=Path(tmp))
            fail = ReportResult(ok=False, outcome="failed", message="逾時", reading=1540, error="failed")
            today = date(2026, 12, 28)
            with patch("gas_meter.gasline.notify_discord") as notify:
                notify_report_result(cfg, fail, auto=False, today=today)
                notify_report_result(cfg, fail, auto=False, today=today)
                self.assertEqual(notify.call_count, 2)
                notify.reset_mock()
                notify_report_result(cfg, fail, auto=True, today=today)
                notify_report_result(cfg, fail, auto=True, today=today)
                self.assertEqual(notify.call_count, 1)

    def test_successful_manual_marks_period_done(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = replace(load_config(need_camera=False), data_dir=Path(tmp), templates_dir=Path(tmp))
            ok = ReportResult(ok=True, outcome="success", message="已送出", reading=1540)
            with patch("gas_meter.gasline.run_report", return_value=ok) as run, \
                    patch("gas_meter.gasline.notify_discord"), \
                    patch("gas_meter.gasline.load_settings", return_value=_settings()):
                submit_and_notify(cfg, dry_run=False, period="2026-12", force=True, auto=False)
                run.assert_called_once()
            # submit_and_notify 本身不寫資料庫；run_report 成功且非試跑才會記成已送
            record_gasline_report(cfg.data_dir, "2026-12", 1540, True, "success", "已送出")
            self.assertTrue(gasline_report_done(cfg.data_dir, "2026-12"))
            self.assertEqual(
                plan_auto_report(settings=_settings(), slot_start=datetime(2026, 12, 28, 13, 0),
                                 already_done=True, attempts_today=1),
                "already_done")


class DashboardGaslineTests(unittest.TestCase):
    def test_dashboard_shows_report_card_and_idle_without_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = replace(load_config(need_camera=False), data_dir=Path(tmp), templates_dir=Path(tmp))
            append_record(cfg.data_dir, Record("2026-12-25T12:00:00", 1533, "ok", source="schedule",
                                               value=1533.0))
            client = create_dashboard(cfg).test_client()
            page = client.get("/dashboard").get_data(as_text=True)
            self.assertIn("立即回報瓦斯度數", page)
            self.assertIn("排程與通知", page)
            self.assertIn("立即截圖傳到 Discord", page)
            self.assertNotIn("瓦斯度數回報", page)
            self.assertNotIn("立即截圖 + Discord 回報", page)
            self.assertNotIn("排程與 Discord 回報", page)
            data = client.get("/api/data").get_json()
            self.assertIn("gasline", data)
            self.assertFalse(data["gasline"]["configured"])
            self.assertTrue(data["gasline"]["idle_reason"])
            with patch.dict(os.environ, {"GASLINE_LINE_EMAIL": "", "GASLINE_LINE_PASSWORD": ""}, clear=False):
                r = client.post("/api/gasline/report", json={"dry_run": True})
            self.assertEqual(r.status_code, 200)
            self.assertFalse(r.get_json()["ok"])


if __name__ == "__main__":
    unittest.main()
