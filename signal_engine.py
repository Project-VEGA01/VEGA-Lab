"""Optional consolidation and trend checks for the six-chart replay."""
from dataclasses import dataclass
from typing import Optional


@dataclass
class MarketMood:
    bias                : str
    gap_pct             : float
    structure           : str
    block_bullish_until : Optional[str] = None
    block_bearish_until : Optional[str] = None


class FVGConsolidationTracker:
    """Consume a single new candle per call and preserve the two latest gaps."""

    def __init__(self):
        self.consolidating = False
        self.gap_history    = []   # last 2 distinct gaps, oldest first
        self._recent        = []   # last 2 raw candles fed, for gap lookback

    def _detect_new_gap(self, o, h, l, c):
        """Compare the incoming candle against the one 2 candles back
        (self._recent[0], if we have 2 stored). Same 3-candle FVG
        definition as detect_fvg()."""
        if len(self._recent) < 2:
            return None
        c_prev = self._recent[0]
        if l > c_prev[1]:
            return {"direction": "bullish", "gap_low": c_prev[1],
                    "gap_high": l, "confirmed": False}
        if h < c_prev[2]:
            return {"direction": "bearish", "gap_low": h,
                    "gap_high": c_prev[2], "confirmed": False}
        return None

    def feed(self, candle_ohlc):
        """
        Call once per NEW candle — a single (o, h, l, c) tuple.
        Returns the current consolidating state (bool).

        Watches the last two DISTINCT gaps directly:
          - If the MOST RECENT gap confirms -> trusted again, exits
            consolidation immediately, history resets to just that
            gap (a fresh start).
          - If we have two gaps on record, opposite directions, and
            NEITHER has confirmed yet -> consolidating.
        """
        o, h, l, c = candle_ohlc

        # 1. Check confirmation of the CURRENT latest gap first, using
        # this candle's close — before a new gap (detected below) can
        # take over the "latest" slot and hide it. A candle can both
        # confirm an old gap AND form a brand new one in the same
        # breath; order matters here.
        if self.gap_history:
            latest = self.gap_history[-1]
            if not latest["confirmed"]:
                if latest["direction"] == "bullish" and c > latest["gap_high"]:
                    latest["confirmed"] = True
                elif latest["direction"] == "bearish" and c < latest["gap_low"]:
                    latest["confirmed"] = True
            if latest["confirmed"]:
                self.consolidating = False
                self.gap_history = [latest]
                self._push_recent(candle_ohlc)
                return self.consolidating

        # 2. Did a new gap just form?
        new_gap = self._detect_new_gap(o, h, l, c)
        if new_gap is not None:
            self.gap_history.append(new_gap)
            if len(self.gap_history) > 2:
                self.gap_history.pop(0)

        self._push_recent(candle_ohlc)

        # 3. Trigger check
        if not self.gap_history:
            return self.consolidating
        latest = self.gap_history[-1]
        if len(self.gap_history) == 2:
            older = self.gap_history[0]
            if (not older["confirmed"] and not latest["confirmed"]
                    and older["direction"] != latest["direction"]):
                self.consolidating = True

        return self.consolidating

    def _push_recent(self, candle_ohlc):
        self._recent.append(candle_ohlc)
        if len(self._recent) > 2:
            self._recent.pop(0)


def detect_market_mood(candles_today, prev_close=None):
    if not candles_today or len(candles_today) < 5:
        return MarketMood("neutral", 0.0, "choppy")

    gap_pct = 0.0
    if prev_close and prev_close > 0:
        first_open = candles_today[0][0]
        gap_pct    = (first_open - prev_close) / prev_close * 100

    early        = candles_today[:15]
    lows         = [c[2] for c in early]
    highs        = [c[1] for c in early]
    lower_lows   = sum(1 for i in range(1, len(lows))  if lows[i]  < lows[i-1])
    higher_highs = sum(1 for i in range(1, len(highs)) if highs[i] > highs[i-1])

    if lower_lows >= 10:
        structure = "downtrend"
    elif higher_highs >= 10:
        structure = "uptrend"
    else:
        structure = "choppy"

    if gap_pct <= -0.3 or structure == "downtrend":
        bias          = "bearish"
        block_bullish = "10:15"
        block_bearish = None
    elif gap_pct >= 0.3 or structure == "uptrend":
        bias          = "bullish"
        block_bearish = "10:15"
        block_bullish = None
    else:
        bias          = "neutral"
        block_bullish = None
        block_bearish = None

    if len(candles_today) >= 10:
        first_10  = candles_today[:10]
        red_count  = sum(1 for o, h, l, c in first_10 if c < o)
        green_count = sum(1 for o, h, l, c in first_10 if c > o)

        if gap_pct >= 0.3 and red_count >= 7:
            bias          = "bearish"
            block_bullish = "10:15"
            block_bearish = None
            structure     = "gap_reversal_bear"
        elif gap_pct <= -0.3 and green_count >= 7:
            bias          = "bullish"
            block_bearish = "10:15"
            block_bullish = None
            structure     = "gap_reversal_bull"

    return MarketMood(
        bias                = bias,
        gap_pct             = round(gap_pct, 3),
        structure           = structure,
        block_bullish_until = block_bullish,
        block_bearish_until = block_bearish,
    )


