"""Tests for vesper.desk_cli (stdlib unittest, fully offline)."""

import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vesper import desk_cli  # noqa: E402
from vesper.evidence import SourceReport  # noqa: E402

CHANNEL_ENV = {
    "TELEGRAM_BOT_TOKEN": "123456:test-not-a-real-token",
    "TELEGRAM_CALLOUT_CHANNEL_ID": "-100123",
    "TELEGRAM_CHAT_ID": "42",
}
SCRUBBED_ENV = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CALLOUT_CHANNEL_ID", "TELEGRAM_CHAT_ID",
                "ARYA_SYMBOLS")


def reply(**over):
    base = dict(symbol="SPY", direction="long", setup="flip reclaim", entry=125.5,
                invalidation=120.0, target=135.0, size_pct=5, confidence=3,
                thesis="Spot holds above the flip at 120.0, risk is a close below it.")
    base.update(over)
    return json.dumps(base)


class FakeModel:
    def __init__(self, text):
        self.text, self.calls = text, 0

    async def __call__(self, messages, **kw):
        self.calls += 1
        return self.text


class FakeSource:
    def __init__(self, name, data):
        self.name, self.data = name, data

    def fetch(self, symbols):
        return self.data, SourceReport(self.name, ok=True)


class FakeTransport:
    def __init__(self):
        self.posts = []

    async def post_to_channel(self, text):
        self.posts.append(text)
        return f"m{len(self.posts)}"


LEVELS = FakeSource("levels", {"SPY": {"spot": 125.5, "flip": 120.0, "wall_above": 135.0}})


class CliCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = str(Path(self.tmp.name) / "ledger.db")
        self.model = FakeModel(reply())
        self.transport = FakeTransport()
        for name, val in (("_model_caller", self.model),
                          ("_evidence_sources", [LEVELS]),
                          ("_transport_factory", lambda: self.transport)):
            p = mock.patch.object(desk_cli, name, val)
            p.start()
            self.addCleanup(p.stop)
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        for k in SCRUBBED_ENV:
            os.environ.pop(k, None)

    def cli(self, *argv):
        """Run the CLI, assert stdout is exactly one JSON object, return (obj, code)."""
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = desk_cli.main([*argv, "--db", self.db, "--json"])
        raw = buf.getvalue()
        self.assertEqual(raw.count("\n"), 1, f"expected one line on stdout, got {raw!r}")
        obj = json.loads(raw)
        self.assertIsInstance(obj, dict)
        self.assertNotIn("test-not-a-real-token", raw)
        return obj, code

    def compose_ok(self):
        obj, code = self.cli("compose", "--symbols", "SPY")
        self.assertEqual(code, 0)
        self.assertTrue(obj["ok"], obj)
        return obj


class TestCompose(CliCase):
    def test_ok_returns_pending_id_and_text(self):
        obj = self.compose_ok()
        self.assertTrue(obj["pending_id"])
        self.assertEqual(obj["symbol"], "SPY")
        self.assertIn("SPY LONG", obj["text"])
        self.assertEqual(obj["callout"]["entry"], 125.5)
        self.assertEqual(self.model.calls, 1)

    def test_dry_run_does_not_propose(self):
        obj, code = self.cli("compose", "--symbols", "SPY", "--dry-run")
        self.assertTrue(obj["ok"])
        self.assertIsNone(obj["pending_id"])
        status, _ = self.cli("status")
        self.assertEqual(status["pending"], 0)

    def test_thin_evidence_names_missing_keys(self):
        with mock.patch.object(desk_cli, "_evidence_sources", [FakeSource("macro", {"vix": 14})]):
            obj, code = self.cli("compose", "--symbols", "SPY")
        self.assertEqual(code, 0)
        self.assertFalse(obj["ok"])
        self.assertEqual(obj["error"], "thin_evidence")
        for key in ("levels", "flow", "crowd", "desk"):
            self.assertIn(key, obj["detail"])
        self.assertEqual(self.model.calls, 0)

    def test_no_sections_at_all_is_thin(self):
        with mock.patch.object(desk_cli, "_evidence_sources", []):
            obj, _ = self.cli("compose", "--symbols", "SPY")
        self.assertEqual(obj["error"], "thin_evidence")

    def test_fabricated_number_is_ungrounded(self):
        self.model.text = reply(target=999.75)
        obj, code = self.cli("compose", "--symbols", "SPY")
        self.assertEqual(code, 0)
        self.assertEqual(obj["error"], "ungrounded")
        self.assertIn("999.75", obj["tokens"])

    def test_model_exception_is_model_failed(self):
        class Boom:
            async def __call__(self, messages, **kw):
                raise RuntimeError("upstream 502 " + "x" * 500)

        with mock.patch.object(desk_cli, "_model_caller", Boom()):
            obj, _ = self.cli("compose", "--symbols", "SPY")
        self.assertEqual(obj["error"], "model_failed")
        self.assertLessEqual(len(obj["detail"]), 300)

    def test_no_symbols_anywhere_is_no_signal(self):
        obj, _ = self.cli("compose")
        self.assertEqual(obj["error"], "no_signal")
        self.assertIn("ARYA_SYMBOLS", obj["detail"])

    def test_symbols_from_env(self):
        os.environ["ARYA_SYMBOLS"] = "SPY"
        obj, _ = self.cli("compose")
        self.assertTrue(obj["ok"], obj)


