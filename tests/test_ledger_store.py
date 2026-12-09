"""Tests for ledger.models and ledger.store (stdlib unittest, temp db)."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ledger import Callout, CalloutStore, LedgerImmutable  # noqa: E402


def make(**over):
    base = dict(symbol="AAPL", direction="long", setup="VWAP reclaim", entry=100.0,
                invalidation=96.0, target=110.0, size_pct=5.0, thesis="Held the open range.")
    base.update(over)
    return Callout(**base)


class StoreCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = CalloutStore(Path(self._tmp.name) / "ledger.db")
        self.addCleanup(self.store.close_db)


class TestValidation(unittest.TestCase):
    def assertRejects(self, field, **over):
        with self.assertRaises(ValueError) as cm:
            make(**over)
        self.assertIn(field, str(cm.exception))

    def test_bad_direction(self):
        self.assertRejects("direction", direction="sideways")

    def test_non_positive_entry(self):
        self.assertRejects("entry", entry=0, invalidation=-1, target=5)

    def test_size_pct_range(self):
        self.assertRejects("size_pct", size_pct=101)
        self.assertRejects("size_pct", size_pct=-1)

    def test_long_invalidation_side(self):
        self.assertRejects("invalidation", invalidation=101)

    def test_short_invalidation_side(self):
        self.assertRejects("invalidation", direction="short", invalidation=95, target=90)

    def test_target_side(self):
        self.assertRejects("target", target=99)

    def test_empty_text_fields(self):
        for f in ("symbol", "setup", "thesis"):
            self.assertRejects(f, **{f: "  "})

    def test_valid_short(self):
        c = make(direction="short", invalidation=104, target=90)
        self.assertEqual(c.status, "open")
        self.assertEqual(len(c.id), 32)


class TestStore(StoreCase):
    def test_publish_round_trip(self):
        c = self.store.publish(make())
        self.assertEqual(self.store.get(c.id), c)
        self.assertEqual(self.store.get(c.id).status, "open")
        self.assertEqual(self.store.open_calls(), [c])

    def test_close_sets_outcome(self):
        c = self.store.publish(make())
        closed = self.store.close(c.id, 2.1, "hit target")
        self.assertEqual(closed.status, "closed")
        self.assertEqual(closed.outcome_r, 2.1)
        self.assertEqual(closed.outcome_note, "hit target")
        self.assertIsNotNone(closed.closed_at)
        self.assertEqual(self.store.open_calls(), [])

    def test_close_exit_price_optional_and_frozen(self):
        a = self.store.publish(make())
        self.assertIsNone(self.store.close(a.id, 1.0).exit_price)
        b = self.store.publish(make())
        self.assertEqual(self.store.close(b.id, 1.0, exit_price=104.0).exit_price, 104.0)
        with self.assertRaises(LedgerImmutable):
            self.store.update(b.id, exit_price=1.0)

    def test_closed_row_frozen_except_note(self):
        c = self.store.publish(make())
        self.store.close(c.id, 1.0, "first")
        for field, value in (("entry", 101.0), ("thesis", "rewritten"), ("outcome_r", 9.0),
                             ("status", "open"), ("channel_msg_id", "x")):
            with self.assertRaises(LedgerImmutable, msg=field):
                self.store.update(c.id, **{field: value})
        with self.assertRaises(LedgerImmutable):
            self.store.close(c.id, 3.0, "again")
        with self.assertRaises(LedgerImmutable):
            self.store.set_channel_msg_id(c.id, "42")
        updated = self.store.update(c.id, outcome_note="edited note")
        self.assertEqual(updated.outcome_note, "edited note")
        self.assertEqual(self.store.get(c.id).outcome_r, 1.0)

    def test_sql_level_guards(self):
        import sqlite3
        c = self.store.publish(make())
        self.store.close(c.id, 1.0, "n")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store._conn.execute("UPDATE callouts SET entry=1 WHERE id=?", (c.id,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.store._conn.execute("DELETE FROM callouts WHERE id=?", (c.id,))

    def test_no_delete_method(self):
        self.assertFalse(hasattr(self.store, "delete"))

    def test_set_channel_msg_id_and_order(self):
        a = self.store.publish(make(published_at="2026-01-01T00:00:00+00:00"))
        b = self.store.publish(make(symbol="MSFT", published_at="2026-01-02T00:00:00+00:00"))
        self.store.set_channel_msg_id(a.id, "99")
        self.assertEqual(self.store.get(a.id).channel_msg_id, "99")
        self.assertEqual([c.id for c in self.store.all_calls()], [b.id, a.id])

    def test_recap_window(self):
        a = self.store.publish(make(published_at="2026-01-01T00:00:00+00:00"))
        b = self.store.publish(make(published_at="2026-02-01T00:00:00+00:00"))
        got = self.store.recap_window("2026-01-15T00:00:00+00:00", "2026-03-01T00:00:00+00:00")
        self.assertEqual([c.id for c in got], [b.id])
        self.assertNotIn(a.id, [c.id for c in got])


if __name__ == "__main__":
    unittest.main()
