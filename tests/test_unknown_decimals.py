"""小數讀成 ?? 時不要編成 .0，倒退檢查只比整數。"""

import tempfile
import unittest
from datetime import date
from pathlib import Path

from gas_meter.dashboard import daily_points
from gas_meter.reading import Outcome, decimal_storage, format_success_line
from gas_meter.sanity import SanitySettings, find_anomalies, reason_for
from gas_meter.storage import (
    Record, append_record, clear_fabricated_unknown_decimals, connect, db_path, edit_record, get_record,
)
from gas_meter import storage


def fake_dec(text, known):
    return type("D", (), {"text": text, "known": known})()


def rec(ts, reading, value, decimals="", note="", status="ok", edited_at=""):
    return Record(ts, reading, status, note=note, value=value, decimals=decimals, edited_at=edited_at)


class StorageTests(unittest.TestCase):
    def test_unknown_decimals_are_not_stored_as_point_zero(self):
        value, decimals = decimal_storage(1533, fake_dec("??", ""))
        self.assertIsNone(value)
        self.assertEqual(decimals, "??")
        partial, partial_dec = decimal_storage(1533, fake_dec("4?", "4"))
        self.assertIsNone(partial)
        self.assertEqual(partial_dec, "4?")
        full, full_dec = decimal_storage(1533, fake_dec("46", "46"))
        self.assertEqual(full, 1533.46)
        self.assertEqual(full_dec, "46")

    def test_display_and_number_fall_back_to_integer(self):
        row = rec("2026-12-11T18:18:00", 1533, None, decimals="??", note="小數 ??")
        self.assertEqual(row.display, "1533.??")
        self.assertEqual(row.number, 1533.0)
        self.assertEqual(row.resolution, 1.0)
        known = rec("2026-12-11T12:00:00", 1533, 1533.46, decimals="46")
        self.assertEqual(known.display, "1533.46")
        self.assertEqual(known.resolution, 0.01)

    def test_last_ok_record_skips_partial_decimals(self):
        # 舊版把 1536.?0 存成 status=ok；last_ok_record 不該拿它當「上次成功讀數」，
        # 否則新讀數都和 1536.0 比，會一直被判成倒退。
        from gas_meter.storage import last_ok_record
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            append_record(data, rec("2026-12-17T15:00:00", 1536, 1536.27, decimals="27"))
            append_record(data, rec("2026-12-17T16:00:00", 1536, None, decimals="?0",
                                    status="ok", note="min score 0.98"))
            append_record(data, rec("2026-12-17T17:00:00", 1536, None, decimals="??",
                                    status="ok", note="min score 0.97"))
            last = last_ok_record(data)
            self.assertEqual(last.display, "1536.27")
            self.assertEqual(last.time, "2026-12-17T15:00:00")

    def test_summary_and_trend_skip_partial_decimals(self):
        # 防禦性檢查：舊資料 status=ok decimals='?0' 不該變成 hero 的「目前度數」，
        # 不該出現在圖表、每日用量裡；之後讀取完整，才又更新。
        from gas_meter.dashboard import summary, trend_for_range
        full = rec("2026-12-17T15:00:00", 1536, 1536.27, decimals="27")
        partial = rec("2026-12-17T16:00:00", 1536, None, decimals="?0", status="ok")
        later_full = rec("2026-12-18T03:00:00", 1537, 1537.05, decimals="05")
        s = summary([full, partial], daily_points([full, partial]))
        self.assertEqual(s["latest"]["display"], "1536.27")
        # 之後又讀到完整的讀數，latest 要跟上
        s2 = summary([full, partial, later_full], daily_points([full, partial, later_full]))
        self.assertEqual(s2["latest"]["display"], "1537.05")
        # last_attempt 是最新那筆嘗試，不論狀態
        self.assertEqual(s["last_attempt"]["time"], "2026-12-17T16:00:00")
        # 走勢只有兩個完整點，不含 partial
        pts, _ = trend_for_range([full, partial, later_full], "14d", date(2026, 12, 18))
        self.assertEqual([p["display"] for p in pts], ["1536.27", "1537.05"])

    def test_edited_record_ignores_stale_unknown_note(self):
        # 原本辨識讀成 1533.??，手動修正成 1533.27：
        # 備註裡的「小數 ??」是辨識時留的，手動修正後不該再讓 display 顯示 1533.??
        edited = rec("2026-12-11T18:18:00", 1533, 1533.27, decimals="27",
                     note="小數 ??；已手動修正（原 1533.??）",
                     edited_at="2026-12-17T23:05:00")
        self.assertFalse(edited.decimals_unknown())
        self.assertEqual(edited.display, "1533.27")
        self.assertEqual(edited.number, 1533.27)
        # 手動修正但沒填小數（只確認整數）時，顯示整數而不是 1533.??
        int_only = rec("2026-12-11T18:18:00", 1533, 1533.0, decimals="",
                       note="小數 ??；已手動修正（原 1533.??）",
                       edited_at="2026-12-17T23:05:00")
        self.assertFalse(int_only.decimals_unknown())
        self.assertEqual(int_only.display, "1533")
        # 還沒修正過的就照舊：備註有「小數 ??」就當成不明
        raw = rec("2026-12-11T18:18:00", 1533, None, decimals="??", note="小數 ??")
        self.assertTrue(raw.decimals_unknown())

    def test_append_and_migrate_keep_null_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            rid = append_record(data, rec("2026-12-11T18:18:00", 1533, None, decimals="??", note="小數 ??"))
            saved = get_record(data, rid)
            self.assertIsNone(saved.value)
            self.assertEqual(saved.display, "1533.??")
            storage._migrated.discard(db_path(data))
            connect(data).close()
            self.assertIsNone(get_record(data, rid).value)

            # 真正只有整數、value 還沒補上的舊列，遷移仍會補上
            con = connect(data)
            with con:
                con.execute("INSERT INTO readings (time, reading, status, source, note, image, decimals) "
                            "VALUES ('2026-01-01T12:00:00', 1500, 'ok', 'cli', '', '', '')")
            con.close()
            storage._migrated.discard(db_path(data))
            connect(data).close()
            legacy = [r for r in __import__("gas_meter.storage", fromlist=["all_records"]).all_records(data)
                      if r.reading == 1500][0]
            self.assertEqual(legacy.value, 1500.0)


