"""Causal, per-chart S1 zone research. No broker, files, network or P&L.

Defaults are engineering hypotheses, not optimized settings. Legacy runners
do not import this module. Only completed, chronological one-minute bars are
accepted. Zone snapshots never change retrospectively.
"""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from math import isfinite

from signal_engine import FVGConsolidationTracker
from strategy_zone import detect_reversal_pattern

MINUTE = timedelta(minutes=1)


@dataclass(frozen=True)
class Bar:
    instrument_id: str
    start: datetime  # minute OPEN time, explicitly timezone-aware
    open: float
    high: float
    low: float
    close: float
    complete: bool = True

    def __post_init__(self):
        if not isinstance(self.complete, bool):
            raise ValueError("complete must be a boolean, not a string or number")
        if not self.instrument_id or self.start.tzinfo is None:
            raise ValueError("bar needs an instrument and timezone-aware start")
        if self.start.utcoffset() != timedelta(hours=5, minutes=30):
            raise ValueError("normalize candle timestamps to Asia/Kolkata (+05:30)")
        if self.start.second or self.start.microsecond:
            raise ValueError("one-minute bar start must be on a minute boundary")
        if not all(isfinite(v) and v > 0 for v in self.ohlc):
            raise ValueError("OHLC must be finite and positive")
        if not self.low <= min(self.open, self.close) <= max(self.open, self.close) <= self.high:
            raise ValueError("invalid OHLC envelope")

    @property
    def ohlc(self):
        return (self.open, self.high, self.low, self.close)

    @property
    def end(self):
        return self.start + MINUTE

    @property
    def direction(self):
        return "bullish" if self.close > self.open else (
            "bearish" if self.close < self.open else "doji")


