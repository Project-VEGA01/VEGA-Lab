"""Offline six-chart decision replay and bounded configuration manifest.

This is NOT a P&L/optimization runner. No order placement, prices inferred from
indices, account access, carry-state writes or changes to live switches.
"""

import argparse
from collections import Counter
from dataclasses import asdict
from datetime import date, datetime, time, timedelta, timezone
import hashlib
from itertools import product
import json
from pathlib import Path

from s1_research_engine import ChartSpec, EngineConfig, SixChartS1, ROLES, CALLS, PUTS
from s1_research_zones import Bar, MINUTE, ZoneConfig

SOURCE_FILES = (
    "research_s1_six_chart.py", "s1_research_engine.py", "s1_research_zones.py",
    "strategy_zone.py", "signal_engine.py",
)


def json_default(value):
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    raise TypeError(f"not JSON serializable: {type(value).__name__}")


def stable_json(value):
    return json.dumps(value, default=json_default, sort_keys=True, indent=2)


def source_fingerprints():
    root = Path(__file__).resolve().parent
    return {name: hashlib.sha256((root / name).read_bytes()).hexdigest()
            for name in SOURCE_FILES}


def bounded_grid():
    """Exactly 64 predeclared variants; none selected by observed returns."""
    grid = []
    for padding, width, lookback, mood, fvg in product(
            (.05, .15, .30, .50), ("wick_to_body", "extreme_band"),
            (8, 12), (False, True), (False, True)):
        config = EngineConfig(
            zone=ZoneConfig(padding_atr=padding, width_method=width, run_lookback=lookback),
            use_mood_veto=mood, use_consolidation_veto=fvg,
        )
        grid.append({"name": f"s1-six-chart-{len(grid):02d}", "config": asdict(config)})
    assert len(grid) == 64
    return grid


