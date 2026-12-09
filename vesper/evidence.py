"""Evidence engine: one call that gathers real market data for a callout.

`build_evidence(symbols)` runs every Source, tags each with provenance, and
returns an EvidenceBundle whose `to_dict()` goes straight into
`vesper.persona.build_callout_prompt`.

NO PLACEHOLDER VALUES, EVER. `vesper/morning.py` carries constants such as
`FALLBACK_SPY_SPOT` (a hard-coded SPY price) that substitute a plausible number when a live
read fails. That is the exact sin this module exists to end: a call built on an
invented level reads as professional and is wrong. If a source did not return a
number, the number is absent from the bundle and the section lands in
`missing`. Do not add a default, a "typical" value or a remembered last price
here. Stale-and-labelled beats absent; absent beats invented.

Import rules: the dataclasses, the Source protocol and the builder use the
standard library only. Every core module (requests / httpx / pandas behind
them) is imported lazily inside a Source's fetch(), so this file imports and is
testable on a box with none of those installed.

Sources are pure: no printing, no sleeping, one attempt per call. The builder
catches every exception per source so one dead source cannot take the bundle
down.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterator, Protocol, runtime_checkable

# Top-level keys a TickerTrace payload may carry its own timestamp under.
_TS_KEYS = ("as_of", "asOf", "updated_at", "updatedAt", "generated_at",
            "generatedAt", "last_updated", "lastUpdated", "date")
_LIST_CAP = 10  # cap list length when embedding upstream payloads in a prompt


# ---------------------------------------------------------------- shapes

@dataclass
class SourceReport:
    name: str
    ok: bool
    as_of: str | None = None  # UTC ISO-8601
    detail: str = ""          # failure reason when not ok, empty otherwise
    stale: bool = False


@dataclass
class EvidenceBundle:
    symbols: list[str]
    built_at: str
    sections: dict[str, Any] = field(default_factory=dict)
    sources: list[SourceReport] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    stale: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return _json_safe({
            "symbols": self.symbols,
            "built_at": self.built_at,
            "sections": self.sections,
            "missing": self.missing,
            "stale": self.stale,
        })


@runtime_checkable
class Source(Protocol):
    """A section producer. `name` doubles as the section name."""

    name: str

    def fetch(self, symbols: list[str]) -> tuple[dict, SourceReport]: ...


# ---------------------------------------------------------------- helpers

def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_ts(value: Any) -> datetime | None:
    """ISO-8601 string or epoch seconds/millis -> aware UTC datetime, else None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, (int, float)):
            v = float(value)
            if v > 1e11:  # epoch millis
                v /= 1000.0
            return datetime.fromtimestamp(v, tz=timezone.utc)
        s = str(value).strip()
        if not s:
            return None
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


def _oldest(values: list[Any]) -> str | None:
    """Oldest parseable timestamp among values, as UTC ISO; None if none parse."""
    parsed = [d for d in (_parse_ts(v) for v in values) if d]
    return _iso(min(parsed)) if parsed else None


def _payload_ts(payload: Any) -> Any:
    if isinstance(payload, dict):
        for k in _TS_KEYS:
            if payload.get(k) is not None:
                return payload[k]
    return None


def _unavailable(payload: Any) -> str | None:
    """TickerTrace returns an {"available": False, "error": ...} envelope, not an
    exception, when it cannot be reached. Treat that as a failure, not data."""
    if not isinstance(payload, dict) or not payload:
        return "empty payload"
    if payload.get("available") is False or (payload.get("error") and len(payload) <= 2):
        return str(payload.get("error") or "unavailable")
    return None


def _cap_lists(obj: Any, depth: int = 0) -> Any:
    """Trim long lists so a payload stays prompt-sized. Values are untouched."""
    if depth > 6:
        return obj
    if isinstance(obj, list):
        return [_cap_lists(x, depth + 1) for x in obj[:_LIST_CAP]]
    if isinstance(obj, dict):
        return {k: _cap_lists(v, depth + 1) for k, v in obj.items()}
    return obj


def _rows(obj: Any, depth: int = 0) -> Iterator[dict]:
    """Every dict that sits inside a list somewhere in the payload."""
    if depth > 4:
        return
    if isinstance(obj, dict):
        for v in obj.values():
            yield from _rows(v, depth + 1)
    elif isinstance(obj, list):
        for x in obj:
            if isinstance(x, dict):
                yield x
            yield from _rows(x, depth + 1)


def _mentions(row: dict, symbol: str) -> bool:
    for v in row.values():
        if isinstance(v, str) and v.strip().upper() == symbol:
            return True
        if isinstance(v, list) and any(isinstance(i, str) and i.strip().upper() == symbol for i in v):
            return True
    return False


