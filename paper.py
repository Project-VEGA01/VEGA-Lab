"""Build a standalone paper market with synthetic prices and optional local Python signals."""
import argparse
from math import sin
from pathlib import Path
from runpy import run_path
from types import MappingProxyType

from ema_entry import EMAEntryState
from research_s1_six_chart import demo_tape
from s1_research_engine import EngineConfig, SixChartS1
from s1_research_zones import Bar, MINUTE, ZoneConfig

ROOT = Path(__file__).resolve().parent
ACTIONS = ("WAIT", "CALL", "PUT", "EXIT")
SCENARIOS = {
    "Reversal": "A steady drop, a six-chart reversal and a second swing.",
    "False start": "The first bounce loses momentum and breaks down again.",
    "Sideways": "Small moves repeatedly cross the long average.",
}
BODIES = (.25, .4, .75, 1.2)
GAPS = (0, 1, 2, 4)


def market(name):
    """96 contiguous minutes. The six streams are related by construction."""
    specs, frames = demo_tape()
    if name not in SCENARIOS:
        raise ValueError("Unknown synthetic session")
    keep = {"Reversal": 36, "False start": 22, "Sideways": 0}[name]
    start = frames[0][0] - MINUTE
    frames = frames[:keep]
    bases = (500, 820, 100, 144, 107, 152)
    factors = (1, 1.85, .60, .70, -.55, -.80)
    for i in range(keep, 96):
        j = i - keep
        if name == "Reversal":
            delta = 3.8 - 1.5 * min(j + 1, 11) + 1.55 * min(max(j - 10, 0), 21)
            delta -= 1.25 * max(j - 31, 0)
            delta += 1.5 * sin(j / 2)
        elif name == "False start":
            delta = -17.8 - 1.22 * min(j + 1, 15) + .96 * min(max(j - 14, 0), 44)
            delta -= .9 * max(j - 58, 0)
            delta += 1.2 * sin(j / 1.9)
        else:
            delta = 2.9 * sin(j / 3.5) + 1.4 * sin(j * 1.53)
        bars = {}
        for slot, spec in enumerate(specs):
            prior = frames[-1][1][spec.role].close if frames else bases[slot]
            noise = (.55 if slot else .15) * sin(1.71 * i + slot)
            drift = -.02 * j if slot >= 2 else 0
            op = round(prior + .11 * sin(i + slot), 2)
            close = round(bases[slot] + factors[slot] * delta + noise + drift, 2)
            high = round(max(op, close) + .3 + abs(noise), 2)
            low = round(min(op, close) - .38, 2)
            bars[spec.role] = Bar(spec.instrument_id, start + i * MINUTE, op, high, low, close)
        frames.append((start + (i + 1) * MINUTE, bars))
    return specs, frames


def reversal_signals(specs, frames, body):
    """Reference signals use the public engine independently of user overrides."""
    engine = SixChartS1(specs, EngineConfig(
        allow_nonreal=True, zone=ZoneConfig(pattern_body_atr=body)))
    events = []
    for now, bars in frames:
        d = engine.feed(bars, observed_at=now)
        if d.action == "BLOCKED_DATA":
            raise ValueError(d.reason)
        # Record the reference lifecycle even if a user's rule ignores the event.
        # This acknowledgement has no price. The paper ledger handles all prices.
        if d.action == "ENTRY_READY":
            engine.acknowledge_entry_fill(d.decision_id, filled_at=now,
                                          contract_ids=[bars["NIFTY_CE"].instrument_id])
            events.append("CALL")
        elif d.action == "EXIT_READY":
            engine.acknowledge_exit_fill(d.decision_id, filled_at=now)
            events.append("EXIT")
        else:
            events.append("WAIT")
    return events


