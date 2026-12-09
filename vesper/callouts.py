"""Arya's callout desk: compose, hold for approval, publish, record.

Flow: ``compose`` (model + grounding guard) -> ``propose`` (pending, nothing
posted) -> owner taps -> ``approve`` (post once, then write the ledger row).
Nothing here touches the order path; this is publishing, not trading.

Stdlib only plus vesper.persona and ledger. No env reads and no network at
import time. The transport is injected; the model caller is injected.
"""

from __future__ import annotations

import inspect
import json
import re
import sqlite3
import threading
import uuid
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Union

from ledger import Callout as LedgerCallout
from ledger import CalloutStore, render_recap
from ledger.store import default_db_path
from vesper.persona import (
    Callout as PersonaCallout,
    build_callout_prompt,
    collect_evidence_numbers,
    find_ungrounded_numbers,
    parse_callout,
    render_callout_text,
)

ModelCaller = Callable[..., Awaitable[Optional[str]]]


class UngroundedCallout(Exception):
    """The model wrote a number that is not in the evidence. Never repaired."""

    def __init__(self, tokens: List[str], raw: str) -> None:
        self.tokens = list(tokens)
        self.raw = raw
        super().__init__(f"ungrounded numbers in model output: {', '.join(self.tokens)}")


class PendingUnavailable(Exception):
    """The pending id is unknown, already approved, or already discarded."""


class LedgerWriteFailed(Exception):
    """The post went out but the ledger row could not be written."""

    def __init__(self, message_id: str, text: str, cause: Exception) -> None:
        self.message_id = message_id
        self.text = text
        super().__init__(f"posted as message {message_id} but ledger write failed: {cause}")


# size_pct and confidence are the two numbers the schema asks the model to
# choose (parse_callout range-checks both); they can never appear in evidence,
# so leaving them in would make the guard reject every real reply. Everything
# else, including every price and the thesis prose, is still checked.
_MODEL_CHOSEN = re.compile(r'"(?:size_pct|confidence)"\s*:\s*-?\d+(?:\.\d+)?')


def _guard_text(raw: str) -> str:
    return _MODEL_CHOSEN.sub('""', raw)


# ---------------------------------------------------------------- pending

_PENDING_SCHEMA = """
CREATE TABLE IF NOT EXISTS pending (
    id TEXT PRIMARY KEY,
    text TEXT NOT NULL,
    callout_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending',
    resolved_at TEXT
);
"""


