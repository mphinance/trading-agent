"""Evidence source `crowd`: public AfterMath alt-data (attention, not conviction).

CONTEXT, NOT CONVICTION. Everything here describes who is talking about a
symbol, not whether the symbol is a good trade. Flagged channels historically
win 17.6% on scored option callouts (2,149 scored, 76% expired worthless), so
crowd attention is as likely pollution as signal. Do not wire any of this into
a signal, a score or a sizing rule. Arya may SEE it; it is never the REASON
for a call. The `note` field in the section says the same thing so the
reader of a prompt cannot miss it.

Three keyless public JSON endpoints, one attempt each, three independent
reports in one section:

* funnel-live    -> per-symbol `hot` (n_24h, chans, calls, puts, call_put_bias)
* sentiment      -> per-symbol `sentiment`, "24h" window only
* trader-signals -> per-symbol `traders`, newest first, capped at 5

Payloads run to hundreds of kilobytes. Each one is parsed and indexed down to
the requested symbols immediately; the raw payload never leaves its function.

Absence semantics differ from failure semantics. A symbol missing from a
payload that DID load is a real zero (`{"n_24h": 0}` / `{"n_posts": 0}`). An
endpoint that FAILED says nothing about any symbol, so its key is omitted for
every symbol and the endpoint name lands in the section's `missing` list.

`net_score` may be null upstream. Null means direction was not parseable from
the posts. It does NOT mean bearish and it does NOT mean zero. It passes
through as None and is never coerced.

Auth: keyless today. If `AH_API_KEY` is set it is sent as a Bearer token,
otherwise no Authorization header is sent. `AH_API_BASE` overrides the host.
"""

from __future__ import annotations

import json
import os
from typing import Any, Callable

from vesper import evidence as _ev
from vesper.evidence import SourceReport, _iso, _norm_symbols, _oldest, _parse_ts

DEFAULT_BASE = "https://ah.mphinance.com"
USER_AGENT = "vesper-evidence/1.0"
TIMEOUT_SECONDS = 15
MAX_BYTES = 8 * 1024 * 1024
MAX_TRADER_SIGNALS = 5

NOTE = ("Crowd is attention and pollution, not an entry signal. Flagged channels "
        "historically win 17.6% on scored option callouts (2,149 scored, 76% "
        "expired worthless).")

ENDPOINTS = {
    "funnel-live": "/api/funnel-live.json",
    "sentiment": "/api/sentiment.json",
    "trader-signals": "/api/trader-signals.json",
}

_SENTIMENT_KEYS = ("n_posts", "n_authors", "net_score", "confidence", "bull", "bear",
                   "calls_opened", "puts_opened", "call_put_ratio", "flags")
_SIGNAL_KEYS = ("date", "direction", "levels", "quote")

Fetch = Callable[[str], Any]


def http_get_json(url: str) -> Any:
    """One GET, 15s timeout, read capped at 8 MB. Raises on any failure."""
    import urllib.request  # stdlib, lazy

    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    key = os.environ.get("AH_API_KEY")
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
        raw = resp.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError(f"response exceeds {MAX_BYTES} bytes")
    return json.loads(raw.decode("utf-8"))


# ---------------------------------------------------------------- indexers

def _num(v: Any) -> Any:
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _index_hot(payload: Any, symbols: list[str]) -> tuple[dict[str, dict], str | None, str | None]:
    if not isinstance(payload, dict) or not isinstance(payload.get("hot_tickers"), list):
        raise ValueError("unexpected shape: no hot_tickers list")
    by_ticker = {str(r.get("ticker", "")).upper(): r for r in payload["hot_tickers"]
                 if isinstance(r, dict)}
    out: dict[str, dict] = {}
    for sym in symbols:
        row = by_ticker.get(sym)
        if row is None:
            out[sym] = {"n_24h": 0}  # nobody flagged is working it: a real zero
            continue
        hot = {k: row[k] for k in ("n_24h", "chans", "calls", "puts") if _num(row.get(k)) is not None}
        calls, puts = row.get("calls"), row.get("puts")
        if _num(calls) is not None and _num(puts) is not None:
            hot["call_put_bias"] = "calls" if calls > puts else "puts" if puts > calls else "even"
        out[sym] = hot
    disclaimer = payload.get("disclaimer")
    return out, (disclaimer if isinstance(disclaimer, str) else None), payload.get("generated_at")


def _index_sentiment(payload: Any, symbols: list[str]) -> tuple[dict[str, dict], Any]:
    windows = payload.get("windows") if isinstance(payload, dict) else None
    day = windows.get("24h") if isinstance(windows, dict) else None
    if not isinstance(day, dict):
        raise ValueError("unexpected shape: no windows['24h']")
    upper = {str(k).upper(): v for k, v in day.items()}
    out: dict[str, dict] = {}
    for sym in symbols:
        row = upper.get(sym)
        if not isinstance(row, dict):
            out[sym] = {"n_posts": 0}
            continue
        # net_score / call_put_ratio may be None; keep them as None, never 0.
        out[sym] = {k: row.get(k) for k in _SENTIMENT_KEYS if k in row}
    return out, payload.get("generated_at")