class OutcomeNumberTests(unittest.TestCase):
    def test_unknown_decimals_do_not_crash_and_compare_integers(self):
        from datetime import datetime
        last = rec("2026-12-14T12:00:00", 1533, 1533.46, decimals="46")
        out = Outcome("ok", datetime(2026, 12, 14, 23, 0), 1535, decimals="??", last=last)
        self.assertEqual(out.display, "1535.??")
        self.assertEqual(out.number, 1535.0)
        self.assertEqual(int(out.number), 1535)
        line = format_success_line(out)
        self.assertIn("1535.??（小數不明）", line)
        self.assertIn("比上次 +2", line)
        partial = Outcome("ok", datetime(2026, 12, 14, 23, 0), 1535, decimals="4?")
        self.assertEqual(partial.number, 1535.0)
        known = Outcome("ok", datetime(2026, 12, 14, 23, 0), 1535, decimals="46", last=last)
        self.assertEqual(known.number, 1535.46)
        self.assertIn("比上次 +2.00", format_success_line(known))


class SanityTests(unittest.TestCase):
    def setUp(self):
        self.settings = SanitySettings()

    def test_unread_decimals_are_not_a_backwards_reading(self):
        prior = rec("2026-12-11T12:00:00", 1533, 1533.46, decimals="46")
        unread = rec("2026-12-11T18:18:00", 1533, 1533.0, note="小數 ??")
        marked = rec("2026-12-11T18:18:00", 1533, None, decimals="??")
        self.assertIsNone(reason_for(unread, prior, self.settings))
        self.assertIsNone(reason_for(marked, prior, self.settings))
        found = find_anomalies([prior, unread, marked], self.settings)
        self.assertEqual(found, [])

    def test_integer_decrease_is_still_backwards_when_decimals_unknown(self):
        prior = rec("2026-12-11T12:00:00", 1534, 1534.20, decimals="20")
        new = rec("2026-12-11T18:18:00", 1533, None, decimals="??")
        self.assertEqual(reason_for(new, prior, self.settings), "倒退：上一筆 1534.20")

    def test_known_decimals_still_compare_the_fraction(self):
        prior = rec("2026-12-11T12:00:00", 1533, 1533.46, decimals="46")
        new = rec("2026-12-11T18:18:00", 1533, 1533.20, decimals="20")
        self.assertEqual(reason_for(new, prior, self.settings), "倒退：上一筆 1533.46")

    def test_rate_check_adds_one_when_fraction_is_missing(self):
        prior = rec("2026-12-14T12:00:00", 1533, None, decimals="??")
        plus_two = rec("2026-12-14T13:00:00", 1535, None, decimals="??")
        plus_four = rec("2026-12-14T13:00:00", 1537, None, decimals="??")
        self.assertIsNone(reason_for(plus_two, prior, self.settings))
        self.assertIn("增加過快", reason_for(plus_four, prior, self.settings))
        # 兩邊都有小數：1 小時增加 3 度仍是過快，不多給那 1 度
        exact_prior = rec("2026-12-14T12:00:00", 100, 100.0, decimals="00")
        exact_new = rec("2026-12-14T13:00:00", 103, 103.0, decimals="00")
        self.assertIn("增加過快", reason_for(exact_new, exact_prior, self.settings))


