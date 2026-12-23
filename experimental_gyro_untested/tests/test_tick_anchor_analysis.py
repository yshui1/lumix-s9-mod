"""Host-side checks of the frame-0 vs tick analysis."""
from __future__ import annotations

import unittest

from experimental_gyro_untested import tick_anchor_analysis as ta

LV, REC = 400_000, 800_800          # 16.67 ms and 33.37 ms in 24 MHz ticks


def synthetic(rise=136, switch_after=5):
    times = [10_000_000 + LV * k for k in range(rise + switch_after + 1)]
    times += [times[-1] + REC * (k + 1) for k in range(256 - len(times))]
    return times


class FrameZeroTests(unittest.TestCase):
    def test_frame0_from_first_batch_and_offset(self):
        ticks = {"first_batch": 1_000_000_000, "first_batch_samples": 510, "skip_samples": 450}
        # first kept sample = 59 samples before the batch end; GCSV t=0 lies 0.041 s after frame 0
        f0 = ta.frame0_ticks(ticks, 0.041)
        self.assertEqual(f0, 1_000_000_000 - 59 * 48_000 - 0.041 * 24_000_000)

    def test_relate_reports_ticks_after_switch(self):
        times = synthetic()
        ticks = {"times": times, "rise_index": 136, "switch_index": 141}
        f0 = times[141 + 12] + 0.004 * 24_000_000     # 12 recording ticks after the switch, 4 ms late
        r = ta.relate(ticks, f0)
        self.assertEqual((r["switch_after_rise_ticks"], r["nearest_tick_after_switch"]), (5, 12))
        self.assertAlmostEqual(r["nearest_tick_minus_frame0_ms"], -4.0)
        self.assertAlmostEqual(r["frame0_minus_switch_s"], (12 * REC + 0.004 * 24e6) / 24e6)
        self.assertEqual(len(r["intervals_ms_from_rise_minus_3"]), 42)


if __name__ == "__main__":
    unittest.main()