class TestApproveDiscard(CliCase):
    def test_missing_pending_is_pending_gone(self):
        os.environ.update(CHANNEL_ENV)
        obj, code = self.cli("approve", "--pending", "nope")
        self.assertEqual(code, 0)
        self.assertEqual(obj["error"], "pending_gone")

    def test_no_bot_token_is_not_configured_and_does_not_post(self):
        pid = self.compose_ok()["pending_id"]
        obj, code = self.cli("approve", "--pending", pid)
        self.assertEqual(code, 0)
        self.assertEqual(obj["error"], "not_configured")
        self.assertIn("TELEGRAM_BOT_TOKEN", obj["detail"])
        self.assertEqual(self.transport.posts, [])
        status, _ = self.cli("status")
        self.assertEqual(status["pending"], 1)

    def test_discard_then_approve_is_pending_gone(self):
        os.environ.update(CHANNEL_ENV)
        pid = self.compose_ok()["pending_id"]
        obj, _ = self.cli("discard", "--pending", pid)
        self.assertEqual(obj, {"ok": True, "discarded": pid})
        obj, _ = self.cli("approve", "--pending", pid)
        self.assertEqual(obj["error"], "pending_gone")
        self.assertEqual(self.transport.posts, [])

    def test_discard_unknown_is_pending_gone(self):
        obj, _ = self.cli("discard", "--pending", "nope")
        self.assertEqual(obj["error"], "pending_gone")

    def test_approve_posts_and_status_counts_one_open(self):
        os.environ.update(CHANNEL_ENV)
        composed = self.compose_ok()
        obj, code = self.cli("approve", "--pending", composed["pending_id"])
        self.assertEqual(code, 0)
        self.assertEqual(obj, {"ok": True, "message_id": "m1", "text": composed["text"]})
        self.assertEqual(self.transport.posts, [composed["text"]])
        status, code = self.cli("status")
        self.assertEqual(code, 0)
        self.assertEqual(status["open"], 1)
        self.assertEqual(status["pending"], 0)
        self.assertTrue(status["channel_configured"])

    def test_ledger_failure_after_post_reports_message_id(self):
        os.environ.update(CHANNEL_ENV)
        pid = self.compose_ok()["pending_id"]
        with mock.patch("ledger.CalloutStore.publish", side_effect=RuntimeError("disk full")):
            obj, code = self.cli("approve", "--pending", pid)
        self.assertEqual(code, 0)
        self.assertEqual(obj["error"], "post_failed")
        self.assertEqual(obj["message_id"], "m1")
        self.assertTrue(obj["text"])

    def test_transport_failure_scrubs_and_keeps_pending(self):
        os.environ.update(CHANNEL_ENV)
        pid = self.compose_ok()["pending_id"]

        class Broken:
            async def post_to_channel(self, text):
                raise RuntimeError("https://api.telegram.org/bot123456:test-not-a-real-token/x")

        with mock.patch.object(desk_cli, "_transport_factory", Broken):
            obj, _ = self.cli("approve", "--pending", pid)
        self.assertEqual(obj["error"], "post_failed")
        self.assertNotIn("message_id", obj)
        status, _ = self.cli("status")
        self.assertEqual(status["pending"], 1)


PRICES = {
    "SPY": {"spot": 125.5, "flip": 120.0, "wall_above": 135.0},
    "QQQ": {"spot": 225.5, "flip": 220.0, "wall_above": 235.0},
    "IWM": {"spot": 325.5, "flip": 320.0, "wall_above": 335.0},
}


