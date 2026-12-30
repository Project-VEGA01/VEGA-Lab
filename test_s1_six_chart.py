"""Offline acceptance tests. Artificial candles are not profit evidence."""

import dataclasses
import hashlib
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime, time, timedelta, timezone

from signal_engine import FVGConsolidationTracker
from strategy_zone import detect_reversal_pattern
from s1_research_zones import (
    Bar, CausalZoneTracker, ChartEvidence, MINUTE, ResearchFVGTracker,
    ZoneConfig, ZoneSnapshot,
)
from s1_research_engine import ChartSpec, EngineConfig, SixChartS1, ROLES, PUTS, CALLS
from research_s1_six_chart import bounded_grid, demo_tape, replay_decisions

IST = timezone(timedelta(hours=5, minutes=30))
START = datetime(2000, 1, 3, 10, 0, tzinfo=IST)
TEST_ZONE_CONFIG = ZoneConfig(atr_period=3, run_lookback=3, run_min_atr=0.5,
                              pattern_body_atr=0.2, padding_atr=0.1)


def bar(i, o, h, l, c, instrument_id="test", **kwargs):
    return Bar(instrument_id, START + i * MINUTE, o, h, l, c, **kwargs)


def specs(provenance="fixture"):
    return [ChartSpec(r, "fixture:" + r, 0.05, provenance,
                      None if r.endswith("INDEX") else 100,
                      None if r.endswith("INDEX") else date(2000, 1, 6)) for r in ROLES]


def engine(**kwargs):
    return SixChartS1(specs(), EngineConfig(zone=TEST_ZONE_CONFIG,
                                          allow_nonreal=True, **kwargs))


def frame(i, direction="bullish", small=False):
    result = {}
    for r in ROLES:
        positive = (direction == "bullish") != (r in PUTS)
        close = 100 + (0.01 if small else 2) * (1 if positive else -1)
        result[r] = bar(i, 100, 103, 97, close, "fixture:" + r)
    return result


def evidence_for(r, at, direction="bullish", *, located=True, pattern="bullish_dominance"):
    d = SixChartS1.expected_direction(r, direction)
    z = ZoneSnapshot(r + ":zone", "support" if d == "bullish" else "resistance",
                     95, 105, at, None, 2) if located else None
    return ChartEvidence("fixture:" + r, at, pattern, d, 1,
                         "fresh_reversal" if located else None, z, 2, False, "fixture")


def mock_evidence(bot, i, direction="bullish", missing_zone=(), missing_pattern=()):
    """Isolate state-machine tests; separate tests exercise the real detectors."""
    for r, tracker in bot.trackers.items():
        e = evidence_for(r, START + (i + 1) * MINUTE, direction, located=r not in missing_zone)
        if r in missing_pattern:
            e = dataclasses.replace(e, direction=None, pattern=None)
        tracker.feed = lambda b, observed_at, e=e: e


class BarAndConfigTests(unittest.TestCase):
    def test_complete_requires_actual_boolean(self):
        with self.assertRaises(ValueError):
            bar(0, 100, 101, 99, 100, complete="false")

    def test_bad_ohlc_and_nonfinite_are_rejected(self):
        for values in [(100, 99, 98, 100), (100, 101, 99, float("nan")), (0, 1, 0, 1)]:
            with self.assertRaises(ValueError):
                bar(0, *values)

    def test_naive_and_nonminute_times_rejected(self):
        for start in [START.replace(tzinfo=None), START + timedelta(seconds=1)]:
            with self.assertRaises(ValueError):
                Bar("test", start, 100, 101, 99, 100)

    def test_zone_config_rejects_invalid_thresholds(self):
        for config in [dict(atr_period=1), dict(padding_atr=-1),
                       dict(run_min_atr=float("nan")), dict(width_method="magic")]:
            with self.assertRaises(ValueError):
                ZoneConfig(**config)

    def test_six_distinct_contracts_required(self):
        with self.assertRaises(ValueError):
            SixChartS1(specs()[:-1], EngineConfig(allow_nonreal=True))
        ss = specs()
        ss[-1] = dataclasses.replace(ss[-1], instrument_id=ss[-2].instrument_id)
        with self.assertRaises(ValueError):
            SixChartS1(ss, EngineConfig(allow_nonreal=True))

    def test_proxy_inputs_rejected_by_default(self):
        for kind in ["fixture", "synthetic", "proxy"]:
            with self.assertRaises(ValueError):
                SixChartS1(specs(kind))

    def test_options_need_strike_and_expiry(self):
        with self.assertRaises(ValueError):
            ChartSpec("NIFTY_CE", "contract", .05, "real")


