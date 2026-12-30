import unittest

from ema_demo import CLOSES, replay, scenarios


class SampleTests(unittest.TestCase):
    def test_closed_prefix_is_unchanged_by_future_data(self):
        before = replay(CLOSES[:10])
        self.assertEqual(before, replay(CLOSES[:10] + (200.0,))[:10])
        self.assertEqual(before, replay()[:10])

    def test_return_cancels_the_first_weak_cross(self):
        rows = replay()
        self.assertEqual((rows[4]["event"], rows[4]["side"]), ("pending", "bullish"))
        self.assertEqual(rows[5]["side"], "bearish")
        self.assertEqual(rows[10]["crossing"], "13:08")
        self.assertEqual(rows[10]["event"], "delayed")
        self.assertEqual(rows[17]["event"], "immediate")

    def test_thresholds_compare_the_same_prices(self):
        experiments = scenarios()
        self.assertEqual(experiments["0"][4]["event"], "immediate")
        for group in experiments.values():
            self.assertEqual([x["close"] for x in group], list(CLOSES))
            self.assertEqual([x["ema"] for x in group], [x["ema"] for x in replay()])

    def test_reject_invalid_values(self):
        for value in (-1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                replay([value])
            with self.assertRaises(ValueError):
                replay(minimum=value)
