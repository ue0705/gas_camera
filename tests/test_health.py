"""儀表板整體健康狀態：讀表、每日同步、雙月回報。"""

import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from unittest.mock import patch

from gas_meter.config import load_config
from gas_meter.dashboard import create_dashboard
from gas_meter.gasline import GaslineSettings
from gas_meter.gasprice import save_state
from gas_meter.health import (evaluate_health, gasprice_check_ok, reading_fresh_limit)
from gas_meter.storage import (Record, append_record, record_gasline_report, record_htgas_sync)


NOW = datetime(2027, 1, 1, 15, 0, 0)


def rec(ts, status="ok", value=1535.0, decimals=""):
    reading = None if value is None else int(value)
    return Record(ts, reading, status, value=value, decimals=decimals)


def ago(**kw) -> str:
    return (NOW - timedelta(**kw)).isoformat(timespec="seconds")


class FreshLimitTests(unittest.TestCase):
    def test_hourly_uses_three_hours(self):
        self.assertEqual(reading_fresh_limit(60), timedelta(hours=3))

    def test_two_slots_when_interval_is_long(self):
        self.assertEqual(reading_fresh_limit(120), timedelta(hours=4))

    def test_daily_times_use_two_days(self):
        self.assertEqual(reading_fresh_limit(0), timedelta(hours=48))


class GaspriceOkTests(unittest.TestCase):
    def test_kept_old_price_is_ok(self):
        self.assertTrue(gasprice_check_ok({
            "last_check_at": ago(hours=1), "last_ok": False,
            "last_action": "out_of_range", "last_error": "官網單價 99.00 超出合理範圍",
        }))
        self.assertTrue(gasprice_check_ok({
            "last_check_at": ago(hours=1), "last_ok": False,
            "last_error": "官網單價 20.00 一次變動超過 30%",
        }))

    def test_fetch_failure_is_not_ok(self):
        self.assertFalse(gasprice_check_ok({
            "last_check_at": ago(hours=1), "last_ok": False,
            "last_action": "failed", "last_error": "timeout",
        }))


