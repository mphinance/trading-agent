"""Offline tests for vesper.evidence. stdlib unittest, no network, no keys."""

import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vesper import evidence as ev  # noqa: E402
from vesper.evidence import (EvidenceBundle, SourceReport, build_evidence,  # noqa: E402
                             evidence_summary)


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class FakeSource:
    def __init__(self, name, data=None, as_of=None, raises=None):
        self.name, self._data, self._as_of, self._raises = name, data, as_of, raises

    def fetch(self, symbols):
        if self._raises:
            raise self._raises
        return (self._data or {}), SourceReport(self.name, ok=True, as_of=self._as_of)


class BuilderTests(unittest.TestCase):
    def test_good_source_present(self):
        b = build_evidence(["spy"], sources=[FakeSource("levels", {"SPY": {"spot": 1.5}})])
        self.assertEqual(b.symbols, ["SPY"])
        self.assertEqual(b.sections["levels"], {"SPY": {"spot": 1.5}})
        self.assertTrue(b.sources[0].ok)
        self.assertEqual(b.missing, [])

    def test_raising_source_isolated(self):
        b = build_evidence(["SPY"], sources=[
            FakeSource("levels", {"x": 1}),
            FakeSource("flow", raises=RuntimeError("boom")),
        ])
        self.assertEqual(b.missing, ["flow"])
        flow = [s for s in b.sources if s.name == "flow"][0]
        self.assertFalse(flow.ok)
        self.assertIn("boom", flow.detail)
        self.assertEqual(b.sections["levels"], {"x": 1})

    def test_empty_source_missing_once(self):
        b = build_evidence(["SPY"], sources=[FakeSource("sector", {})])
        self.assertEqual(b.missing, ["sector"])
        self.assertNotIn("sector", b.sections)

    def test_stale_labelled_not_dropped(self):
        old = _iso(datetime.now(timezone.utc) - timedelta(hours=3))
        fresh = _iso(datetime.now(timezone.utc))
        b = build_evidence(["SPY"], sources=[
            FakeSource("levels", {"a": 1}, as_of=old),
            FakeSource("flow", {"b": 2}, as_of=fresh),
        ])
        self.assertEqual(b.stale, ["levels"])
        self.assertEqual(b.sections["levels"], {"a": 1})
        self.assertTrue(b.sources[0].stale)
        self.assertFalse(b.sources[1].stale)

    def test_unknown_as_of_not_called_stale(self):
        b = build_evidence(["SPY"], sources=[FakeSource("macro", {"a": 1}, as_of=None)])
        self.assertEqual(b.stale, [])

    def test_to_dict_json_roundtrip(self):
        b = build_evidence(["SPY"], sources=[
            FakeSource("levels", {"t": (1, 2), "n": float("nan")}),
        ])
        d = json.loads(json.dumps(b.to_dict()))
        self.assertEqual(set(d), {"symbols", "built_at", "sections", "missing", "stale"})
        self.assertIsNone(d["sections"]["levels"]["n"])

    def test_default_sources_no_credentials(self):
        # Block the lazy imports so the test can never reach the network,
        # whatever is installed on the box. Import failure is a source failure.
        blocked = {"core.td": None, "core.tickertrace": None, "core.macro_regime": None}
        with mock.patch.dict(sys.modules, blocked):
            with mock.patch.dict(os.environ, {}, clear=False), \
                    mock.patch("vesper.evidence_crowd.http_get_json",
                               side_effect=OSError("offline")):
                os.environ.pop("DISCORD_BOT_TOKEN", None)
                b = build_evidence(["SPY", "QQQ"])
        self.assertEqual(sorted(b.missing),
                         ["crowd", "desk", "flow", "levels", "macro", "sector"])
        self.assertEqual(b.sections, {})
        self.assertEqual(len(b.sources), 6)
        self.assertTrue(all(not s.ok for s in b.sources))
        json.dumps(b.to_dict())

    def test_levels_without_key_reports_not_ok(self):
        fake_td = mock.Mock()
        fake_td.TDPro.return_value.configured = False
        core = mock.Mock(td=fake_td)
        with mock.patch.dict(sys.modules, {"core": core, "core.td": fake_td}):
            b = build_evidence(["SPY"], sources=[ev.LevelsSource()])
        self.assertEqual(b.missing, ["levels"])
        self.assertIn("TD_API_KEY", b.sources[0].detail)

    def test_levels_source_shape_no_invention(self):
        client = mock.Mock(configured=True)
        client.levels.return_value = {
            "spot": 500.25, "flip": 498.0, "regime": "positive gamma", "as_of": None,
            "walls": [{"strike": 495, "net_gex": -1.0, "side": "below"},
                      {"strike": 500, "net_gex": 9.0, "side": "above"},
                      {"strike": 505, "net_gex": 3.0, "side": "above"},
                      {"strike": 510, "net_gex": -5.0, "side": "above"}],
        }
        client.get_market_health.return_value = {}
        fake_td = mock.Mock()
        fake_td.TDPro.return_value = client
        with mock.patch.dict(sys.modules, {"core": mock.Mock(td=fake_td), "core.td": fake_td}):
            data, rep = ev.LevelsSource().fetch(["SPY"])
        spy = data["symbols"]["SPY"]
        self.assertEqual((spy["spot"], spy["gamma_flip"]), (500.25, 498.0))
        self.assertEqual([w["strike"] for w in spy["walls"]], [500, 510, 505])
        self.assertNotIn("market_health", data)
        self.assertTrue(rep.ok)

    def test_tickertrace_unavailable_envelope_is_failure(self):
        tt = mock.Mock()
        tt.get_briefing.return_value = {"available": False, "error": "unreachable"}
        tt.get_stock_activity.return_value = {"available": False, "error": "unreachable"}
        tt.get_institutional_flow.return_value = {"available": False, "error": "unreachable"}
        with mock.patch.dict(sys.modules, {"core": mock.Mock(tickertrace=tt), "core.tickertrace": tt}):
            b = build_evidence(["SPY"], sources=[ev.FlowSource()])
        self.assertEqual(b.missing, ["flow"])
        self.assertFalse(b.sources[0].ok)

    def test_flow_falls_back_to_institutional(self):
        tt = mock.Mock()
        tt.get_briefing.return_value = {"headline": "x", "date": "2026-01-01"}
        tt.get_stock_activity.return_value = {}
        tt.get_institutional_flow.return_value = {"rows": [{"ticker": "SPY"}]}
        with mock.patch.dict(sys.modules, {"core": mock.Mock(tickertrace=tt), "core.tickertrace": tt}):
            data, rep = ev.FlowSource().fetch(["SPY"])
        self.assertIn("institutional_flow", data)
        self.assertNotIn("symbols", data)

    def test_sector_trims_to_requested_symbols(self):
        tt = mock.Mock()
        tt.get_sector_flow.return_value = {"sectors": [
            {"sector": "Tech", "tickers": ["NVDA"], "net": 1},
            {"sector": "Energy", "net": 2}]}
        tt.get_divergences.return_value = {"items": [
            {"ticker": "NVDA", "note": "a"}, {"ticker": "XOM", "note": "b"}]}
        with mock.patch.dict(sys.modules, {"core": mock.Mock(tickertrace=tt), "core.tickertrace": tt}):
            data, rep = ev.SectorSource().fetch(["NVDA"])
        self.assertEqual(data["symbols"]["NVDA"]["sector"]["sector"], "Tech")
        self.assertEqual(len(data["symbols"]["NVDA"]["divergences"]), 1)


class SummaryTests(unittest.TestCase):
    def test_all_missing_summary_invents_nothing(self):
        b = EvidenceBundle(symbols=["SPY"], built_at="2026-01-01T00:00:00Z",
                           missing=["levels", "flow"],
                           sources=[SourceReport("levels", False, detail="TD_API_KEY not set")])
        s = evidence_summary(b)
        self.assertIn("missing (2)", s)
        self.assertIn("present (0)", s)
        self.assertIn("TD_API_KEY not set", s)
        # every digit in the output comes from the bundle or the counts above
        import re
        allowed = {"2026", "01", "00", "0", "2"}
        self.assertTrue(set(re.findall(r"\d+", s)) <= allowed, s)


class HygieneTests(unittest.TestCase):
    def test_no_dashes_or_placeholder_constants(self):
        for path in (ROOT / "vesper" / "evidence.py", Path(__file__)):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn(chr(0x2014), text, path.name)
            self.assertNotIn(chr(0x2013), text, path.name)
        self.assertNotIn("769" + ".35", (ROOT / "vesper" / "evidence.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
