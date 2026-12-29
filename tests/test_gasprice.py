"""官網氣價解析、更新規則、通知去重、新帳單核對。全部用固定 HTML，不連外網。"""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from gas_meter import config as config_mod
from gas_meter.app import handle_scheduled_run
from gas_meter.config import load_config
from gas_meter.gasprice import (
    check_new_bills,
    check_price,
    dashboard_fields,
    load_state,
    parse_latest_price,
    run_daily,
    save_state,
)
from gas_meter.scheduler import ScheduledRun
from gas_meter.storage import upsert_htgas_bills

FIXTURE = Path(__file__).parent / "fixtures" / "htgas_home_price.html"
PROJECT_CONFIG = Path(__file__).resolve().parent.parent / "config.toml"


def _html() -> str:
    return FIXTURE.read_text(encoding="utf-8")


class FakeBill:
    def __init__(self, ym, pointer, usage, amount, status="已繳"):
        self.ym = ym
        self.pointer = pointer
        self.usage = usage
        self.amount = amount
        self.status = status


class ParseTests(unittest.TestCase):
    def test_parses_residential_price_and_roc_date(self):
        parsed = parse_latest_price(_html())
        self.assertEqual(parsed.price, 11.46)
        self.assertEqual(parsed.since, date(2026, 8, 1))

    def test_ignores_commented_old_price(self):
        html = _html()
        self.assertIn("10.63", html)
        parsed = parse_latest_price(html)
        self.assertEqual(parsed.price, 11.46)
        self.assertNotEqual(parsed.since, date(2020, 8, 2))

    def test_does_not_take_industrial_price(self):
        parsed = parse_latest_price(_html())
        self.assertNotEqual(parsed.price, 17.77)
        html = _html().replace("一般、商業用戶 11.46元/度", "一般、商業用戶 12.00元/度")
        self.assertEqual(parse_latest_price(html).price, 12.00)

    def test_parse_failure_raises(self):
        with self.assertRaises(Exception):
            parse_latest_price("<html><body>沒有價格卡片</body></html>")


class UpdateRuleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg_path = self.root / "config.toml"
        self.cfg_path.write_text(PROJECT_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
        self.data = self.root / "data"
        self.data.mkdir()
        self.cfg = SimpleNamespace(data_dir=self.data)
        self.notices = []

    def tearDown(self):
        self.tmp.cleanup()

    def _notify(self, webhook, content):
        self.notices.append(content)

    def _check(self, html=None, today=None, fetch=None):
        with patch("gas_meter.gasprice._notify", side_effect=self._notify):
            return check_price(
                self.cfg, html=html if html is not None else _html(),
                today=today or date(2026, 12, 29), webhook="https://example.invalid/hook",
                config_path=self.cfg_path, fetch=fetch,
            )

    def _billing(self):
        return config_mod.load_section("billing", self.cfg_path)

    def test_same_price_does_not_write_config_or_notify(self):
        before = self.cfg_path.read_text(encoding="utf-8")
        action = self._check()
        self.assertEqual(action, "unchanged")
        self.assertEqual(self.cfg_path.read_text(encoding="utf-8"), before)
        self.assertEqual(self._billing()["price_since"], "2026-08-01")
        self.assertEqual(self.notices, [])

    def test_same_price_keeps_price_since_even_if_site_date_changes(self):
        html = _html().replace("自115年8月1日零時起實施", "自115年12月1日零時起實施")
        before_since = self._billing()["price_since"]
        action = self._check(html=html)
        self.assertEqual(action, "unchanged")
        self.assertEqual(self._billing()["price_since"], before_since)
        self.assertEqual(self.notices, [])

    def test_price_change_updates_config_and_notifies(self):
        self.cfg_path.write_text(
            self.cfg_path.read_text(encoding="utf-8")
            .replace("price_per_m3 = 11.46", "price_per_m3 = 11.21")
            .replace('price_since = "2026-08-01"', 'price_since = "2025-11-01"'),
            encoding="utf-8",
        )
        action = self._check()
        self.assertEqual(action, "updated")
        billing = self._billing()
        self.assertEqual(billing["price_per_m3"], 11.46)
        self.assertEqual(billing["price_since"], "2026-08-01")
        self.assertEqual(len(self.notices), 1)
        self.assertIn("11.21", self.notices[0])
        self.assertIn("11.46", self.notices[0])
        self.assertIn("2026-08-01", self.notices[0])

    def test_future_effective_date_does_not_update(self):
        html = (_html()
                .replace("自115年8月1日零時起實施", "自116年1月1日零時起實施")
                .replace("一般、商業用戶 11.46元/度", "一般、商業用戶 12.00元/度"))
        before = self.cfg_path.read_text(encoding="utf-8")
        action = self._check(html=html, today=date(2026, 12, 29))
        self.assertEqual(action, "future")
        self.assertEqual(self.cfg_path.read_text(encoding="utf-8"), before)
        self.assertEqual(self.notices, [])

    def test_parse_failure_keeps_old_price(self):
        before = self._billing()["price_per_m3"]
        action = self._check(html="<html>壞掉的頁面</html>")
        self.assertEqual(action, "failed")
        self.assertEqual(self._billing()["price_per_m3"], before)
        self.assertFalse(load_state(self.data).get("last_ok"))

    def test_out_of_range_price_keeps_old_price(self):
        html = _html().replace("一般、商業用戶 11.46元/度", "一般、商業用戶 99.00元/度")
        action = self._check(html=html)
        self.assertEqual(action, "out_of_range")
        self.assertEqual(self._billing()["price_per_m3"], 11.46)
        self.assertEqual(len(self.notices), 1)
        action = self._check(html=html)
        self.assertEqual(action, "out_of_range")
        self.assertEqual(len(self.notices), 1)

    def test_change_over_30_percent_keeps_old_price(self):
        html = _html().replace("一般、商業用戶 11.46元/度", "一般、商業用戶 20.00元/度")
        action = self._check(html=html)
        self.assertEqual(action, "change_too_big")
        self.assertEqual(self._billing()["price_per_m3"], 11.46)


class AbnormalPriceStatusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg_path = self.root / "config.toml"
        self.cfg_path.write_text(PROJECT_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
        self.data = self.root / "data"
        self.data.mkdir()
        self.cfg = SimpleNamespace(data_dir=self.data)
        self.notices = []

    def tearDown(self):
        self.tmp.cleanup()

    def _notify(self, webhook, content):
        self.notices.append(content)

    def _check(self, html):
        with patch("gas_meter.gasprice._notify", side_effect=self._notify):
            return check_price(
                self.cfg, html=html, today=date(2026, 12, 29),
                webhook="https://example.invalid/hook", config_path=self.cfg_path,
            )

    def _fields(self):
        with patch("gas_meter.gasprice.auto_price_enabled", return_value=True):
            return dashboard_fields(self.data)

    def _set_price(self, price: float):
        text = self.cfg_path.read_text(encoding="utf-8")
        text = text.replace("price_per_m3 = 11.46", f"price_per_m3 = {price}")
        self.cfg_path.write_text(text, encoding="utf-8")

    def test_out_of_range_shows_keep_old_and_does_not_count_fail_streak(self):
        save_state(self.data, {"fail_streak": 1, "fail_day": "2026-12-28", "last_ok": True,
                               "last_check_at": "2026-12-28T12:00:00", "last_ok_at": "2026-12-28T12:00:00"})
        html = _html().replace("一般、商業用戶 11.46元/度", "一般、商業用戶 99.00元/度")
        self.assertEqual(self._check(html), "out_of_range")
        state = load_state(self.data)
        self.assertFalse(state.get("last_ok"))
        self.assertEqual(state.get("fail_streak"), 1)
        fields = self._fields()
        self.assertTrue(fields["price_using_old"])
        self.assertFalse(fields["price_check_ok"])
        self.assertEqual(len(self.notices), 1)

        self.assertEqual(self._check(html), "out_of_range")
        self.assertEqual(len(self.notices), 1)
        self.assertEqual(load_state(self.data).get("fail_streak"), 1)
        self.assertTrue(self._fields()["price_using_old"])

    def test_change_too_big_shows_keep_old_and_does_not_count_fail_streak(self):
        save_state(self.data, {"fail_streak": 2, "fail_day": "2026-12-27", "last_ok": True,
                               "last_check_at": "2026-12-27T12:00:00"})
        html = _html().replace("一般、商業用戶 11.46元/度", "一般、商業用戶 20.00元/度")
        self.assertEqual(self._check(html), "change_too_big")
        state = load_state(self.data)
        self.assertFalse(state.get("last_ok"))
        self.assertEqual(state.get("fail_streak"), 2)
        self.assertTrue(self._fields()["price_using_old"])
        self.assertEqual(len(self.notices), 1)

        self.assertEqual(self._check(html), "change_too_big")
        self.assertEqual(len(self.notices), 1)
        self.assertEqual(load_state(self.data).get("fail_streak"), 2)

    def test_recovers_when_site_price_returns_to_normal(self):
        bad = _html().replace("一般、商業用戶 11.46元/度", "一般、商業用戶 99.00元/度")
        self.assertEqual(self._check(bad), "out_of_range")
        self.assertTrue(self._fields()["price_using_old"])

        self.assertEqual(self._check(_html()), "unchanged")
        fields = self._fields()
        self.assertFalse(fields["price_using_old"])
        self.assertTrue(fields["price_check_ok"])
        self.assertTrue(load_state(self.data).get("last_ok"))

        huge = _html().replace("一般、商業用戶 11.46元/度", "一般、商業用戶 20.00元/度")
        self.assertEqual(self._check(huge), "change_too_big")
        self.assertTrue(self._fields()["price_using_old"])
        self.assertEqual(self._check(_html()), "unchanged")
        self.assertFalse(self._fields()["price_using_old"])
        self.assertTrue(self._fields()["price_check_ok"])

    def test_recovers_when_config_matches_site_price(self):
        bad = _html().replace("一般、商業用戶 11.46元/度", "一般、商業用戶 99.00元/度")
        self.assertEqual(self._check(bad), "out_of_range")
        self.assertTrue(self._fields()["price_using_old"])

        self._set_price(99.00)
        self.assertEqual(self._check(bad), "unchanged")
        fields = self._fields()
        self.assertFalse(fields["price_using_old"])
        self.assertTrue(fields["price_check_ok"])

        self.cfg_path.write_text(PROJECT_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
        huge = _html().replace("一般、商業用戶 11.46元/度", "一般、商業用戶 20.00元/度")
        self.assertEqual(self._check(huge), "change_too_big")
        self._set_price(20.00)
        self.assertEqual(self._check(huge), "unchanged")
        self.assertFalse(self._fields()["price_using_old"])
        self.assertTrue(self._fields()["price_check_ok"])

    def test_fetch_error_keeps_old_price(self):
        def boom():
            raise TimeoutError("逾時")
        before = self.cfg_path.read_text(encoding="utf-8")
        action = check_price(
            self.cfg, html=None, today=date(2026, 12, 29),
            webhook="https://example.invalid/hook", config_path=self.cfg_path, fetch=boom,
        )
        self.assertEqual(action, "failed")
        self.assertEqual(self.cfg_path.read_text(encoding="utf-8"), before)

    def test_missing_auto_price_defaults_true(self):
        text = self.cfg_path.read_text(encoding="utf-8")
        text = "\n".join(line for line in text.splitlines() if not line.startswith("auto_price"))
        self.cfg_path.write_text(text + "\n", encoding="utf-8")
        from gas_meter.gasprice import auto_price_enabled
        self.assertTrue(auto_price_enabled(self.cfg_path))


class NotifyRestartTests(unittest.TestCase):
    def test_restart_does_not_repeat_failure_notice(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "config.toml"
            cfg_path.write_text(PROJECT_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
            data = root / "data"
            data.mkdir()
            cfg = SimpleNamespace(data_dir=data)
            notices = []

            def fake_notify(webhook, content):
                notices.append(content)

            save_state(data, {"fail_streak": 2, "fail_day": "2026-12-27", "fail_notified": False})
            with patch("gas_meter.gasprice._notify", side_effect=fake_notify), \
                    patch("gas_meter.gasprice._now_iso", return_value="2026-12-28T12:00:00"):
                check_price(cfg, html="<html>壞</html>", today=date(2026, 12, 28),
                            webhook="https://example.invalid/hook", config_path=cfg_path)
            self.assertEqual(len(notices), 1)
            self.assertTrue(load_state(data).get("fail_notified"))

            # 模擬容器重啟：重新讀 state，同一失敗不再發
            with patch("gas_meter.gasprice._notify", side_effect=fake_notify), \
                    patch("gas_meter.gasprice._now_iso", return_value="2026-12-29T12:00:00"):
                check_price(cfg, html="<html>壞</html>", today=date(2026, 12, 29),
                            webhook="https://example.invalid/hook", config_path=cfg_path)
            self.assertEqual(len(notices), 1)


class BillCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg_path = self.root / "config.toml"
        text = PROJECT_CONFIG.read_text(encoding="utf-8")
        self.cfg_path.write_text(text, encoding="utf-8")
        self.data = self.root / "data"
        self.data.mkdir()
        self.cfg = SimpleNamespace(data_dir=self.data)
        self.notices = []

    def tearDown(self):
        self.tmp.cleanup()

    def _notify(self, webhook, content):
        self.notices.append(content)

    def _check(self):
        with patch("gas_meter.gasprice._notify", side_effect=self._notify):
            return check_new_bills(self.cfg, webhook="https://example.invalid/hook",
                                   config_path=self.cfg_path)

    def test_existing_bills_are_not_notified_on_first_run(self):
        # 假帳單：80 度 × 11.46 + 200 = 1116.8，故意寫成差很多的 1500
        upsert_htgas_bills(self.data, [FakeBill("202611", 1600, 80, 1500)])
        alerted = self._check()
        self.assertEqual(alerted, [])
        self.assertEqual(self.notices, [])
        self.assertTrue(load_state(self.data).get("bills_seeded"))

    def test_new_bill_mismatch_notifies_once(self):
        upsert_htgas_bills(self.data, [FakeBill("202609", 1500, 50, 773)])
        self._check()  # 先把舊帳單建檔
        self.assertEqual(self.notices, [])

        upsert_htgas_bills(self.data, [FakeBill("202611", 1600, 80, 1500)])
        alerted = self._check()
        self.assertEqual(alerted, ["202611"])
        self.assertEqual(len(self.notices), 1)
        self.assertIn("調價", self.notices[0])
        self.assertIn("不會自動改設定", self.notices[0])

        alerted = self._check()
        self.assertEqual(alerted, [])
        self.assertEqual(len(self.notices), 1)

        # 重啟後也不重發
        alerted = self._check()
        self.assertEqual(alerted, [])
        self.assertEqual(len(self.notices), 1)

    def test_new_bill_within_five_yuan_does_not_notify(self):
        self._check()
        # 80 * 11.46 + 200 = 1116.8 → 1117，差不到 5
        upsert_htgas_bills(self.data, [FakeBill("202611", 1600, 80, 1117)])
        self.assertEqual(self._check(), [])
        self.assertEqual(self.notices, [])


class IsolationTests(unittest.TestCase):
    def test_gasprice_error_does_not_break_scheduled_read_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = replace(load_config(need_camera=False), data_dir=Path(tmp), templates_dir=Path(tmp))
            weekly = SimpleNamespace(
                ws=SimpleNamespace(enabled=True, weekday=1, webhook="https://example.invalid/hook"),
                on_scheduled_reading=lambda out: None,
            )
            run = ScheduledRun(outcome=None, slot_start=datetime(2026, 12, 20, 18, 0),
                               slot_end=datetime(2026, 12, 20, 19, 0), skipped=True, failure_streak=0)
            with patch("gas_meter.app._run_htgas_sync", side_effect=RuntimeError("氣價查詢失敗")) as sync, \
                    patch("gas_meter.app._notify_once") as notify:
                handle_scheduled_run(cfg, weekly, run)
                notify.assert_not_called()
                sync.assert_called_once()

    def test_bill_sync_failure_still_checks_gas_price(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = replace(load_config(need_camera=False), data_dir=Path(tmp), templates_dir=Path(tmp))
            from gas_meter.app import _daily_bill_and_price
            with patch("gas_meter.htgas.run_sync", side_effect=RuntimeError("帳單失敗")) as bills, \
                    patch("gas_meter.gasprice.run_daily", return_value={"price": "unchanged"}) as price:
                _daily_bill_and_price(cfg)
                bills.assert_called_once()
                price.assert_called_once()

    def test_gas_price_error_does_not_block_bill_sync(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = replace(load_config(need_camera=False), data_dir=Path(tmp), templates_dir=Path(tmp))
            from gas_meter.app import _daily_bill_and_price
            with patch("gas_meter.htgas.run_sync") as bills, \
                    patch("gas_meter.gasprice.run_daily", side_effect=RuntimeError("官網掛了")):
                _daily_bill_and_price(cfg)
                bills.assert_called_once()

    def test_run_daily_swallows_fetch_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "config.toml"
            cfg_path.write_text(PROJECT_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
            data = root / "data"
            data.mkdir()
            cfg = SimpleNamespace(data_dir=data)

            def boom():
                raise RuntimeError("連線失敗")

            result = run_daily(cfg, fetch=boom, config_path=cfg_path, webhook="")
            self.assertEqual(result["price"], "failed")
            self.assertEqual(config_mod.load_section("billing", cfg_path)["price_per_m3"], 11.46)


if __name__ == "__main__":
    unittest.main()
