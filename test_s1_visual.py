"""Visual exporter safety and parity checks using artificial, local candles."""

from dataclasses import asdict, replace
from datetime import datetime
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import research_s1_visual as visual
from research_s1_six_chart import (
    SOURCE_FILES, demo_tape, export_demo_tape, load_tape, replay_decisions, stable_json,
)
from s1_research_engine import CALLS, ROLES, EngineConfig, SixChartS1


TEST_TEMPLATE = ('<!doctype html><html><body><script id="vega-payload" '
                 'type="application/json">__VEGA_PAYLOAD__</script></body></html>')


def decoded(value):
    return json.loads(stable_json(value))


def embedded_payload(path, element_id="vega-payload"):
    html = Path(path).read_text(encoding="utf-8")
    prefix = f'<script id="{element_id}" type="application/json">'
    return json.loads(html.split(prefix, 1)[1].split("</script>", 1)[0])


class TraceTests(unittest.TestCase):
    def setUp(self):
        self.specs, self.frames = demo_tape()
        self.config = EngineConfig(allow_nonreal=True)

    def trace(self, frames=None, acknowledge=True):
        return visual.build_payload(
            self.specs, self.frames if frames is None else frames, self.config,
            acknowledge_fixture_fills=acknowledge,
        )

    def test_decisions_and_fixture_acknowledgements_equal_canonical_replay(self):
        for acknowledge in (False, True):
            with self.subTest(acknowledge=acknowledge):
                actual = self.trace(acknowledge=acknowledge)
                expected = replay_decisions(
                    self.specs, self.frames, self.config,
                    acknowledge_fixture_fills=acknowledge,
                )
                self.assertEqual([f["decision"] for f in actual["frames"]],
                                 expected["decisions"])
                self.assertEqual(actual["manifest"]["fixture_fill_notifications"],
                                 expected["fixture_fill_notifications"])
                self.assertEqual(actual["manifest"]["held_contract_ids_at_end"],
                                 list(expected["held_contract_ids_at_end"]))
                self.assertEqual(actual["manifest"]["action_counts"], expected["action_counts"])
        demo = self.trace()
        self.assertEqual(demo["manifest"]["action_counts"]["ENTRY_READY"], 1)
        self.assertEqual(demo["manifest"]["action_counts"]["EXIT_READY"], 1)

    def test_each_prefix_trace_matches_full_run_including_zone_state(self):
        for acknowledge in (False, True):
            full = self.trace(acknowledge=acknowledge)["frames"]
            for length in range(1, len(self.frames)):
                with self.subTest(acknowledge=acknowledge, length=length):
                    prefix = self.trace(self.frames[:length], acknowledge)["frames"]
                    self.assertEqual(prefix, full[:length])

    def test_future_price_changes_cannot_rewrite_earlier_frames(self):
        full = self.trace()["frames"]
        at, batch = self.frames[-1]
        changed = {role: replace(bar, high=bar.high * 2) for role, bar in batch.items()}
        altered = self.trace(self.frames[:-1] + [(at, changed)])["frames"]
        self.assertEqual(full[:-1], altered[:-1])

    def test_zones_are_current_copies_with_no_future_confirmation(self):
        trace = self.trace()["frames"]
        candidate_seen = confirmed_seen = False
        for frame in trace:
            at = datetime.fromisoformat(frame["observed_at"])
            for role in ROLES:
                zones = frame["active_zones"][role]
                self.assertEqual(len(zones), len({z["zone_id"] for z in zones}))
                for zone in zones:
                    self.assertTrue(zone["zone_id"].startswith(frame["bars"][role]["instrument_id"]))
                    for field in ("created_at", "confirmed_at", "departed_at", "return_started_at"):
                        if zone[field] is not None:
                            self.assertLessEqual(zone[field], at)
                    if zone["confirmed_at"] is None:
                        candidate_seen = True
                        self.assertEqual(zone["created_at"], at)
                        self.assertEqual(zone["bounces"], 0)
                    else:
                        confirmed_seen = True
        self.assertTrue(candidate_seen)
        self.assertTrue(confirmed_seen)
        first_candidate = next(frame for frame in trace
                               if frame["active_zones"][ROLES[0]])
        candidate = first_candidate["active_zones"][ROLES[0]][0]
        later = next(zone for frame in trace for zone in frame["active_zones"][ROLES[0]]
                     if zone["zone_id"] == candidate["zone_id"] and zone["confirmed_at"])
        self.assertIsNone(candidate["confirmed_at"])
        self.assertEqual(candidate["bounces"], 0)
        self.assertEqual(later["bounces"], 1)

    def test_snapshot_deduplication_prioritizes_confirmed_zone_and_copies(self):
        bot = SixChartS1(self.specs, self.config)
        for at, batch in self.frames[:22]:
            bot.feed(batch, observed_at=at)
        tracker = bot.trackers[ROLES[0]]
        confirmed = tracker.zones[0]
        tracker.pending.extend([replace(confirmed, confirmed_at=None), confirmed])
        snapshot = visual.active_zone_snapshots(bot)
        self.assertEqual(snapshot[ROLES[0]], [asdict(confirmed)])
        snapshot[ROLES[0]][0]["bounces"] = 999
        self.assertEqual(tracker.zones[0].bounces, 1)

    def test_demo_position_state_is_recorded_after_fill_acknowledgement(self):
        trace = self.trace()["frames"]
        contracts = [spec.instrument_id for spec in self.specs if spec.role in CALLS]
        for frame in trace:
            if frame["decision"]["action"] == "ENTRY_READY":
                self.assertEqual(frame["held_contract_ids"], contracts)
            elif frame["decision"]["action"] == "EXIT_READY":
                self.assertEqual(frame["held_contract_ids"], [])

    def test_incomplete_and_mismatched_frames_keep_canonical_blocked_decisions(self):
        at, batch = self.frames[22]
        missing = dict(batch)
        del missing[ROLES[-1]]
        forming = dict(batch)
        forming[ROLES[-1]] = replace(forming[ROLES[-1]], complete=False)
        wrong_contract = dict(batch)
        wrong_contract[ROLES[-1]] = replace(wrong_contract[ROLES[-1]], instrument_id="other")
        for broken in (missing, forming, wrong_contract):
            frames = self.frames[:22] + [(at, broken)]
            actual = self.trace(frames)
            expected = replay_decisions(self.specs, frames, self.config,
                                        acknowledge_fixture_fills=True)
            self.assertEqual(actual["frames"][-1]["decision"]["action"], "BLOCKED_DATA")
            self.assertEqual([f["decision"] for f in actual["frames"]], expected["decisions"])
            self.assertEqual(actual["frames"][-1]["active_zones"],
                             actual["frames"][-2]["active_zones"])
            self.assertTrue(actual["frames"][-1]["held_contract_ids"])

    def test_real_proxy_synthetic_and_mixed_data_cannot_receive_demo_ack(self):
        for provenance in ("real", "proxy", "synthetic"):
            for all_roles in (False, True):
                specs = [replace(spec, provenance=provenance)
                         if all_roles or spec.role == ROLES[0] else spec
                         for spec in self.specs]
                with self.assertRaisesRegex(ValueError, "fixture-only"):
                    visual.build_payload(specs, self.frames, self.config,
                                         acknowledge_fixture_fills=True)


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="vega-s1-visual-test-")
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.template = self.root / "template.html"
        self.template.write_text(TEST_TEMPLATE, encoding="utf-8", newline="\n")
        self.specs, self.frames = demo_tape()

    def export(self, out=None, **kwargs):
        return visual.export_visual(out or self.root / "new-run",
                                    template_path=self.template, **kwargs)

    def tape(self, specs=None, *, name="input.json", frames=None):
        path = self.root / name
        # Deliberately include CRLF and a trailing newline: hash original bytes.
        content = stable_json(export_demo_tape(
            self.specs if specs is None else specs,
            self.frames if frames is None else frames,
        ))
        path.write_bytes((content.replace("\n", "\r\n") + "\r\n").encode("utf-8"))
        return path

    def test_schema_identity_and_exact_source_and_fixture_hashes(self):
        payload = self.export(demo=True)
        html = self.root / "new-run" / visual.HTML_NAME
        parsed = embedded_payload(html)
        self.assertEqual(parsed, decoded(payload))
        self.assertEqual(parsed["schema"], "vega-six-chart-visual-v1")
        self.assertIs(parsed["fixture"], True)
        self.assertEqual(parsed["specs"], decoded([asdict(s) for s in self.specs]))
        self.assertEqual(parsed["config"], decoded(asdict(EngineConfig(allow_nonreal=True))))
        self.assertEqual(set(parsed["frames"][0]),
                         {"observed_at", "bars", "decision", "active_zones", "held_contract_ids"})
        manifest = parsed["manifest"]
        source_names = {*SOURCE_FILES, "ema_entry.py", "ema_demo.py", "research_s1_visual.py", "s1_replay_viewer.html"}
        self.assertEqual(set(manifest["source_sha256"]), source_names)
        for name, digest in manifest["source_sha256"].items():
            path = self.template if name == "s1_replay_viewer.html" else Path(visual.__file__).with_name(name)
            self.assertEqual(digest, hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(manifest["source_sha256_before"], manifest["source_sha256_after"])
        fixture = html.with_name("fixture-input.json")
        self.assertEqual(manifest["data_sha256"], hashlib.sha256(fixture.read_bytes()).hexdigest())
        self.assertEqual(manifest["data_sha256_before"], manifest["data_sha256_after"])
        specs, frames, digest = load_tape(fixture)
        self.assertEqual(specs, self.specs)
        self.assertEqual(frames, self.frames)
        self.assertEqual(digest, manifest["data_sha256"])
        self.assertIs(manifest["source_unchanged"], True)
        self.assertIs(manifest["data_unchanged"], True)
        for flag in ("pnl_computed",
                     "live_trading_enabled_by_this_runner", "provenance_independently_verified"):
            self.assertIs(manifest[flag], False)
        self.assertEqual(set(p.name for p in html.parent.iterdir()),
                         {visual.HTML_NAME, "fixture-input.json"})

    def test_fixture_input_requires_opt_in_and_never_acknowledges_fills(self):
        path = self.tape()
        with self.assertRaisesRegex(ValueError, "opt-in"):
            self.export(input_path=path)
        self.assertFalse((self.root / "new-run").exists())
        with patch.object(SixChartS1, "acknowledge_entry_fill", side_effect=AssertionError("unexpected fill")), \
             patch.object(SixChartS1, "acknowledge_exit_fill", side_effect=AssertionError("unexpected fill")):
            payload = self.export(input_path=path, allow_nonreal=True)
        actions = [f["decision"]["action"] for f in payload["frames"]]
        self.assertIn("ENTRY_READY", actions)
        self.assertIn("ENTRY_EXPIRED", actions)
        self.assertNotIn("EXIT_READY", actions)
        self.assertTrue(all(f["held_contract_ids"] == [] for f in payload["frames"]))
        self.assertEqual(payload["manifest"]["fixture_fill_notifications"], [])
        self.assertFalse(payload["manifest"]["automatic_fill_acknowledgements"])
        self.assertIn("Signal review only", payload["position_mode"])
        expected = replay_decisions(self.specs, self.frames, EngineConfig(allow_nonreal=True))
        self.assertEqual([f["decision"] for f in payload["frames"]], expected["decisions"])
        self.assertEqual(payload["manifest"]["data_sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertFalse((self.root / "new-run" / "fixture-input.json").exists())

    def test_declared_real_input_keeps_identities_and_never_acknowledges_fills(self):
        # Relabeling artificial data tests the declared-real code path only;
        # these candles remain a test fixture, not real-market evidence.
        specs = [replace(spec, provenance="real", strike=(23150 if spec.role.startswith("NIFTY")
                                                        else 74500) if spec.strike else None)
                 for spec in self.specs]
        path = self.tape(specs)
        before = path.read_bytes()
        with patch.object(SixChartS1, "acknowledge_entry_fill", side_effect=AssertionError("unexpected fill")), \
             patch.object(SixChartS1, "acknowledge_exit_fill", side_effect=AssertionError("unexpected fill")):
            payload = self.export(input_path=path)
        self.assertFalse(payload["fixture"])
        self.assertFalse(payload["config"]["allow_nonreal"])
        self.assertEqual(payload["specs"], [asdict(spec) for spec in specs])
        expected = replay_decisions(specs, self.frames, EngineConfig())
        self.assertEqual([f["decision"] for f in payload["frames"]], expected["decisions"])
        self.assertTrue(all(f["held_contract_ids"] == [] for f in payload["frames"]))
        self.assertEqual(payload["manifest"]["data_sha256"], hashlib.sha256(before).hexdigest())
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse(payload["manifest"]["pnl_computed"])

    def test_proxy_synthetic_and_mixed_input_have_fixture_label(self):
        for provenance in ("proxy", "synthetic", "real"):
            specs = [replace(spec, provenance=provenance) if spec.role == ROLES[0] else spec
                     for spec in self.specs]
            path = self.tape(specs, name=f"{provenance}.json")
            payload = self.export(self.root / provenance, input_path=path, allow_nonreal=True)
            self.assertTrue(payload["fixture"])
            self.assertEqual(payload["manifest"]["fixture_fill_notifications"], [])

    def test_existing_directory_or_file_is_never_overwritten(self):
        payload = self.export(demo=True)
        out = self.root / "new-run"
        before = {p.name: p.read_bytes() for p in out.iterdir()}
        with self.assertRaises(FileExistsError):
            self.export(out, demo=True)
        self.assertEqual({p.name: p.read_bytes() for p in out.iterdir()}, before)
        existing = self.root / "existing-file"
        existing.write_bytes(b"keep me")
        with self.assertRaises(FileExistsError):
            self.export(existing, demo=True)
        self.assertEqual(existing.read_bytes(), b"keep me")
        empty = self.root / "empty"
        empty.mkdir()
        with self.assertRaises(FileExistsError):
            self.export(empty, demo=True)
        self.assertEqual(list(empty.iterdir()), [])
        self.assertEqual(payload["manifest"]["frames"], len(self.frames))

    def test_template_marker_must_appear_exactly_once(self):
        for template in ("<html>missing</html>", TEST_TEMPLATE + "__VEGA_PAYLOAD__"):
            self.template.write_text(template, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "exactly one"):
                self.export(demo=True)
            self.assertFalse((self.root / "new-run").exists())

    def test_hostile_identifiers_are_safe_and_round_trip_verbatim(self):
        hostile = '</script><script>alert("x")</script>&<>\u2028\u2029'
        specs = [replace(spec, instrument_id=spec.instrument_id + hostile) for spec in self.specs]
        ids = {spec.role: spec.instrument_id for spec in specs}
        frames = [(at, {role: replace(bar, instrument_id=ids[role]) for role, bar in batch.items()})
                  for at, batch in self.frames]
        path = self.tape(specs, frames=frames)
        payload = self.export(input_path=path, allow_nonreal=True)
        html = (self.root / "new-run" / visual.HTML_NAME).read_text(encoding="utf-8")
        self.assertEqual(html.count("<script"), 1)
        self.assertEqual(html.count("</script>"), 1)
        self.assertNotIn(hostile, html)
        encoded = visual.script_safe_json(payload)
        for character in "<>&\u2028\u2029":
            self.assertNotIn(character, encoded)
        for escape in ("\\u003c", "\\u003e", "\\u0026", "\\u2028", "\\u2029"):
            self.assertIn(escape, encoded)
        self.assertEqual(embedded_payload(self.root / "new-run" / visual.HTML_NAME), decoded(payload))
        self.assertEqual(json.loads(encoded)["specs"][0]["instrument_id"], specs[0].instrument_id)

    def test_changed_source_or_template_hash_prevents_publication(self):
        before = visual.source_fingerprints(self.template)
        for name in before:
            changed = dict(before, **{name: "0" * 64})
            with self.subTest(name=name), \
                 patch.object(visual, "source_fingerprints", side_effect=[before, changed]):
                with self.assertRaisesRegex(RuntimeError, "source changed"):
                    self.export(demo=True)
            self.assertFalse((self.root / "new-run").exists())

    def test_template_change_between_hash_and_read_prevents_publication(self):
        before = visual.source_fingerprints(self.template)
        self.template.write_bytes((TEST_TEMPLATE + "<!-- changed -->").encode("utf-8"))
        with patch.object(visual, "source_fingerprints", return_value=before):
            with self.assertRaisesRegex(RuntimeError, "source changed"):
                self.export(demo=True)
        self.assertFalse((self.root / "new-run").exists())

    def test_input_change_during_replay_prevents_publication(self):
        path = self.tape()
        original_build = visual.build_payload

        def change_input(*args, **kwargs):
            payload = original_build(*args, **kwargs)
            path.write_bytes(path.read_bytes() + b"\n")
            return payload

        with patch.object(visual, "build_payload", side_effect=change_input):
            with self.assertRaisesRegex(RuntimeError, "input data changed"):
                self.export(input_path=path, allow_nonreal=True)
        self.assertFalse((self.root / "new-run").exists())

    def cli(self, *args):
        # The parent owns the real HTML template. This subprocess uses a
        # temporary template without creating or editing that parent file.
        code = ("import sys; from pathlib import Path; import research_s1_visual as v; "
                "v.TEMPLATE_PATH = Path(sys.argv[1]); v.main(sys.argv[2:])")
        return subprocess.run([sys.executable, "-B", "-c", code, str(self.template), *map(str, args)],
                              cwd=Path(visual.__file__).parent, capture_output=True, text=True)

    def test_cli_demo_and_input_round_trip_with_immutable_output(self):
        demo, review = self.root / "demo", self.root / "review"
        command = ("--demo", "--out", demo)
        completed = self.cli(*command)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("NOT_profit_backtest", completed.stdout)
        before = {p.name: p.read_bytes() for p in demo.iterdir()}
        repeated = self.cli(*command)
        self.assertNotEqual(repeated.returncode, 0)
        self.assertIn("output already exists", repeated.stderr)
        self.assertEqual({p.name: p.read_bytes() for p in demo.iterdir()}, before)
        completed = self.cli("--input", demo / "fixture-input.json", "--allow-nonreal", "--out", review)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = embedded_payload(review / visual.HTML_NAME)
        self.assertEqual(payload["manifest"]["fixture_fill_notifications"], [])
        self.assertTrue(all(frame["held_contract_ids"] == [] for frame in payload["frames"]))
        self.assertFalse(payload["manifest"]["pnl_computed"])

    def test_cli_requires_one_source_and_new_output_argument(self):
        for args in (("--out", self.root / "out"), ("--demo",),
                     ("--demo", "--input", "anything.json", "--out", self.root / "out")):
            result = self.cli(*args)
            self.assertEqual(result.returncode, 2)
        self.assertFalse((self.root / "out").exists())

    def test_actual_template_cli_embedding_decisions_hashes_and_hostile_input(self):
        template_path = Path(visual.__file__).with_name("s1_replay_viewer.html")
        if not template_path.is_file():
            self.skipTest("parent-owned HTML template has not been added yet")
        template_bytes = template_path.read_bytes()
        template = template_bytes.decode("utf-8")
        self.assertEqual(template.count(visual.PAYLOAD_MARKER), 1)
        script = Path(visual.__file__)
        hostile = '</script><script>alert("x")</script>&<>\u2028\u2029'
        specs = [replace(spec, instrument_id=spec.instrument_id + hostile) for spec in self.specs]
        ids = {spec.role: spec.instrument_id for spec in specs}
        frames = [(at, {role: replace(bar, instrument_id=ids[role]) for role, bar in batch.items()})
                  for at, batch in self.frames]
        hostile_path = self.tape(specs, name="actual-template-hostile.json", frames=frames)
        for label, args, expected_specs, expected_frames, acknowledge in (
            ("demo", ["--demo"], self.specs, self.frames, True),
            ("hostile", ["--input", str(hostile_path), "--allow-nonreal"], specs, frames, False),
        ):
            with self.subTest(mode=label):
                out = self.root / f"actual-template-{label}"
                result = subprocess.run(
                    [sys.executable, "-B", str(script), *args, "--out", str(out)],
                    cwd=script.parent, capture_output=True, text=True,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                path = out / visual.HTML_NAME
                payload = embedded_payload(path, "vega-data")
                self.assertEqual(payload["schema"], visual.SCHEMA)
                self.assertEqual(payload["specs"], decoded([asdict(s) for s in expected_specs]))
                self.assertEqual(set(payload), {"schema", "title", "fixture", "specs", "config",
                                                "position_mode", "manifest", "frames"})
                expected = replay_decisions(expected_specs, expected_frames,
                                            EngineConfig(allow_nonreal=True),
                                            acknowledge_fixture_fills=acknowledge)
                self.assertEqual([frame["decision"] for frame in payload["frames"]],
                                 decoded(expected["decisions"]))
                manifest = payload["manifest"]
                self.assertEqual(manifest["source_sha256"]["s1_replay_viewer.html"],
                                 hashlib.sha256(template_bytes).hexdigest())
                self.assertEqual(manifest["source_sha256_before"], manifest["source_sha256_after"])
                data_path = out / "fixture-input.json" if acknowledge else hostile_path
                self.assertEqual(manifest["data_sha256"], hashlib.sha256(data_path.read_bytes()).hexdigest())
                self.assertFalse(manifest["pnl_computed"])
                self.assertEqual("ema_demo" in manifest, acknowledge)
                # Every template byte is preserved except the single data marker.
                self.assertEqual(path.read_bytes(), visual.render_html(template, payload).encode("utf-8"))
                html = path.read_text(encoding="utf-8")
                self.assertEqual(html.count("<script"), template.count("<script"))
                self.assertEqual(html.count("</script>"), template.count("</script>"))
                self.assertNotIn(hostile, html)
        self.assertEqual(template_path.read_bytes(), template_bytes)

    def test_empty_input_does_not_create_an_output_directory(self):
        path = self.tape(frames=[])
        with self.assertRaisesRegex(ValueError, "no frames"):
            self.export(input_path=path, allow_nonreal=True)
        self.assertFalse((self.root / "new-run").exists())


if __name__ == "__main__":
    unittest.main()
