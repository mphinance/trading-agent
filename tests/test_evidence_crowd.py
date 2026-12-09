import json
import unittest

from vesper.evidence import build_evidence
from vesper.evidence_crowd import CrowdSource

DISC = "Alt-data for research only. Not advice."
FUNNEL = {"generated_at": "2026-12-09T14:00:00Z", "disclaimer": DISC, "hot_tickers": [
    {"ticker": "SPY", "n_60m": 0, "n_24h": 26, "chans": 15, "calls": 17, "puts": 7}]}
SENT = {"generated_at": "2026-12-09T14:00:00Z", "windows": {"24h": {
    "SPY": {"n_posts": 40, "n_authors": 12, "net_score": None, "confidence": "low",
            "bull": 3, "bear": 2, "calls_opened": 5, "puts_opened": 4,
            "call_put_ratio": None, "flags": ["spam"], "by_topic": {"x": 1}, "views": 99}}}}
TRADERS = {"generated_at": "2026-11-20T00:00:00Z", "traders": [
    {"handle": "alice", "profile_id": "p1", "signals": [
        {"date": "2026-11-19", "id": "1", "title": "t", "instruments": ["SPY"],
         "direction": "long", "levels": [600], "quote": "up", "share_url": "u"},
        {"date": "2026-11-18", "id": "2", "instruments": ["QQQ"], "direction": "short",
         "levels": [], "quote": "dn"}]}]}


def make_fetch(overrides=None, fail=()):
    data = {"funnel-live": FUNNEL, "sentiment": SENT, "trader-signals": TRADERS}
    data.update(overrides or {})

    def fetch(url):
        for key, payload in data.items():
            if key in url:
                if key in fail:
                    raise RuntimeError("HTTP 500")
                return payload
        raise AssertionError(url)
    return fetch


class CrowdTests(unittest.TestCase):
    def run_src(self, symbols=("SPY", "ZZZZ"), **kw):
        return CrowdSource(fetch=make_fetch(**kw), base="http://x").fetch(list(symbols))

    def test_absent_symbol_is_explicit_zero(self):
        sec, rep = self.run_src()
        self.assertTrue(rep.ok)
        z = sec["symbols"]["ZZZZ"]
        self.assertEqual(z["hot"]["n_24h"], 0)
        self.assertEqual(z["sentiment"]["n_posts"], 0)
        spy = sec["symbols"]["SPY"]
        self.assertEqual(spy["hot"]["call_put_bias"], "calls")
        self.assertEqual(spy["hot"]["chans"], 15)

    def test_null_net_score_stays_null(self):
        sec, _ = self.run_src()
        s = sec["symbols"]["SPY"]["sentiment"]
        self.assertIn("net_score", s)
        self.assertIsNone(s["net_score"])
        self.assertIsNone(s["call_put_ratio"])
        self.assertNotIn("by_topic", s)

    def test_signal_filtering(self):
        sec, _ = self.run_src(symbols=("SPY", "QQQ", "IWM"))
        spy = sec["symbols"]["SPY"]["traders"]
        self.assertEqual(len(spy), 1)
        self.assertEqual(spy[0]["handle"], "alice")
        self.assertNotIn("title", spy[0])
        self.assertEqual([t["direction"] for t in sec["symbols"]["QQQ"]["traders"]], ["short"])
        self.assertEqual(sec["symbols"]["IWM"]["traders"], [])

    def test_one_endpoint_fails(self):
        sec, rep = self.run_src(fail=("sentiment",))
        self.assertEqual(sec["missing"], ["sentiment"])
        self.assertTrue(rep.ok)
        spy = sec["symbols"]["SPY"]
        self.assertIn("hot", spy)
        self.assertIn("traders", spy)
        self.assertNotIn("sentiment", spy)

    def test_all_fail_is_not_ok(self):
        sec, rep = self.run_src(fail=("funnel-live", "sentiment", "trader-signals"))
        self.assertEqual(sec, {})
        self.assertFalse(rep.ok)

    def test_large_payload_trims(self):
        hot = [{"ticker": f"T{i}", "n_24h": i, "chans": 1, "calls": 1, "puts": 0}
               for i in range(400)]
        hot.append(FUNNEL["hot_tickers"][0])
        day = {f"T{i}": {"n_posts": i, "by_topic": {"pad": "x" * 800}} for i in range(400)}
        day["SPY"] = SENT["windows"]["24h"]["SPY"]
        big_f = dict(FUNNEL, hot_tickers=hot)
        big_s = dict(SENT, windows={"24h": day})
        self.assertGreater(len(json.dumps(big_s)), 300_000)
        sec, _ = self.run_src(symbols=("SPY",), overrides={"funnel-live": big_f, "sentiment": big_s})
        self.assertEqual(list(sec["symbols"]), ["SPY"])
        self.assertLess(len(json.dumps(sec)), 4000)

    def test_disclaimer_and_note(self):
        sec, _ = self.run_src()
        self.assertEqual(sec["disclaimer"], DISC)
        self.assertIn("17.6%", sec["note"])
        self.assertIn("2,149 scored, 76% expired worthless", sec["note"])

    def test_stale_label_through_builder(self):
        b = build_evidence(["SPY"], sources=[CrowdSource(fetch=make_fetch(), base="http://x")])
        self.assertIn("crowd", b.sections)
        self.assertIn("crowd", b.stale)  # trader-signals is from 2026-11-20


if __name__ == "__main__":
    unittest.main()
