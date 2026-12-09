"""Append-only SQLite ledger for callouts.

Lives in its own database file (``~/.hermes/telegram-callout/ledger.db`` by default).
Once a row is closed every field except ``outcome_note`` is frozen. The rule is
enforced here in the store and again by SQL triggers, so a stray connection
cannot rewrite history either. There is no delete method, and a trigger
rejects DELETE statements.
"""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import asdict, fields
from pathlib import Path
from typing import Any, Dict, List, Optional

from .models import Callout, utc_now_iso

_COLUMNS = [f.name for f in fields(Callout)]
_FROZEN_WHEN_CLOSED = [c for c in _COLUMNS if c != "outcome_note"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS callouts (
    id TEXT PRIMARY KEY,
    symbol TEXT NOT NULL,
    direction TEXT NOT NULL,
    setup TEXT NOT NULL,
    entry REAL NOT NULL,
    invalidation REAL NOT NULL,
    target REAL NOT NULL,
    size_pct REAL NOT NULL,
    thesis TEXT NOT NULL,
    analyst TEXT NOT NULL,
    published_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    closed_at TEXT,
    outcome_r REAL,
    outcome_note TEXT,
    exit_price REAL,
    channel_msg_id TEXT
);

CREATE INDEX IF NOT EXISTS idx_callouts_published ON callouts(published_at);
CREATE INDEX IF NOT EXISTS idx_callouts_status ON callouts(status);

CREATE TRIGGER IF NOT EXISTS callouts_no_delete
BEFORE DELETE ON callouts
BEGIN
    SELECT RAISE(ABORT, 'ledger is append-only');
END;
"""

_FROZEN_TRIGGER = (
    "CREATE TRIGGER IF NOT EXISTS callouts_frozen_when_closed "
    "BEFORE UPDATE ON callouts WHEN OLD.status = 'closed' AND ("
    + " OR ".join(f"NEW.{c} IS NOT OLD.{c}" for c in _FROZEN_WHEN_CLOSED)
    + ") BEGIN SELECT RAISE(ABORT, 'closed callout is frozen'); END;"
)


class LedgerImmutable(Exception):
    """Raised on any attempt to change a frozen field of a closed callout."""


def default_db_path() -> Path:
    return Path.home() / ".hermes" / "telegram-callout" / "ledger.db"


def _row_to_callout(row: sqlite3.Row) -> Callout:
    return Callout(**{c: row[c] for c in _COLUMNS})


class CalloutStore:
    """Thread-safe SQLite ledger of callouts."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        path = Path(db_path) if db_path is not None else default_db_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            try:
                self._conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.DatabaseError:
                pass
            self._conn.executescript(_SCHEMA)
            have = {r["name"] for r in self._conn.execute("PRAGMA table_info(callouts)")}
            if "exit_price" not in have:  # ledgers created before exit_price existed
                self._conn.execute("ALTER TABLE callouts ADD COLUMN exit_price REAL")
            self._conn.execute("DROP TRIGGER IF EXISTS callouts_frozen_when_closed")
            self._conn.execute(_FROZEN_TRIGGER)
            self._conn.commit()

    def close_db(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    def publish(self, callout: Callout) -> Callout:
        """Insert a new callout with status ``open``."""
        callout.status = "open"
        callout.closed_at = None
        callout.outcome_r = None
        callout.exit_price = None
        data = asdict(callout)
        with self._lock:
            self._conn.execute(
                f"INSERT INTO callouts ({', '.join(_COLUMNS)}) "
                f"VALUES ({', '.join(':' + c for c in _COLUMNS)})",
                data,
            )
            self._conn.commit()
        return callout

    def close(
        self,
        callout_id: str,
        outcome_r: float,
        outcome_note: Optional[str] = None,
        exit_price: Optional[float] = None,
    ) -> Callout:
        """Close an open callout with its outcome. A closed callout cannot be closed again."""
        with self._lock:
            current = self._fetch(callout_id)
            if current is None:
                raise KeyError(callout_id)
            if current.status == "closed":
                raise LedgerImmutable(f"callout {callout_id} is already closed")
            self._conn.execute(
                "UPDATE callouts SET status='closed', closed_at=?, outcome_r=?, outcome_note=?, exit_price=? WHERE id=?",
                (utc_now_iso(), float(outcome_r), outcome_note,
                 None if exit_price is None else float(exit_price), callout_id),
            )
            self._conn.commit()
            return self._fetch(callout_id)

    def set_channel_msg_id(self, callout_id: str, msg_id: str) -> Callout:
        return self.update(callout_id, channel_msg_id=str(msg_id))

    def update(self, callout_id: str, **changes: Any) -> Callout:
        """Change fields of a callout.

        On a closed row only ``outcome_note`` may change; anything else raises
        ``LedgerImmutable``. ``id`` can never change.
        """
        unknown = [k for k in changes if k not in _COLUMNS]
        if unknown:
            raise ValueError(f"unknown field: {unknown[0]}")
        if "id" in changes:
            raise LedgerImmutable("id is immutable")
        with self._lock:
            current = self._fetch(callout_id)
            if current is None:
                raise KeyError(callout_id)
            if current.status == "closed":
                frozen = [k for k in changes if k != "outcome_note"]
                if frozen:
                    raise LedgerImmutable(f"callout {callout_id} is closed; {frozen[0]} is frozen")
            if not changes:
                return current
            candidate = asdict(current)
            candidate.update(changes)
            Callout(**candidate)  # re-validate
            sets = ", ".join(f"{k}=:{k}" for k in changes)
            try:
                self._conn.execute(
                    f"UPDATE callouts SET {sets} WHERE id=:_id", {**changes, "_id": callout_id}
                )
                self._conn.commit()
            except sqlite3.IntegrityError as exc:
                raise LedgerImmutable(str(exc)) from exc
            return self._fetch(callout_id)

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    def _fetch(self, callout_id: str) -> Optional[Callout]:
        row = self._conn.execute("SELECT * FROM callouts WHERE id=?", (callout_id,)).fetchone()
        return _row_to_callout(row) if row else None

    def get(self, callout_id: str) -> Optional[Callout]:
        with self._lock:
            return self._fetch(callout_id)

    def _query(self, where: str = "", params: tuple = ()) -> List[Callout]:
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM callouts {where} ORDER BY published_at DESC, rowid DESC", params
            ).fetchall()
        return [_row_to_callout(r) for r in rows]

    def open_calls(self) -> List[Callout]:
        return self._query("WHERE status='open'")

    def all_calls(self) -> List[Callout]:
        """Every callout, newest first."""
        return self._query()

    def recap_window(self, since_iso: str, until_iso: str) -> List[Callout]:
        """Callouts published or closed inside [since_iso, until_iso], newest first."""
        return self._query(
            "WHERE (published_at >= ? AND published_at <= ?) OR (closed_at >= ? AND closed_at <= ?)",
            (since_iso, until_iso, since_iso, until_iso),
        )