def _json_safe(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_json_safe(v) for v in obj]
    if isinstance(obj, datetime):
        return _iso(obj)
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if obj is None or isinstance(obj, (str, int, bool)):
        return obj
    if hasattr(obj, "__dataclass_fields__"):
        from dataclasses import asdict
        return _json_safe(asdict(obj))
    return str(obj)


def _norm_symbols(symbols: list[str]) -> list[str]:
    out: list[str] = []
    for s in symbols or []:
        s = str(s).strip().upper()
        if s and s not in out:
            out.append(s)
    return out


# ---------------------------------------------------------------- sources

class LevelsSource:
    """Dealer-gamma levels per symbol (TDPro levels()) plus market health once."""

    name = "levels"

    def fetch(self, symbols: list[str]) -> tuple[dict, SourceReport]:
        from core import td  # lazy: pulls in requests

        client = td.TDPro()
        if not client.configured:
            raise RuntimeError("TD_API_KEY not set")

        per_symbol: dict[str, dict] = {}
        failures: list[str] = []
        stamps: list[Any] = []
        for sym in symbols:
            data = client.levels(sym)
            if not isinstance(data, dict) or data.get("error"):
                failures.append(f"{sym}: {(data or {}).get('error', 'no data') if isinstance(data, dict) else 'no data'}")
                continue
            entry: dict[str, Any] = {}
            # Values pass through exactly as returned; a None stays absent.
            for key, src in (("spot", "spot"), ("gamma_flip", "flip"), ("regime", "regime"),
                             ("flip_split", "flip_split")):
                if data.get(src) is not None:
                    entry[key] = data[src]
            walls = [w for w in (data.get("walls") or []) if w.get("net_gex") is not None]
            walls.sort(key=lambda w: abs(w["net_gex"]), reverse=True)
            if walls:
                entry["walls"] = [{k: w[k] for k in ("strike", "net_gex", "side") if k in w}
                                  for w in walls[:3]]
            if entry:
                per_symbol[sym] = entry
                stamps.append(data.get("as_of"))

        section: dict[str, Any] = {}
        if per_symbol:
            section["symbols"] = per_symbol
        try:
            health = client.get_market_health()
            if isinstance(health, dict) and health:
                section["market_health"] = health
        except Exception as exc:  # partial failure is not fatal
            failures.append(f"market_health: {exc}")

        report = SourceReport(self.name, ok=bool(section), as_of=_oldest(stamps),
                              detail="; ".join(failures))
        return section, report


class FlowSource:
    """TickerTrace briefing plus per-symbol stock activity (institutional flow fallback)."""

    name = "flow"

    def fetch(self, symbols: list[str]) -> tuple[dict, SourceReport]:
        from core import tickertrace as tt  # lazy: pulls in httpx

        section: dict[str, Any] = {}
        failures: list[str] = []
        stamps: list[Any] = []

        brief = tt.get_briefing()
        err = _unavailable(brief)
        if err:
            failures.append(f"briefing: {err}")
        else:
            section["briefing"] = _cap_lists(brief)
            stamps.append(_payload_ts(brief))

        activity: dict[str, Any] = {}
        for sym in symbols:
            act = tt.get_stock_activity(sym)
            err = _unavailable(act)
            if err:
                failures.append(f"{sym}: {err}")
                continue
            activity[sym] = _cap_lists(act)
            stamps.append(_payload_ts(act))
        if activity:
            section["symbols"] = activity
        elif symbols:
            # No per-ticker activity at all: fall back to the market-wide table.
            inst = tt.get_institutional_flow()
            err = _unavailable(inst)
            if err:
                failures.append(f"institutional_flow: {err}")
            else:
                section["institutional_flow"] = _cap_lists(inst)
                stamps.append(_payload_ts(inst))

        report = SourceReport(self.name, ok=bool(section), as_of=_oldest(stamps),
                              detail="; ".join(failures))
        return section, report


