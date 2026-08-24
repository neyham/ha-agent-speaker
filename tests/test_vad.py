from __future__ import annotations

import unittest

from gateway.vad import NoiseTracker, end_threshold, start_threshold


class NoiseTrackerTests(unittest.TestCase):
    def test_short_speech_spikes_do_not_become_the_floor(self) -> None:
        tracker = NoiseTracker()
        for value in [5200.0] * 30 + [15000.0] * 8:
            tracker.update(value)
        self.assertEqual(tracker.floor, 5200.0)
        self.assertLess(start_threshold(tracker.floor), 7000.0)

    def test_thresholds_have_floor_cap_and_hysteresis(self) -> None:
        self.assertEqual(start_threshold(0.0), 700.0)
        self.assertEqual(start_threshold(20000.0), 12000.0)
        start = start_threshold(5500.0)
        end = end_threshold(5500.0, start)
        self.assertLess(end, start)
        self.assertGreater(end, 5500.0)


if __name__ == "__main__":
    unittest.main()
