"""Identify reversal candles using the current and preceding bars."""
from math import isfinite

MIN_BODY_NIFTY = 8
MIN_BODY_SENSEX = 25


def detect_reversal_pattern(candles_ohlc, instrument="NIFTY", *, min_body=None):
    """
    Detect bullish or bearish reversal pattern on the LAST candle
    (or last 3 candles for morning/evening star).

    Returns dict with:
      direction    : "bullish" or "bearish"
      pattern      : pattern name
      pattern_high : high of the pattern candle (for N+1 confirmation)
      pattern_low  : low  of the pattern candle (for N+1 confirmation)
      depth        : how many candles the pattern uses (1, 2, or 3)
      logic        : WHY this pattern signals reversal

    Or None if no pattern detected. Research callers may supply a positive
    finite min_body in this chart's own price units. Omitting it preserves
    the original index-specific thresholds and all existing runner behavior.
    """
    if len(candles_ohlc) < 3:
        return None

    is_nifty = "NIFTY" in instrument.upper()
    if min_body is None:
        min_body = MIN_BODY_NIFTY if is_nifty else MIN_BODY_SENSEX
    elif not isfinite(min_body) or min_body <= 0:
        raise ValueError("min_body must be positive and finite")

    # Current and previous candles
    o,  h,  l,  c  = candles_ohlc[-1]
    po, ph, pl, pc = candles_ohlc[-2]
    ppo, pph, ppl, ppc = candles_ohlc[-3]

    body      = abs(c  - o)
    prev_body = abs(pc - po)
    prev_rng  = ph - pl
    rng       = h  - l

    upper_wick = h - max(o, c)
    lower_wick = min(o, c) - l

    def result(direction, pattern, depth, logic):
        return {
            "direction"   : direction,
            "pattern"     : pattern,
            "pattern_high": h,          # confirmation: N+1 must close above this
            "pattern_low" : l,          # confirmation: N+1 must close below this
            "depth"       : depth,
            "logic"       : logic,
        }

    # ── MORNING STAR (depth=3, bullish) — check 3-candle first ─
    if len(candles_ohlc) >= 3:
        body3  = abs(ppc - ppo)
        body2  = abs(pc  - po)
        rng3   = pph - ppl
        star_ok  = (body2 < body3 * 0.40 and rng3 > 0)
        c1_bear  = (ppc < ppo and body3 >= min_body
                    and rng3 > 0 and body3 / rng3 >= 0.50)
        c3_bull  = (c > o and body >= min_body)
        c3_above = c > (ppo + ppc) / 2
        if c1_bear and star_ok and c3_bull and c3_above:
            return result("bullish", "morning_star", 3,
                "3-candle reversal: (1) Large bearish candle — sellers "
                "in control. (2) Small body doji — sellers exhausted, "
                "indecision. (3) Buyers take control, closing above "
                "the midpoint of candle 1. Seller energy is gone.")

    # ── EVENING STAR (depth=3, bearish) ──────────────────────
    if len(candles_ohlc) >= 3:
        body3  = abs(ppc - ppo)
        body2  = abs(pc  - po)
        rng3   = pph - ppl
        star_ok  = (body2 < body3 * 0.40 and rng3 > 0)
        c1_bull  = (ppc > ppo and body3 >= min_body
                    and rng3 > 0 and body3 / rng3 >= 0.50)
        c3_bear  = (c < o and body >= min_body)
        c3_below = c < (ppo + ppc) / 2
        if c1_bull and star_ok and c3_bear and c3_below:
            return result("bearish", "evening_star", 3,
                "3-candle reversal: (1) Large bullish candle — buyers "
                "in control. (2) Small body doji — buyers exhausted, "
                "indecision. (3) Sellers take control, closing below "
                "the midpoint of candle 1. Buyer energy is gone.")

    # ── BULLISH ENGULFING (depth=2) ───────────────────────────
    if (c > o and pc < po
            and body >= min_body
            and o <= pc and c >= po
            and body > prev_body * 0.8):
        return result("bullish", "bullish_engulfing", 2,
            "The previous candle showed sellers in control. "
            "Buyers stepped in and absorbed ALL selling pressure, "
            "then pushed above the previous open. Every seller "
            "from that candle is now underwater.")

    # ── BEARISH ENGULFING (depth=2) ───────────────────────────
    if (c < o and pc > po
            and body >= min_body
            and o >= pc and c <= po
            and body > prev_body * 0.8):
        return result("bearish", "bearish_engulfing", 2,
            "The previous candle showed buyers in control. "
            "Sellers stepped in and overwhelmed ALL buying pressure, "
            "then pushed below the previous open. Every buyer "
            "from that candle is now underwater.")

    # ── PIERCING LINE (depth=2, bullish) ─────────────────────
    if (pc < po and prev_body >= min_body
            and prev_rng > 0 and prev_body / prev_rng >= 0.40
            and o < pl
            and c > (po + pc) / 2 and c < po
            and body >= min_body):
        return result("bullish", "piercing_line", 2,
            "The bears pushed for new lows (gap down open). "
            "Buyers rejected those new lows decisively, closing "
            "above the previous candle's midpoint. Bears tried "
            "harder and still lost — strong buying defense.")

    # ── DARK CLOUD COVER (depth=2, bearish) ──────────────────
    if (pc > po and prev_body >= min_body
            and prev_rng > 0 and prev_body / prev_rng >= 0.40
            and o > ph
            and c < (po + pc) / 2 and c > po
            and body >= min_body):
        return result("bearish", "dark_cloud_cover", 2,
            "The bulls pushed for new highs (gap up open). "
            "Sellers rejected those new highs decisively, closing "
            "below the previous candle's midpoint. Bulls tried "
            "harder and still lost — strong selling defense.")

    # ── BULLISH HARAMI (depth=2) ───────
    if (pc < po and prev_body >= min_body
            and c > o
            and min(o, c) > pc and max(o, c) < po
            and body <= prev_body * 0.5):
        return result("bullish", "bullish_harami", 2,
            "The previous candle was a strong bearish move. This one's "
            "entire range sits inside it — a sudden, sharp contraction. "
            "The selling that drove the big move has abruptly run out "
            "of energy, and buyers found room to push back within it.")

    # ── BEARISH HARAMI (depth=2) ───────
    if (pc > po and prev_body >= min_body
            and c < o
            and min(o, c) > po and max(o, c) < pc
            and body <= prev_body * 0.5):
        return result("bearish", "bearish_harami", 2,
            "The previous candle was a strong bullish move. This one's "
            "entire range sits inside it — a sudden, sharp contraction. "
            "The buying that drove the big move has abruptly run out "
            "of energy, and sellers found room to push back within it.")

    # ── HAMMER (depth=1) ────────────────
    # Shape only — direction comes from where it sits (location check)
    # and what led into it (prior run), same as every other pattern.
    if (rng >= min_body
            and lower_wick >= body * 2
            and lower_wick >= rng * 0.5
            and upper_wick <= rng * 0.1):
        return result("bullish", "hammer", 1,
            "Sellers pushed price sharply lower during this candle, but "
            "buyers stepped in hard and drove it all the way back up to "
            "close near the top. The long lower wick shows sellers were "
            "completely rejected at the low.")

    # ── SHOOTING STAR (depth=1) ─────────
    if (rng >= min_body
            and upper_wick >= body * 2
            and upper_wick >= rng * 0.5
            and lower_wick <= rng * 0.1):
        return result("bearish", "shooting_star", 1,
            "Buyers pushed price sharply higher during this candle, but "
            "sellers stepped in hard and drove it all the way back down "
            "to close near the bottom. The long upper wick shows buyers "
            "were completely rejected at the high.")

    # ── BULLISH DOMINANCE (depth=1, fallback) ─────────────────
    if (c > o and body >= min_body
            and rng > 0 and body / rng >= 0.60
            and upper_wick <= rng * 0.25
            and lower_wick <= rng * 0.25):
        return result("bullish", "bullish_dominance", 1,
            "Buyers controlled the entire candle — open near low, "
            "close near high, minimal wicks. No seller could get "
            "traction at any point during this candle.")

    # ── BEARISH DOMINANCE (depth=1, fallback) ─────────────────
    if (c < o and body >= min_body
            and rng > 0 and body / rng >= 0.60
            and upper_wick <= rng * 0.25
            and lower_wick <= rng * 0.25):
        return result("bearish", "bearish_dominance", 1,
            "Sellers controlled the entire candle — open near high, "
            "close near low, minimal wicks. No buyer could push back "
            "at any point during this candle.")

    return None