class CleanupTests(unittest.TestCase):
    def test_dry_run_lists_and_apply_clears_value_but_skips_edits(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            bad = append_record(data, rec("2026-12-11T18:18:00", 1533, 1533.0, note="min score 0.98；小數 ??"))
            other = append_record(data, rec("2026-12-11T19:00:00", 1533, 1533.0, note="小數 ??", edited_at="2026-12-14T01:00:00"))
            real = append_record(data, rec("2026-12-11T12:00:00", 1533, 1533.46, decimals="46"))
            listed = clear_fabricated_unknown_decimals(data, apply=False)
            self.assertEqual([r.id for r in listed], [bad])
            self.assertEqual(get_record(data, bad).value, 1533.0)
            clear_fabricated_unknown_decimals(data, apply=True)
            fixed = get_record(data, bad)
            self.assertIsNone(fixed.value)
            self.assertEqual(fixed.decimals, "??")
            self.assertEqual(fixed.display, "1533.??")
            self.assertEqual(get_record(data, other).value, 1533.0)
            self.assertEqual(get_record(data, real).value, 1533.46)
            self.assertEqual(fixed.number, 1533.0)
            # 小數讀不全時連那筆都跳過（不拿「只有整數」的 1533.0 去和 1533.46 比）：
            # 當天只剩真的完整讀數 1533.46 代表當日。
            points = daily_points([get_record(data, real), fixed])
            self.assertEqual([p.reading for p in points], [1533.46])


class CmdReadTests(unittest.TestCase):
    """真正跑 cmd_read。截圖和辨識用假的 Outcome 代替，缺了 import 會在這裡爆。"""

    def _run(self, decimals: str, last: Record | None):
        from contextlib import redirect_stdout
        from datetime import datetime
        from io import StringIO
        from unittest.mock import patch

        from gas_meter.config import load_config
        from gas_meter.digits import DigitMatch, Reading
        from gas_meter.__main__ import cmd_read

        reading = Reading([DigitMatch(5, 0.99, 0.02), DigitMatch(9, 0.98, 0.03),
                           DigitMatch(4, 0.97, 0.04)], False)
        out = Outcome("ok", datetime(2026, 12, 14, 23, 0), 1535, reading=reading,
                      image=Path("/tmp/meter.jpg"), decimals=decimals, last=last)
        buf = StringIO()
        with patch("gas_meter.__main__.take_reading", return_value=out) as take, redirect_stdout(buf):
            code = cmd_read(load_config(need_camera=False), None, False, True)
        take.assert_called_once()
        self.assertEqual(code, 0)
        return buf.getvalue()

    def test_known_decimals(self):
        last = rec("2026-12-14T12:00:00", 1533, 1533.00, decimals="")
        text = self._run("94", last)
        self.assertIn("1535.94", text)
        self.assertIn("比上次 +2.94", text)
        self.assertNotIn("小數不明", text)

    def test_unknown_decimals(self):
        last = rec("2026-12-14T12:00:00", 1533, 1533.46, decimals="46")
        text = self._run("??", last)
        self.assertIn("1535.??（小數不明）", text)
        self.assertIn("比上次 +2", text)


if __name__ == "__main__":
    unittest.main()