class EvaluateHealthTests(unittest.TestCase):
    def ok_records(self, hours=1):
        return [rec(ago(hours=hours))]

    def healthy(self, **kw):
        args = dict(
            now=NOW, records=self.ok_records(),
            htgas_enabled=True, htgas_configured=True,
            htgas_status={"last_try_at": ago(hours=2), "last_ok_at": ago(hours=2), "last_error": ""},
            gasprice_enabled=True,
            gasprice_state={"last_check_at": ago(hours=2), "last_ok": True, "last_action": "unchanged"},
            gasline_enabled=True, gasline_configured=True, gasline_last=None,
        )
        args.update(kw)
        return evaluate_health(**args)

    def test_all_ok(self):
        h = self.healthy()
        self.assertTrue(h["ok"])
        self.assertEqual(h["problems"], [])

    def test_never_run_jobs_are_not_failures(self):
        h = evaluate_health(now=NOW, records=[], htgas_enabled=True, htgas_configured=True,
                            htgas_status={}, gasprice_enabled=True, gasprice_state={},
                            gasline_enabled=True, gasline_configured=True)
        self.assertTrue(h["ok"])

    def test_disabled_features_are_ignored(self):
        h = evaluate_health(
            now=NOW, records=self.ok_records(),
            htgas_enabled=False, htgas_configured=True,
            htgas_status={"last_try_at": ago(hours=1), "last_ok_at": "", "last_error": "boom"},
            gasprice_enabled=False,
            gasprice_state={"last_check_at": ago(hours=1), "last_ok": False, "last_action": "failed"},
            gasline_enabled=False, gasline_configured=True,
            gasline_last={"ok": 0, "outcome": "failed", "period": "2026-12", "dry_run": 0},
        )
        self.assertTrue(h["ok"])

    def test_latest_reading_failed(self):
        records = [rec(ago(hours=2)), rec(ago(hours=1), status="capture_failed", value=None)]
        h = self.healthy(records=records)
        self.assertFalse(h["ok"])
        self.assertTrue(any("目前度數讀取未成功" in p and "截圖失敗" in p for p in h["problems"]))

    def test_pending_latest_is_not_success(self):
        records = [rec(ago(hours=2)), rec(ago(minutes=10), status="pending")]
        h = self.healthy(records=records)
        self.assertFalse(h["ok"])
        self.assertTrue(any("待確認" in p for p in h["problems"]))

    def test_stale_success_reading(self):
        h = self.healthy(records=[rec(ago(hours=4))])
        self.assertFalse(h["ok"])
        self.assertTrue(any("過期" in p for p in h["problems"]))

    def test_fresh_within_three_hours(self):
        h = self.healthy(records=[rec(ago(hours=2, minutes=50))])
        self.assertTrue(h["ok"])

    def test_schedule_disabled_skips_stale(self):
        h = self.healthy(records=[rec(ago(hours=10))], schedule_enabled=False)
        self.assertTrue(h["ok"])

    def test_htgas_last_try_failed(self):
        h = self.healthy(htgas_status={
            "last_try_at": ago(hours=1), "last_ok_at": ago(hours=25), "last_error": "驗證碼失敗",
        })
        self.assertFalse(h["ok"])
        self.assertTrue(any("欣泰帳單歷史失敗" in p for p in h["problems"]))

    def test_htgas_stale_success(self):
        h = self.healthy(htgas_status={
            "last_try_at": ago(hours=27), "last_ok_at": ago(hours=27), "last_error": "",
        })
        self.assertFalse(h["ok"])
        self.assertTrue(any("欣泰帳單歷史超過一天" in p for p in h["problems"]))

    def test_htgas_not_configured_ignored(self):
        h = self.healthy(htgas_configured=False, htgas_status={
            "last_try_at": ago(hours=1), "last_ok_at": "", "last_error": "沒帳號",
        })
        self.assertTrue(h["ok"])

    def test_gasprice_kept_old_is_healthy(self):
        h = self.healthy(gasprice_state={
            "last_check_at": ago(hours=2), "last_ok": False, "last_action": "change_too_big",
            "last_error": "官網單價 20.00 一次變動超過 30%",
        })
        self.assertTrue(h["ok"])

    def test_gasprice_failed(self):
        h = self.healthy(gasprice_state={
            "last_check_at": ago(hours=1), "last_ok": False, "last_action": "failed",
            "last_error": "抓不到首頁",
        })
        self.assertFalse(h["ok"])
        self.assertTrue(any("每日瓦斯價格更新失敗" in p for p in h["problems"]))

    def test_gasprice_stale(self):
        h = self.healthy(gasprice_state={
            "last_check_at": ago(hours=27), "last_ok": True, "last_action": "unchanged",
        })
        self.assertFalse(h["ok"])
        self.assertTrue(any("每日瓦斯價格超過一天" in p for p in h["problems"]))

    def test_gasline_failed_until_recovered(self):
        last = {"ok": 0, "outcome": "login_failed", "message": "無法登入",
                "period": "2026-12", "dry_run": 0}
        h = self.healthy(gasline_last=last, gasline_period_done=False)
        self.assertFalse(h["ok"])
        self.assertTrue(any("瓦斯度數回報失敗" in p for p in h["problems"]))
        recovered = self.healthy(gasline_last=last, gasline_period_done=True)
        self.assertTrue(recovered["ok"])

    def test_gasline_dry_run_ignored(self):
        h = self.healthy(gasline_last={
            "ok": 0, "outcome": "failed", "period": "2026-12", "dry_run": 1,
        })
        self.assertTrue(h["ok"])

    def test_gasline_success(self):
        h = self.healthy(gasline_last={
            "ok": 1, "outcome": "success", "period": "2026-12", "dry_run": 0,
            "time": ago(hours=3),
        })
        self.assertTrue(h["ok"])

    def test_items_include_sync_fields(self):
        h = self.healthy()
        names = [it["name"] for it in h["items"]]
        self.assertEqual(names, ["讀表", "欣泰帳單", "瓦斯價格", "瓦斯度數回報"])
        for it in h["items"]:
            self.assertIn("ok", it)
            self.assertIn("last_run", it)
            self.assertIn("last_ok", it)
            self.assertIn("reason", it)
        reading = h["items"][0]
        self.assertTrue(reading["ok"])
        self.assertEqual(reading["last_run"], ago(hours=1))
        self.assertEqual(reading["last_ok"], ago(hours=1))
        self.assertTrue(h["last_sync"])

    def test_never_run_item_has_empty_times(self):
        h = evaluate_health(now=NOW, records=[], htgas_enabled=True, htgas_configured=True,
                            htgas_status={}, gasprice_enabled=True, gasprice_state={},
                            gasline_enabled=True, gasline_configured=True)
        self.assertTrue(h["ok"])
        bill = next(it for it in h["items"] if it["name"] == "欣泰帳單")
        self.assertTrue(bill["ok"])
        self.assertEqual(bill["last_run"], "")
        self.assertEqual(bill["last_ok"], "")

    def test_failed_item_has_reason_and_times(self):
        h = self.healthy(htgas_status={
            "last_try_at": ago(hours=1), "last_ok_at": ago(hours=25), "last_error": "驗證碼失敗",
        })
        bill = next(it for it in h["items"] if it["name"] == "欣泰帳單")
        self.assertFalse(bill["ok"])
        self.assertEqual(bill["reason"], "驗證碼失敗")
        self.assertEqual(bill["last_run"], ago(hours=1))
        self.assertEqual(bill["last_ok"], ago(hours=25))
        self.assertFalse(h["ok"])
        self.assertIn("problems", h)


