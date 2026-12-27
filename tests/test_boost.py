"""連續讀取：重拍、整串判斷、小計。"""

import tempfile
import threading
import unittest
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from gas_meter.boost import MAX_SHOTS, Booster, boost_payload, longest_chain
from gas_meter.config import load_config
from gas_meter.dashboard import Services, create_dashboard
from gas_meter.reading import Outcome
from gas_meter.scheduler import DailyScheduler
from gas_meter.storage import (Record, add_boost, all_records, append_record, edit_record, list_boosts,
                               set_status)

T0 = datetime(2026, 12, 27, 21, 0)


class BoostTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name)
        self.cfg = replace(load_config(need_camera=False), data_dir=self.data,
                           templates_dir=self.data / "templates")

    def run_boost(self, minutes, status=None):
        """minutes：每分鐘依序會拍到什麼，例如 [["1537.36"], ["1537.3?", "1537.38"]]。"""
        script = [(m, a, text) for m, shots in enumerate(minutes) for a, text in enumerate(shots)]
        self.taken = 0

        def take(cfg, retries=None, source=""):
            m, a, text = script[self.taken]
            self.taken += 1
            t = T0 + timedelta(minutes=m, seconds=5 * a)
            ts = t.isoformat(timespec="seconds")
            if text == "fail":
                rid = append_record(self.data, Record(ts, None, "capture_failed", source=source))
                return Outcome("capture_failed", t, record_id=rid)
            whole, dec = text.split(".")
            full = "?" not in dec
            st = "unknown_digit" if not full else (status or {}).get(text, "ok")
            rid = append_record(self.data, Record(ts, int(whole), st, source=source, decimals=dec,
                                                  value=float(text) if full else None))
            return Outcome(st, t, int(whole), decimals=dec, decimal_reading=SimpleNamespace(text=dec), record_id=rid)

        b = Booster(self.cfg, take=take, shots=len(minutes), interval_sec=0, retry_wait_sec=0)
        self.assertTrue(b.start())
        b.join(30)
        self.assertFalse(b.running)
        self.assertEqual(self.taken, len(script))
        return boost_payload(self.cfg)

    def rows(self):
        return [(r.display, r.status) for r in all_records(self.data)]

    def test_thirty_rows_and_subtotal_on_the_last(self):
        p = self.run_boost([[f"{1537.36 + 0.02 * i:.2f}"] for i in range(30)])
        recs = all_records(self.data)
        self.assertEqual(len(recs), 30)
        self.assertEqual(list(p["sums"]), [recs[-1].id])
        t = p["sums"][recs[-1].id]["subtotal"]
        self.assertEqual((t["used"], t["minutes"], t["good"]), (0.58, 29, 30))
        self.assertAlmostEqual(t["cost"], round(0.58 * t["price"], 1))

    def test_only_first_and_last_are_retaken(self):
        self.run_boost([["1537.5?", "fail", "1537.52"], ["1537.5?"], ["1537.5?", "1537.55"]])
        self.assertEqual(self.rows(), [("1537.52", "ok"), ("1537.5?", "unknown_digit"), ("1537.55", "ok")])

    def test_going_backwards_is_retaken(self):
        self.run_boost([["1537.47"], ["1537.45"], ["1537.44", "1537.50"]])
        self.assertEqual(self.rows(), [("1537.47", "ok"), ("1537.45", "rejected"), ("1537.50", "ok")])

    def test_wrong_first_reading_is_dropped_from_the_subtotal(self):
        # 第一筆 .36 讀成 .56：後面每一筆都比它小，錯的是第一筆
        p = self.run_boost([["1537.56"], ["1537.36"], ["1537.38"], ["1537.40", "1537.40"]],
                           status={"1537.36": "suspect", "1537.38": "suspect", "1537.40": "suspect"})
        self.assertEqual(self.rows(), [("1537.56", "rejected"), ("1537.36", "ok"), ("1537.38", "ok"), ("1537.40", "ok")])
        t = next(iter(p["sums"].values()))["subtotal"]
        self.assertEqual((t["used"], t["from_seq"], t["to_seq"]), (0.04, 2, 4))

    def test_unread_minute_between_equal_readings_is_filled(self):
        p = self.run_boost([["1536.99"], ["1536.9?"], ["1536.99"], ["1537.0?"] * 4])
        self.assertEqual(self.rows()[1], ("1536.99", "ok"))
        self.assertEqual(self.rows()[3], ("1537.0?", "unknown_digit"))
        self.assertEqual(next(iter(p["sums"].values()))["subtotal"]["used"], 0)

    def test_lower_than_history_keeps_status_but_still_sums(self):
        append_record(self.data, Record("2026-12-27T20:00:00", 1537, "ok", value=1537.90, decimals="90"))
        p = self.run_boost([["1537.36"], ["1537.38"], ["1537.40"]],
                           status={f"1537.{d}": "suspect" for d in (36, 38, 40)})
        self.assertEqual([s for _, s in self.rows()], ["ok", "suspect", "suspect", "suspect"])
        self.assertEqual(next(iter(p["sums"].values()))["subtotal"]["used"], 0.04)

    def test_manual_edit_changes_the_subtotal(self):
        self.run_boost([["1537.36"], ["1537.38"], ["1537.40"]])
        last = all_records(self.data)[-1]
        edit_record(self.data, last.id, reading=1537, decimals="42", status="ok")
        self.assertEqual(boost_payload(self.cfg)["sums"][last.id]["subtotal"]["used"], 0.06)
        set_status(self.data, last.id, "rejected")
        self.assertEqual(boost_payload(self.cfg)["sums"][last.id]["subtotal"]["used"], 0.02)

    def test_all_failed_has_no_subtotal(self):
        p = self.run_boost([["fail"] * 4, ["fail"] * 4])
        self.assertIsNone(next(iter(p["sums"].values()))["subtotal"])
        self.assertEqual(len(self.rows()), 2)

    def test_stop_early_reads_one_more_and_sums(self):
        texts = iter(["1537.36", "1537.4?", "1537.40"])  # 第一筆，然後按提早結束：收尾那筆重拍一次

        def take(cfg, retries=None, source=""):
            whole, dec = next(texts).split(".")
            t = datetime.now()
            full = "?" not in dec
            rid = append_record(self.data, Record(t.isoformat(timespec="seconds"), int(whole),
                                                  "ok" if full else "unknown_digit", source=source, decimals=dec,
                                                  value=float(f"{whole}.{dec}") if full else None))
            first.set()
            return Outcome("ok", t, int(whole), decimals=dec, decimal_reading=SimpleNamespace(text=dec), record_id=rid)

        first = threading.Event()
        b = Booster(self.cfg, take=take, interval_sec=60, retry_wait_sec=0)
        with patch("gas_meter.boost.MAX_PER_MIN", 1000), patch("gas_meter.boost.TOL", 0.03):
            b.start()
            first.wait(5)
            b.stop()
            b.join(10)
            info = next(iter(boost_payload(self.cfg)["sums"].values()))
        self.assertEqual((info["state"], info["kept"], info["subtotal"]["used"]), ("stopped", 2, 0.04))

    def fake_take(self, hook=None):
        """每筆多 0.01 度；hook(第幾筆) 在讀那筆的時候呼叫。"""
        self.count = 0

        def take(cfg, retries=None, source=""):
            self.count += 1
            t = T0 + timedelta(minutes=self.count)
            value = round(1537 + 0.01 * self.count, 2)
            whole, dec = f"{value:.2f}".split(".")
            rid = append_record(self.data, Record(t.isoformat(timespec="seconds"), int(whole), "ok", source=source,
                                                  decimals=dec, value=value))
            if hook:
                hook(self.count)
            return Outcome("ok", t, int(whole), decimals=dec, decimal_reading=SimpleNamespace(text=dec), record_id=rid)
        return take

    def test_extend_adds_a_round_and_keeps_one_subtotal(self):
        got = []
        # 第 2 筆時加一次；第 60 筆（原本的最後一筆）正在讀時再加一次
        b = Booster(self.cfg, interval_sec=0, retry_wait_sec=0,
                    take=self.fake_take(lambda n: got.append(b.extend()) if n in (2, 60) else None))
        b.start()
        b.join(60)
        self.assertEqual((got, self.count), ([60, 90], 90))
        self.assertIsNone(b.extend())  # 已經結束
        sums = list(boost_payload(self.cfg)["sums"].values())
        self.assertEqual(len(sums), 1)
        self.assertEqual((sums[0]["planned"], sums[0]["state"], sums[0]["subtotal"]["used"]), (90, "done", 0.89))

    def test_extend_stops_at_six_hours(self):
        got = []
        b = Booster(self.cfg, interval_sec=0, retry_wait_sec=0,
                    take=self.fake_take(lambda n: got.extend(b.extend() for _ in range(13)) if n == 1 else None))
        b.start()
        b.join(120)
        self.assertEqual(got, [*range(60, 361, 30), None, None])
        self.assertEqual(self.count, MAX_SHOTS)
        self.assertEqual(next(iter(boost_payload(self.cfg)["sums"].values()))["subtotal"]["used"], 3.59)

    def test_pressing_the_button_again_extends(self):
        self.assertIsNotNone(self.cfg.decimal)
        real = Booster(self.cfg, take=self.fake_take(), interval_sec=60, retry_wait_sec=0)
        with patch("gas_meter.dashboard.Booster", return_value=real):
            web = create_dashboard(self.cfg, Services(cfg=self.cfg)).test_client()
        try:
            self.assertEqual(web.post("/api/boost").get_json()["planned"], 30)
            for planned in range(60, 361, 30):
                self.assertEqual(web.post("/api/boost").get_json()["planned"], planned)
            self.assertEqual(web.post("/api/boost").status_code, 409)
            self.assertEqual(web.get("/api/boost").get_json()["running"]["planned"], 360)
        finally:
            real.stop()
            real.join(10)
        self.assertEqual(real.extend(), None)

    def test_hourly_reads_once_without_retry_during_boost(self):
        add_boost(self.data, 30, None)
        s = DailyScheduler(self.cfg)
        s._sleep = lambda _: None
        start = datetime.now().replace(minute=0, second=0, microsecond=0)
        with patch("gas_meter.scheduler.take_reading",
                   return_value=Outcome("capture_failed", start)) as take, \
                patch("gas_meter.scheduler.retry_would_overlap", return_value=False):
            s._execute(start, start + timedelta(hours=1))
        self.assertEqual(take.call_count, 1)

    def test_flow_limit(self):
        pts = [(T0 + timedelta(minutes=i), v) for i, v in enumerate([1.00, 1.03, 1.86, 1.08])]
        self.assertEqual(longest_chain(pts), [0, 1, 3])

    def test_restart_closes_the_unfinished_run(self):
        add_boost(self.data, 30, 11.46)
        create_dashboard(self.cfg, Services(cfg=self.cfg))
        self.assertEqual(list_boosts(self.data)[0]["state"], "interrupted")


if __name__ == "__main__":
    unittest.main()