class PatternReuseTests(unittest.TestCase):
    def test_legacy_default_threshold_unchanged(self):
        candles = [(100, 101, 99, 100), (100, 101, 99, 100), (100, 104.1, 99.9, 104)]
        self.assertIsNone(detect_reversal_pattern(candles))
        found = detect_reversal_pattern(candles, min_body=1)
        self.assertEqual(found["pattern"], "bullish_dominance")
        self.assertIsNone(detect_reversal_pattern(candles))

    def test_morning_star_not_blacklisted_in_detector(self):
        candles = [(110, 111, 99, 100), (100, 101, 98, 99.9), (100, 108, 99, 107)]
        self.assertEqual(detect_reversal_pattern(candles, min_body=1)["pattern"], "morning_star")

    def test_legacy_and_explicit_threshold_match_across_random_candles(self):
        rng = random.Random(431)
        candles = []
        for _ in range(200):
            o, c = rng.uniform(100, 130), rng.uniform(100, 130)
            candles.append((o, max(o, c) + 1, min(o, c) - 1, c))
            for instrument, threshold in [("NIFTY", 8), ("SENSEX", 25)]:
                self.assertEqual(detect_reversal_pattern(candles, instrument),
                                 detect_reversal_pattern(candles, instrument, min_body=threshold))


class FVGTests(unittest.TestCase):
    def test_later_opposite_gap_is_recorded_after_first_confirmation(self):
        bars = [(100, 101, 99, 100), (101, 104, 100, 103),
                (104, 106, 103, 105), (105, 108, 104, 107), (100, 101, 97, 98)]
        legacy, fixed = FVGConsolidationTracker(), ResearchFVGTracker()
        for b in bars:
            legacy.feed(b)
            fixed.feed(b)
        self.assertEqual(legacy.gap_history[-1]["direction"], "bullish")
        self.assertEqual(fixed.gap_history[-1]["direction"], "bearish")

    def test_confirmation_and_new_gap_on_same_bar_are_both_processed(self):
        fixed = ResearchFVGTracker()
        for b in [(100, 101, 99, 100), (101, 104, 100, 103), (104, 106, 103, 105)]:
            fixed.feed(b)
        fixed.feed((105, 108, 104.5, 107))
        self.assertEqual(len(fixed.gap_history), 2)
        self.assertTrue(fixed.gap_history[0]["confirmed"])
        self.assertFalse(fixed.gap_history[1]["confirmed"])

    def test_opposite_unconfirmed_gaps_enter_then_leave_consolidation(self):
        fixed = ResearchFVGTracker()
        # Seed exact state to test the transition without imposing impossible
        # prices solely to manufacture two non-overlapping gap geometries.
        fixed.gap_history = [
            dict(direction="bullish", gap_low=100, gap_high=110, confirmed=False),
            dict(direction="bearish", gap_low=90, gap_high=100, confirmed=False),
        ]
        self.assertTrue(fixed.feed((100, 102, 98, 100)))
        self.assertFalse(fixed.feed((90, 91, 88, 89)))
        self.assertLessEqual(len(fixed.gap_history), 2)


