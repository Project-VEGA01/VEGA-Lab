![VEGA Lab — NIFTY and SENSEX signal replay](assets/vega.svg)

**Write a trading rule. Replay the same market. See what changed.** VEGA Lab lets you edit two built-in strategies or bring your own and test them with virtual credits on fictional NIFTY and SENSEX candles.

[**Download VEGA Lab ↓**](https://github.com/Project-VEGA01/VEGA-Lab/archive/refs/heads/main.zip) · [Write a strategy](PAPER.md) · [Six-chart reversal](#six-chart-reversal) · [EMA 200 crossover](#ema-200-crossover) · [Share feedback](https://github.com/Project-VEGA01/VEGA-Lab/issues/new)

Extract the ZIP and open **`demo/paper.html`** in a browser. Everything runs on your computer. The browser demo needs no installation, sign-in or API key.

## Paper trading

Choose **Reversal**, **False start** or **Sideways**. Change S1’s candle strength or S2’s EMA gap and select **Run paper test**. Compare the result with the previous run on that scenario. Move the slider to inspect each simulated option purchase or sale.

![Offline paper trading with a strategy editor, synthetic candles and simulated option fills](assets/paper.png)

Try this in **My rules**. It closes a position after five candles and waits for a confirmed crossover to enter again.

```text
EXIT if held >= 5
CALL if flat and s2_call
PUT if flat and s2_put
```

Save and import rules as text, adjust fees and slippage, or download the order history as a CSV. For your own Python code, start with [the example strategy](examples/my_strategy.py) and follow [the paper trading guide](PAPER.md#bring-your-own-python-strategy). Run only Python files you trust.

Each run uses 1,000 virtual credits and one fictional option unit at a time. The simulator uses the next candle’s open and illustrative costs. The scenarios test how the rules behave and cannot establish profitability.

## Six-chart reversal

Open **Signal replay** or **`demo/index.html`** to study a decision. Four of five checks have passed. **Would you wait for the next candle?** Hide the checks, record your answer and select **Next minute** to see how S1 responds.

![S1 replay with six charts, four checks passed and the final confirmation pending](assets/six-chart.png)

| Check | What S1 looks for |
| --- | --- |
| 01 · Reversal | A reversal pattern at support on either index |
| 02 · Agreement | Both NIFTY and SENSEX show a bullish pattern |
| 03 · Calls | Both call options turn up at support |
| 04 · Puts | Both put options turn down at resistance |
| 05 · Confirmation | All six charts continue in the expected direction on the next closed minute |

The demo follows a call entry and a mirrored exit. Frame 21 shows the setup. Frame 22 confirms it. Frames 35 and 36 show the opposite sequence. Use the slider or arrow keys to see the candles in order. Each chart keeps its own price scale.

## EMA 200 crossover

A small crossing can disappear on the next candle. S2 compares the close with a 200-period exponential moving average (EMA). A large enough move confirms immediately. A smaller move gets up to three minutes to widen. Crossing back cancels the pending signal.

Try **S2 · EMA 200** at 13:04. Switch the minimum gap between **0** and **1** to see the same price produce two different decisions. With the gap set to **1**, select **Jump to confirmation** to see why the crossing at 13:08 qualifies at 13:10.

<details>
<summary>See the EMA experiment</summary>

![Synthetic closing prices crossing the EMA and its shaded minimum gap](assets/ema.png)

The first 200 prices equal 100 to initialize the average. Both the curve and the decisions come from Python. Changing the gap switches between four runs of the same prices.

</details>

## Run the code

Python 3.10 or newer. The demo and tests use the standard library. From the extracted folder, run the following commands with your Python interpreter.

```sh
python -m unittest discover -q
python research_s1_visual.py --demo --with-paper --out outputs/replay
python ema_demo.py
```

The second command writes a new local replay and its input file. Choose a fresh output folder each time to preserve earlier runs. See [the replay guide](GUIDE.md) for the input format, timing rules and a small experiment you can modify.

| Explore the source | Start here |
| --- | --- |
| Paper trading | [Synthetic markets](paper.py) · [Rules and account](paper_engine.js) · [Browser controls](paper_view.js) |
| Six-chart decisions | [State transitions](s1_research_engine.py) · [Zone detection](s1_research_zones.py) · [Candle patterns](strategy_zone.py) |
| EMA decisions | [Crossover logic](ema_entry.py) · [Synthetic experiment](ema_demo.py) |
| Browser replay | [Exporter](research_s1_visual.py) · [Viewer](s1_replay_viewer.html) |

## Feedback

[Open an issue](https://github.com/Project-VEGA01/VEGA-Lab/issues/new) with the experiment, frame or time, what you expected and what you saw. A synthetic example is enough. Keep account details, credentials and trading records out of issues.

VEGA Lab has no broker connection, live market feed or real-money order routing.