def indicators(frames):
    # All moving averages start with 200 artificial, flat closes at 500.
    averages = {9: 500., 20: 500., 200: 500.}
    previous = 500.
    for now, bars in frames:
        index = bars["NIFTY_INDEX"]
        call, put = bars["NIFTY_CE"], bars["NIFTY_PE"]
        row = dict(time=now.strftime("%H:%M"), open=index.open, high=index.high, low=index.low,
                   close=index.close, previous=previous, sensex=bars["SENSEX_INDEX"].close,
                   call_open=call.open, put_open=put.open, call=call.close, put=put.close,
                   sensex_call=bars["SENSEX_CE"].close, sensex_put=bars["SENSEX_PE"].close)
        for period, average in averages.items():
            averages[period] = average + (index.close - average) * 2 / (period + 1)
            row[f"ema{period}"] = averages[period]
        previous = index.close
        yield row


def crossover_signals(frames, rows, gap, delay):
    state = EMAEntryState("confirm_later" if delay else "cross", max_confirmation_minutes=3)
    previous = (500., 500.)
    events = []
    for (now, _), row in zip(frames, rows, strict=True):
        close, average = row["close"], row["ema200"]
        signal = state.update(now, close, average, previous, gap)
        events.append("WAIT" if not signal else "CALL" if signal.direction == "bullish" else "PUT")
        previous = close, average
    return events


def plugin_signals(path, rows, s1, s2):
    # This is an explicit CLI-only trust boundary, not a Python sandbox.
    # A fresh module per session avoids carrying the example's state forward.
    decide = run_path(str(path)).get("decide")
    if not callable(decide):
        raise ValueError("The selected strategy must define decide(history)")
    history, signals = [], []
    for row, first, second in zip(rows, s1, s2, strict=True):
        history.append(MappingProxyType(dict(row, s1=first, s2=second)))
        action = decide(tuple(history))
        if type(action) is not str or action not in ACTIONS:
            raise ValueError(f"At {row['time']} decide must return one of {ACTIONS}")
        signals.append(action)
    return signals


def build_market(strategy=None):
    result = []
    for name, description in SCENARIOS.items():
        specs, frames = market(name)
        rows = list(indicators(frames))
        s1 = {str(b): reversal_signals(specs, frames, b) for b in BODIES}
        s2 = {f"{gap}/{wait}": crossover_signals(frames, rows, gap, wait)
              for gap in GAPS for wait in (0, 3)}
        signals = plugin_signals(strategy, rows, s1["0.4"], s2["1/3"]) if strategy else None
        result.append(dict(name=name, description=description, rows=rows, s1=s1, s2=s2,
                           custom=signals))
    return result


def export_paper(path, strategy=None, *, link_replay=False):
    from research_s1_visual import script_safe_json
    path = Path(path)
    if path.exists() or path.is_symlink():
        raise FileExistsError("Choose a new file to avoid overwriting an earlier run")
    if path.suffix.lower() != ".html":
        raise ValueError("Choose an .html output file")
    if strategy is not None and (strategy.suffix != ".py" or not strategy.is_file()):
        raise ValueError("Select a local Python strategy file")
    payload = dict(sessions=build_market(strategy), replay=link_replay)
    template = (ROOT / "paper_view.html").read_text(encoding="utf-8")
    for name, content in (("PAYLOAD", script_safe_json(payload)),
                          ("ENGINE", (ROOT / "paper_engine.js").read_text(encoding="utf-8")),
                          ("VIEW", (ROOT / "paper_view.js").read_text(encoding="utf-8"))):
        marker = f"__PAPER_{name}__"
        if template.count(marker) != 1:
            raise ValueError("Missing or repeated paper template marker")
        template = template.replace(marker, content)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as out:
        out.write(template)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--strategy", type=Path, help="Run a trusted local Python file with decide(history)")
    cli.add_argument("--trust-local-code", action="store_true",
                     help="I reviewed this Python file and trust it to run with my permissions")
    cli.add_argument("--out", required=True, type=Path, help="New .html file")
    args = cli.parse_args()
    if args.strategy and not args.trust_local_code:
        cli.error("Python runs with your permissions. Review the file before adding --trust-local-code.")
    try:
        export_paper(args.out, args.strategy)
    except (ValueError, OSError) as exc:
        cli.error(str(exc))
    print("Open in a browser:", args.out.resolve())


if __name__ == "__main__":
    main()
