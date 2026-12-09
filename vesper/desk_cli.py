"""JSON command surface for Arya's callout desk.

A separate process (the Hermes plugin, another repo) drives the desk through
this module instead of importing it:

    python -m vesper.desk_cli publish --symbols SPY,QQQ --limit 1 --json

``publish`` is the default path: Arya posts autonomously. Compose, guard,
post, write the ledger row, one command, no human tap and no pending row.
The manual path below (compose -> approve / discard) is kept for when the
owner wants to look first:

    python -m vesper.desk_cli compose --symbols SPY,QQQ --json
    python -m vesper.desk_cli approve --pending <id> --json
    python -m vesper.desk_cli discard --pending <id> --json
    python -m vesper.desk_cli recap --days 7 --json
    python -m vesper.desk_cli status --json

Every command prints exactly ONE JSON object on stdout and exits 0 for a
handled outcome, refusals included. Anything else that would have reached
stdout while a command runs is redirected to stderr, so a stray print in a
dependency cannot corrupt the contract. An unhandled crash still prints one
JSON object (error "crashed") and exits 1.

This is publishing, not trading: nothing here reaches the order path. No
token and no env value is ever printed; exception text is scrubbed before it
lands in a ``detail`` field.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import re
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger("vesper.desk_cli")

# Sections that count as real evidence. Sector and macro alone are backdrop,
# not a reason to make a call.
EVIDENCE_KEYS = ("levels", "flow", "crowd", "desk")
DETAIL_CAP = 300

# Test seams. Tests patch these; production leaves them None / default.
_model_caller: Any = None      # async callable matching call_openrouter
_evidence_sources: Any = None  # list of evidence Source objects
_transport_factory: Any = None  # zero-arg callable returning a transport


# ------------------------------------------------------------------ helpers

_SECRET_PATTERNS = (
    re.compile(r"bot\d+:[A-Za-z0-9_-]+"),          # Telegram bot token in a URL
    re.compile(r"\b\d{6,}:[A-Za-z0-9_-]{20,}"),     # bare Telegram bot token
    re.compile(r"sk-[A-Za-z0-9_-]{8,}"),            # OpenRouter / Anthropic keys
    re.compile(r"td_live_[A-Za-z0-9_-]+"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._-]+"),
)


def _scrub(text: str) -> str:
    out = str(text)
    for pat in _SECRET_PATTERNS:
        out = pat.sub("[redacted]", out)
    return out[:DETAIL_CAP]


def _parse_symbols(raw: Optional[str]) -> List[str]:
    if not raw:
        return []
    return [s.strip().upper() for s in raw.split(",") if s.strip()]


def _db_path(arg: Optional[str]) -> Path:
    if arg:
        return Path(arg)
    from ledger.store import default_db_path

    return default_db_path()


def _transport() -> Any:
    """The real channel transport, built only by ``approve``.

    Imported lazily: ``vesper.bot`` pulls httpx at package import, and the
    read-only commands must keep working on a box without it.
    """
    if _transport_factory is not None:
        return _transport_factory()
    from vesper.bot.callout_channel import CalloutChannel

    return CalloutChannel()


# Mirrors CalloutChannel.configured without importing vesper.bot (see _transport).
CHANNEL_ENV = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CALLOUT_CHANNEL_ID", "TELEGRAM_CHAT_ID")


def _channel_configured() -> bool:
    return all(_env_set(n) for n in CHANNEL_ENV)


def _env_set(name: str) -> bool:
    # Same reading rule as callout_channel._env: an example placeholder is unset.
    v = os.getenv(name, "").strip()
    return bool(v) and not v.startswith("your_")


class _RecordingTransport:
    """Wraps the real transport so the CLI learns the posted message id.

    ``CalloutDesk.approve`` returns the posted text, not the message id, and
    the contract needs both. Wrapping keeps callouts.py untouched.
    """

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.message_id: Optional[str] = None

    async def post_to_channel(self, text: str) -> str:
        fn = getattr(self._inner, "post_to_channel", None) or self._inner.post
        res = fn(text)
        if asyncio.iscoroutine(res) or hasattr(res, "__await__"):
            res = await res
        self.message_id = str(res)
        return self.message_id


_OPEN_DESKS: List[Any] = []


def _desk(db: Path, transport: Any) -> Any:
    from vesper.callouts import CalloutDesk

    desk = CalloutDesk(db, transport, model_caller=_model_caller)
    _OPEN_DESKS.append(desk)
    return desk


def _close_desks() -> None:
    while _OPEN_DESKS:
        desk = _OPEN_DESKS.pop()
        for handle in (desk.pending, desk.store):
            try:
                handle.close_db()
            except Exception:
                pass


# ----------------------------------------------------------------- commands

def cmd_compose(args: argparse.Namespace) -> Dict[str, Any]:
    from vesper.callouts import UngroundedCallout
    from vesper.evidence import build_evidence
    from vesper.persona import render_callout_text

    symbols = _parse_symbols(args.symbols) or _parse_symbols(os.getenv("ARYA_SYMBOLS", ""))
    if not symbols:
        return {"ok": False, "error": "no_signal",
                "detail": "No symbols given; pass --symbols or set ARYA_SYMBOLS.",
                "tokens": []}

    if _evidence_sources is not None:
        bundle = build_evidence(symbols, sources=_evidence_sources)
    else:
        bundle = build_evidence(symbols)

    # A call built on nothing is worse than no call. This is the gate.
    present = [k for k in EVIDENCE_KEYS if k in bundle.sections]
    if not present:
        return {"ok": False, "error": "thin_evidence",
                "detail": ("No usable evidence for " + ", ".join(symbols)
                           + "; missing " + ", ".join(EVIDENCE_KEYS) + "."),
                "tokens": [], "missing": list(EVIDENCE_KEYS)}

    desk = _desk(_db_path(args.db), None)
    try:
        callout = asyncio.run(desk.compose(bundle.to_dict()))
    except UngroundedCallout as exc:
        return {"ok": False, "error": "ungrounded",
                "detail": "The model wrote numbers that are not in the evidence.",
                "tokens": list(exc.tokens)}
    except Exception as exc:
        return {"ok": False, "error": "model_failed",
                "detail": _scrub(f"{type(exc).__name__}: {exc}"), "tokens": []}

    text = render_callout_text(callout)
    pending_id = None if args.dry_run else asyncio.run(desk.propose(callout))
    return {"ok": True, "pending_id": pending_id, "symbol": callout.symbol,
            "text": text, "callout": asdict(callout)}


def cmd_approve(args: argparse.Namespace) -> Dict[str, Any]:
    from vesper.callouts import LedgerWriteFailed, PendingUnavailable

    desk = _desk(_db_path(args.db), None)
    row = desk.pending.get(args.pending)
    if row is None or row.get("state") != "pending":
        return {"ok": False, "error": "pending_gone",
                "detail": f"Pending {args.pending} is unknown, already posted or discarded."}

    # Checked before anything is claimed, so a missing token never touches the row.
    for name in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CALLOUT_CHANNEL_ID"):
        if not _env_set(name):
            return {"ok": False, "error": "not_configured", "detail": f"{name} is not set."}

    rec = _RecordingTransport(_transport())
    desk.transport = rec
    try:
        text = asyncio.run(desk.approve(args.pending))
    except PendingUnavailable:
        return {"ok": False, "error": "pending_gone",
                "detail": f"Pending {args.pending} is unknown, already posted or discarded."}
    except LedgerWriteFailed as exc:
        # A posted call with no ledger row is the single worst state this
        # system can reach: the public saw a call that the scorecard will
        # never grade. Return the message id and text so the caller can tell
        # a human it went out and get the row written by hand.
        return {"ok": False, "error": "post_failed",
                "detail": _scrub("Posted to the channel but the ledger row was not written: "
                                 + str(exc.__cause__ or exc)),
                "message_id": exc.message_id, "text": exc.text}
    except Exception as exc:
        if type(exc).__name__ == "CalloutChannelNotConfigured":
            # The message names the variable, never its value. Matched by name
            # so this module never imports vesper.bot just to catch it.
            return {"ok": False, "error": "not_configured", "detail": _scrub(str(exc)) + "."}
        # The post itself failed; desk.approve released the pending row, so
        # nothing went out and the owner can retry. Type name only: transport
        # errors can carry the bot URL, which embeds the token.
        return {"ok": False, "error": "post_failed",
                "detail": f"Post to the channel failed ({type(exc).__name__}); nothing went out."}

    return {"ok": True, "message_id": rec.message_id, "text": text}


def _build_bundle(symbols: List[str]) -> Any:
    from vesper.evidence import build_evidence

    if _evidence_sources is not None:
        return build_evidence(symbols, sources=_evidence_sources)
    return build_evidence(symbols)


async def _publish_one(desk: Any, rec: _RecordingTransport, symbol: str) -> Dict[str, Any]:
    """Compose, guard, post and record ONE symbol.

    Returns {"kind": "posted"|"skipped"|"failed", ...}. Never raises for a
    handled outcome, so one bad symbol cannot abort the batch. Deliberately
    does not go through ``propose``/``approve``: those create a pending row,
    and the autonomous path must never leave one behind.
    """
    from ledger import Callout as LedgerCallout
    from vesper.callouts import UngroundedCallout
    from vesper.persona import render_callout_text

    bundle = _build_bundle([symbol])
    # A call built on nothing is worse than no call. Same gate as compose.
    if not any(k in bundle.sections for k in EVIDENCE_KEYS):
        return {"kind": "skipped", "symbol": symbol, "reason": "thin_evidence",
                "detail": "No levels, flow, crowd or desk evidence."}

    try:
        callout = await desk.compose(bundle.to_dict())
    except UngroundedCallout as exc:
        return {"kind": "skipped", "symbol": symbol, "reason": "ungrounded",
                "detail": "The model wrote numbers that are not in the evidence.",
                "tokens": list(exc.tokens)}
    except Exception as exc:
        return {"kind": "skipped", "symbol": symbol, "reason": "model_failed",
                "detail": _scrub(f"{type(exc).__name__}: {exc}")}

    text = render_callout_text(callout)
    rec.message_id = None
    try:
        msg_id = await rec.post_to_channel(text)
    except Exception as exc:
        # Nothing went out. Type name only: transport errors can carry the
        # bot URL, which embeds the token.
        return {"kind": "failed", "symbol": symbol, "error": "post_error",
                "detail": f"Post to the channel failed ({type(exc).__name__}); nothing went out."}

    try:
        desk.store.publish(
            LedgerCallout(
                symbol=callout.symbol,
                direction=callout.direction,
                setup=callout.setup,
                entry=callout.entry,
                invalidation=callout.invalidation,
                target=callout.target,
                size_pct=callout.size_pct,
                thesis=callout.thesis,
                channel_msg_id=msg_id,
            )
        )
    except Exception as exc:
        # A posted call with no ledger row is the single worst state this
        # system can reach: the public saw a call the scorecard will never
        # grade. Surface it with the message id so a human can fix the row.
        return {"kind": "failed", "symbol": symbol, "error": "post_failed",
                "detail": _scrub("Posted to the channel but the ledger row was not written: "
                                 f"{type(exc).__name__}: {exc}"),
                "message_id": msg_id, "text": text}

    return {"kind": "posted", "symbol": callout.symbol, "message_id": msg_id,
            "text": text, "callout": asdict(callout)}


def cmd_publish(args: argparse.Namespace) -> Dict[str, Any]:
    symbols = _parse_symbols(args.symbols) or _parse_symbols(os.getenv("ARYA_SYMBOLS", ""))
    if not symbols:
        return {"ok": False, "error": "no_signal",
                "detail": "No symbols given; pass --symbols or set ARYA_SYMBOLS."}
    limit = max(1, int(args.limit))

    # Refuse before spending a model call if the channel cannot be posted to.
    for name in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CALLOUT_CHANNEL_ID"):
        if not _env_set(name):
            return {"ok": False, "error": "not_configured", "detail": f"{name} is not set."}

    rec = _RecordingTransport(_transport())
    desk = _desk(_db_path(args.db), rec)

    posted: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    failed: List[Dict[str, Any]] = []

    async def run() -> None:
        went_out = 0
        for sym in symbols:
            if went_out >= limit:
                break
            res = await _publish_one(desk, rec, sym)
            kind = res.pop("kind")
            if kind == "posted":
                posted.append(res)
                went_out += 1
            elif kind == "skipped":
                skipped.append(res)
            else:
                failed.append(res)
                # A post_failed DID go out publicly, so it counts toward the
                # limit; a post_error did not.
                if res.get("message_id"):
                    went_out += 1

    asyncio.run(run())

    published_anything = bool(posted) or any(f.get("message_id") for f in failed)
    if not published_anything:
        return {"ok": False, "error": "nothing_publishable",
                "detail": f"None of {', '.join(symbols)} produced a publishable call.",
                "skipped": skipped, "failed": failed}
    out: Dict[str, Any] = {"ok": True, "posted": posted, "skipped": skipped}
    if failed:
        out["failed"] = failed
    return out


def cmd_discard(args: argparse.Namespace) -> Dict[str, Any]:
    from vesper.callouts import PendingUnavailable

    desk = _desk(_db_path(args.db), None)
    try:
        asyncio.run(desk.discard(args.pending))
    except PendingUnavailable:
        return {"ok": False, "error": "pending_gone",
                "detail": f"Pending {args.pending} is unknown, already posted or discarded."}
    return {"ok": True, "discarded": args.pending}


def cmd_recap(args: argparse.Namespace) -> Dict[str, Any]:
    desk = _desk(_db_path(args.db), None)
    return {"ok": True, "text": asyncio.run(desk.recap(int(args.days)))}


def _evidence_status() -> Dict[str, List[str]]:
    symbols = _parse_symbols(os.getenv("ARYA_SYMBOLS", ""))
    if not symbols:
        # Nothing to fetch for; report every section as missing without
        # touching the network.
        return {"sections": [], "missing": list(EVIDENCE_KEYS)}
    from vesper.evidence import build_evidence

    if _evidence_sources is not None:
        bundle = build_evidence(symbols, sources=_evidence_sources)
    else:
        bundle = build_evidence(symbols)
    return {"sections": list(bundle.sections), "missing": list(bundle.missing)}


def cmd_status(args: argparse.Namespace) -> Dict[str, Any]:
    desk = _desk(_db_path(args.db), None)
    return {
        "ok": True,
        "open": len(desk.store.open_calls()),
        "pending": len(desk.pending.list_pending()),
        "channel_configured": _channel_configured(),
        "evidence": _evidence_status(),
    }


# --------------------------------------------------------------------- main

def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m vesper.desk_cli",
                                description="JSON command surface for the callout desk.")
    p.add_argument("--json", action="store_true", help="accepted for clarity; output is always JSON")
    sub = p.add_subparsers(dest="command", required=True)

    def add(name: str) -> argparse.ArgumentParser:
        sp = sub.add_parser(name)
        sp.add_argument("--db", default=None, help="ledger path (default: ledger.default_db_path())")
        sp.add_argument("--json", action="store_true", help="accepted; output is always JSON")
        return sp

    pub = add("publish")
    pub.add_argument("--symbols", default=None, help="comma separated, tried in order")
    pub.add_argument("--limit", type=int, default=1, help="max calls that go out (default 1)")
    pub.set_defaults(func=cmd_publish)

    c = add("compose")
    c.add_argument("--symbols", default=None, help="comma separated, e.g. SPY,QQQ")
    c.add_argument("--dry-run", action="store_true", help="compose and render, do not propose")
    c.set_defaults(func=cmd_compose)

    a = add("approve")
    a.add_argument("--pending", required=True)
    a.set_defaults(func=cmd_approve)

    d = add("discard")
    d.add_argument("--pending", required=True)
    d.set_defaults(func=cmd_discard)

    r = add("recap")
    r.add_argument("--days", type=int, default=7)
    r.set_defaults(func=cmd_recap)

    s = add("status")
    s.set_defaults(func=cmd_status)
    return p


def main(argv: Optional[List[str]] = None, out: Any = None) -> int:
    out = out if out is not None else sys.stdout
    if not logging.getLogger().handlers:
        logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    args = _parser().parse_args(argv)
    code = 0
    try:
        # Keep stdout to exactly one JSON object: anything a dependency prints
        # while the command runs goes to stderr instead.
        with contextlib.redirect_stdout(sys.stderr):
            result = args.func(args)
    except Exception as exc:  # unhandled: still one JSON object, non-zero exit
        logger.error("desk_cli %s crashed: %s", args.command, type(exc).__name__)
        result = {"ok": False, "error": "crashed",
                  "detail": _scrub(f"{type(exc).__name__}: {exc}")}
        code = 1
    finally:
        _close_desks()
    out.write(json.dumps(result, default=str) + "\n")
    out.flush()
    return code


if __name__ == "__main__":
    sys.exit(main())
