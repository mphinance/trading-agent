"""Markdown rendering for callouts and the recap. Hyphen-minus only, never em or en dashes."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterable, Optional

from .models import Callout


def _clean(text: str) -> str:
    return str(text).replace("\u2014", "-").replace("\u2013", "-")


def _num(x: float) -> str:
    return f"{x:.2f}".rstrip("0").rstrip(".")


def _r(r: float) -> str:
    return f"{r:+.1f}R"


def render_callout(c: Callout) -> str:
    """The text posted when a callout is published."""
    return _clean(
        f"{c.symbol.upper()} {c.direction.upper()} - {c.setup}\n"
        f"Entry {_num(c.entry)} | Invalidation {_num(c.invalidation)} | "
        f"Target {_num(c.target)} | Size {_num(c.size_pct)}%\n"
        f"{c.thesis}\n"
        f"- {c.analyst}"
    )


def render_recap(calls: Iterable[Callout], today: Optional[str] = None) -> str:
    calls = list(calls)
    if not calls:
        return "No callouts."
    day = today or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    closed = [c for c in calls if c.status == "closed" and c.outcome_r is not None]
    open_ = [c for c in calls if c.status == "open"]
    lines = [f"**Callout recap {day}**", ""]
    for c in closed:
        lines.append(
            f"{c.symbol.upper()}  {c.direction}  {c.setup}  "
            f"entry {_num(c.entry)}  inv {_num(c.invalidation)}"
            + (f"  exit {_num(c.exit_price)}" if c.exit_price is not None else "")
            + f"  {_r(c.outcome_r)}"
        )
    if closed:
        rs = [c.outcome_r for c in closed]
        wins = sum(1 for r in rs if r > 0)
        lines.append("")
        lines.append(
            f"Closed: {len(rs)} | Win rate: {wins / len(rs) * 100:.0f}% | "
            f"Mean R: {sum(rs) / len(rs):+.2f} | Total R: {sum(rs):+.1f}"
        )
    else:
        lines.append("Closed: 0")
    if open_:
        lines.append("")
        lines.append("Still open:")
        for c in open_:
            lines.append(
                f"- {c.symbol.upper()}  {c.direction}  {c.setup}  "
                f"entry {_num(c.entry)}, invalidation {_num(c.invalidation)}"
            )
    return _clean("\n".join(lines))