class DashboardHealthApiTests(unittest.TestCase):
    def test_api_data_includes_health(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            cfg = replace(load_config(need_camera=False), data_dir=data, templates_dir=data / "templates")
            append_record(data, rec(datetime.now().isoformat(timespec="seconds")))
            record_htgas_sync(data, True)
            save_state(data, {
                "last_check_at": datetime.now().isoformat(timespec="seconds"),
                "last_ok": True, "last_action": "unchanged",
            })
            client = create_dashboard(cfg).test_client()
            payload = client.get("/api/data").get_json()
            self.assertIn("health", payload)
            self.assertIn("ok", payload["health"])
            self.assertIn("problems", payload["health"])
            self.assertIn("items", payload["health"])
            self.assertTrue(payload["health"]["items"])
            item = payload["health"]["items"][0]
            for key in ("name", "ok", "last_run", "last_ok", "reason"):
                self.assertIn(key, item)
            page = client.get("/dashboard").get_data(as_text=True)
            self.assertIn("sunHealth", page)
            self.assertIn("moonHealth", page)
            self.assertIn("face-smile", page)
            self.assertIn("face-cry", page)
            self.assertIn("healthCard", page)
            self.assertNotIn("cursor: help", page)
            self.assertNotIn("sunHealthTitle", page)
            self.assertNotIn("moonHealthTitle", page)

    def test_api_reports_failed_gasline(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            cfg = replace(load_config(need_camera=False), data_dir=data, templates_dir=data / "templates")
            append_record(data, rec(datetime.now().isoformat(timespec="seconds")))
            record_gasline_report(data, "2026-12", 1535, False, "failed", "網站跳出錯誤")
            settings = GaslineSettings(enabled=True, url="https://example.invalid/report",
                                       email="a@b.c", password="secret")
            with patch("gas_meter.gasline.load_settings", return_value=settings):
                health = create_dashboard(cfg).test_client().get("/api/data").get_json()["health"]
            self.assertFalse(health["ok"])
            self.assertTrue(any("瓦斯度數回報" in p for p in health["problems"]))