@dataclass(frozen=True)
class ZoneConfig:
    atr_period: int = 14
    run_lookback: int = 8
    run_min_atr: float = 1.0
    pattern_body_atr: float = 0.40
    padding_atr: float = 0.15
    departure_atr: float = 0.50
    max_age_minutes: int = 180
    width_method: str = "wick_to_body"

    def __post_init__(self):
        for name in ("atr_period", "run_lookback", "max_age_minutes"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 2:
                raise ValueError(f"{name} must be an integer >= 2")
        for name in ("run_min_atr", "pattern_body_atr", "departure_atr"):
            if not isfinite(getattr(self, name)) or getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive and finite")
        if not isfinite(self.padding_atr) or self.padding_atr < 0:
            raise ValueError("padding_atr must be nonnegative and finite")
        if self.width_method not in ("wick_to_body", "extreme_band"):
            raise ValueError("unknown zone width method")


@dataclass(frozen=True)
class ZoneSnapshot:
    zone_id: str
    kind: str
    low: float
    high: float
    created_at: datetime
    confirmed_at: datetime | None
    scale: float
    bounces: int = 0
    departed_at: datetime | None = None
    ready_for_return: bool = False
    return_started_at: datetime | None = None

    @property
    def direction(self):
        return "bullish" if self.kind == "support" else "bearish"

    def broken(self, bar):
        return bar.close < self.low if self.kind == "support" else bar.close > self.high

    def overlaps(self, bars):
        return min(b.low for b in bars) <= self.high and max(b.high for b in bars) >= self.low


@dataclass(frozen=True)
class ChartEvidence:
    instrument_id: str
    as_of: datetime
    pattern: str | None
    direction: str | None
    pattern_depth: int
    location: str | None
    zone: ZoneSnapshot | None
    atr: float | None
    consolidating: bool
    reason: str


class ResearchFVGTracker(FVGConsolidationTracker):
    """Same gap definitions; unlike legacy feed, later gaps are still seen."""

    def feed(self, candle_ohlc):
        o, h, l, c = candle_ohlc
        if self.gap_history:
            latest = self.gap_history[-1]
            if not latest["confirmed"]:
                confirmed_now = (
                    latest["direction"] == "bullish" and c > latest["gap_high"]
                ) or (latest["direction"] == "bearish" and c < latest["gap_low"])
                if confirmed_now:
                    latest["confirmed"] = True
                    self.consolidating = False
                    self.gap_history = [latest]
        # No early return: this bar can also establish the next distinct gap.
        new_gap = self._detect_new_gap(o, h, l, c)
        if new_gap is not None:
            self.gap_history.append(new_gap)
            self.gap_history = self.gap_history[-2:]
        self._push_recent(candle_ohlc)
        if len(self.gap_history) == 2:
            older, latest = self.gap_history
            if (not older["confirmed"] and not latest["confirmed"]
                    and older["direction"] != latest["direction"]):
                self.consolidating = True
        return self.consolidating


class CausalZoneTracker:
    """Two location paths: one earlier same-day bounce, or a fresh reversal.

    A fresh candidate is emitted at a completed reversal pattern. It becomes
    an observed first bounce only after the next directional candle CLOSES.
    To qualify as an *earlier* bounce on a later visit, price must have moved
    away, and that departure must predate the entire new pattern.
    """

    def __init__(self, instrument_id, tick_size, config=None):
        if not instrument_id or not isfinite(tick_size) or tick_size <= 0:
            raise ValueError("invalid chart identity or tick size")
        self.instrument_id = instrument_id
        self.tick_size = tick_size
        self.config = config or ZoneConfig()
        self.reset()

    def reset(self):
        self.history = []
        self.zones = []
        self.pending = []
        self.fvg = ResearchFVGTracker()

    def _atr(self):
        p = self.config.atr_period
        if len(self.history) < p + 1:
            return None
        bars = self.history[-(p + 1):]
        ranges = [max(b.high - b.low, abs(b.high - a.close), abs(b.low - a.close))
                  for a, b in zip(bars, bars[1:])]
        return max(self.tick_size, sum(ranges) / p)

    def _update_zones(self, bar):
        survivors = []
        for z in self.zones:
            if (bar.end - z.created_at > timedelta(minutes=self.config.max_age_minutes)
                    or z.broken(bar)):
                continue
            if z.return_started_at is not None:
                if bar.end == z.return_started_at + MINUTE and bar.direction == z.direction:
                    z = replace(z, bounces=z.bounces + 1)
                z = replace(z, return_started_at=None)
            if z.ready_for_return and z.overlaps([bar]):
                z = replace(z, ready_for_return=False, return_started_at=bar.end)
            distance = self.config.departure_atr * z.scale
            # A complete candle outside the band separates visits. Repeated
            # overlapping wicks must not manufacture new bounces every minute.
            away = (bar.low > z.high + distance if z.kind == "support"
                    else bar.high < z.low - distance)
            if away and not z.ready_for_return:
                z = replace(z, ready_for_return=True,
                            departed_at=z.departed_at or bar.end)
            survivors.append(z)
        self.zones = survivors
        for z in self.pending:
            if (bar.end == z.created_at + MINUTE and bar.direction == z.direction
                    and not z.broken(bar)):
                # Do not duplicate an existing overlapping area on every bar.
                overlaps = any(old.kind == z.kind and old.low <= z.high
                               and old.high >= z.low for old in self.zones)
                if not overlaps:
                    distance = self.config.departure_atr * z.scale
                    away = (bar.low > z.high + distance if z.kind == "support"
                            else bar.high < z.low - distance)
                    self.zones.append(replace(
                        z, confirmed_at=bar.end, bounces=1,
                        departed_at=bar.end if away else None,
                        ready_for_return=away,
                    ))
        self.pending = []  # first-following-candle rule; no indefinite waiting

    def _fresh_zone(self, bars, pattern, scale):
        depth = pattern["depth"]
        before = bars[:-depth]
        n = self.config.run_lookback
        if len(before) < n:
            return None
        run = before[-n:]
        pattern_bars = bars[-depth:]
        direction = pattern["direction"]
        net_run = run[-1].close - run[0].open
        padding = max(self.tick_size, self.config.padding_atr * scale)
        if direction == "bullish":
            if net_run > -self.config.run_min_atr * scale:
                return None
            base = min(pattern_bars, key=lambda b: b.low)
            if base.low > min(b.low for b in run) + padding:
                return None
            low = max(self.tick_size, base.low - padding)
            high = (min(base.open, base.close) if self.config.width_method == "wick_to_body"
                    else base.low) + padding
            kind = "support"
        else:
            if net_run < self.config.run_min_atr * scale:
                return None
            base = max(pattern_bars, key=lambda b: b.high)
            if base.high < max(b.high for b in run) - padding:
                return None
            high = base.high + padding
            low = max(self.tick_size,
                      (max(base.open, base.close) if self.config.width_method == "wick_to_body"
                       else base.high) - padding)
            kind = "resistance"
        return ZoneSnapshot(
            f"{self.instrument_id}:{bars[-1].end.isoformat()}:{kind}",
            kind, low, high, bars[-1].end, None, scale,
        )

    def feed(self, bar, *, observed_at):
        if bar.instrument_id != self.instrument_id:
            raise ValueError("contract changed without a new chart tracker")
        if not bar.complete or observed_at < bar.end:
            raise ValueError("cannot use an incomplete or future candle")
        if self.history and bar.start <= self.history[-1].start:
            raise ValueError("duplicate or out-of-order candle")
        if self.history and (bar.start.date() != self.history[-1].start.date()
                             or bar.start != self.history[-1].start + MINUTE):
            # Missing bars cannot form an imaginary consecutive pattern.
            self.reset()
        scale = self._atr()  # frozen prior-bar scale, excludes candidate candle
        known_before = tuple(self.zones)
        self._update_zones(bar)
        consolidating = self.fvg.feed(bar.ohlc)
        self.history.append(bar)
        keep = max(64, self.config.atr_period + self.config.run_lookback + 5)
        self.history = self.history[-keep:]
        pattern = None if scale is None else detect_reversal_pattern(
            [b.ohlc for b in self.history],
            min_body=max(self.tick_size, self.config.pattern_body_atr * scale),
        )
        location = zone = None
        reason = "warmup" if scale is None else "no_reversal_pattern"
        if pattern is not None:
            pattern_bars = self.history[-pattern["depth"]:]
            kind = "support" if pattern["direction"] == "bullish" else "resistance"
            active_ids = {z.zone_id for z in self.zones}
            hits = [z for z in known_before if z.zone_id in active_ids and z.kind == kind
                    and z.confirmed_at is not None
                    and z.confirmed_at <= pattern_bars[0].start
                    and z.departed_at is not None and z.departed_at <= pattern_bars[0].start
                    and z.overlaps(pattern_bars) and not z.broken(bar)]
            if hits:
                # Nearest matching same-type area, not a global wrong-type priority.
                zone = min(hits, key=lambda z: abs((z.low + z.high) / 2 - bar.close))
                location, reason = "earlier_bounce", "earlier_same_day_bounce"
            else:
                zone = self._fresh_zone(self.history, pattern, scale)
                if zone is not None:
                    self.pending.append(zone)
                    location, reason = "fresh_reversal", "fresh_candidate_not_established_support"
                else:
                    reason = "pattern_without_qualified_zone"
        return ChartEvidence(
            self.instrument_id, bar.end,
            pattern["pattern"] if pattern else None,
            pattern["direction"] if pattern else None,
            pattern["depth"] if pattern else 0,
            location, zone, scale, consolidating, reason,
        )