class ZoneTests(unittest.TestCase):
    def setUp(self):
        self.tracker = CausalZoneTracker("test", .05, TEST_ZONE_CONFIG)

    def feed(self, bars):
        return [self.tracker.feed(b, observed_at=b.end) for b in bars]

    @staticmethod
    def down_then_reversal():
        return [bar(i, *values) for i, values in enumerate([
            (110, 111, 107, 108), (108, 109, 105, 106),
            (106, 107, 103, 104), (104, 105, 101, 102),
            (102, 103, 99, 100), (99.8, 102.5, 99.5, 102.3),
            (102.1, 102.4, 102, 102.2),
        ])]

    def test_fresh_first_reversal_needs_no_earlier_bounce(self):
        results = self.feed(self.down_then_reversal()[:6])
        self.assertEqual(results[-1].location, "fresh_reversal")
        self.assertIsNone(results[-1].zone.confirmed_at)
        self.assertEqual(self.tracker.zones, [])

    def test_large_red_candle_alone_does_not_create_support(self):
        self.feed(self.down_then_reversal()[:5])
        self.assertFalse(any(z.kind == "support" for z in self.tracker.zones + self.tracker.pending))

    def test_next_small_green_confirms_zone_without_breaking_high(self):
        results = self.feed(self.down_then_reversal())
        original = results[-2].zone
        supports = [z for z in self.tracker.zones if z.kind == "support"]
        self.assertEqual(len(supports), 1)
        self.assertEqual(supports[0].bounces, 1)
        self.assertEqual(supports[0].confirmed_at, self.down_then_reversal()[-1].end)
        self.assertIsNone(original.confirmed_at)  # immutable prior snapshot

    def test_once_bounced_area_qualifies_on_later_return(self):
        self.feed(self.down_then_reversal())
        self.feed([bar(7, 102.2, 108, 102, 107), bar(8, 107, 108, 103, 104),
                   bar(9, 104, 105, 101, 102)])
        result = self.feed([bar(10, 100, 103, 99.5, 102.8)])[-1]
        self.assertEqual(result.location, "earlier_bounce")
        self.assertEqual(result.zone.bounces, 1)

    def test_adjacent_candles_inside_area_not_counted_as_separate_bounces(self):
        self.feed(self.down_then_reversal())
        initial = self.tracker.zones[0]
        for i in range(7, 12):
            self.feed([bar(i, 99.8, 100.1, 99.7, 99.9)])
        found = next(z for z in self.tracker.zones if z.zone_id == initial.zone_id)
        self.assertEqual(found.bounces, 1)

    def test_broken_zone_removed(self):
        self.feed(self.down_then_reversal())
        zone_id = self.tracker.zones[0].zone_id
        self.feed([bar(7, 99, 100, 95, 96)])
        self.assertNotIn(zone_id, [z.zone_id for z in self.tracker.zones])

    def test_overlapping_wicks_without_departure_do_not_recount_bounce(self):
        self.feed(self.down_then_reversal())
        zone_id = self.tracker.zones[0].zone_id
        for i in range(7, 13):
            self.feed([bar(i, 100, 108, 99.5, 107)])
        found = next(z for z in self.tracker.zones if z.zone_id == zone_id)
        self.assertEqual(found.bounces, 1)

    def test_expired_zone_cannot_be_reused(self):
        self.tracker = CausalZoneTracker("test", .05,
                                        dataclasses.replace(TEST_ZONE_CONFIG, max_age_minutes=2))
        self.feed(self.down_then_reversal())
        zone_id = self.tracker.zones[0].zone_id
        self.feed([bar(7, 102, 103, 101, 102), bar(8, 102, 103, 101, 102)])
        self.assertNotIn(zone_id, [z.zone_id for z in self.tracker.zones])

    def test_zone_width_freezes_after_large_later_candle(self):
        self.feed(self.down_then_reversal())
        original = self.tracker.zones[0]
        self.feed([bar(7, 103, 150, 102, 149)])
        current = next(z for z in self.tracker.zones if z.zone_id == original.zone_id)
        self.assertEqual((current.low, current.high, current.scale),
                         (original.low, original.high, original.scale))

    def test_wrong_next_colour_does_not_confirm_fresh_zone(self):
        self.feed(self.down_then_reversal()[:6])
        self.feed([bar(6, 102.3, 102.5, 100, 101)])
        self.assertFalse(any(z.kind == "support" for z in self.tracker.zones))

    def test_gap_and_new_day_reset_zone_history(self):
        self.feed(self.down_then_reversal())
        self.feed([bar(20, 100, 101, 99, 100)])
        self.assertEqual(len(self.tracker.history), 1)
        self.assertEqual(self.tracker.zones, [])
        next_day = dataclasses.replace(bar(21, 100, 101, 99, 100), start=START + timedelta(days=1))
        self.feed([next_day])
        self.assertEqual(len(self.tracker.history), 1)

    def test_future_forming_duplicate_and_wrong_contract_rejected(self):
        b = bar(0, 100, 101, 99, 100)
        for candidate, observed in [(b, b.start), (dataclasses.replace(b, complete=False), b.end),
                                     (dataclasses.replace(b, instrument_id="other"), b.end)]:
            with self.assertRaises(ValueError):
                self.tracker.feed(candidate, observed_at=observed)
        self.feed([b])
        with self.assertRaises(ValueError):
            self.feed([b])

    def test_net_upward_prior_move_does_not_qualify_as_fresh_support(self):
        bars = [bar(i, 100 + i, 102 + i, 99 + i, 101 + i) for i in range(6)]
        results = self.feed(bars)
        self.assertFalse(any(e.location == "fresh_reversal" and e.direction == "bullish"
                             for e in results))

    def test_same_scaled_prices_produce_same_pattern_and_location(self):
        original = self.feed(self.down_then_reversal())
        other = CausalZoneTracker("scaled", .5, TEST_ZONE_CONFIG)
        result = []
        for b in self.down_then_reversal():
            scaled = Bar("scaled", b.start, *(10 * v for v in b.ohlc))
            result.append(other.feed(scaled, observed_at=scaled.end))
        self.assertEqual([(e.pattern, e.location) for e in original],
                         [(e.pattern, e.location) for e in result])

    def test_prefix_decisions_do_not_depend_on_later_prices(self):
        full_bars = self.down_then_reversal() + [bar(7, 102, 150, 101, 149)]
        full = self.feed(full_bars)
        for length in range(1, len(full_bars)):
            tracker = CausalZoneTracker("test", .05, TEST_ZONE_CONFIG)
            prefix = [tracker.feed(b, observed_at=b.end) for b in full_bars[:length]]
            self.assertEqual(prefix, full[:length])


