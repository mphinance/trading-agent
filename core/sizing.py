"""Position sizing: units = floor(cash at risk / risk per unit).

Ported from the owner's TypeScript, which is the only code in the estate that
computes a size instead of accepting one:
``attention-line-phone/backend/src/services/risk/sizing.ts`` (``positionSize``,
``unitsWithin``, ``SizingRejectReason``).

Rules (the owner's written rule, 3 to 5% max position):

- risk per unit is ``abs(entry - invalidation) * multiplier`` (100 for an
  option contract).
- cash at risk is ``equity * max_pct / 100``.
- units round DOWN, always. A size that floors to zero is a real answer, not
  an error, and no minimum unit is ever forced in.
- every refusal is a named ``reason`` on the result; nothing here raises.

Deliberately NOT derived from ``vesper/risk.py:calculate_equity_size``, which
ignores its own reward-to-risk check and forces at least one share.

Standard library only. Pure arithmetic, no I/O.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

# Copied from vesper/risk.py (RiskEnforcer.MIN_RISK_REWARD_RATIO) so a caller
# that wants the reward-to-risk check can apply it explicitly. position_size()
# does not take a target, so it does not use this itself.
MIN_RISK_REWARD_RATIO = 1.5

# Tolerance carried across from sizing.ts. Without it, 0.3 / 0.1 evaluates to
# 2.9999999999999996 and floors to 2 when the budget plainly buys 3.
EPS = 1e-9

# Named rejection reasons. ``reason`` is always one of these or None.
NO_EQUITY = "no_equity"
NO_RISK_DISTANCE = "no_risk_distance"
RISK_TOO_LARGE = "risk_too_large"
SIZE_BELOW_MINIMUM = "size_below_minimum"
INVALID_INPUT = "invalid_input"

REJECT_REASONS = frozenset(
    {NO_EQUITY, NO_RISK_DISTANCE, RISK_TOO_LARGE, SIZE_BELOW_MINIMUM, INVALID_INPUT}
)


@dataclass
class SizeResult:
    units: int
    size_pct: float
    reason: str | None  # None when sized, a named rejection otherwise
    detail: str


def _is_num(x: object) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def units_within(budget: float, risk_per_unit: float) -> int:
    """Largest whole number of units whose risk fits inside ``budget``.

    Mirrors ``unitsWithin`` in sizing.ts: floor with an epsilon nudge so float
    noise cannot drop a unit the budget pays for, then a check that the nudge
    never buys a unit the budget cannot pay for.
    """
    if not (risk_per_unit > 0) or not (budget > 0):
        return 0
    units = math.floor(budget / risk_per_unit + EPS)
    if units * risk_per_unit > budget * (1 + 1e-12):
        units -= 1
    return max(0, units)


def _reject(reason: str, detail: str) -> SizeResult:
    return SizeResult(units=0, size_pct=0.0, reason=reason, detail=detail)


def position_size(
    *,
    equity: float,
    entry: float,
    invalidation: float,
    max_pct: float = 5.0,
    min_pct: float = 1.0,
    multiplier: int = 1,
    min_units: int = 0,
) -> SizeResult:
    """Size a position so a stop at ``invalidation`` loses at most ``max_pct``
    of ``equity``.

    ``size_pct`` is the realised risk (units * risk per unit) as a percent of
    equity, clamped into ``[min_pct, max_pct]``; 0.0 whenever units is 0. The
    unclamped figure is always in ``detail``.
    """
    if not _is_num(equity) or equity <= 0:
        return _reject(NO_EQUITY, f"equity={equity!r} must be a positive finite number")
    if not _is_num(entry) or entry <= 0:
        return _reject(INVALID_INPUT, f"entry={entry!r} must be a positive finite number")
    if not _is_num(invalidation) or invalidation < 0:
        return _reject(
            INVALID_INPUT, f"invalidation={invalidation!r} must be a non-negative finite number"
        )
    if not _is_num(max_pct) or not (0 < max_pct <= 100):
        return _reject(INVALID_INPUT, f"max_pct={max_pct!r} must be in (0, 100]")
    if not _is_num(min_pct) or not (0 <= min_pct <= max_pct):
        return _reject(INVALID_INPUT, f"min_pct={min_pct!r} must be in [0, max_pct={max_pct}]")
    if not _is_num(multiplier) or multiplier <= 0:
        return _reject(INVALID_INPUT, f"multiplier={multiplier!r} must be positive")
    if not _is_num(min_units) or min_units < 0:
        return _reject(INVALID_INPUT, f"min_units={min_units!r} must be >= 0")

    cash_at_risk = equity * max_pct / 100
    distance = abs(entry - invalidation)
    risk_per_unit = distance * multiplier
    if not (risk_per_unit > 0):
        return _reject(
            NO_RISK_DISTANCE,
            f"|entry {entry} - invalidation {invalidation}| = {distance}, nothing to size against",
        )

    if risk_per_unit > equity:
        # No max_pct could ever fit one unit: a single unit stopped out loses
        # more than the whole account.
        return _reject(
            RISK_TOO_LARGE,
            f"risk/unit {risk_per_unit:g} (={distance:g} x {multiplier}) exceeds equity {equity:g}",
        )

    units = units_within(cash_at_risk, risk_per_unit)
    if units == 0 or units < min_units:
        return _reject(
            SIZE_BELOW_MINIMUM,
            f"floor({cash_at_risk:g} / {risk_per_unit:g}) = {units} units"
            f" (cash at risk {equity:g} x {max_pct:g}%, risk/unit {distance:g} x {multiplier})"
            f" < min_units {max(min_units, 1)}",
        )

    actual_risk = units * risk_per_unit
    raw_pct = actual_risk / equity * 100
    size_pct = min(max(raw_pct, min_pct), max_pct)
    return SizeResult(
        units=units,
        size_pct=size_pct,
        reason=None,
        detail=(
            f"floor({cash_at_risk:g} / {risk_per_unit:g}) = {units} units;"
            f" risk {actual_risk:g} = {raw_pct:.4g}% of equity {equity:g}"
        ),
    )
