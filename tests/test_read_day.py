"""抄表日設定，以及儀表板的瓦斯回報入口。"""

import tempfile
import unittest
from dataclasses import replace
from datetime import date
from pathlib import Path

from gas_meter.config import load_config
from gas_meter.dashboard import create_dashboard
from gas_meter.htgas import ReadDaySettings, is_read_day


class ReadDayTests(unittest.TestCase):
    def test_default_is_the_20th_of_even_months(self):
        s = ReadDaySettings()
        self.assertTrue(is_read_day(date(2026, 12, 20), s))
        self.assertFalse(is_read_day(date(2026, 12, 17), s))
        self.assertFalse(is_read_day(date(2026, 11, 20), s))

    def test_31_means_month_end(self):
        self.assertTrue(is_read_day(date(2027, 2, 28), ReadDaySettings(day=31)))


class DashboardReportUiTests(unittest.TestCase):
    def test_dashboard_has_gasline_report_not_old_htgas_submit(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = replace(load_config(need_camera=False), data_dir=Path(tmp), templates_dir=Path(tmp))
            client = create_dashboard(cfg).test_client()
            self.assertEqual(client.post("/api/htgas/submit", json={"dry_run": True}).status_code, 404)
            page = client.get("/dashboard").get_data(as_text=True)
            self.assertNotIn("MntGrcs_UserInput", page)
            self.assertIn("UserQueryQ.aspx", page)
            self.assertIn("立即回報瓦斯度數", page)
            self.assertNotIn("立即截圖 + Discord 回報", page)
            self.assertEqual(client.get("/api/settings").status_code, 200)
            self.assertEqual(client.get("/api/data").status_code, 200)


if __name__ == "__main__":
    unittest.main()
