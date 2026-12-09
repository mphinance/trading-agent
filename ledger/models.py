"""The Callout record: one end-of-day trade call, validated on construction."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

DIRECTIONS = ("long", "short")
STATUSES = ("open", "closed")


def utc_now_iso() -> str:
    """Current UTC time as ISO-8601 (second precision, +00:00 suffix)."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Callout:
    symbol: str
    direction: str
    setup: str
    entry: float
    invalidation: float
    target: float
    size_pct: float
    thesis: str
    analyst: str = "Arya"
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    published_at: str = field(default_factory=utc_now_iso)
    status: str = "open"
    closed_at: Optional[str] = None
    outcome_r: Optional[float] = None
    outcome_note: Optional[str] = None
    exit_price: Optional[float] = None
    channel_msg_id: Optional[str] = None

    def __post_init__(self) -> None:
        for name in ("symbol", "setup", "thesis"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        if self.direction not in DIRECTIONS:
            raise ValueError(f"direction must be one of {DIRECTIONS}, got {self.direction!r}")
        if self.status not in STATUSES:
            raise ValueError(f"status must be one of {STATUSES}, got {self.status!r}")
        if not self.entry > 0:
            raise ValueError("entry must be positive")
        if self.exit_price is not None and not self.exit_price > 0:
            raise ValueError("exit_price must be positive")
        if not 0 <= self.size_pct <= 100:
            raise ValueError("size_pct must be between 0 and 100")
        if self.direction == "long":
            if not self.invalidation < self.entry:
                raise ValueError("invalidation must be below entry for a long")
            if not self.target > self.entry:
                raise ValueError("target must be above entry for a long")
        else:
            if not self.invalidation > self.entry:
                raise ValueError("invalidation must be above entry for a short")
            if not self.target < self.entry:
                raise ValueError("target must be below entry for a short")
