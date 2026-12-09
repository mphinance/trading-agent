import unittest

from core.sizing import (
    EPS,
    NO_EQUITY,
    NO_RISK_DISTANCE,
    RISK_TOO_LARGE,
    SIZE_BELOW_MINIMUM,
    position_size,
    units_within,
)


class PositionSizeTest(unittest.TestCase):
    def test_long_rounds_down(self):
        # cash at risk 10_000 * 5% = 500; risk/unit |50 - 47| = 3; 500/3 = 166.67
        r = position_size(equity=10_000, entry=50, invalidation=47)
        self.assertIsNone(r.reason)
        self.assertEqual(r.units, 166)  # down, never 167
        self.assertLessEqual(r.units * 3, 500)
        self.assertAlmostEqual(r.size_pct, 166 * 3 / 10_000 * 100)

    def test_short_side_uses_absolute_distance(self):
        r = position_size(equity=10_000, entry=47, invalidation=50)
        self.assertEqual(r.units, 166)

    def test_option_multiplier(self):
        # risk/contract |2.50 - 1.25| * 100 = 125; cash at risk 20_000 * 3% = 600
        r = position_size(equity=20_000, entry=2.50, invalidation=1.25, max_pct=3, multiplier=100)
        self.assertIsNone(r.reason)
        self.assertEqual(r.units, 4)  # 600 / 125 = 4.8 -> 4
        self.assertAlmostEqual(r.size_pct, 4 * 125 / 20_000 * 100)  # 2.5%

    def test_zero_equity(self):
        r = position_size(equity=0, entry=10, invalidation=9)
        self.assertEqual((r.units, r.size_pct, r.reason), (0, 0.0, NO_EQUITY))

    def test_entry_equals_invalidation(self):
        r = position_size(equity=10_000, entry=10, invalidation=10)
        self.assertEqual((r.units, r.size_pct, r.reason), (0, 0.0, NO_RISK_DISTANCE))

    def test_floors_to_zero_is_named_not_forced(self):
        # cash at risk 1_000 * 5% = 50; one contract risks |3 - 2| * 100 = 100
        r = position_size(equity=1_000, entry=3, invalidation=2, multiplier=100)
        self.assertEqual(r.units, 0)
        self.assertEqual(r.size_pct, 0.0)
        self.assertEqual(r.reason, SIZE_BELOW_MINIMUM)
        self.assertIn("floor(50 / 100) = 0 units", r.detail)
        self.assertIn("1000 x 5%", r.detail)

    def test_min_units_not_met(self):
        r = position_size(equity=10_000, entry=50, invalidation=47, min_units=200)
        self.assertEqual((r.units, r.reason), (0, SIZE_BELOW_MINIMUM))

    def test_one_unit_larger_than_account(self):
        r = position_size(equity=1_000, entry=30, invalidation=10, multiplier=100)
        self.assertEqual((r.units, r.reason), (0, RISK_TOO_LARGE))

    def test_size_pct_clamped_to_min(self):
        # cash 10_000 * 1.5% = 150; risk/unit 90 -> 1 unit, risk 90 = 0.9% raw,
        # reported clamped up to min_pct 1.0 (raw figure stays in detail)
        r = position_size(equity=10_000, entry=90, invalidation=0, max_pct=1.5, min_pct=1.0)
        self.assertEqual(r.units, 1)
        self.assertEqual(r.size_pct, 1.0)
        self.assertIn("0.9% of equity", r.detail)
        r = position_size(equity=10_000, entry=50, invalidation=40, max_pct=5, min_pct=1)
        # 500/10 = 50 units, risk 500 = 5% (already inside the band)
        self.assertEqual(r.units, 50)
        self.assertAlmostEqual(r.size_pct, 5.0)

    def test_matches_typescript_formula_character_for_character(self):
        # sizing.ts, unitsWithin():
        #   let units = Math.floor(budgetUsd / riskPerUnit + EPS);
        #   if (units * riskPerUnit > budgetUsd * (1 + 1e-12)) units -= 1;
        #   return Math.max(0, units);
        # with const EPS = 1e-9, and positionSize():
        #   const cashAtRisk = (equity * riskPct) / 100;
        #   const riskPerUnit = Math.abs(entry - stop) * multiplier;
        # The source comment's own case: 0.3 / 0.1 = 2.9999999999999996 must
        # size 3 units, not 2.
        self.assertEqual(EPS, 1e-9)
        self.assertEqual(0.3 / 0.1, 2.9999999999999996)
        self.assertEqual(units_within(0.3, 0.1), 3)
        r = position_size(equity=10, entry=0.1, invalidation=0.0, max_pct=3, min_pct=0)
        self.assertEqual((10 * 3) / 100, 0.3)
        self.assertEqual(r.units, 3)
        self.assertIsNone(r.reason)

    def test_epsilon_never_buys_an_unaffordable_unit(self):
        self.assertEqual(units_within(0.3 - 1e-6, 0.1), 2)


if __name__ == "__main__":
    unittest.main()