class SectorSource:
    """The symbol's sector row and any divergence naming a requested symbol."""

    name = "sector"

    def fetch(self, symbols: list[str]) -> tuple[dict, SourceReport]:
        from core import tickertrace as tt  # lazy: pulls in httpx

        failures: list[str] = []
        stamps: list[Any] = []
        sectors = tt.get_sector_flow()
        divs = tt.get_divergences()
        s_err, d_err = _unavailable(sectors), _unavailable(divs)
        if s_err:
            failures.append(f"sector_flow: {s_err}")
        if d_err:
            failures.append(f"divergences: {d_err}")
        sector_rows = list(_rows(sectors)) if not s_err else []
        div_rows = list(_rows(divs)) if not d_err else []
        if not s_err:
            stamps.append(_payload_ts(sectors))
        if not d_err:
            stamps.append(_payload_ts(divs))

        per_symbol: dict[str, dict] = {}
        for sym in symbols:
            entry: dict[str, Any] = {}
            # Sector row: a row that names the symbol, else the row whose name
            # matches the sector TickerTrace reports for that symbol.
            row = next((r for r in sector_rows if _mentions(r, sym)), None)
            if row is None and sector_rows:
                act = tt.get_stock_activity(sym)
                sector_name = act.get("sector") if isinstance(act, dict) else None
                if isinstance(sector_name, str) and sector_name.strip():
                    low = sector_name.strip().lower()
                    row = next((r for r in sector_rows if any(
                        isinstance(r.get(k), str) and r[k].strip().lower() == low
                        for k in ("sector", "name", "category"))), None)
            if row is not None:
                entry["sector"] = _cap_lists(row)
            hits = [_cap_lists(r) for r in div_rows if _mentions(r, sym)]
            if hits:
                entry["divergences"] = hits[:_LIST_CAP]
            if entry:
                per_symbol[sym] = entry

        section = {"symbols": per_symbol} if per_symbol else {}
        report = SourceReport(self.name, ok=not (s_err and d_err), as_of=_oldest(stamps),
                              detail="; ".join(failures))
        return section, report


class MacroSource:
    """Cross-asset macro regime (core/macro_regime.py; async, needs pandas + yfinance)."""

    name = "macro"

    def fetch(self, symbols: list[str]) -> tuple[dict, SourceReport]:
        import asyncio
        from concurrent.futures import ThreadPoolExecutor

        from core import macro_regime  # lazy: pulls in pandas / yfinance

        # Own thread so asyncio.run works even if the caller already has a loop.
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(lambda: asyncio.run(macro_regime.detect_macro_regime())).result()
        if getattr(result, "status", None) != "success" or not result.data:
            return {}, SourceReport(self.name, ok=False,
                                    detail=str(getattr(result, "error", None) or "no data"))
        # The detector reports no timestamp, so as_of stays None (unknown),
        # never fabricated as "now".
        return dict(result.data), SourceReport(self.name, ok=True)


def default_sources() -> list[Source]:
    # Crowd and desk are context, not conviction (see their modules).
    from vesper.evidence_crowd import CrowdSource
    from vesper.evidence_desk import DeskSource
    return [LevelsSource(), FlowSource(), SectorSource(), MacroSource(),
            CrowdSource(), DeskSource()]


# ---------------------------------------------------------------- builder

def build_evidence(symbols: list[str], *, max_age_seconds: int = 900,
                   sources: list[Source] | None = None) -> EvidenceBundle:
    syms = _norm_symbols(symbols)
    now = _now()
    bundle = EvidenceBundle(symbols=syms, built_at=_iso(now))

    for src in (sources if sources is not None else default_sources()):
        name = getattr(src, "name", type(src).__name__)
        try:
            data, report = src.fetch(syms)
        except Exception as exc:  # one dead source must never take the bundle down
            detail = f"{type(exc).__name__}: {exc}"
            bundle.sources.append(SourceReport(name, ok=False, detail=detail))
            bundle.missing.append(name)
            continue

        ts = _parse_ts(report.as_of)
        if ts is not None and (now - ts).total_seconds() > max_age_seconds:
            report.stale = True
        bundle.sources.append(report)

        if not data:
            bundle.missing.append(name)
            continue
        bundle.sections[name] = data
        if report.stale:
            bundle.stale.append(name)
    return bundle


def evidence_summary(bundle: EvidenceBundle) -> str:
    present = list(bundle.sections)
    lines = [
        f"Evidence for: {', '.join(bundle.symbols) or '(no symbols)'} (built {bundle.built_at})",
        f"Sections present ({len(present)}): {', '.join(present) or 'none'}",
        f"Sections missing ({len(bundle.missing)}): {', '.join(bundle.missing) or 'none'}",
        f"Sources stale ({len(bundle.stale)}): {', '.join(bundle.stale) or 'none'}",
    ]
    for r in bundle.sources:
        if not r.ok and r.detail:
            lines.append(f"  {r.name}: {r.detail}")
    return "\n".join(lines)


# ---------------------------------------------------------------- CLI

def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m vesper.evidence",
                                description="Build an evidence bundle for symbols.")
    p.add_argument("symbols", nargs="*", help="e.g. SPY QQQ")
    p.add_argument("--json", action="store_true", help="print bundle.to_dict() as JSON")
    p.add_argument("--section", help="print one section only (as JSON)")
    args = p.parse_args(argv)

    bundle = build_evidence(args.symbols)
    if args.section:
        print(json.dumps(bundle.to_dict()["sections"].get(args.section), indent=2))
    elif args.json:
        print(json.dumps(bundle.to_dict(), indent=2))
    else:
        print(evidence_summary(bundle))
    return 0


if __name__ == "__main__":
    sys.exit(main())
