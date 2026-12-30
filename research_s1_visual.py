"""Export an offline, self-contained six-chart S1 decision replay.

Only --demo acknowledges artificial fixture fills, without prices or P&L.
Every --input run is signal review only, including explicitly allowed fixtures.
The existing engine owns all strategy decisions; this module records snapshots.
"""

import argparse
from collections import Counter
from dataclasses import asdict
import hashlib
import json
from pathlib import Path

from ema_demo import scenarios
from research_s1_six_chart import (
    SOURCE_FILES, demo_tape, export_demo_tape, json_default, load_tape, stable_json,
)
from s1_research_engine import CALLS, ROLES, EngineConfig, SixChartS1


SCHEMA = "vega-six-chart-visual-v1"
PAYLOAD_MARKER = "__VEGA_PAYLOAD__"
TEMPLATE_PATH = Path(__file__).resolve().with_name("s1_replay_viewer.html")
HTML_NAME = "index.html"
VISUAL_SOURCE_FILES = (*SOURCE_FILES, "ema_demo.py", "ema_entry.py", "research_s1_visual.py", "s1_replay_viewer.html")


def source_fingerprints(template_path=None):
    """Hash the actual strategy, exporter and template bytes used for this run."""
    root = Path(__file__).resolve().parent
    template = Path(template_path) if template_path is not None else TEMPLATE_PATH
    return {
        name: hashlib.sha256(
            (template if name == "s1_replay_viewer.html" else root / name).read_bytes()
        ).hexdigest()
        for name in VISUAL_SOURCE_FILES
    }


def active_zone_snapshots(bot):
    """Copy current confirmed zones and fresh candidates, never final-run zones.

    asdict recursively copies the frozen snapshots. A later confirmation,
    departure, bounce or invalidation cannot change an earlier output frame.
    Confirmed zones take priority if an ID appears in both tracker lists.
    """
    result = {}
    for role in ROLES:
        tracker = bot.trackers[role]
        seen, zones = set(), []
        for zone in (*tracker.zones, *tracker.pending):
            if zone.zone_id not in seen:
                seen.add(zone.zone_id)
                zones.append(asdict(zone))
        result[role] = zones
    return result


def build_payload(specs, frames, config, *, acknowledge_fixture_fills=False):
    """Feed whole frames, then apply the canonical fixture-only acknowledgements.

    held_contract_ids records state after the optional demo acknowledgement.
    Decision evidence remains exactly the engine's original asdict snapshot.
    """
    specs = list(specs)
    if acknowledge_fixture_fills and any(s.provenance != "fixture" for s in specs):
        raise ValueError("automatic fill acknowledgements are fixture-only; never real fills")
    bot = SixChartS1(specs, config)
    trace, notifications = [], []
    for observed_at, batch in frames:
        decision = bot.feed(batch, observed_at=observed_at)
        snapshot = {
            "observed_at": observed_at.isoformat(),
            "bars": {role: asdict(bar) for role, bar in batch.items()},
            "decision": asdict(decision),
            "active_zones": active_zone_snapshots(bot),
        }
        if acknowledge_fixture_fills and decision.action == "ENTRY_READY":
            contracts = [bot.specs[role].instrument_id for role in CALLS]
            bot.acknowledge_entry_fill(
                decision.decision_id, filled_at=decision.as_of, contract_ids=contracts,
            )
            notifications.append({"kind": "fixture_entry_ack_no_price_or_pnl",
                                  "at": decision.as_of, "contracts": contracts})
        elif acknowledge_fixture_fills and decision.action == "EXIT_READY":
            bot.acknowledge_exit_fill(decision.decision_id, filled_at=decision.as_of)
            notifications.append({"kind": "fixture_exit_ack_no_price_or_pnl",
                                  "at": decision.as_of})
        snapshot["held_contract_ids"] = list(bot.held_contract_ids)
        trace.append(snapshot)
    if not trace:
        raise ValueError("input contains no frames")
    position_mode = (
        "Artificial demo: ready entry and exit signals receive simulated fill "
        "acknowledgements to illustrate position state. No prices or P&L are modeled."
        if acknowledge_fixture_fills else
        "Signal review only: ready signals receive no automatic fill acknowledgements; "
        "no positions, executable prices or P&L are inferred from the input."
    )
    return {
        "schema": SCHEMA,
        "title": "VEGA S1 - Six-chart visual replay",
        "fixture": any(spec.provenance != "real" for spec in specs),
        "specs": [asdict(spec) for spec in specs],
        "config": asdict(config),
        "position_mode": position_mode,
        "manifest": {
            "kind": "six_chart_visual_replay_NOT_profit_backtest",
            "status": ("ARTIFICIAL_DEMO_DECISION_REVIEW_NO_PNL"
                       if acknowledge_fixture_fills else "INPUT_DECISION_REVIEW_NO_PNL"),
            "declared_provenance": {spec.role: spec.provenance for spec in specs},
            "provenance_independently_verified": False,
            "frames": len(trace),
            "action_counts": dict(Counter(frame["decision"]["action"] for frame in trace)),
            "fixture_fill_notifications": notifications,
            "held_contract_ids_at_end": list(bot.held_contract_ids),
            "data_gap_while_holding": bot.data_gap_while_holding,
            "automatic_fill_acknowledgements": acknowledge_fixture_fills,
            "pnl_computed": False,
            "live_trading_enabled_by_this_runner": False,
        },
        "frames": trace,
    }


