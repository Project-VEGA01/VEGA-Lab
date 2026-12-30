"""Generate an EMA200 experiment on synthetic closes with no external data."""
from datetime import datetime, timedelta, timezone
from math import isfinite

from ema_entry import EMAEntryState

PERIOD = 200
# A flat warm-up makes the initial average exactly 100. The visible segment
# contains a brief excursion, a sustained recovery, and a sharp reversal.
SEED = (100.0,) * PERIOD
CLOSES = (98.7, 98.3, 98.9, 99.6, 100.2, 99.5, 99.2, 99.7, 100.3, 100.6,
          101.4, 102.0, 101.6, 102.4, 102.1, 101.8, 100.6, 98.4, 98.1, 97.8)
START = datetime(2000, 1, 3, 13, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))


def replay(closes=CLOSES, minimum=1.0):
    """Evaluate a completed close before moving on to the following minute."""
    if not isfinite(minimum) or minimum < 0:
        raise ValueError("Expected a finite, nonnegative minimum")
    state = EMAEntryState(max_confirmation_minutes=3)
    average = sum(SEED) / PERIOD
    previous = SEED[-1], average
    rows = []
    for i, close in enumerate(closes):
        if not isfinite(close) or close <= 0:
            raise ValueError("Expected a finite positive close")
        now = START + timedelta(minutes=i)
        average += (close - average) * 2 / (PERIOD + 1)
        old = state.pending
        signal = state.update(now, close, average, previous, minimum)
        previous = close, average
        direction = signal.direction if signal else state.pending[0] if state.pending else None
        event = "quiet"
        if signal:
            event = "delayed" if signal.delayed else "immediate"
        elif state.pending:
            event = "pending"
        elif old:
            event = "cleared"
        rows.append(dict(time=now.strftime("%H:%M"), close=close, ema=round(average, 5),
                         distance=round(close - average, 5), event=event, side=direction,
                         crossing=signal.crossing_ts.strftime("%H:%M") if signal else None))
    return rows


def scenarios():
    return {str(n): replay(minimum=n) for n in (0, 0.5, 1, 2)}


if __name__ == "__main__":
    print("IST     Close    EMA200    Event       Direction")
    for row in replay():
        print(f"{row['time']}  {row['close']:6.2f}   {row['ema']:7.3f}   "
              f"{row['event']:<11} {row['side'] or '-'}")