class PerSymbolSource:
    """Levels for the symbols it knows, nothing (thin) for the rest."""

    name = "levels"

    def __init__(self, known=PRICES):
        self.known, self.asked = known, []

    def fetch(self, symbols):
        self.asked.append(list(symbols))
        data = {s: self.known[s] for s in symbols if s in self.known}
        return data, SourceReport(self.name, ok=True)


def grounded_reply(sym, **over):
    p = PRICES[sym]
    fields = dict(symbol=sym, entry=p["spot"], invalidation=p["flip"], target=p["wall_above"],
                  thesis=f"Spot holds above the flip at {p['flip']}, risk is a close below it.")
    fields.update(over)
    return reply(**fields)


class QueueModel:
    def __init__(self, replies):
        self.replies, self.calls = list(replies), 0

    async def __call__(self, messages, **kw):
        self.calls += 1
        return self.replies.pop(0)


class TestPublish(CliCase):
    def setUp(self):
        super().setUp()
        os.environ.update(CHANNEL_ENV)
        self.source = PerSymbolSource()
        p = mock.patch.object(desk_cli, "_evidence_sources", [self.source])
        p.start()
        self.addCleanup(p.stop)

    def use_model(self, *replies):
        self.model = QueueModel(replies)
        p = mock.patch.object(desk_cli, "_model_caller", self.model)
        p.start()
        self.addCleanup(p.stop)

    def ledger_rows(self):
        from ledger import CalloutStore
        store = CalloutStore(Path(self.db))
        try:
            return store.all_calls()
        finally:
            store.close_db()

    def pending_rows(self):
        conn = sqlite3.connect(self.db)
        try:
            return conn.execute("SELECT COUNT(*) FROM pending").fetchone()[0]
        except sqlite3.OperationalError:  # table never created
            return 0
        finally:
            conn.close()

    def test_single_symbol_publishes_once_and_writes_one_row(self):
        self.use_model(grounded_reply("SPY"))
        obj, code = self.cli("publish", "--symbols", "SPY")
        self.assertEqual(code, 0)
        self.assertTrue(obj["ok"], obj)
        self.assertEqual(len(obj["posted"]), 1)
        self.assertEqual(obj["posted"][0]["symbol"], "SPY")
        self.assertEqual(obj["posted"][0]["message_id"], "m1")
        self.assertEqual(obj["skipped"], [])
        self.assertEqual(len(self.transport.posts), 1)
        rows = self.ledger_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].channel_msg_id, "m1")

    def test_middle_ungrounded_publishes_other_two(self):
        self.use_model(grounded_reply("SPY"), grounded_reply("QQQ", target=999.75),
                       grounded_reply("IWM"))
        obj, _ = self.cli("publish", "--symbols", "SPY,QQQ,IWM", "--limit", "3")
        self.assertTrue(obj["ok"], obj)
        self.assertEqual([p["symbol"] for p in obj["posted"]], ["SPY", "IWM"])
        self.assertEqual([(s["symbol"], s["reason"]) for s in obj["skipped"]],
                         [("QQQ", "ungrounded")])
        self.assertEqual(len(self.transport.posts), 2)
        self.assertEqual(len(self.ledger_rows()), 2)

    def test_evidence_is_built_per_symbol(self):
        self.use_model(grounded_reply("SPY"), grounded_reply("QQQ"))
        self.cli("publish", "--symbols", "SPY,QQQ", "--limit", "2")
        self.assertEqual(self.source.asked, [["SPY"], ["QQQ"]])

    def test_limit_one_publishes_only_the_first(self):
        self.use_model(grounded_reply("SPY"), grounded_reply("QQQ"))
        obj, _ = self.cli("publish", "--symbols", "SPY,QQQ", "--limit", "1")
        self.assertEqual([p["symbol"] for p in obj["posted"]], ["SPY"])
        self.assertEqual(self.model.calls, 1)
        self.assertEqual(len(self.transport.posts), 1)

    def test_default_limit_is_one(self):
        self.use_model(grounded_reply("SPY"), grounded_reply("QQQ"))
        obj, _ = self.cli("publish", "--symbols", "SPY,QQQ")
        self.assertEqual(len(obj["posted"]), 1)

    def test_limit_skips_past_refusals_to_find_a_post(self):
        self.use_model(grounded_reply("QQQ"))
        obj, _ = self.cli("publish", "--symbols", "TSLA,QQQ")
        self.assertEqual([p["symbol"] for p in obj["posted"]], ["QQQ"])
        self.assertEqual(obj["skipped"][0]["reason"], "thin_evidence")

    def test_fully_thin_batch_is_nothing_publishable_with_no_post(self):
        self.use_model()
        obj, code = self.cli("publish", "--symbols", "TSLA,NVDA")
        self.assertEqual(code, 0)
        self.assertFalse(obj["ok"])
        self.assertEqual(obj["error"], "nothing_publishable")
        self.assertEqual([s["reason"] for s in obj["skipped"]], ["thin_evidence"] * 2)
        self.assertEqual(self.model.calls, 0)
        self.assertEqual(self.transport.posts, [])
        self.assertEqual(self.ledger_rows(), [])

    def test_publish_leaves_no_pending_rows(self):
        self.use_model(grounded_reply("SPY"), grounded_reply("QQQ"))
        obj, _ = self.cli("publish", "--symbols", "SPY,QQQ", "--limit", "2")
        self.assertEqual(len(obj["posted"]), 2)
        self.assertEqual(self.pending_rows(), 0)
        status, _ = self.cli("status")
        self.assertEqual(status["pending"], 0)
        self.assertEqual(status["open"], 2)

    def test_ledger_failure_goes_to_failed_and_batch_continues(self):
        from ledger import CalloutStore
        real = CalloutStore.publish
        calls = {"n": 0}

        def flaky(store, callout):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("disk full")
            return real(store, callout)

        self.use_model(grounded_reply("SPY"), grounded_reply("QQQ"))
        with mock.patch("ledger.CalloutStore.publish", flaky):
            obj, _ = self.cli("publish", "--symbols", "SPY,QQQ", "--limit", "2")
        self.assertTrue(obj["ok"], obj)
        self.assertEqual(obj["failed"][0]["symbol"], "SPY")
        self.assertEqual(obj["failed"][0]["error"], "post_failed")
        self.assertEqual(obj["failed"][0]["message_id"], "m1")
        self.assertTrue(obj["failed"][0]["text"])
        self.assertEqual([p["symbol"] for p in obj["posted"]], ["QQQ"])
        self.assertEqual(len(self.ledger_rows()), 1)

    def test_no_symbols_is_no_signal(self):
        obj, _ = self.cli("publish")
        self.assertEqual(obj["error"], "no_signal")

    def test_no_bot_token_refuses_before_any_model_call(self):
        os.environ.pop("TELEGRAM_BOT_TOKEN")
        self.use_model(grounded_reply("SPY"))
        obj, code = self.cli("publish", "--symbols", "SPY")
        self.assertEqual(code, 0)
        self.assertEqual(obj["error"], "not_configured")
        self.assertIn("TELEGRAM_BOT_TOKEN", obj["detail"])
        self.assertEqual(self.model.calls, 0)
        self.assertEqual(self.transport.posts, [])


