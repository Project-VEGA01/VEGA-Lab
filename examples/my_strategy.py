"""Copy to local/my_strategy.py and edit decide. No packages or credentials needed."""


def decide(history):
    # Only completed candles are passed in. The newest one is last.
    bar = history[-1]
    if len(history) < 2:
        return "WAIT"
    before = history[-2]
    if before["ema9"] <= before["ema20"] and bar["ema9"] > bar["ema20"]:
        return "CALL"
    if before["ema9"] >= before["ema20"] and bar["ema9"] < bar["ema20"]:
        return "PUT"
    return "WAIT"
