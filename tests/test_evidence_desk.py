import os
import unittest
from unittest import mock

from vesper.evidence_desk import DeskSource, parse_fills


def msg(content, ts="2026-12-09T15:00:00+00:00"):
    return {"id": "1", "timestamp": ts, "content": content, "author": {"username": "u"}}


class DeskTests(unittest.TestCase):
    def test_no_token(self):
        async def boom(limit):
            raise AssertionError("must not fetch")
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DISCORD_BOT_TOKEN", None)
            sec, rep = DeskSource(fetcher=boom).fetch(["SPY"])
        self.assertFalse(rep.ok)
        self.assertIn("DISCORD_BOT_TOKEN", rep.detail)
        self.assertEqual(sec, {})

    def test_full_parse(self):
        f = parse_fills([msg("$SPY 605c @2.40")])
        self.assertEqual(len(f), 1)
        self.assertEqual((f[0]["symbol"], f[0]["side"], f[0]["price"]), ("SPY", "call", 2.40))
        self.assertEqual(f[0]["raw"], "$SPY 605c @2.40")

    def test_ticker_only_has_no_price_or_side(self):
        f = parse_fills([msg("filled NVDA")])
        self.assertEqual(f[0]["symbol"], "NVDA")
        self.assertNotIn("price", f[0])
        self.assertNotIn("side", f[0])

    def test_no_ticker_skipped(self):
        self.assertEqual(parse_fills([msg("nice one today"), msg("")]), [])

    def test_empty_list(self):
        self.assertEqual(parse_fills([]), [])

    def test_raw_truncated(self):
        f = parse_fills([msg("$SPY " + "x" * 500)])
        self.assertEqual(len(f[0]["raw"]), 200)

    def test_source_section(self):
        async def fetcher(limit):
            return [msg("$QQQ put at 1.10"), msg("screenshot only")]
        with mock.patch.dict(os.environ, {"DISCORD_BOT_TOKEN": "x"}):
            sec, rep = DeskSource(fetcher=fetcher).fetch([])
        self.assertTrue(rep.ok)
        self.assertEqual(sec["window"], "last 2 messages")
        self.assertEqual(sec["fills"][0]["side"], "put")
        self.assertEqual(sec["fills"][0]["price"], 1.10)
        self.assertIn("not a verified broker record", sec["note"])

    def test_empty_channel_is_not_error(self):
        async def fetcher(limit):
            return []
        with mock.patch.dict(os.environ, {"DISCORD_BOT_TOKEN": "x"}):
            sec, rep = DeskSource(fetcher=fetcher).fetch([])
        self.assertTrue(rep.ok)
        self.assertEqual(sec["fills"], [])


if __name__ == "__main__":
    unittest.main()
