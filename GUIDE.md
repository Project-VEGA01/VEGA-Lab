# Replay guide

This guide covers the signal viewer. For virtual trades, editable rules and custom Python strategies, see [Paper trading](PAPER.md).

## What a frame means

A candle labelled 10:20 covers the minute that begins at 10:20 in India. VEGA can first evaluate its completed values at 10:21. The clock shows that observation time. A common source of misleading backtests is using the closing price before that minute ends. This is called *look-ahead bias*.

For S1 the first four checks use one completed minute. The fifth uses the very next minute. A small candle can confirm the move if its direction agrees. A candle with equal open and close cannot confirm it. The price does not need to break the previous high. Missing, stale or mismatched inputs can prevent a signal.

The bundled demo acknowledges the call entry without assuming a price, so you can see the corresponding exit. External inputs only produce signals. If the entry is never acknowledged it expires. A setup disappearing in that mode is expected.

## Try a failed confirmation

[The fixture](demo/fixture-input.json) contains six synthetic price streams. Save the following as `experiment.py` in the project folder and run it with Python. It changes one call candle at frame 22 into a doji, a candle whose opening and closing prices are equal.

```python
import json
from pathlib import Path
from research_s1_visual import export_visual

source = Path("demo/fixture-input.json")
data = json.loads(source.read_text(encoding="utf-8"))
bar = data["frames"][21]["bars"]["NIFTY_CE"]
bar["close"] = bar["open"]

target = Path("outputs/doji.json")
target.parent.mkdir(exist_ok=True)
with target.open("x", encoding="utf-8") as output:
    json.dump(data, output)

replay = export_visual("outputs/doji", input_path=target, allow_nonreal=True)
print(replay["frames"][21]["decision"]["action"])
```

The script prints `CONFIRMATION_FAILED`. Open `outputs/doji/index.html` and advance to frame 22 to see which chart broke the agreement. The bundled demo stays unchanged.

## Input conventions

- Use the schema in the fixture. Each chart has a unique instrument ID, a role, a tick size and a source label. Option charts also have fixed strikes and expiries.
- Each frame has an observation time and six candles. Each candle has its instrument ID, start time, open, high, low, close and completion flag. Use timestamps with the Indian offset of +05:30 and increasing whole minutes.
- The importer requires explicit permission for synthetic, fixture and proxy inputs. It verifies the declared structure. The source label alone cannot verify authenticity.
- The exporter embeds input candles in the HTML. Keep exports made from private inputs on your device. Review notes stay in the browser tab until you download them or close it.

## Inspect an EMA decision

```python
from ema_demo import replay

for bar in replay(minimum=1.0):
    if bar["event"] in ("delayed", "immediate"):
        print(bar["crossing"], bar["time"], bar["side"])
```

At 13:08 a crossing begins. At 13:10 the move has widened enough to confirm. At 13:17 a bearish move clears the gap on its first close. Each row uses only prices available through that minute.

[Back to VEGA Lab](README.md)
