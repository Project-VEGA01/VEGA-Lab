# Paper trading in VEGA Lab

Extract the [project ZIP](https://github.com/Project-VEGA01/VEGA-Lab/archive/refs/heads/main.zip) and open **`demo/paper.html`** in a browser. The file works offline. All three sessions use fictional candles. You need no account, API token or money.

## Try one change

1. Choose **S1** and **Reversal**. The first test runs when you open the page.
2. Click **Start**, then use **Next bar** or drag the slider. At 10:22 the six charts have confirmed the signal. Step ahead to see the simulated purchase in the order history.
3. Click **End**. Change the minimum candle body from 0.40 to 1.20 and click **Run paper test**. The stricter rule skips the example. Compare the new result to the previous run.
4. Choose **S2** and **Sideways**. Compare an EMA gap of zero with a gap of two points. Try immediate confirmation and then a three-minute wait.
5. Choose **My rules** to write a strategy. Select **Save rules** to download the text, scenario, indicator settings and costs. **Import .txt** loads that file into the current editor. Select **Run paper test** to apply it. Unsaved edits stay in this tab and disappear on reload.

Each tab keeps its own settings. **Reset settings** restores the current tab. The market scenario is shared across tabs. **Download CSV** saves the simulated fills visible at the slider position. At the end of a session it includes every fill.

## Write rules in the browser

A rule has an action, the word `if` and a condition. The first match wins. A line beginning with `#` is a comment. If no line matches, the position stays as it is.

```text
# Leave after five candles. Only take fresh S2 signals when flat.
EXIT if held >= 5
CALL if flat and s2_call
PUT if flat and s2_put
```

| Action | Effect at the next opening price |
| --- | --- |
| `CALL` | Hold one fictional Nifty call |
| `PUT` | Hold one fictional Nifty put |
| `EXIT` | Sell the current option if one is held |
| `WAIT` | Leave the position unchanged |

Repeating the current direction adds no units. Switching directions sells the existing option before purchasing the other one. Purchases that exceed available cash are skipped.

Compare numbers with `>`, `>=`, `<`, `<=`, `==` or `!=`. Combine conditions with `and` and `or`. The interpreter groups `and` first. Use spaces around the words. This small rule language accepts up to 3,000 characters. It has no functions, parentheses or arithmetic. For more complex logic use the Python example below.

| Field | Meaning at the completed candle |
| --- | --- |
| `open high low close previous change` | Nifty index prices, previous close and change from that close |
| `ema9 ema20 ema200` | Nifty exponential moving averages, seeded with 200 fictional closes of 500 |
| `sensex call put sensex_call sensex_put` | Sensex index, Nifty call and put, Sensex call and put closing prices |
| `s1_entry s1_exit` | S1 reference call entry or opposite six-chart exit |
| `s2_call s2_put` | S2 confirmed bullish or bearish crossover |
| `flat in_call in_put` | Whether the paper account is empty, holding a call or holding a put |
| `held entry premium` | Candles held including the fill bar, actual simulated purchase price, current option close. Zero when flat |

S1 uses the public six-chart engine. Its minimum body is expressed as a multiple of average true range, a measure of recent candle movement. The S1 reference sequence assumes it took each confirmed call and waited for its opposite exit. If your rules skip or close that trade early, the reference sequence still continues independently. Use `in_call` or `flat` to check your actual paper position.

S2 uses the public EMA 200 entry engine. The editable gap sets how many points beyond the average count as confirmation. With delayed confirmation enabled, a weak cross gets three further candles to widen. The default paper strategy switches sides on the next confirmed opposite signal.

## Bring your own Python strategy

Copy [examples/my_strategy.py](examples/my_strategy.py) to `local/my_strategy.py` in the extracted project. Create the `local` folder first. That folder is ignored by Git. Edit the copy and save it. You can keep multiple files and select one per run.

```python
def decide(history):
    bar = history[-1]
    if bar["s1"] == "EXIT":
        return "EXIT"
    if bar["s1"] == "CALL" and bar["ema9"] < bar["ema20"]:
        return "CALL"
    return "WAIT"
```

**Only run Python you have reviewed and trust.** It runs with your operating system permissions and can read files or contact the network. The browser never executes a Python file. A Python strategy runs locally only when explicitly selected. Keep credentials out of strategies.

With Python 3.10 or newer, run this from the project folder after reviewing your file.

```sh
python paper.py --strategy local/my_strategy.py --trust-local-code --out outputs/my-test.html
```

Open `outputs/my-test.html` and choose **Python**. This report also includes the built-in strategies for comparison. Edit your source and choose a fresh output name for the next run.

- VEGA calls `decide(history)` once per completed minute. It passes a tuple of read-only rows through the current candle. The last item, `history[-1]`, is the newest.
- Each row contains the price and average fields above plus `time` (the close in Indian time), `call_open`, `put_open`, `s1` and `s2`. The latter two are the default reference signals. Each is an action string.
- Return exactly `"CALL"`, `"PUT"`, `"EXIT"` or `"WAIT"`. The browser applies costs and handles the position. Python receives price history and signals only. The browser-only position fields are unavailable to the Python callback.
- The generated report embeds the signals and synthetic candles. It omits your source file and its path. Keep the report private if your signals are sensitive.

## How the simulation counts trades

Each test starts with 1,000 virtual credits and can hold a single fictional option unit. Both indexes and all four option charts are scripted together. Only the Nifty options are used for simulated fills. This exercise cannot establish profitability.

Signals use closed one-minute candles. The next candle opens at the same clock boundary. Its opening option price supplies the simulated fill, so the order appears when the replay advances. Slippage raises the buy price and reduces the sell price. The fee applies once per side. A switch incurs both costs on each side. The defaults are illustrative, with no tax schedule, exchange charges or broker-specific rates.

Account value equals cash plus the closing price of the held unit. Net credits measure the change from the starting account value. Maximum drawdown is the largest decline from a prior peak at candle close. The last bar is reserved for closing any position at its open. Signals from the final two closes are ignored. The model assumes immediate and complete fills at the adjusted opening price.

## Rebuild and test

```sh
python research_s1_visual.py --demo --with-paper --out outputs/demo
python -m unittest discover -q
node --test test_paper.js
```

The last command uses Node.js 20 or newer to test the browser’s accounting and rule interpreter. Node is optional for running the demo. The original [signal replay](GUIDE.md) remains separate. External replay inputs are never fed into this paper market.

[Back to VEGA Lab](README.md)