class TestRecapStatus(CliCase):
    def test_recap_returns_text(self):
        obj, code = self.cli("recap", "--days", "7")
        self.assertEqual(code, 0)
        self.assertTrue(obj["ok"])
        self.assertIsInstance(obj["text"], str)

    def test_status_without_symbols_does_not_fetch(self):
        class Exploding:
            name = "levels"

            def fetch(self, symbols):
                raise AssertionError("status must not fetch without symbols")

        with mock.patch.object(desk_cli, "_evidence_sources", [Exploding()]):
            obj, code = self.cli("status")
        self.assertEqual(code, 0)
        self.assertEqual(obj["open"], 0)
        self.assertEqual(obj["pending"], 0)
        self.assertFalse(obj["channel_configured"])
        self.assertEqual(obj["evidence"]["sections"], [])

    def test_status_with_symbols_reports_sections(self):
        os.environ["ARYA_SYMBOLS"] = "SPY"
        obj, _ = self.cli("status")
        self.assertEqual(obj["evidence"]["sections"], ["levels"])

    def test_stray_print_goes_to_stderr(self):
        def noisy(args):
            print("chatter")
            return {"ok": True}

        # main() rebuilds the parser on every call, so the patched name is used.
        with mock.patch.object(desk_cli, "cmd_status", noisy):
            obj, _ = self.cli("status")
        self.assertTrue(obj["ok"])


if __name__ == "__main__":
    unittest.main()