class SixChartTests(unittest.TestCase):
    def setUp(self):
        self.bot = engine()

    def setup_signal(self, **kwargs):
        mock_evidence(self.bot, 0, **kwargs)
        return self.bot.feed(frame(0), observed_at=START + MINUTE)

    def entry_ready(self):
        self.setup_signal()
        return self.bot.feed(frame(1, small=True), observed_at=START + 2 * MINUTE)

    def held(self):
        ready = self.entry_ready()
        self.bot.acknowledge_entry_fill(ready.decision_id, filled_at=ready.as_of,
                                       contract_ids=["fixture:NIFTY_CE"])

    def test_entry_waits_for_next_closed_candle_and_accepts_tiny_bodies(self):
        setup = self.setup_signal()
        self.assertEqual(setup.action, "AWAITING_CONFIRMATION")
        self.assertEqual(sum(setup.steps), 4)
        decision = self.bot.feed(frame(1, small=True), observed_at=START + 2 * MINUTE)
        self.assertEqual(decision.action, "ENTRY_READY")
        self.assertEqual(sum(decision.steps), 5)
        self.assertEqual(decision.earliest_execution_at, START + 2 * MINUTE)
        self.assertEqual(self.bot.held_contract_ids, ())

    def test_one_primary_index_zone_is_sufficient_by_default(self):
        self.assertEqual(self.setup_signal(missing_zone=("SENSEX_INDEX",)).action,
                         "AWAITING_CONFIRMATION")

    def test_all_four_options_need_zones(self):
        for role in CALLS + PUTS:
            bot = engine()
            mock_evidence(bot, 0, missing_zone=(role,))
            self.assertEqual(bot.feed(frame(0), observed_at=START + MINUTE).action, "NO_SETUP")

    def test_stricter_second_index_zone_option_is_explicit(self):
        bot = engine(both_index_zones=True)
        mock_evidence(bot, 0, missing_zone=("SENSEX_INDEX",))
        self.assertEqual(bot.feed(frame(0), observed_at=START + MINUTE).action, "NO_SETUP")

    def test_optional_consolidation_filter_blocks_entry_not_normal_exit(self):
        self.bot = engine(use_consolidation_veto=True)
        mock_evidence(self.bot, 0)
        e = dataclasses.replace(evidence_for("NIFTY_INDEX", START + MINUTE), consolidating=True)
        self.bot.trackers["NIFTY_INDEX"].feed = lambda b, observed_at: e
        self.assertEqual(self.bot.feed(frame(0), observed_at=START + MINUTE).reason,
                         "optional_consolidation_veto")
        self.bot = engine(use_consolidation_veto=True)
        self.held()
        mock_evidence(self.bot, 2, direction="bearish")
        e = dataclasses.replace(evidence_for("NIFTY_INDEX", START + 3 * MINUTE, "bearish"),
                                consolidating=True)
        self.bot.trackers["NIFTY_INDEX"].feed = lambda b, observed_at: e
        self.assertEqual(self.bot.feed(frame(2, "bearish"), observed_at=START + 3 * MINUTE).action,
                         "AWAITING_CONFIRMATION")

    def test_patterns_may_have_different_names(self):
        mock_evidence(self.bot, 0)
        for i, r in enumerate(ROLES):
            e = evidence_for(r, START + MINUTE, pattern="morning_star" if i % 2 else "dominance")
            self.bot.trackers[r].feed = lambda b, observed_at, e=e: e
        self.assertEqual(self.bot.feed(frame(0), observed_at=START + MINUTE).action,
                         "AWAITING_CONFIRMATION")

    def test_one_missing_pattern_prevents_full_setup(self):
        self.assertEqual(self.setup_signal(missing_pattern=("SENSEX_INDEX",)).action, "NO_SETUP")

    def test_one_wrong_confirmation_or_doji_fails(self):
        for close in (99.9, 100):
            bot = engine()
            mock_evidence(bot, 0)
            bot.feed(frame(0), observed_at=START + MINUTE)
            f = frame(1, small=True)
            f["NIFTY_CE"] = dataclasses.replace(f["NIFTY_CE"], close=close)
            self.assertEqual(bot.feed(f, observed_at=START + 2 * MINUTE).action,
                             "CONFIRMATION_FAILED")

    def test_green_confirmation_below_zone_still_invalidates_setup(self):
        self.setup_signal()
        f = frame(1, small=True)
        f["NIFTY_CE"] = bar(1, 90, 94, 89, 91, "fixture:NIFTY_CE")
        self.assertEqual(self.bot.feed(f, observed_at=START + 2 * MINUTE).reason, "setup_zone_broken")

    def test_missing_chart_cancels_pending_without_advancing_trackers(self):
        self.setup_signal()
        f = frame(1)
        del f["NIFTY_PE"]
        self.assertEqual(self.bot.feed(f, observed_at=START + 2 * MINUTE).action, "BLOCKED_DATA")
        self.assertIsNone(self.bot.pending)

    def test_future_stale_unsynchronized_forming_and_rollover_blocked(self):
        cases = []
        f = frame(0)
        cases.append((f, START))
        cases.append((f, START + 2 * MINUTE))
        for changes in [dict(start=START + MINUTE), dict(complete=False), dict(instrument_id="new-contract")]:
            modified = dict(f)
            modified["NIFTY_PE"] = dataclasses.replace(f["NIFTY_PE"], **changes)
            cases.append((modified, START + MINUTE))
        for f, now in cases:
            self.assertEqual(engine().feed(f, observed_at=now).action, "BLOCKED_DATA")

    def test_duplicate_frame_does_not_reemit_signal(self):
        self.setup_signal()
        self.assertEqual(self.bot.feed(frame(0), observed_at=START + MINUTE).action, "BLOCKED_DATA")

    def test_gap_cannot_supply_missing_confirmation(self):
        self.setup_signal()
        result = self.bot.feed(frame(2, small=True), observed_at=START + 3 * MINUTE)
        self.assertNotEqual(result.action, "ENTRY_READY")

    def test_entry_window_applies_to_confirmation_too(self):
        self.bot = engine(entry_end=time(10, 2))
        self.setup_signal()
        result = self.bot.feed(frame(1, small=True), observed_at=START + 2 * MINUTE)
        self.assertEqual(result.reason, "outside_entry_window")

    def test_unfilled_entry_expires_without_inventing_position(self):
        self.entry_ready()
        self.assertEqual(self.bot.feed(frame(2), observed_at=START + 3 * MINUTE).action, "ENTRY_EXPIRED")
        self.assertEqual(self.bot.held_contract_ids, ())

    def test_cannot_acknowledge_early_or_wrong_contract_entry(self):
        ready = self.entry_ready()
        with self.assertRaises(ValueError):
            self.bot.acknowledge_entry_fill(ready.decision_id, filled_at=START,
                                           contract_ids=["fixture:NIFTY_CE"])
        with self.assertRaises(ValueError):
            self.bot.acknowledge_entry_fill(ready.decision_id, filled_at=ready.as_of,
                                           contract_ids=["fixture:NIFTY_PE"])

    def test_full_opposite_exit_requires_additional_closed_candle(self):
        self.held()
        mock_evidence(self.bot, 2, direction="bearish")
        setup = self.bot.feed(frame(2, "bearish"), observed_at=START + 3 * MINUTE)
        self.assertEqual(setup.action, "AWAITING_CONFIRMATION")
        ready = self.bot.feed(frame(3, "bearish", small=True), observed_at=START + 4 * MINUTE)
        self.assertEqual(ready.action, "EXIT_READY")
        self.assertEqual(self.bot.held_contract_ids, ("fixture:NIFTY_CE",))
        self.bot.acknowledge_exit_fill(ready.decision_id, filled_at=ready.as_of)
        self.assertEqual(self.bot.held_contract_ids, ())  # never auto-buy puts

    def test_one_opposite_chart_does_not_trigger_normal_exit(self):
        self.held()
        mock_evidence(self.bot, 2, direction="bearish", missing_pattern=("SENSEX_PE",))
        result = self.bot.feed(frame(2, "bearish"), observed_at=START + 3 * MINUTE)
        self.assertEqual(result.action, "NO_SETUP")
        self.assertTrue(self.bot.held_contract_ids)

    def test_data_failure_does_not_fabricate_exit(self):
        self.held()
        self.bot.feed({}, observed_at=START + 3 * MINUTE)
        self.assertTrue(self.bot.held_contract_ids)
        self.assertTrue(self.bot.data_gap_while_holding)

    def test_exit_ready_is_latched_until_a_real_acknowledgement(self):
        self.held()
        mock_evidence(self.bot, 2, direction="bearish")
        self.bot.feed(frame(2, "bearish"), observed_at=START + 3 * MINUTE)
        ready = self.bot.feed(frame(3, "bearish", small=True), observed_at=START + 4 * MINUTE)
        self.assertEqual(self.bot.feed(frame(4, "bearish"), observed_at=START + 5 * MINUTE).action,
                         "AWAITING_EXIT_FILL")
        self.assertEqual(self.bot.ready.decision_id, ready.decision_id)
        self.assertTrue(self.bot.held_contract_ids)

    def test_entry_does_not_acknowledge_partial_or_unknown_fill_implicitly(self):
        ready = self.entry_ready()
        for ids in [[], ["fixture:NIFTY_CE", "fixture:NIFTY_CE"], ["unknown"]]:
            with self.assertRaises(ValueError):
                self.bot.acknowledge_entry_fill(ready.decision_id, filled_at=ready.as_of,
                                               contract_ids=ids)

    def test_readiness_keeps_exact_confirmation_candles_for_audit(self):
        ready = self.entry_ready()
        self.assertEqual(dict(ready.confirmation), frame(1, small=True))

    def test_zone_expiring_during_confirmation_cannot_authorize_entry(self):
        self.setup_signal()
        evidence = []
        for r, e in self.bot.pending.evidence:
            old = dataclasses.replace(e.zone, created_at=START + MINUTE - timedelta(minutes=180))
            evidence.append((r, dataclasses.replace(e, zone=old)))
        self.bot.pending = dataclasses.replace(self.bot.pending, evidence=tuple(evidence))
        result = self.bot.feed(frame(1, small=True), observed_at=START + 2 * MINUTE)
        self.assertEqual(result.reason, "setup_zone_broken")

    def test_expired_contracts_blocked(self):
        ss = [dataclasses.replace(s, expiry=date(2000, 1, 2)) if s.expiry else s for s in specs()]
        bot = SixChartS1(ss, EngineConfig(allow_nonreal=True))
        self.assertTrue(bot.feed(frame(0), observed_at=START + MINUTE).reason.startswith("expired_contract"))

    def test_normal_exit_is_allowed_after_entry_cutoff(self):
        self.bot = engine(entry_end=time(10, 3))
        self.held()
        mock_evidence(self.bot, 2, direction="bearish")
        self.assertEqual(self.bot.feed(frame(2, "bearish"), observed_at=START + 3 * MINUTE).action,
                         "AWAITING_CONFIRMATION")

    def test_protective_exit_is_separate_from_normal_six_chart_exit(self):
        self.held()
        self.bot.acknowledge_protective_exit(filled_at=START + 3 * MINUTE)
        self.assertEqual(self.bot.held_contract_ids, ())


