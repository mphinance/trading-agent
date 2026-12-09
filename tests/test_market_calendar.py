import os
import time
import unittest
import warnings
from datetime import date, datetime, timezone

from core import market_calendar as mc

UTC = timezone.utc


class MarketCalendarTest(unittest.TestCase):
    def test_known_holidays_each_year(self):
        for d in (
            date(2024, 3, 29),  # Good Friday
            date(2025, 6, 19),  # Juneteenth
            date(2026, 7, 3),  # Independence Day observed
            date(2027, 12, 24),  # Christmas observed
        ):
            with self.subTest(d=d):
                self.assertFalse(mc.is_trading_day(d))
                self.assertEqual(mc.market_phase(datetime.combine(d, datetime.min.time()).replace(hour=11)), "holiday")

    def test_half_days(self):
        for d in (date(2026, 11, 27), date(2026, 12, 24), date(2027, 12, 23)):
            with self.subTest(d=d):
                self.assertTrue(mc.is_trading_day(d))
                self.assertTrue(mc.is_early_close(d))
        noon = datetime(2026, 11, 27, 12, 0)
        self.assertEqual(mc.market_phase(noon), "early_close")
        self.assertTrue(mc.is_market_open(noon))
        two_pm = datetime(2026, 11, 27, 14, 0)
        self.assertEqual(mc.market_phase(two_pm), "closed")
        self.assertFalse(mc.is_market_open(two_pm))

    def test_normal_tuesday(self):
        d = date(2026, 12, 8)
        self.assertEqual(d.weekday(), 1)
        self.assertTrue(mc.is_trading_day(d))
        self.assertFalse(mc.is_early_close(d))
        self.assertEqual(mc.market_phase(datetime(2026, 12, 8, 8, 0)), "pre")
        self.assertEqual(mc.market_phase(datetime(2026, 12, 8, 9, 30)), "open")
        self.assertEqual(mc.market_phase(datetime(2026, 12, 8, 15, 59)), "open")
        self.assertEqual(mc.market_phase(datetime(2026, 12, 8, 16, 0)), "closed")
        self.assertEqual(mc.market_phase(datetime(2026, 12, 8, 3, 0)), "closed")

    def test_weekend(self):
        sat = date(2026, 12, 12)
        self.assertFalse(mc.is_trading_day(sat))
        self.assertEqual(mc.market_phase(datetime(2026, 12, 12, 11, 0)), "closed")
        self.assertEqual(mc.next_trading_day(date(2026, 12, 11)), date(2026, 12, 14))

    def test_next_trading_day_skips_holidays(self):
        # Thu 2026-12-24 half day -> Fri 12-25 holiday -> weekend -> Mon 12-28
        self.assertEqual(mc.next_trading_day(date(2026, 12, 24)), date(2026, 12, 28))
        # Thu 2027-12-23 -> Fri 12-24 observed Christmas -> Mon 12-27
        self.assertEqual(mc.next_trading_day(date(2027, 12, 23)), date(2027, 12, 27))

    def test_ignores_process_timezone(self):
        old = os.environ.get("TZ")
        os.environ["TZ"] = "Asia/Tokyo"
        time.tzset()
        try:
            # 15:00 UTC on Tue 2026-12-08 is 10:00 ET (and 00:00 Wed in Tokyo).
            instant = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)
            self.assertEqual(mc.market_phase(instant), "open")
            self.assertTrue(mc.is_market_open(instant))
            # 02:00 UTC Sat 2026-12-12 is Friday 21:00 ET: a Friday, closed.
            self.assertEqual(mc.market_phase(datetime(2026, 12, 12, 2, 0, tzinfo=UTC)), "closed")
            # 14:30 UTC on 2026-11-27 is 09:30 ET on the half day.
            self.assertEqual(mc.market_phase(datetime(2026, 11, 27, 14, 30, tzinfo=UTC)), "early_close")
            # Naive is ET wall clock, never Tokyo local.
            self.assertEqual(mc.market_phase(datetime(2026, 12, 8, 10, 0)), "open")
        finally:
            if old is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old
            time.tzset()

    def test_past_table_warns(self):
        mc._warned_years.discard(2028)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            mc.is_trading_day(date(2028, 3, 1))
        self.assertTrue(any("2027" in str(w.message) for w in caught))
        self.assertEqual(mc.TABLE_LAST_YEAR, 2027)

    def test_table_counts(self):
        for year, holidays, halves in ((2026, 10, 2), (2027, 10, 2)):
            self.assertEqual(sum(d.year == year for d in mc.MARKET_HOLIDAYS), holidays)
            self.assertEqual(sum(d.year == year for d in mc.EARLY_CLOSES), halves)


if __name__ == "__main__":
    unittest.main()
