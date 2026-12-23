"""Tests for the explicitly uncalibrated Gyroflow GCSV preview exporter."""
from __future__ import annotations

import importlib.util
import json
import math
import tempfile
import unittest
from pathlib import Path

from experimental_gyro_untested import preview_export as p
from experimental_gyro_untested import rawlog

HAS_TELEMETRY = importlib.util.find_spec("telemetry_parser") is not None
EVIDENCE = Path(__file__).resolve().parents[1] / "evidence" / "com4_recording_shadow_gyro.jsonl"


def load_rows():
    lines = EVIDENCE.read_text(encoding="utf-8").splitlines()
    return json.loads(lines[0]), [json.loads(x) for x in lines[1:]]


class PreviewExportTests(unittest.TestCase):
    def setUp(self):
        self.meta, self.rows = load_rows()

    def test_count_feasible_phase_window_and_whole_us_choice(self):
        feasible = p.count_feasible_phases(self.rows)
        self.assertEqual(len(feasible), 2606)
        self.assertEqual((feasible[0], feasible[-1]), (275, 2880))
        delta = p.choose_preview_delta(self.rows)
        self.assertEqual(delta, 1572)
        self.assertIn(delta, feasible)
        self.assertEqual((int(self.rows[0]["counter_ticks"]) + delta) % 24, 0)
        # Midpoint choice is deliberately not the rejected correlation estimate.
        self.assertNotEqual(delta, 25596)

    def test_flat_timestamps_and_identity_raw_axes(self):
        ts, raw = p.flatten_preview(self.rows, 1572)
        self.assertEqual(len(ts), 2503)
        self.assertEqual(ts[0], 4797371292)
        self.assertEqual(ts[-1], 4802375292)
        self.assertTrue(all(b - a == 2000 for a, b in zip(ts, ts[1:])))
        self.assertEqual(raw[0], (26944629, 1404283, -101436))
        self.assertEqual(raw[499], (17683452, 2603237, 17160044))
        # The array boundary is continuous: ord1 sample0 immediately follows ord0 sample499.
        self.assertEqual(ts[500] - ts[499], 2000)
        self.assertEqual(raw[500][0], self.rows[1]["gyro_yaw"][0])
        self.assertEqual(len(raw), sum(r["batch_count"] for r in self.rows))

    def test_export_is_marked_uncalibrated_and_roundtrips_into_raw_v1(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "preview.gcsv"
            rawout = Path(td) / "preview.s9gyro"
            info = p.export_preview(EVIDENCE, out, raw_out=rawout)
            text = out.read_text(encoding="utf-8")
            lines = text.splitlines()
            self.assertEqual(lines[0], "GYROFLOW IMU LOG")
            self.assertIn("id,Panasonic_DC-S9_RAM_PROBE_PREVIEW", lines)
            self.assertTrue(any(x.startswith("note,UNCALIBRATED PREVIEW;") for x in lines))
            self.assertIn("orientation,XYZ", lines)
            self.assertEqual(lines[7], "t,gx,gy,gz")
            self.assertEqual(len(lines), 8 + 2503)
            self.assertIn("not final sidecar", info["status"])
            self.assertFalse(info["timing_status"].startswith("supported"))
            parsed = rawlog.parse_raw_log(rawout.read_bytes(), strict=True)
            self.assertEqual(parsed.header.orientation, "XYZ")
            self.assertEqual(len(parsed.records), 2503)
            self.assertEqual(parsed.records[0].timestamp_us, 4797371292)
            self.assertEqual(parsed.records[0].raw_gyro(), (26944629, 1404283, -101436))
            self.assertAlmostEqual(parsed.header.gyro_scale_rad_s_per_lsb, math.radians(1e-6))


@unittest.skipUnless(HAS_TELEMETRY, "telemetry-parser not installed")
class PreviewTelemetryParserTests(unittest.TestCase):
    def test_real_telemetry_parser_accepts_gcsv_with_expected_units_timing(self):
        import telemetry_parser
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "preview.gcsv"
            p.export_preview(EVIDENCE, out)
            parser = telemetry_parser.Parser(str(out))
            telemetry = parser.telemetry()
            normalized = parser.normalized_imu()
            self.assertEqual(len(telemetry), 1)
            self.assertEqual(telemetry[0]["Gyroscope"]["Orientation"], "XYZ")
            self.assertEqual(len(normalized), 2503)
            self.assertAlmostEqual(normalized[0]["timestamp_ms"], 0.0)
            self.assertAlmostEqual(normalized[1]["timestamp_ms"], 2.0)
            self.assertAlmostEqual(normalized[-1]["timestamp_ms"], 5004.0)
            expected = [26944629 * math.radians(1e-6) * 180 / math.pi,
                        1404283 * math.radians(1e-6) * 180 / math.pi,
                        -101436 * math.radians(1e-6) * 180 / math.pi]
            for got, want in zip(normalized[0]["gyro"], expected):
                self.assertAlmostEqual(got, want, places=6)


if __name__ == "__main__":
    unittest.main(verbosity=2)