class MoodTracker:
    FLIP_CONFIRM_CANDLES = 5
    NEUTRAL_BAND         = 2

    def __init__(self):
        self.current_bias   = "neutral"
        self.flip_counter   = 0
        self.flip_candidate = None

    def update(self, raw_score, gap_pct, candle_count):
        if raw_score >= 3:
            suggested = "bullish"
        elif raw_score <= -3:
            suggested = "bearish"
        else:
            if self.current_bias == "neutral":
                suggested = "neutral"
            elif raw_score > self.NEUTRAL_BAND:
                suggested = "bullish"
            elif raw_score < -self.NEUTRAL_BAND:
                suggested = "bearish"
            else:
                suggested = "neutral"

        if candle_count < 30:
            if gap_pct <= -0.3:
                return "bearish"
            elif gap_pct >= 0.3:
                return "bullish"
            else:
                return suggested

        if suggested == self.current_bias:
            self.flip_counter   = 0
            self.flip_candidate = None
            return self.current_bias

        if suggested != self.flip_candidate:
            self.flip_candidate = suggested
            self.flip_counter   = 1
        else:
            self.flip_counter += 1

        if self.flip_counter >= self.FLIP_CONFIRM_CANDLES:
            self.current_bias   = self.flip_candidate
            self.flip_counter   = 0
            self.flip_candidate = None

        return self.current_bias


def detect_live_mood(candles_today, prev_close=None, lookback=15,
                     _tracker=None):
    if not candles_today or len(candles_today) < 5:
        return MarketMood("neutral", 0.0, "choppy")

    gap_pct = 0.0
    if prev_close and prev_close > 0:
        first_open = candles_today[0][0]
        gap_pct    = (first_open - prev_close) / prev_close * 100

    def window_score(size, weight):
        recent = (candles_today[-size:] if len(candles_today) >= size
                  else candles_today)
        if len(recent) < 5:
            return 0
        highs        = [c[1] for c in recent]
        lows         = [c[2] for c in recent]
        higher_highs = sum(1 for i in range(1, len(highs)) if highs[i] > highs[i-1])
        lower_lows   = sum(1 for i in range(1, len(lows))  if lows[i]  < lows[i-1])
        possible     = len(recent) - 1
        threshold    = max(3, int(possible * 0.65))
        if higher_highs >= threshold:
            return weight
        if lower_lows >= threshold:
            return -weight
        return 0

    score = (
        window_score(lookback, 3)
        + window_score(30, 2)
        + window_score(60, 1)
    )

    day_open  = candles_today[0][0]
    day_close = candles_today[-1][3]
    day_high  = max(c[1] for c in candles_today)
    day_low   = min(c[2] for c in candles_today)
    day_range = day_high - day_low

    score += 1 if day_close > day_open else (-1 if day_close < day_open else 0)

    if day_range > 0:
        close_pos = (day_close - day_low) / day_range
        if close_pos >= 0.65:
            score += 1
        elif close_pos <= 0.35:
            score -= 1

    if _tracker is not None:
        bias = _tracker.update(score, gap_pct, len(candles_today))
    else:
        if score >= 3:
            bias = "bullish"
        elif score <= -3:
            bias = "bearish"
        else:
            bias = "neutral"

    structure = ("uptrend" if score >= 3 else
                 "downtrend" if score <= -3 else "choppy")

    return MarketMood(
        bias                = bias,
        gap_pct             = round(gap_pct, 3),
        structure           = structure,
        block_bullish_until = None,
        block_bearish_until = None,
    )