class IntegratedSixStreamTests(unittest.TestCase):
    def test_actual_pattern_and_zone_pipeline_accepts_six_chart_fresh_setup(self):
        bot = engine()
        decisions = []
        for original in ZoneTests.down_then_reversal():
            batch = {}
            for role in ROLES:
                values = original.ohlc
                if role in PUTS:
                    o, h, l, c = values
                    values = (220 - o, 220 - l, 220 - h, 220 - c)
                batch[role] = Bar("fixture:" + role, original.start, *values)
            decisions.append(bot.feed(batch, observed_at=original.end))
        self.assertEqual(decisions[-2].action, "AWAITING_CONFIRMATION")
        self.assertEqual(decisions[-1].action, "ENTRY_READY")
        self.assertTrue(all(e.location == "fresh_reversal" for _, e in decisions[-1].evidence))

    def test_full_demo_uses_real_functions_for_entry_and_exit(self):
        ss, frames = demo_tape()
        result = replay_decisions(ss, frames, EngineConfig(allow_nonreal=True),
                                  acknowledge_fixture_fills=True)
        self.assertEqual(result["action_counts"]["ENTRY_READY"], 1)
        self.assertEqual(result["action_counts"]["EXIT_READY"], 1)
        self.assertEqual(result["held_contract_ids_at_end"], ())
        self.assertFalse(result["pnl_computed"])

    def test_every_demo_prefix_matches_full_replay(self):
        ss, frames = demo_tape()
        config = EngineConfig(allow_nonreal=True)
        full = replay_decisions(ss, frames, config, acknowledge_fixture_fills=True)["decisions"]
        for length in range(1, len(frames)):
            shorter = replay_decisions(ss, frames[:length], config,
                                       acknowledge_fixture_fills=True)["decisions"]
            self.assertEqual(shorter, full[:length])

    def test_future_price_changes_do_not_change_past_decisions(self):
        ss, frames = demo_tape()
        config = EngineConfig(allow_nonreal=True)
        original = replay_decisions(ss, frames, config)["decisions"]
        now, last_frame = frames[-1]
        new_last = {r: dataclasses.replace(b, high=b.high * 2) for r, b in last_frame.items()}
        changed = replay_decisions(ss, frames[:-1] + [(now, new_last)], config)["decisions"]
        self.assertEqual(original[:-1], changed[:-1])

    def test_automatic_acknowledgements_for_real_data_forbidden(self):
        ss, frames = demo_tape()
        ss = [dataclasses.replace(s, provenance="real") for s in ss]
        with self.assertRaises(ValueError):
            replay_decisions(ss, frames, EngineConfig(), acknowledge_fixture_fills=True)


