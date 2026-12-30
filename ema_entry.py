"""Shared S2 entry decision: strong cross now, weak cross may confirm later.

This module creates decisions, not orders. Callers retain mood, cap, daily-risk
and execution checks. Unconfirmed setups expire on a date/window boundary or
when a close returns to the EMA. A confirmed decision is consumed even if a
later gate rejects it; it cannot be recycled into a second entry.
"""
from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class EntryConfirmation:
    direction: str
    crossing_ts: object
    confirmation_ts: object
    separation: float

    @property
    def delayed(self):
        return self.confirmation_ts != self.crossing_ts


class EMAEntryState:
    def __init__(self, mode="confirm_later", *, max_confirmation_minutes=None):
        if mode not in ("cross", "confirm_later"):
            raise ValueError("entry mode must be cross or confirm_later")
        self.mode = mode
        if max_confirmation_minutes is not None and (
                type(max_confirmation_minutes) is not int or max_confirmation_minutes < 1):
            raise ValueError("max_confirmation_minutes must be a positive integer or None")
        # Research opt-in only. Production callers retain unlimited same-window
        # confirmation by default; elapsed clock minutes count missing bars too.
        self.max_confirmation_minutes = max_confirmation_minutes
        self.expirations = []
        self.pending = None
        self.last_ts = None

    def cancel(self):
        self.pending = None

    def update(self, ts, close, average, previous, minimum, eligible=True):
        # Replayed or stale candles must not consume a newer setup.
        if self.last_ts is not None and ts <= self.last_ts:
            return None
        self.last_ts = ts
        if self.pending and self.pending[1].date() != ts.date():
            self.cancel()
        if self.pending and self.max_confirmation_minutes is not None:
            age = (ts - self.pending[1]).total_seconds() / 60
            if age > self.max_confirmation_minutes:
                self.expirations.append({"crossing_ts": self.pending[1].isoformat(),
                                         "observed_ts": ts.isoformat(), "direction": self.pending[0],
                                         "elapsed_minutes": age})
                self.cancel()
        if (not eligible or previous is None or not isfinite(close)
                or not isfinite(average) or not all(isfinite(v) for v in previous)):
            self.cancel()
            return None
        if not isfinite(minimum) or minimum < 0:
            raise ValueError("entry separation must be finite and nonnegative")
        prev_close, prev_average = previous
        side = close - average
        direction = ("bullish" if prev_close <= prev_average and side > 0 else
                     "bearish" if prev_close >= prev_average and side < 0 else None)
        if self.pending:
            sign = 1 if self.pending[0] == "bullish" else -1
            if sign * side <= 0:
                self.cancel()
        if direction:
            if abs(side) >= minimum:
                self.cancel()
                return EntryConfirmation(direction, ts, ts, abs(side))
            self.pending = (direction, ts) if self.mode == "confirm_later" else None
        if self.mode == "confirm_later" and self.pending and abs(side) >= minimum:
            direction, crossing_ts = self.pending
            self.cancel()
            return EntryConfirmation(direction, crossing_ts, ts, abs(side))
        return None