def demo_tape():
    """Intentionally mirrored fixtures to test mechanics, NEVER market evidence."""
    specs = [ChartSpec(r, "fixture:" + r, .05, "fixture",
                       None if r.endswith("INDEX") else (500 if r.startswith("NIFTY") else 820),
                       None if r.endswith("INDEX") else date(2000, 1, 6)) for r in ROLES]
    start = datetime(2000, 1, 3, 10, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    prices = [(200 - 2 * i, 200.5 - 2 * i, 197.5 - 2 * i, 198 - 2 * i)
              for i in range(20)]
    prices += [(159.8, 162.5, 159.5, 162.3), (162.1, 162.4, 162.0, 162.2)]
    close = 162.2
    for _ in range(12):
        prices.append((close, close + 2.2, close - .2, close + 2))
        close += 2
    prices += [(close + .2, close + .5, close - 2.7, close - 2.4),
               (close - 2.3, close - 2.2, close - 2.5, close - 2.4)]
    frames = []
    # Different synthetic price levels and candle shapes make it possible
    # to follow the same event across the six panels. Exact reversals and
    # confirmations remain synchronized by construction.
    bases = (500, 820, 100, 144, 85, 118)
    scales = (1.0, 1.85, .6, .7, .55, .8)
    wiggles = (0, .15, -.35, .35, .1, -.85, .4, .25, -.05, .2)
    for i, values in enumerate(prices):
        bars = {}
        for slot, role in enumerate(ROLES):
            o, h, l, c = values
            if 0 < i < 18 or 23 <= i < 32:
                phase = (i + 3 * slot) % len(wiggles)
                c += wiggles[phase]
                o += wiggles[phase - 1]
                if phase == 5:
                    o = c + (.5 if i < 18 else -.5)
                h = max(o, c) + .4 + abs(wiggles[phase - 1])
                l = min(o, c) - .4 - abs(wiggles[phase])
            def scale(price):
                return round(bases[slot] + scales[slot] * (price - 180), 2)
            if role in PUTS:
                o, h, l, c = 400 - o, 400 - l, 400 - h, 400 - c
            bars[role] = Bar("fixture:" + role, start + i * MINUTE, *map(scale, (o, h, l, c)))
        frames.append((start + (i + 1) * MINUTE, bars))
    return specs, frames


def load_tape(path):
    raw = Path(path).read_bytes()
    payload = json.loads(raw)
    if payload.get("schema") != "vega-six-chart-bars-v1":
        raise ValueError("expected schema vega-six-chart-bars-v1")
    specs = []
    for item in payload["charts"]:
        item = dict(item)
        if item.get("expiry") is not None:
            item["expiry"] = date.fromisoformat(item["expiry"])
        specs.append(ChartSpec(**item))
    frames = []
    for frame in payload["frames"]:
        observed_at = datetime.fromisoformat(frame["observed_at"])
        bars = {}
        for role, record in frame["bars"].items():
            record = dict(record)
            record["start"] = datetime.fromisoformat(record["start"])
            bars[role] = Bar(**record)
        frames.append((observed_at, bars))
    if not frames:
        raise ValueError("input contains no frames")
    return specs, frames, hashlib.sha256(raw).hexdigest()


def replay_decisions(specs, frames, config, *, acknowledge_fixture_fills=False):
    if acknowledge_fixture_fills and any(s.provenance != "fixture" for s in specs):
        raise ValueError("automatic fill acknowledgements are fixture-only; never real fills")
    bot = SixChartS1(specs, config)
    decisions, notifications = [], []
    for observed_at, batch in frames:
        decision = bot.feed(batch, observed_at=observed_at)
        decisions.append(asdict(decision))
        if acknowledge_fixture_fills and decision.action == "ENTRY_READY":
            contracts = [bot.specs[r].instrument_id for r in CALLS]
            bot.acknowledge_entry_fill(decision.decision_id, filled_at=decision.as_of,
                                       contract_ids=contracts)
            notifications.append({"kind": "fixture_entry_ack_no_price_or_pnl",
                                  "at": decision.as_of, "contracts": contracts})
        elif acknowledge_fixture_fills and decision.action == "EXIT_READY":
            bot.acknowledge_exit_fill(decision.decision_id, filled_at=decision.as_of)
            notifications.append({"kind": "fixture_exit_ack_no_price_or_pnl", "at": decision.as_of})
    return {
        "kind": "six_chart_decision_replay_NOT_profit_backtest",
        "declared_provenance": {s.role: s.provenance for s in specs},
        "provenance_independently_verified": False,
        "config": asdict(config),
        "frames": len(decisions),
        "action_counts": dict(Counter(d["action"] for d in decisions)),
        "reason_counts": dict(Counter(d["reason"] for d in decisions)),
        "decisions": decisions,
        "fixture_fill_notifications": notifications,
        "held_contract_ids_at_end": bot.held_contract_ids,
        "data_gap_while_holding": bot.data_gap_while_holding,
        "pnl_computed": False,
        "live_trading_enabled_by_this_runner": False,
        "limitations": [
            "No executable price, cost, affordability, stop-loss or profit model.",
            "A ready signal is not an order or a fill.",
            "Strict synchronous minutes; no cross-chart lag allowance in this first version.",
            "One frozen set of six chart identities per replay; no silent ATM switching.",
            "Optional filters and zone thresholds are unoptimized research hypotheses.",
            "Mirrored resistance/exit colour rules and fail-closed dojis are explicit defaults.",
        ],
    }


def export_demo_tape(specs, frames):
    return {"schema": "vega-six-chart-bars-v1", "charts": [asdict(s) for s in specs],
            "frames": [{"observed_at": observed_at,
                        "bars": {r: asdict(b) for r, b in batch.items()}}
                       for observed_at, batch in frames]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--demo", action="store_true", help="synthetic mechanics demonstration")
    source.add_argument("--input", type=Path, help="explicit six-stream JSON input")
    parser.add_argument("--allow-nonreal", action="store_true")
    parser.add_argument("--out", required=True, type=Path, help="NEW output directory")
    args = parser.parse_args()
    before = source_fingerprints()
    if args.out.exists():
        raise FileExistsError("output already exists; use a new directory")
    if args.demo:
        specs, frames = demo_tape()
        tape = export_demo_tape(specs, frames)
        data_hash = hashlib.sha256(stable_json(tape).encode("utf-8")).hexdigest()
    else:
        specs, frames, data_hash = load_tape(args.input)
    config = EngineConfig(allow_nonreal=args.demo or args.allow_nonreal)
    result = replay_decisions(specs, frames, config, acknowledge_fixture_fills=args.demo)
    after = source_fingerprints()
    if before != after:
        raise RuntimeError("source changed during replay; do not publish mixed-version results")
    manifest = {"source_sha256": before, "data_sha256": data_hash,
                "input": "artificial_fixture" if args.demo else args.input.name,
                "grid_status": "DECLARED_NOT_RUN", "grid_size": 64}
    args.out.mkdir(parents=True, exist_ok=False)
    for name, content in [("manifest.json", manifest), ("decisions.json", result),
                          ("declared-grid.json", bounded_grid())]:
        (args.out / name).write_text(stable_json(content) + "\n", encoding="utf-8", newline="\n")
    if args.demo:
        # Persist exact bytes whose hash is in manifest (no implicit newline).
        (args.out / "fixture-input.json").write_text(stable_json(tape), encoding="utf-8", newline="\n")
    summary = {k: result[k] for k in ("kind", "frames", "action_counts", "pnl_computed")}
    summary["output"] = str(args.out.resolve())
    print(stable_json(summary))


if __name__ == "__main__":
    main()
