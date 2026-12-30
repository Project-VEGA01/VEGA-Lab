"""Tests for the synthetic feed, reference rules and opt-in local Python extension."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from paper import (ROOT, SCENARIOS, build_market, crossover_signals, export_paper,
                   indicators, market, plugin_signals, reversal_signals)
from research_s1_visual import export_visual


class PaperTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_fixed_streams_and_synchronized_clock(self):
        for name in SCENARIOS:
            specs, frames = market(name)
            self.assertEqual(len(frames), 96)
            for now, bars in frames:
                self.assertEqual(set(bars), {s.role for s in specs})
                for spec in specs:
                    bar = bars[spec.role]
                    self.assertEqual(spec.provenance, "fixture")
                    self.assertEqual(bar.instrument_id, spec.instrument_id)
                    self.assertEqual(now, bar.end)
                    self.assertTrue(bar.complete)

    def test_no_future_candles_needed(self):
        specs, frames = market("False start")
        rows = list(indicators(frames))
        for n in (1, 21, 22, 62):
            early = frames[:n]
            self.assertEqual(rows[:n], list(indicators(early)))
            self.assertEqual(reversal_signals(specs, early, .4),
                             reversal_signals(specs, frames, .4)[:n])
            self.assertEqual(crossover_signals(early, rows[:n], 1, 3),
                             crossover_signals(frames, rows, 1, 3)[:n])

    def test_python_receives_immutable_past_and_resets(self):
        file = self.tmp / "strategy.py"
        file.write_text("""
count = 0
def decide(history):
    global count
    count += 1
    assert len(history) == count
    try:
        history[-1]["close"] = 0
    except TypeError:
        pass
    else:
        raise AssertionError("history was writable")
    return "CALL" if len(history) == 1 else "WAIT"
""", encoding="utf-8")
        for session in build_market(file):
            self.assertEqual(session["custom"], ["CALL"] + ["WAIT"] * 95)

    def test_invalid_strategy_fails(self):
        path = self.tmp / "bad.py"
        for code in ("x=0", "def decide(history): return 'ORDER'"):
            path.write_text(code, encoding="utf-8")
            with self.assertRaises(ValueError):
                plugin_signals(path, [{"time": "10:00"}], ["WAIT"], ["WAIT"])

    def test_cli_does_not_run_untrusted_code(self):
        path = self.tmp / "unreviewed.py"
        path.write_text("raise RuntimeError('executed!')", encoding="utf-8")
        cmd = [sys.executable, "-B", str(ROOT / "paper.py"), "--strategy", str(path),
               "--out", str(self.tmp / "a.html")]
        proc = subprocess.run(cmd, capture_output=True, text=True, cwd=self.tmp)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("--trust-local-code", proc.stderr)
        self.assertNotIn("executed!", proc.stderr)
        self.assertFalse((self.tmp / "a.html").exists())

    def test_example_and_output_privacy(self):
        path = self.tmp / "python.html"
        export_paper(path, ROOT / "examples" / "my_strategy.py")
        text = path.read_text(encoding="utf-8")
        self.assertNotIn(str(ROOT), text)
        self.assertNotIn("def decide(", text)
        self.assertNotIn('src="http', text)
        payload = json.loads(text.split('<script id="paper-data" type="application/json">')[1]
                             .split("</script>")[0])
        self.assertFalse(payload["replay"])
        for session in payload["sessions"]:
            self.assertIn("CALL", session["custom"])
            self.assertIn("PUT", session["custom"])
        with self.assertRaises(FileExistsError):
            export_paper(path)

    def test_demo_assets_are_current(self):
        folder = self.tmp / "demo"
        export_visual(folder, demo=True, with_paper=True)
        for name in ("index.html", "paper.html", "fixture-input.json"):
            self.assertEqual((folder / name).read_bytes(), (ROOT / "demo" / name).read_bytes(), name)

    def test_external_data_cannot_enter_paper_demo(self):
        with self.assertRaisesRegex(ValueError, "synthetic"):
            export_visual(self.tmp / "bad", input_path=ROOT / "demo" / "fixture-input.json",
                          with_paper=True)


if __name__ == "__main__":
    unittest.main()
