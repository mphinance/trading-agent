"""Tests for vesper.callouts (stdlib unittest, fully offline)."""

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ledger import CalloutStore  # noqa: E402
from vesper.callouts import (  # noqa: E402
    CalloutDesk,
    PendingUnavailable,
    UngroundedCallout,
)

EVIDENCE = {"symbol": "NVDA", "spot": 125.5, "flip": 120.0, "wall_above": 135.0, "note": "gamma flip at 120"}


def reply(**over):
    base = dict(symbol="NVDA", direction="long", setup="flip reclaim", entry=125.5,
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


class FakeTransport:
    def __init__(self):
        self.posts = []

    async def post_to_channel(self, text):
        self.posts.append(text)
        return f"m{len(self.posts)}"


def run(coro):
    return asyncio.run(coro)


class DeskCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.transport = FakeTransport()
        self.model = FakeModel(reply())
        self.desk = CalloutDesk(Path(self.tmp.name) / "l.db", self.transport, self.model)

    def proposed(self):
        c = run(self.desk.compose(EVIDENCE))
        return run(self.desk.propose(c))


class TestCompose(DeskCase):
    def test_happy_path(self):
        c = run(self.desk.compose(EVIDENCE))
        self.assertEqual((c.symbol, c.direction, c.entry), ("NVDA", "long", 125.5))
        self.assertEqual(self.model.calls, 1)

    def test_ungrounded_price_raises(self):
        self.desk._model_caller = FakeModel(reply(target=142.0))
        with self.assertRaises(UngroundedCallout) as cm:
            run(self.desk.compose(EVIDENCE))
        self.assertIn("142.0", cm.exception.tokens)
        self.assertIn("142.0", cm.exception.raw)


    def test_ungrounded_number_in_thesis_raises(self):
        self.desk._model_caller = FakeModel(reply(thesis="Targets 150 on a squeeze."))
        with self.assertRaises(UngroundedCallout) as cm:
            run(self.desk.compose(EVIDENCE))
        self.assertEqual(cm.exception.tokens, ["150"])


class TestFlow(DeskCase):
    def test_propose_does_not_touch_transport(self):
        pid = self.proposed()
        self.assertEqual(self.transport.posts, [])
        self.assertEqual([p["id"] for p in self.desk.pending.list_pending()], [pid])
        self.assertEqual(self.desk.store.all_calls(), [])

    def test_approve_posts_once_and_writes_one_row(self):
        pid = self.proposed()
        text = run(self.desk.approve(pid))
        self.assertEqual(self.transport.posts, [text])
        rows = self.desk.store.all_calls()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0].status, rows[0].channel_msg_id), ("open", "m1"))
        with self.assertRaises(PendingUnavailable):
            run(self.desk.approve(pid))
        self.assertEqual(len(self.transport.posts), 1)
        self.assertEqual(len(self.desk.store.all_calls()), 1)

    def test_failed_post_releases_pending_and_writes_nothing(self):
        pid = self.proposed()

        async def boom(text):
            raise RuntimeError("down")

        self.transport.post_to_channel = boom
        with self.assertRaises(RuntimeError):
            run(self.desk.approve(pid))
        self.assertEqual(self.desk.store.all_calls(), [])
        self.assertEqual(len(self.desk.pending.list_pending()), 1)

    def test_discard_leaves_ledger_empty_and_nothing_posted(self):
        pid = self.proposed()
        run(self.desk.discard(pid))
        self.assertEqual(self.desk.store.all_calls(), [])
        self.assertEqual(self.desk.store.open_calls(), [])
        self.assertEqual(self.transport.posts, [])
        self.assertEqual(self.desk.pending.list_pending(), [])
        with self.assertRaises(PendingUnavailable):
            run(self.desk.approve(pid))

    def test_pending_never_in_recap(self):
        self.proposed()
        self.assertEqual(run(self.desk.recap(7)), "No callouts.")
        pid = self.proposed()
        run(self.desk.approve(pid))
        out = run(self.desk.recap(7))
        self.assertEqual(out.upper().count("NVDA"), 1)


class TestPendingStore(DeskCase):
    def test_take_is_single_use(self):
        pid = self.desk.pending.add("t", "{}")
        self.assertIsNotNone(self.desk.pending.take(pid))
        self.assertIsNone(self.desk.pending.take(pid))
        self.assertEqual(self.desk.pending.get(pid)["state"], "consumed")

    def test_accepts_store_instance(self):
        store = CalloutStore(Path(self.tmp.name) / "x.db")
        from vesper.callouts import PendingStore
        d = CalloutDesk(store, self.transport, self.model, pending=PendingStore(":memory:"))
        self.assertIs(d.store, store)


if __name__ == "__main__":
    unittest.main()
