"""首頁「過去 24 小時 / 7 天 / 30 天」用量。"""

import unittest
from datetime import datetime, timedelta

from gas_meter.dashboard import summary
from gas_meter.storage import Record

NOW = datetime(2027, 1, 1, 7, 40)


def rec(t: datetime, value: float, status: str = "ok") -> Record:
    whole, dec = f"{value:.2f}".split(".")
    return Record(t.isoformat(timespec="seconds"), int(whole), status, source="schedule", decimals=dec, value=value)


def usage(records, now=NOW, price=10.0):
    return summary(records, [], price, now=now)["usage"]


class RollingUsageTest(unittest.TestCase):
    def hourly(self, days):
        end = datetime(2027, 1, 1, 7, 0)
        n = days * 24
        return [rec(end - timedelta(hours=n - i), 1500 + i / 100) for i in range(n + 1)]

    def test_first_of_month_still_has_all_windows(self):
        u = usage(self.hourly(40))
        self.assertEqual([u[k]["value"] for k in ("h24", "d7", "d30")], [0.24, 1.68, 7.2])
        self.assertEqual(u["h24"]["since"], "2026-12-31T07:00:00")
        self.assertEqual(u["h24"]["cost"], 2)
        self.assertFalse(any(x["partial"] for x in u.values()))

    def test_few_seconds_late_does_not_add_an_hour(self):
        rs = self.hourly(2)
        i = len(rs) - 25
        rs[i] = rec(datetime(2026, 12, 31, 7, 0, 9), rs[i].number)
        self.assertEqual(usage(rs)["h24"]["value"], 0.24)

    def test_short_history_is_marked_partial(self):
        u = usage(self.hourly(10))
        self.assertFalse(u["d7"]["partial"])
        self.assertTrue(u["d30"]["partial"])
        self.assertEqual(u["d30"]["value"], 2.4)

    def test_old_bill_reading_is_not_used_as_start(self):
        old = rec(datetime(2026, 10, 25, 12, 0), 1400.0)
        self.assertEqual(usage([old] + self.hourly(10))["d30"]["value"], 2.4)

    def test_stale_or_missing_readings_give_none(self):
        u = usage(self.hourly(10), now=NOW + timedelta(days=2))
        self.assertIsNone(u["h24"])
        self.assertIsNotNone(u["d7"])
        self.assertEqual(usage([]), {"h24": None, "d7": None, "d30": None})
        self.assertIsNone(usage(self.hourly(10)[-1:])["h24"])

    def test_pending_readings_are_ignored(self):
        rs = self.hourly(2) + [rec(datetime(2027, 1, 1, 7, 30), 1999.0, "pending")]
        self.assertEqual(usage(rs)["h24"]["value"], 0.24)


if __name__ == "__main__":
    unittest.main()
