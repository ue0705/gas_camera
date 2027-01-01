"""林口日出日落：Python 公式與前端 theme.js 都要落在合理範圍。"""

import subprocess
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from gas_meter.sun import TAIPEI, is_daylight, sun_times

THEME_JS = Path(__file__).resolve().parent.parent / "gas_meter" / "theme.js"


def _hm(when: datetime) -> str:
    return when.astimezone(TAIPEI).strftime("%H:%M")


class SunTimesTests(unittest.TestCase):
    def test_new_year_linkou_matches_expected_window(self):
        rise, sett = sun_times(date(2027, 1, 1))
        self.assertEqual(rise.tzinfo, TAIPEI)
        # 公開日出資料約 06:39 / 17:18，公式允許幾分鐘誤差
        self.assertGreaterEqual(_hm(rise), "06:35")
        self.assertLessEqual(_hm(rise), "06:45")
        self.assertGreaterEqual(_hm(sett), "17:12")
        self.assertLessEqual(_hm(sett), "17:22")

    def test_summer_day_is_longer_than_winter(self):
        summer = sun_times(date(2026, 6, 21))
        winter = sun_times(date(2026, 12, 21))
        summer_len = summer[1] - summer[0]
        winter_len = winter[1] - winter[0]
        self.assertGreater(summer_len, winter_len)
        self.assertGreater(summer_len, timedelta(hours=13))
        self.assertLess(winter_len, timedelta(hours=11))

    def test_daylight_follows_sunrise_and_sunset(self):
        rise, sett = sun_times(date(2027, 1, 1))
        self.assertFalse(is_daylight(rise - timedelta(minutes=1)))
        self.assertTrue(is_daylight(rise + timedelta(minutes=1)))
        self.assertTrue(is_daylight(sett - timedelta(minutes=1)))
        self.assertFalse(is_daylight(sett + timedelta(minutes=1)))

    def test_naive_datetime_is_treated_as_taipei(self):
        noon = datetime(2027, 1, 1, 12, 0)
        night = datetime(2027, 1, 1, 20, 0)
        self.assertTrue(is_daylight(noon))
        self.assertFalse(is_daylight(night))


class ThemeJsTests(unittest.TestCase):
    def test_theme_js_new_year_matches_python(self):
        script = r"""
const fs = require("fs");
const vm = require("vm");
const ctx = { console, Date, Math, localStorage: { getItem() { return null; } } };
ctx.globalThis = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
const when = new Date("2027-01-01T04:00:00Z"); // 台北 12:00
const t = ctx.GasTheme.linkouSunTimes(when);
const fmt = (m) => String(Math.floor(m / 60)).padStart(2, "0") + ":" + String(Math.round(m % 60)).padStart(2, "0");
if (!ctx.GasTheme.isDaylight(when)) throw new Error("noon should be day");
if (ctx.GasTheme.isDaylight(new Date("2027-01-01T12:30:00Z"))) throw new Error("20:30 Taipei should be night");
if (ctx.GasTheme.readPref() !== "auto") throw new Error("default pref");
console.log(fmt(t.sunrise) + " " + fmt(t.sunset));
"""
        out = subprocess.check_output(["node", "-e", script, str(THEME_JS)], text=True).strip()
        rise, sett = out.split()
        self.assertGreaterEqual(rise, "06:35")
        self.assertLessEqual(rise, "06:45")
        self.assertGreaterEqual(sett, "17:12")
        self.assertLessEqual(sett, "17:22")
        py_rise, py_sett = sun_times(date(2027, 1, 1))
        py_rise_m = py_rise.hour * 60 + py_rise.minute
        js_rise_m = int(rise[:2]) * 60 + int(rise[3:])
        py_set = py_sett.hour * 60 + py_sett.minute
        js_set = int(sett[:2]) * 60 + int(sett[3:])
        self.assertLessEqual(abs(py_rise_m - js_rise_m), 1)
        self.assertLessEqual(abs(py_set - js_set), 1)


class ThemePageTests(unittest.TestCase):
    def test_pages_load_auto_theme(self):
        import tempfile
        from dataclasses import replace
        from gas_meter.config import load_config
        from gas_meter.dashboard import create_dashboard

        with tempfile.TemporaryDirectory() as tmp:
            cfg = replace(load_config(need_camera=False), data_dir=Path(tmp), templates_dir=Path(tmp))
            client = create_dashboard(cfg).test_client()
            js = client.get("/theme.js")
            self.assertEqual(js.status_code, 200)
            self.assertIn("linkouSunTimes", js.get_data(as_text=True))
            for path in ("/dashboard", "/logs", "/"):
                page = client.get(path).get_data(as_text=True)
                self.assertIn("/theme.js", page)
            dash = client.get("/dashboard").get_data(as_text=True)
            self.assertIn("自動", dash)
            self.assertIn("THEME_NEXT", dash)
            logs = client.get("/logs").get_data(as_text=True)
            self.assertIn("THEME_NEXT", logs)