def script_safe_json(payload):
    """Escape HTML delimiters and JavaScript line separators inside JSON."""
    encoded = json.dumps(payload, default=json_default, ensure_ascii=False,
                         allow_nan=False, separators=(",", ":"))
    for character, escape in (("<", "\\u003c"), (">", "\\u003e"), ("&", "\\u0026"),
                              ("\u2028", "\\u2028"), ("\u2029", "\\u2029")):
        encoded = encoded.replace(character, escape)
    return encoded


def render_html(template, payload):
    if template.count(PAYLOAD_MARKER) != 1:
        raise ValueError("HTML template must contain exactly one __VEGA_PAYLOAD__ marker")
    return template.replace(PAYLOAD_MARKER, script_safe_json(payload))


def export_visual(out, *, demo=False, input_path=None, allow_nonreal=False,
                  template_path=None, with_paper=False):
    """Publish only to a newly created directory after all validation succeeds."""
    if demo == (input_path is not None):
        raise ValueError("choose exactly one of demo or input_path")
    if with_paper and not demo:
        raise ValueError("paper trading uses only the synthetic demo")
    out = Path(out)
    if out.exists() or out.is_symlink():
        raise FileExistsError("output already exists; use a new directory")
    template_path = Path(template_path) if template_path is not None else TEMPLATE_PATH
    before = source_fingerprints(template_path)
    template_bytes = template_path.read_bytes()
    if hashlib.sha256(template_bytes).hexdigest() != before["s1_replay_viewer.html"]:
        raise RuntimeError("source changed while reading the HTML template")
    template = template_bytes.decode("utf-8")
    if template.count(PAYLOAD_MARKER) != 1:
        raise ValueError("HTML template must contain exactly one __VEGA_PAYLOAD__ marker")
    fixture_bytes = None
    if demo:
        specs, frames = demo_tape()
        fixture_bytes = stable_json(export_demo_tape(specs, frames)).encode("utf-8")
        data_hash = hashlib.sha256(fixture_bytes).hexdigest()
        input_label = "artificial_fixture"
    else:
        input_path = Path(input_path)
        specs, frames, data_hash = load_tape(input_path)
        input_label = input_path.name
    config = EngineConfig(allow_nonreal=demo or allow_nonreal)
    payload = build_payload(specs, frames, config, acknowledge_fixture_fills=demo)
    after = source_fingerprints(template_path)
    if before != after:
        raise RuntimeError("source changed during replay; do not publish mixed-version results")
    data_after = hashlib.sha256(
        fixture_bytes if demo else input_path.read_bytes()
    ).hexdigest()
    if data_hash != data_after:
        raise RuntimeError("input data changed during replay; do not publish mixed-data results")
    payload["manifest"].update({
        "input": input_label,
        "source_sha256": before,
        "source_sha256_before": before,
        "source_sha256_after": after,
        "source_unchanged": True,
        "data_sha256": data_hash,
        "data_sha256_before": data_hash,
        "data_sha256_after": data_after,
        "data_unchanged": True,
    })
    if demo:
        payload["manifest"]["ema_demo"] = scenarios()
        if with_paper:
            payload["manifest"]["paper_demo"] = True
    html_bytes = render_html(template, payload).encode("utf-8")
    out.mkdir(parents=True, exist_ok=False)
    # Exclusive creation also rejects an unexpected file appearing during publication.
    with (out / HTML_NAME).open("xb") as destination:
        destination.write(html_bytes)
    if fixture_bytes is not None:
        with (out / "fixture-input.json").open("xb") as destination:
            destination.write(fixture_bytes)
    if with_paper:
        from paper import export_paper
        export_paper(out / 'paper.html', link_replay=True)
    return payload


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--demo", action="store_true", help="artificial mechanics demonstration")
    source.add_argument("--input", type=Path, help="explicit six-stream JSON; signal review only")
    parser.add_argument("--allow-nonreal", action="store_true",
                        help="explicitly allow fixture, synthetic or proxy input")
    parser.add_argument("--out", required=True, type=Path, help="NEW output directory")
    parser.add_argument("--with-paper", action="store_true", help="include synthetic paper trading with --demo")
    args = parser.parse_args(argv)
    payload = export_visual(args.out, demo=args.demo, input_path=args.input,
                            allow_nonreal=args.allow_nonreal, with_paper=args.with_paper)
    print(stable_json({"kind": payload["manifest"]["kind"], "frames": len(payload["frames"]),
                       "fixture": payload["fixture"], "pnl_computed": False,
                       "output": str((args.out / HTML_NAME).resolve())}))


if __name__ == "__main__":
    main()