class PendingStore:
    """Proposals awaiting the owner's tap. Separate table from the ledger.

    ``state`` is explicit: pending -> consumed (approved) or discarded.
    ``take`` claims a row with one conditional UPDATE, so a double tap loses.
    """

    def __init__(self, db_path: Union[str, Path]) -> None:
        if str(db_path) != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(_PENDING_SCHEMA)
            self._conn.commit()

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    @staticmethod
    def _row(r: sqlite3.Row) -> Dict[str, Any]:
        return {k: r[k] for k in r.keys()}

    def add(self, text: str, callout_json: str) -> str:
        pid = uuid.uuid4().hex[:12]
        with self._lock:
            self._conn.execute(
                "INSERT INTO pending (id, text, callout_json, created_at) VALUES (?,?,?,?)",
                (pid, text, callout_json, self._now()),
            )
            self._conn.commit()
        return pid

    def get(self, pid: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            r = self._conn.execute("SELECT * FROM pending WHERE id=?", (pid,)).fetchone()
        return self._row(r) if r else None

    def _claim(self, pid: str, new_state: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE pending SET state=?, resolved_at=? WHERE id=? AND state='pending'",
                (new_state, self._now(), pid),
            )
            self._conn.commit()
            if cur.rowcount != 1:
                return None
            r = self._conn.execute("SELECT * FROM pending WHERE id=?", (pid,)).fetchone()
        return self._row(r)

    def take(self, pid: str) -> Optional[Dict[str, Any]]:
        """Return the proposal and mark it consumed, atomically. None if not pending."""
        return self._claim(pid, "consumed")

    def discard(self, pid: str) -> bool:
        return self._claim(pid, "discarded") is not None

    def release(self, pid: str) -> None:
        """Put a consumed proposal back to pending (the post failed, nothing went out)."""
        with self._lock:
            self._conn.execute(
                "UPDATE pending SET state='pending', resolved_at=NULL WHERE id=? AND state='consumed'",
                (pid,),
            )
            self._conn.commit()

    def list_pending(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM pending WHERE state='pending' ORDER BY created_at, rowid"
            ).fetchall()
        return [self._row(r) for r in rows]

    def close_db(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass


# ------------------------------------------------------------------- desk


class CalloutDesk:
    """Compose, hold, publish and record Arya's calls."""

    def __init__(
        self,
        store: Union[CalloutStore, str, Path],
        transport: Any,
        model_caller: Optional[ModelCaller] = None,
        pending: Optional[PendingStore] = None,
    ) -> None:
        if isinstance(store, CalloutStore):
            self.store = store
            pending_path: Union[str, Path] = default_db_path().with_name("pending.db")
        else:
            self.store = CalloutStore(Path(store))
            pending_path = store  # same file, separate table
        self.pending = pending if pending is not None else PendingStore(pending_path)
        self.transport = transport
        self._model_caller = model_caller

    async def _call_model(self, messages: List[Dict[str, str]]) -> Optional[str]:
        caller = self._model_caller
        if caller is None:
            from vesper.llm import call_openrouter  # lazy: pulls httpx

            caller = call_openrouter
        return await caller(messages, json_mode=True, timeout_sec=30.0)

    async def compose(self, evidence: Dict[str, Any]) -> PersonaCallout:
        raw = await self._call_model(build_callout_prompt(evidence))
        if not raw:
            raise ValueError("model returned no text")
        # Guard on the raw text, before parsing and before any rendering.
        bad = find_ungrounded_numbers(_guard_text(raw), collect_evidence_numbers(evidence))
        if bad:
            raise UngroundedCallout(bad, raw)
        return parse_callout(raw)

    async def propose(self, callout: PersonaCallout) -> str:
        text = render_callout_text(callout)
        return self.pending.add(text, json.dumps(asdict(callout), sort_keys=True))

    async def _post(self, text: str) -> str:
        fn = getattr(self.transport, "post_to_channel", None) or self.transport.post
        res = fn(text)
        if inspect.isawaitable(res):
            res = await res
        return str(res)

    async def approve(self, pending_id: str) -> str:
        row = self.pending.take(pending_id)
        if row is None:
            raise PendingUnavailable(f"pending {pending_id!r} is not available to approve")
        text = row["text"]
        try:
            msg_id = await self._post(text)
        except BaseException:
            self.pending.release(pending_id)  # nothing went out; the owner can retry
            raise
        try:
            data = json.loads(row["callout_json"])
            self.store.publish(
                LedgerCallout(
                    symbol=data["symbol"],
                    direction=data["direction"],
                    setup=data["setup"],
                    entry=data["entry"],
                    invalidation=data["invalidation"],
                    target=data["target"],
                    size_pct=data["size_pct"],
                    thesis=data["thesis"],
                    channel_msg_id=msg_id,
                )
            )
        except Exception as exc:
            raise LedgerWriteFailed(msg_id, text, exc) from exc
        return text

    async def discard(self, pending_id: str) -> None:
        if not self.pending.discard(pending_id):
            raise PendingUnavailable(f"pending {pending_id!r} is not available to discard")

    async def recap(self, days: int) -> str:
        now = datetime.now(timezone.utc)
        since = (now - timedelta(days=days)).isoformat(timespec="seconds")
        until = now.isoformat(timespec="seconds")
        return render_recap(self.store.recap_window(since, until))
