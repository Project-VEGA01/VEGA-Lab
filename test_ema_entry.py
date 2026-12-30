"""EMA entry and expiry rules on synthetic inputs."""
from datetime import datetime, timedelta
import unittest

from ema_entry import EMAEntryState

START = datetime(2025, 1, 2, 10)


class EntryStateTests(unittest.TestCase):
    def feed(self, state, minute, close, previous, **kwargs):
        return state.update(START + timedelta(minutes=minute), close, 100, (previous, 100), 10, **kwargs)

    def test_strong_cross_is_ready_without_extra_candle(self):
        for mode in ("cross", "confirm_later"):
            signal = self.feed(EMAEntryState(mode), 0, 110, 99)
            self.assertEqual(signal.direction, "bullish")
            self.assertFalse(signal.delayed)

    def test_weak_cross_can_confirm_several_candles_later(self):
        state = EMAEntryState()
        for i, (previous, close) in enumerate(((99, 102), (102, 105), (105, 108))):
            self.assertIsNone(self.feed(state, i, close, previous))
        signal = self.feed(state, 3, 110, 108)
        self.assertTrue(signal.delayed)
        self.assertEqual(signal.crossing_ts, START)
        self.assertIsNone(state.pending)
        self.assertIsNone(self.feed(state, 4, 115, 110))

    def test_historical_cross_mode_does_not_accept_later_confirmation(self):
        state = EMAEntryState("cross")
        self.assertIsNone(self.feed(state, 0, 102, 99))
        self.assertIsNone(self.feed(state, 1, 112, 102))

    def test_bearish_later_confirmation_is_symmetric(self):
        state = EMAEntryState()
        self.assertIsNone(self.feed(state, 0, 98, 102))
        signal = self.feed(state, 1, 90, 98)
        self.assertEqual(signal.direction, "bearish")
        self.assertTrue(signal.delayed)

    def test_return_to_ema_cancels_setup(self):
        state = EMAEntryState()
        self.feed(state, 0, 102, 99)
        self.assertIsNone(self.feed(state, 1, 100, 102))
        self.assertIsNone(state.pending)
        signal = self.feed(state, 2, 110, 100)
        self.assertFalse(signal.delayed)  # A new crossing, not the old setup.

    def test_opposite_weak_cross_replaces_old_setup(self):
        state = EMAEntryState()
        self.feed(state, 0, 102, 99)
        self.feed(state, 1, 98, 102)
        signal = self.feed(state, 2, 88, 98)
        self.assertEqual(signal.direction, "bearish")
        self.assertEqual(signal.crossing_ts, START + timedelta(minutes=1))

    def test_setup_cannot_carry_into_tomorrow(self):
        state = EMAEntryState()
        self.feed(state, 0, 102, 99)
        signal = state.update(START + timedelta(days=1), 112, 100, (102, 100), 10)
        self.assertIsNone(signal)
        self.assertIsNone(state.pending)

    def test_ineligible_bar_cancels_and_cannot_seed_new_setup(self):
        state = EMAEntryState()
        self.feed(state, 0, 102, 99)
        self.feed(state, 1, 110, 102, eligible=False)
        self.assertIsNone(state.pending)
        self.assertIsNone(self.feed(state, 2, 115, 110))

    def test_stale_candle_cannot_rewrite_pending_setup(self):
        state = EMAEntryState()
        self.feed(state, 2, 102, 99)
        self.assertIsNone(self.feed(state, 1, 80, 102))
        signal = self.feed(state, 3, 112, 102)
        self.assertEqual(signal.direction, "bullish")
        self.assertEqual(signal.crossing_ts, START + timedelta(minutes=2))

    def test_unknown_mode_and_invalid_threshold_are_rejected(self):
        with self.assertRaises(ValueError):
            EMAEntryState("typo")
        with self.assertRaises(ValueError):
            EMAEntryState().update(START, 110, 100, (99, 100), -1)


class FreshnessTests(unittest.TestCase):
    def feed(self, state, minute, close, previous):
        return state.update(START + timedelta(minutes=minute), close, 100, (previous, 100), 10)

    def test_exact_deadline_confirms_both_directions(self):
        for sign in (1, -1):
            state = EMAEntryState(max_confirmation_minutes=3)
            self.feed(state, 0, 100 + sign * 2, 100 - sign)
            self.assertIsNotNone(self.feed(state, 3, 100 + sign * 10, 100 + sign * 2))
            self.assertEqual(state.expirations, [])

    def test_elapsed_gap_expires_and_cannot_rearm_without_a_new_cross(self):
        state = EMAEntryState(max_confirmation_minutes=3)
        self.feed(state, 0, 102, 99)
        self.assertIsNone(self.feed(state, 4, 111, 102))
        self.assertIsNone(self.feed(state, 5, 112, 111))
        self.assertEqual(len(state.expirations), 1)
        self.assertEqual(state.expirations[0]["elapsed_minutes"], 4)

    def test_expired_old_setup_does_not_suppress_new_strong_opposite_cross(self):
        state = EMAEntryState(max_confirmation_minutes=3)
        self.feed(state, 0, 102, 99)
        signal = self.feed(state, 4, 90, 102)
        self.assertEqual(signal.direction, "bearish")
        self.assertFalse(signal.delayed)

    def test_none_preserves_long_same_day_wait_and_strong_cross_ignores_timeout(self):
        state = EMAEntryState()
        self.feed(state, 0, 102, 99)
        self.assertIsNotNone(self.feed(state, 85, 111, 102))
        self.assertEqual(state.expirations, [])
        self.assertIsNotNone(self.feed(EMAEntryState(max_confirmation_minutes=3), 0, 111, 99))

    def test_stale_bar_cannot_expire_or_consume_setup(self):
        state = EMAEntryState(max_confirmation_minutes=3)
        self.feed(state, 2, 102, 99)
        self.assertIsNone(self.feed(state, 1, 111, 102))
        self.assertIsNotNone(self.feed(state, 5, 111, 102))

    def test_invalid_timeout_rejected(self):
        for value in (0, -1, 1.5, True, "3"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                EMAEntryState(max_confirmation_minutes=value)
