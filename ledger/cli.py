"""``python -m ledger.cli``: publish, close and recap callouts without Telegram."""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional

from .models import Callout
from .recap import render_callout, render_recap
from .store import CalloutStore, LedgerImmutable
from .transport import FileTransport, NullTransport


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="callout")
    p.add_argument("--db", help="ledger database path (default under ~/.hermes)")
    p.add_argument("--out", help="append posted text to this file instead of stdout")
    sub = p.add_subparsers(dest="cmd", required=True)

    pub = sub.add_parser("publish")
    pub.add_argument("--symbol", required=True)
    pub.add_argument("--direction", required=True)
    pub.add_argument("--setup", required=True)
    pub.add_argument("--entry", type=float, required=True)
    pub.add_argument("--invalidation", type=float, required=True)
    pub.add_argument("--target", type=float, required=True)
    pub.add_argument("--size-pct", type=float, required=True)
    pub.add_argument("--thesis", required=True)
    pub.add_argument("--analyst", default="Arya")

    cl = sub.add_parser("close")
    cl.add_argument("id")
    cl.add_argument("--outcome-r", type=float, required=True)
    cl.add_argument("--note", default=None)
    cl.add_argument("--exit-price", type=float, default=None,
                    help="actual fill, only if you have one; never inferred")

    rc = sub.add_parser("recap")
    rc.add_argument("--days", type=int, default=7)
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = _parser().parse_args(argv)
    store = CalloutStore(Path(args.db) if args.db else None)
    transport = FileTransport(args.out) if args.out else NullTransport()
    try:
        if args.cmd == "publish":
            call = Callout(
                symbol=args.symbol, direction=args.direction, setup=args.setup,
                entry=args.entry, invalidation=args.invalidation, target=args.target,
                size_pct=args.size_pct, thesis=args.thesis, analyst=args.analyst,
            )
            store.publish(call)
            msg_id = transport.post(render_callout(call))
            store.set_channel_msg_id(call.id, msg_id)
            print(f"id: {call.id}")
        elif args.cmd == "close":
            call = store.close(args.id, args.outcome_r, args.note, args.exit_price)
            print(f"closed {call.id} at {call.outcome_r:+.1f}R")
        else:
            now = datetime.now(timezone.utc)
            since = (now - timedelta(days=args.days)).isoformat(timespec="seconds")
            calls = store.recap_window(since, now.isoformat(timespec="seconds"))
            seen = {c.id for c in calls}
            calls += [c for c in store.open_calls() if c.id not in seen]
            print(render_recap(calls))
    except (ValueError, KeyError, LedgerImmutable) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    finally:
        store.close_db()
    return 0


if __name__ == "__main__":
    sys.exit(main())
