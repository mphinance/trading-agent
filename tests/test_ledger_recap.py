"""Tests for ledger.recap."""

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ledger import Callout, render_recap  # noqa: E402


def closed(symbol, direction, entry, inv, target, r, setup="VWAP reclaim"):
    return Callout(symbol=symbol, direction=direction, setup=setup, entry=entry,
                   invalidation=inv, target=target, size_pct=5, thesis="t",
                   status="closed", closed_at="2026-01-02T00:00:00+00:00", outcome_r=r)


def fixture():
    return [
        closed("AAPL", "long", 100, 96, 110, 2.0),
        closed("TSLA", "short", 200, 210, 180, -1.0),
        closed("NVDA", "long", 50, 48, 56, 1.5, setup="Range \u2014 break"),
        Callout(symbol="AMD", direction="long", setup="Gap fill", entry=10, invalidation=9,
                target=12, size_pct=2, thesis="t"),
    ]


class TestRecap(unittest.TestCase):
    def test_totals_exact(self):
        out = render_recap(fixture(), today="2026-01-03")
        self.assertIn("Callout recap 2026-01-03", out)
        self.assertIn("Closed: 3 | Win rate: 67% | Mean R: +0.83 | Total R: +2.5", out)

    def test_lines(self):
        out = render_recap(fixture(), today="2026-01-03")
        self.assertIn("AAPL  long  VWAP reclaim  entry 100  inv 96  +2.0R", out)
        self.assertIn("TSLA  short  VWAP reclaim  entry 200  inv 210  -1.0R", out)
        self.assertIn("Still open:", out)
        self.assertIn("AMD", out.split("Still open:")[1])

    def test_no_em_or_en_dash(self):
        calls = fixture()
        calls[0].setup = "a \u2013 b"
        out = render_recap(calls)
        self.assertNotIn("\u2014", out)
        self.assertNotIn("\u2013", out)

    def test_no_invented_prices(self):
        calls = fixture()
        allowed = {2026.0, 1.0, 3.0, 67.0, 0.83, 2.5, 3.0}  # date, totals (count, win %, mean, sum)
        for c in calls:
            allowed |= {c.entry, c.invalidation, c.size_pct, abs(c.outcome_r or 0.0)}
        out = render_recap(calls, today="2026-01-03")
        self.assertNotIn("->", out)
        self.assertNotIn("exit", out)
        for num in re.findall(r"\d+(?:\.\d+)?", out):
            self.assertIn(float(num), allowed, msg=f"unexpected number {num} in recap")

    def test_supplied_exit_price_is_shown(self):
        c = closed("AAPL", "long", 100, 96, 110, 2.0)
        c.exit_price = 107.5
        self.assertIn("entry 100  inv 96  exit 107.5  +2.0R", render_recap([c]))

    def test_empty(self):
        self.assertEqual(render_recap([]), "No callouts.")

    def test_only_open(self):
        out = render_recap(fixture()[3:], today="2026-01-03")
        self.assertIn("Closed: 0", out)
        self.assertIn("Still open:", out)


if __name__ == "__main__":
    unittest.main()