def _index_traders(payload: Any, symbols: list[str]) -> tuple[dict[str, list[dict]], Any]:
    traders = payload.get("traders") if isinstance(payload, dict) else None
    if not isinstance(traders, list):
        raise ValueError("unexpected shape: no traders list")
    out: dict[str, list[dict]] = {s: [] for s in symbols}
    for t in traders:
        if not isinstance(t, dict):
            continue
        for sig in t.get("signals") or []:
            if not isinstance(sig, dict):
                continue
            insts = {str(i).strip().upper() for i in (sig.get("instruments") or [])}
            for sym in symbols:
                if sym in insts:
                    entry = {"handle": t.get("handle")}
                    entry.update({k: sig.get(k) for k in _SIGNAL_KEYS})
                    out[sym].append(entry)
    for sym in symbols:
        out[sym].sort(key=lambda e: str(e.get("date") or ""), reverse=True)
        out[sym] = out[sym][:MAX_TRADER_SIGNALS]
    return out, payload.get("generated_at")


# ---------------------------------------------------------------- source

class CrowdSource:
    name = "crowd"

    def __init__(self, fetch: Fetch | None = None, base: str | None = None,
                 max_age_seconds: int = 900):
        self._fetch = fetch or http_get_json
        self._base = base
        # Same default as build_evidence. The source labels itself stale so a
        # direct fetch() caller cannot be handed old data marked fresh; the
        # builder then re-checks against its own max_age_seconds.
        self.max_age_seconds = max_age_seconds

    def _url(self, endpoint: str) -> str:
        base = self._base or os.environ.get("AH_API_BASE") or DEFAULT_BASE
        return base.rstrip("/") + ENDPOINTS[endpoint]

    def fetch(self, symbols: list[str]) -> tuple[dict, SourceReport]:
        syms = _norm_symbols(symbols)
        failures: list[str] = []
        missing: list[str] = []
        stamps: dict[str, Any] = {}  # endpoint -> its own generated_at
        hot: dict[str, dict] = {}
        sent: dict[str, dict] = {}
        trad: dict[str, list[dict]] = {}
        disclaimer: str | None = None

        def run(endpoint: str, indexer: Callable[[Any], None]) -> None:
            # Each endpoint is independent; one failure never touches the others.
            try:
                payload = self._fetch(self._url(endpoint))
                indexer(payload)  # index down before anything else sees the payload
            except Exception as exc:
                missing.append(endpoint)
                failures.append(f"{endpoint}: {type(exc).__name__}: {exc}")

        def do_hot(p: Any) -> None:
            nonlocal disclaimer
            idx, disc, ts = _index_hot(p, syms)
            hot.update(idx)
            disclaimer = disc
            stamps["funnel-live"] = ts

        def do_sent(p: Any) -> None:
            idx, ts = _index_sentiment(p, syms)
            sent.update(idx)
            stamps["sentiment"] = ts

        def do_trad(p: Any) -> None:
            idx, ts = _index_traders(p, syms)
            trad.update(idx)
            stamps["trader-signals"] = ts

        run("funnel-live", do_hot)
        run("sentiment", do_sent)
        run("trader-signals", do_trad)

        if len(missing) == len(ENDPOINTS):
            return {}, SourceReport(self.name, ok=False, detail="; ".join(failures))

        per_symbol: dict[str, dict] = {}
        for sym in syms:
            entry: dict[str, Any] = {}
            if "funnel-live" not in missing:
                entry["hot"] = hot[sym]
            if "sentiment" not in missing:
                entry["sentiment"] = sent[sym]
            if "trader-signals" not in missing:
                entry["traders"] = trad[sym]
            per_symbol[sym] = entry

        section: dict[str, Any] = {"note": NOTE, "symbols": per_symbol}
        if disclaimer:
            section["disclaimer"] = disclaimer  # verbatim, once
        if missing:
            section["missing"] = missing
        # Per-endpoint as_of, only for endpoints whose data is in this section,
        # so the reader can see WHICH leg is old. None = endpoint sent no
        # parseable generated_at (age unknown, not fresh).
        legs = {ep: (_iso(d) if (d := _parse_ts(ts)) else None) for ep, ts in stamps.items()}
        section["sources"] = legs
        # Section as_of is the OLDEST leg consumed: one nineteen-day-old
        # endpoint makes the whole section stale. That is the honest label.
        as_of = _oldest(list(legs.values()))
        now = _ev._now()
        old = [ep for ep, ts in legs.items()
               if ts and (now - _parse_ts(ts)).total_seconds() > self.max_age_seconds]
        if old:
            failures.append("stale: " + ", ".join(old))
        report = SourceReport(self.name, ok=True, as_of=as_of, stale=bool(old),
                              detail="; ".join(failures))
        return section, report
