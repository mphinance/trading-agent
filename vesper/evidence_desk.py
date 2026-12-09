"""Evidence source `desk`: what the desk says it filled, from the Discord channel.

CONTEXT, NOT CONVICTION. A fill on the desk tells Arya what was done, not why
it was right. It must never become the reason for a call.

TEXT ONLY. Broker fill screenshots get dropped in this channel, but nothing
here reads or describes images. Only the message `content` string is parsed.
If a fill exists only as a screenshot it is invisible to this source, by design.

Nothing is guessed: a side or price that is not written in the text is left
out of the fill, and a message that yields no symbol is skipped.

`DISCORD_BOT_TOKEN` is read lazily at call time, never at import, and never
logged or put in an error string.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Awaitable, Callable

from vesper.evidence import SourceReport, _oldest

CHANNEL_ID = "1534305662899720462"  # callouts channel in guild 1523084544440271068
TOKEN_ENV = "DISCORD_BOT_TOKEN"
API = "https://discord.com/api/v10"
USER_AGENT = "vesper-evidence/1.0"
RAW_MAX = 200
NOTE = ("Real fills from the desk. Attribution is what was typed in the channel, "
        "not a verified broker record.")

_CASHTAG = re.compile(r"\$([A-Za-z]{1,5})\b")
_UPPER = re.compile(r"\b[A-Z]{1,5}\b")
_STOP = {
    "A", "I", "AT", "TO", "IN", "ON", "OF", "OR", "AND", "THE", "FOR", "BUY", "SELL",
    "CALL", "PUT", "CALLS", "PUTS", "LONG", "SHORT", "FILL", "FILLS", "DTE", "EOD",
    "EOW", "ITM", "OTM", "ATM", "IV", "PM", "AM", "UTC", "ET", "PT", "TP", "SL",
    "NEW", "ALL", "OUT", "LOL", "OK", "NO", "YES", "IS", "IT", "MY", "ME", "WE",
}
_STRIKE_CP = re.compile(r"\b\d+(?:\.\d+)?\s*([cCpP])\b")
_SIDE_WORDS = re.compile(r"\b(calls?|puts?|long|short|buy|bought|sell|sold)\b", re.I)
_SIDE_MAP = {"call": "call", "calls": "call", "put": "put", "puts": "put", "long": "long",
             "short": "short", "buy": "buy", "bought": "buy", "sell": "sell", "sold": "sell"}
_PRICE_AT = re.compile(r"(?:@|\bat\b)\s*\$?\s*(\d+(?:\.\d+)?)", re.I)
_PRICE_DOLLAR = re.compile(r"\$(\d+\.\d+)")
_NOISE = re.compile(r"https?://\S+|<[@#!&][^>]*>|<a?:\w+:\d+>")

Fetcher = Callable[[int], Awaitable[list]]


async def fetch_recent(limit: int = 50) -> list[dict]:
    """Newest-first messages from the desk channel, trimmed to four fields."""
    token = os.environ.get(TOKEN_ENV)
    if not token:
        raise RuntimeError(f"{TOKEN_ENV} not set")

    def _get() -> list:
        import urllib.request  # stdlib, lazy
        req = urllib.request.Request(
            f"{API}/channels/{CHANNEL_ID}/messages?limit={int(limit)}",
            headers={"Authorization": f"Bot {token}", "User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read(8 * 1024 * 1024).decode("utf-8"))

    raw = await asyncio.to_thread(_get)
    return [{"id": m.get("id"), "timestamp": m.get("timestamp"), "content": m.get("content", ""),
             "author": {"username": (m.get("author") or {}).get("username")}}
            for m in raw if isinstance(m, dict)]


def parse_fills(messages: list[dict]) -> list[dict]:
    fills: list[dict] = []
    for m in messages or []:
        text = m.get("content") if isinstance(m, dict) else None
        if not isinstance(text, str) or not text.strip():
            continue
        clean = _NOISE.sub(" ", text)

        tag = _CASHTAG.search(clean)
        symbol = tag.group(1).upper() if tag else next(
            (t for t in _UPPER.findall(clean) if t not in _STOP), None)
        if not symbol:
            continue

        fill: dict[str, Any] = {"symbol": symbol}
        cp = _STRIKE_CP.search(clean)
        word = _SIDE_WORDS.search(clean)
        if cp:
            fill["side"] = "call" if cp.group(1).lower() == "c" else "put"
        elif word:
            fill["side"] = _SIDE_MAP[word.group(1).lower()]
        px = _PRICE_AT.search(clean) or _PRICE_DOLLAR.search(clean)
        if px:
            fill["price"] = float(px.group(1))
        fill["raw"] = text[:RAW_MAX]
        fills.append(fill)
    return fills


class DeskSource:
    name = "desk"

    def __init__(self, fetcher: Fetcher | None = None, limit: int = 50):
        self._fetcher = fetcher or fetch_recent
        self._limit = limit

    def fetch(self, symbols: list[str]) -> tuple[dict, SourceReport]:
        if not os.environ.get(TOKEN_ENV):
            return {}, SourceReport(self.name, ok=False, detail=f"{TOKEN_ENV} not set")
        # Own thread so asyncio.run works even if the caller already has a loop.
        with ThreadPoolExecutor(max_workers=1) as pool:
            msgs = pool.submit(lambda: asyncio.run(self._fetcher(self._limit))).result()
        fills = parse_fills(msgs)
        section = {"window": f"last {len(msgs)} messages", "fills": fills, "note": NOTE}
        # as_of is the newest message: stale means the desk has been quiet.
        newest = max((m.get("timestamp") for m in msgs if m.get("timestamp")), default=None)
        return section, SourceReport(self.name, ok=True, as_of=_oldest([newest]) if newest else None)
