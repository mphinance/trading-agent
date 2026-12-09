"""US equity market calendar (NYSE/Nasdaq regular session), in America/New_York.

Ported from the owner's TypeScript,
``attention-line-phone/backend/src/utils/marketHours.ts`` (``isTradingDay``,
``isEarlyCloseDay``, ``isMarketOpen``, ``getMarketPhase`` and its 2024 to 2027
holiday and half-day tables).

THE TABLES BELOW ARE HAND-KEPT. Nothing computes or fetches them. They end in
``TABLE_LAST_YEAR``; past that year every holiday reads as a trading day and
every half day reads as a full session. To make that expiry loud rather than
silent, this module emits a ``warnings.warn`` at import when today's ET year is
past the table, and again whenever a date past the table is queried. Extend
both tables together from the NYSE's published calendar, then bump
``TABLE_LAST_YEAR``.

Every function works in ET regardless of the process timezone:

- an aware ``datetime`` is converted to ET;
- a naive ``datetime`` is taken to already be ET wall-clock time (it is never
  interpreted through the process's local zone);
- a ``date`` is an ET calendar date.

Session boundaries (ET): pre-market 04:00 to 09:30, regular session 09:30 to
16:00, or 09:30 to 13:00 on an early-close day. Standard library only.
"""

from __future__ import annotations

import warnings
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")

TABLE_LAST_YEAR = 2027

# Full-day closures.
MARKET_HOLIDAYS: frozenset[date] = frozenset(
    date.fromisoformat(s)
    for s in (
        # 2024
        "2024-01-01",  # New Year's Day
        "2024-01-15",  # MLK Jr. Day
        "2024-02-19",  # Presidents' Day
        "2024-03-29",  # Good Friday
        "2024-05-27",  # Memorial Day
        "2024-06-19",  # Juneteenth
        "2024-07-04",  # Independence Day
        "2024-09-02",  # Labor Day
        "2024-11-28",  # Thanksgiving
        "2024-12-25",  # Christmas
        # 2025
        "2025-01-01",  # New Year's Day
        "2025-01-20",  # MLK Jr. Day
        "2025-02-17",  # Presidents' Day
        "2025-04-18",  # Good Friday
        "2025-05-26",  # Memorial Day
        "2025-06-19",  # Juneteenth
        "2025-07-04",  # Independence Day
        "2025-09-01",  # Labor Day
        "2025-11-27",  # Thanksgiving
        "2025-12-25",  # Christmas
        # 2026
        "2026-01-01",  # New Year's Day
        "2026-01-19",  # MLK Jr. Day
        "2026-02-16",  # Presidents' Day
        "2026-04-03",  # Good Friday
        "2026-05-25",  # Memorial Day
        "2026-06-19",  # Juneteenth
        "2026-07-03",  # Independence Day (observed, July 4 is a Saturday)
        "2026-09-07",  # Labor Day
        "2026-11-26",  # Thanksgiving
        "2026-12-25",  # Christmas
        # 2027
        "2027-01-01",  # New Year's Day
        "2027-01-18",  # MLK Jr. Day
        "2027-02-15",  # Presidents' Day
        "2027-03-26",  # Good Friday
        "2027-05-31",  # Memorial Day
        "2027-06-18",  # Juneteenth (observed, June 19 is a Saturday)
        "2027-07-05",  # Independence Day (observed, July 4 is a Sunday)
        "2027-09-06",  # Labor Day
        "2027-11-25",  # Thanksgiving
        "2027-12-24",  # Christmas (observed, December 25 is a Saturday)
    )
)

