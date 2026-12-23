"""Regression checks for paired-capture overlap and the per-sample timing hypothesis."""
from __future__ import annotations

import importlib.util
import json
import unittest
from pathlib import Path

from experimental_gyro_untested import combined_analysis as a

HAS_NUMPY = importlib.util.find_spec("numpy") is not None
EVIDENCE = Path(__file__).resolve().parents[1] / "evidence"


@unittest.skipUnless(HAS_NUMPY, "numpy required for alignment correlation")
class CombinedAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.gyro = EVIDENCE / "com4_combined_gyro.jsonl"
        self.bis = EVIDENCE / "com4_combined_bis.jsonl"
        self.summary = a.summarize(self.gyro, self.bis)

    def test_actual_evidence_overlap_and_shared_normalizer(self):
        s = self.summary
        self.assertTrue(s["bis_inside_first_gyro_interval"])
        self.assertEqual(s["gyro_counts"], [501, 500, 501, 500, 501])
        self.assertEqual(s["bis_nonzero"], 128)
        self.assertEqual(s["bis_triples_changed"], 127)
        self.assertEqual(s["gyro_norms"], [383185])
        self.assertEqual(s["bis_norms"], [383185])
        self.assertTrue(s["normalizer_same_across_streams"])
        self.assertAlmostEqual(s["bis_after_first_gyro_ms"], 0.2365)
        self.assertAlmostEqual(s["bis_last_after_first_gyro_ms"], 254.20716666666664)

    def test_timing_hypothesis_is_bounded_and_continuous(self):
        al = self.summary["alignment_hypothesis"]
        self.assertTrue(al["available"])
        bound = al["count_derived_first_sample_phase_ticks"]
        self.assertLess(bound["lower_exclusive"], al["consensus_first_sample_ticks_after_T0"])
        self.assertLessEqual(al["consensus_first_sample_ticks_after_T0"], bound["upper_inclusive"])
        self.assertEqual(al["consensus_first_sample_ticks_after_T0"], 25596)
        self.assertTrue(al["all_following_batches_predicted_inside_preceding_handler_intervals"])
        grid = al["per_batch_grid_assignment"]
        self.assertEqual(grid[0]["grid_index_first"], -501)
        self.assertEqual(grid[-1]["grid_index_last"], 2001)
        for x, y in zip(grid, grid[1:]):
            self.assertEqual(x["grid_index_last"] + 1, y["grid_index_first"])
        self.assertIn("not a hardware per-sample stamp", al["status"])
        # Raw and detrended derivative correlations for Y/pitch and roll/roll.
        self.assertGreater(al["correlations"]["bis_y_derivative_vs_gyro_pitch"]["pearson_raw_at_lag"]["0"], 0.95)
        self.assertGreater(al["correlations"]["bis_roll_derivative_vs_gyro_roll"]["pearson_linearly_detrended_at_lag0"], 0.9)

    def test_estimated_sample_rows_are_monotonic_and_explicitly_provisional(self):
        _, g, _, _ = a.load_evidence(self.gyro, self.bis)
        rows = a.timed_gyro_rows(g, self.summary["alignment_hypothesis"])
        self.assertEqual(len(rows), 2503)
        self.assertTrue(all(y["estimated_counter_ticks"] > x["estimated_counter_ticks"] for x, y in zip(rows, rows[1:])))
        self.assertTrue(all(y["estimated_counter_ticks"] - x["estimated_counter_ticks"] == 48000 for x, y in zip(rows, rows[1:])))
        self.assertTrue(all(x["timing_status"] == "hypothesis" for x in rows))
        self.assertEqual(rows[0]["grid_index"], -501)
        self.assertEqual(rows[-1]["grid_index"], 2001)
        self.assertEqual(rows[500]["ordinal"], 0)
        self.assertEqual(rows[501]["ordinal"], 1)
        # First sample of the following batch starts exactly one period after last prior sample.
        self.assertEqual(rows[501]["estimated_counter_ticks"] - rows[500]["estimated_counter_ticks"], 48000)
        self.assertEqual(rows[0]["raw_yaw"], g[0]["gyro_yaw"][0])
        self.assertEqual(rows[-1]["raw_roll"], g[-1]["gyro_roll"][-1])

    def test_recording_shadow_run_rejects_nonrecording_instantaneous_phase_model(self):
        gyro = EVIDENCE / "com4_recording_shadow_gyro.jsonl"
        bis = EVIDENCE / "com4_recording_shadow_bis.jsonl"
        s = a.summarize(gyro, bis)
        al = s["alignment_hypothesis"]
        self.assertTrue(s["bis_inside_first_gyro_interval"])
        self.assertTrue(al["count_model_feasible"])
        self.assertEqual(al["count_derived_first_sample_phase_ticks"]["feasible_tick_count"], 2606)
        self.assertEqual(al["count_derived_first_sample_phase_ticks"]["upper_inclusive"], 2880)
        self.assertFalse(al["timing_hypothesis_supported"])
        self.assertFalse(al["all_following_batches_predicted_inside_preceding_handler_intervals"])
        # Cross-stream peaks move to +6.58/+7.40 samples, far beyond feasible
        # sub-sample grid phase: recording path has extra delay or different
        # association. Do not export the non-recording timing table for it.
        peaks = al["fractional_peak_timing"]
        self.assertGreater(peaks["bis_y_derivative_vs_gyro_pitch"]["gyro_index_offset_samples"], 6)
        self.assertGreater(peaks["bis_roll_derivative_vs_gyro_roll"]["gyro_index_offset_samples"], 7)
        self.assertFalse(s["normalizer_same_across_streams"])
        self.assertEqual(s["gyro_norms"], [346992, 350535, 355044])
        self.assertEqual(s["bis_norms"], [346992])
        _, g, _, _ = a.load_evidence(gyro, bis)
        with self.assertRaises(ValueError):
            a.timed_gyro_rows(g, al)

    def test_constant_bis_pitch_calibration_skips_phase_correlation(self):
        gyro = EVIDENCE / "com4_cal_pitch_ibisoff_gyro.jsonl"
        bis = EVIDENCE / "com4_cal_pitch_ibisoff_bis.jsonl"
        s = a.summarize(gyro, bis)
        self.assertTrue(s["bis_inside_first_gyro_interval"])
        self.assertEqual(s["bis_nonzero"], 0)
        al = s["alignment_hypothesis"]
        self.assertFalse(al["available"])
        self.assertIn("constant", al["reason"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