class ManifestTests(unittest.TestCase):
    def test_grid_is_bounded_unique_and_does_not_raise_risk(self):
        grid = bounded_grid()
        self.assertEqual(len(grid), 64)
        self.assertEqual(len({json.dumps(c, default=str, sort_keys=True) for c in grid}), 64)
        self.assertEqual(len({json.dumps(c["config"], default=str, sort_keys=True) for c in grid}), 64)
        for variant in grid:
            config = variant["config"]
            self.assertFalse(config["allow_nonreal"])
            self.assertNotIn("lot_size", config)
            self.assertNotIn("capital", config)

    def test_cli_saved_data_hash_matches_exact_bytes_and_cannot_overwrite(self):
        with tempfile.TemporaryDirectory(prefix="vega-s1-test-") as directory:
            out = Path(directory) / "new-run"
            script = Path(__file__).with_name("research_s1_six_chart.py")
            command = [sys.executable, "-B", str(script), "--demo", "--out", str(out)]
            result = subprocess.run(command, capture_output=True, text=True, check=True)
            self.assertIn("NOT_profit_backtest", result.stdout)
            manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["data_sha256"],
                             hashlib.sha256((out / "fixture-input.json").read_bytes()).hexdigest())
            old_result = (out / "decisions.json").read_bytes()
            repeated = subprocess.run(command, capture_output=True, text=True)
            self.assertNotEqual(repeated.returncode, 0)
            self.assertEqual((out / "decisions.json").read_bytes(), old_result)

    def test_exported_input_round_trips_through_cli_without_simulated_fills(self):
        with tempfile.TemporaryDirectory(prefix="vega-s1-test-") as directory:
            demo, replay = Path(directory) / "demo", Path(directory) / "replay"
            script = Path(__file__).with_name("research_s1_six_chart.py")
            subprocess.run([sys.executable, "-B", str(script), "--demo", "--out", str(demo)],
                           capture_output=True, check=True)
            subprocess.run([sys.executable, "-B", str(script), "--input", str(demo / "fixture-input.json"),
                            "--allow-nonreal", "--out", str(replay)], capture_output=True, check=True)
            result = json.loads((replay / "decisions.json").read_text(encoding="utf-8"))
            self.assertEqual(result["fixture_fill_notifications"], [])
            self.assertFalse(result["pnl_computed"])


if __name__ == "__main__":
    unittest.main()