# Early closes: open 09:30, close 13:00 ET. Only the day-before-July-4 sessions
# that actually occur are listed; when Independence Day is observed on an
# adjacent weekday the NYSE schedules no early close (so none in 2026 or 2027).
EARLY_CLOSES: frozenset[date] = frozenset(
    date.fromisoformat(s)
    for s in (
        "2024-07-03",  # day before Independence Day
        "2024-11-29",  # day after Thanksgiving
        "2024-12-24",  # Christmas Eve
        "2025-07-03",  # day before Independence Day
        "2025-11-28",  # day after Thanksgiving
        "2025-12-24",  # Christmas Eve
        "2026-11-27",  # day after Thanksgiving
        "2026-12-24",  # Christmas Eve
        "2027-11-26",  # day after Thanksgiving
        "2027-12-23",  # day before the observed Christmas holiday
    )
)

PRE_MARKET_OPEN = time(4, 0)
REGULAR_OPEN = time(9, 30)
REGULAR_CLOSE = time(16, 0)
EARLY_CLOSE = time(13, 0)

_warned_years: set[int] = set()


def _warn_if_past_table(year: int) -> None:
    if year > TABLE_LAST_YEAR and year not in _warned_years:
        _warned_years.add(year)
        warnings.warn(
            f"core.market_calendar holiday tables end in {TABLE_LAST_YEAR}; "
            f"{year} holidays and half days are unknown and will read as normal "
            "sessions. Extend MARKET_HOLIDAYS / EARLY_CLOSES and TABLE_LAST_YEAR.",
            RuntimeWarning,
            stacklevel=3,
        )


def _to_et(now: datetime) -> datetime:
    if now.tzinfo is None or now.tzinfo.utcoffset(now) is None:
        return now.replace(tzinfo=ET)
    return now.astimezone(ET)


def _as_date(d: date) -> date:
    # A datetime is a date subclass; reduce it to its ET calendar date.
    if isinstance(d, datetime):
        return _to_et(d).date()
    return d


def is_trading_day(d: date) -> bool:
    """A weekday that is not a full market holiday. Half days count."""
    d = _as_date(d)
    _warn_if_past_table(d.year)
    return d.weekday() < 5 and d not in MARKET_HOLIDAYS


def is_early_close(d: date) -> bool:
    """True on a 13:00 ET early-close session, regardless of time of day."""
    d = _as_date(d)
    _warn_if_past_table(d.year)
    return d in EARLY_CLOSES


def session_close(d: date) -> time:
    """ET close of the regular session on ``d``: 13:00 on a half day, else 16:00."""
    return EARLY_CLOSE if is_early_close(d) else REGULAR_CLOSE


def market_phase(now: datetime) -> str:
    """One of ``"pre" | "open" | "early_close" | "closed" | "holiday"``.

    - ``holiday``: a weekday full closure from the table (weekends are
      ``closed``, not ``holiday``).
    - ``pre``: 04:00 to 09:30 ET on a trading day.
    - ``open``: regular session on a normal day.
    - ``early_close``: regular session (09:30 to 13:00) on a half day, i.e. the
      market IS open and closes at 13:00. After 13:00 the phase is ``closed``.
    - ``closed``: everything else, including after-hours (the TypeScript
      reports after-hours separately; this interface folds it into closed).
    """
    et = _to_et(now)
    d = et.date()
    if d.weekday() >= 5:
        return "closed"
    _warn_if_past_table(d.year)
    if d in MARKET_HOLIDAYS:
        return "holiday"
    t = et.time()
    if PRE_MARKET_OPEN <= t < REGULAR_OPEN:
        return "pre"
    close = session_close(d)
    if REGULAR_OPEN <= t < close:
        return "early_close" if d in EARLY_CLOSES else "open"
    return "closed"


def is_market_open(now: datetime) -> bool:
    """True during the regular session, 09:30 inclusive to the close exclusive."""
    return market_phase(now) in ("open", "early_close")


def next_trading_day(d: date) -> date:
    """The first trading day strictly after ``d``."""
    nxt = _as_date(d) + timedelta(days=1)
    while not is_trading_day(nxt):
        nxt += timedelta(days=1)
    return nxt


_warn_if_past_table(datetime.now(ET).year)
