from __future__ import annotations

import contextlib
import io
import json
import math
from pathlib import Path
import struct
import tempfile
import unittest

from experimental_gyro_untested.convert import (
    ConversionError, convert_file, iter_jsonl, main as convert_main, to_gcsv,
)
from experimental_gyro_untested.demo import synthetic_capture
from experimental_gyro_untested.rawlog import (
    HEADER_SIZE, MAGIC, RECORD_SIZE, RawLogError, RawRecord,
    build_raw_log, encode_header, encode_record, parse_raw_log, read_raw_log,
    validate_orientation, write_raw_log,
)

try:  # optional: install telemetry-parser to run the interoperability checks
    import telemetry_parser
except ImportError:  # pragma: no cover - depends on the test environment
    telemetry_parser = None


class RawLogTests(unittest.TestCase):
    def setUp(self):
        self.ts = [10_000, 12_000, 14_000, 16_000]
        self.raw = [(100, -200, 300), (101, -201, 301), (-5, 0, 5), (0, 0, 0)]
        self.scale = 0.0005
        self.blob = build_raw_log(self.ts, self.raw, gyro_scale_rad_s_per_lsb=self.scale,
                                  sample_rate_millihz=500_000, orientation="Zxy")

    def test_layout_is_exactly_96_plus_24n(self):
        self.assertEqual(HEADER_SIZE, 96)
        self.assertEqual(RECORD_SIZE, 24)
        self.assertEqual(len(self.blob), 96 + 4 * 24)
        self.assertEqual(self.blob[:8], MAGIC)
        self.assertEqual(struct.unpack_from("<H", self.blob, 8)[0], 1)
        self.assertEqual(struct.unpack_from("<H", self.blob, 12)[0], 24)

    def test_roundtrip(self):
        log = parse_raw_log(self.blob)
        self.assertEqual(log.header.record_count, 4)
        self.assertEqual(log.header.sample_rate_millihz, 500_000)
        self.assertEqual(log.header.sample_period_us, 2_000)
        self.assertEqual(log.header.orientation, "Zxy")
        self.assertEqual(log.header.first_timestamp_us, 10_000)
        self.assertEqual(log.header.last_timestamp_us, 16_000)
        self.assertEqual(log.header.dropped_samples, 0)
        self.assertEqual([r.raw_gyro() for r in log.records], self.raw)
        self.assertEqual([r.sequence for r in log.records], [0, 1, 2, 3])
        self.assertEqual(log.issues, [])

    def test_file_roundtrip_is_atomic_and_readable(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "clip.s9gyro"
            write_raw_log(path, self.blob)
            self.assertEqual(read_raw_log(path).records[1].gy, -201)
            self.assertEqual(list(Path(td).glob("*.tmp")), [])

    def test_orientation_validation(self):
        for value in ("XYZ", "Xyz", "Zxy", "ZYX", "xYZ"):
            self.assertEqual(validate_orientation(value), value)
        for value in ("", "XY", "XXZ", "ABC", "XYZZ", "X YZ"):
            with self.assertRaises(ValueError):
                validate_orientation(value)

    def test_bad_magic(self):
        with self.assertRaisesRegex(RawLogError, "magic"):
            parse_raw_log(b"NOPE1234" + self.blob[8:])

    def test_short_header(self):
        with self.assertRaisesRegex(RawLogError, "shorter"):
            parse_raw_log(self.blob[:95])

    def test_truncated_tail_rejected_strict_but_salvageable(self):
        truncated = self.blob[:-5]
        with self.assertRaisesRegex(RawLogError, "trailing|count|last timestamp"):
            parse_raw_log(truncated)
        log = parse_raw_log(truncated, strict=False)
        self.assertEqual(len(log.records), 3)
        self.assertTrue(any("trailing" in issue for issue in log.issues))
        self.assertTrue(any("header count" in issue for issue in log.issues))

    def test_header_count_mismatch_strict(self):
        bad = bytearray(self.blob)
        struct.pack_into("<Q", bad, 0x28, 5)  # record_count field
        with self.assertRaisesRegex(RawLogError, "header count"):
            parse_raw_log(bytes(bad))
        self.assertTrue(any("header count" in x for x in parse_raw_log(bytes(bad), strict=False).issues))

    def test_sequence_gap_is_kept_as_evidence(self):
        bad = bytearray(self.blob)
        # third record's sequence at record start +20
        struct.pack_into("<I", bad, HEADER_SIZE + 2 * RECORD_SIZE + 20, 7)
        log = parse_raw_log(bytes(bad))
        self.assertEqual(len(log.records), 4)
        self.assertTrue(any("sequence jumps" in issue for issue in log.issues))
        with contextlib.redirect_stderr(io.StringIO()):
            text = to_gcsv(log)
        self.assertIn("4000,-5,0,5", text)  # timestamp is relative to first sample (10000)

    def test_timestamp_going_backwards_is_always_an_error(self):
        bad = bytearray(self.blob)
        struct.pack_into("<Q", bad, HEADER_SIZE + RECORD_SIZE, 9_000)
        with self.assertRaisesRegex(RawLogError, "backwards"):
            parse_raw_log(bytes(bad), strict=False)

    def test_int32_bounds(self):
        too_big = RawRecord(0, 1 << 31, 0, 0, 0)
        with self.assertRaisesRegex(ValueError, "int32"):
            encode_record(too_big)

    def test_zero_scale_is_allowed_in_raw_but_conversion_refuses(self):
        blob = build_raw_log([0, 2000], [(1, 2, 3), (4, 5, 6)],
                             gyro_scale_rad_s_per_lsb=0.0, sample_rate_millihz=500_000)
        log = parse_raw_log(blob)
        with self.assertRaisesRegex(ConversionError, "scale is unknown"):
            to_gcsv(log)
        text = to_gcsv(log, gyro_scale_rad_s_per_lsb=0.0005)
        self.assertIn("gscale,0.0005\n", text)

    def test_dropped_counter_roundtrips(self):
        blob = build_raw_log([30_000, 32_000], [(1, 2, 3), (4, 5, 6)],
                             gyro_scale_rad_s_per_lsb=0.001, sample_rate_millihz=500_000,
                             dropped_samples=17)
        log = parse_raw_log(blob)
        self.assertEqual(log.header.dropped_samples, 17)
        self.assertEqual(struct.unpack_from("<Q", blob, 0x40)[0], 17)


class ConverterTests(unittest.TestCase):
    def setUp(self):
        self.ts = [5_000_000 + i * 2_000 for i in range(200)]
        self.raw = []
        for i in range(200):
            t = i / 500
            wx = 0.5 * math.sin(2 * math.pi * 0.4 * t)
            wy = 0.2 * math.cos(2 * math.pi * 0.2 * t)
            wz = 0.1 * math.sin(2 * math.pi * 0.1 * t)
            self.raw.append((round(wx / 0.001), round(wy / 0.001), round(wz / 0.001)))
        self.log = parse_raw_log(build_raw_log(
            self.ts, self.raw, gyro_scale_rad_s_per_lsb=0.001,
            sample_rate_millihz=500_000, orientation="XYZ"))

    def test_gcsv_layout_and_scaling(self):
        text = to_gcsv(self.log, video_name="P1000001.mp4")
        lines = text.splitlines()
        self.assertEqual(lines[0], "GYROFLOW IMU LOG")
        self.assertIn("version,1.3", lines)
        self.assertIn("orientation,XYZ", lines)
        self.assertIn("videofilename,P1000001.mp4", lines)
        self.assertIn("tscale,0.000001", lines)
        self.assertIn("gscale,0.001", lines)
        self.assertEqual(lines[-201], "t,gx,gy,gz")
        t0, gx0, gy0, gz0 = map(int, lines[-200].split(","))
        self.assertEqual((t0, gx0, gy0, gz0), (0, *self.raw[0]))
        self.assertEqual(lines[-1], f"{199 * 2000},{self.raw[-1][0]},{self.raw[-1][1]},{self.raw[-1][2]}")
        self.assertNotIn("ax,", lines[-201])
        self.assertNotIn("videofilename", to_gcsv(self.log))

    def test_gcsv_scale_override_and_orientation_override(self):
        text = to_gcsv(self.log, gyro_scale_rad_s_per_lsb=0.002, orientation="xYZ")
        self.assertIn("gscale,0.002", text)
        self.assertIn("orientation,xYZ", text)
        with self.assertRaises(ConversionError):
            to_gcsv(self.log, gyro_scale_rad_s_per_lsb=-1.0)
        with self.assertRaises(ConversionError):
            to_gcsv(self.log, orientation="nope")

    def test_jsonl_structure_and_values(self):
        lines = list(iter_jsonl(self.log, fps=50.0, frame_width=1920, frame_height=1080,
                                pixel_pitch_nm=5930, sensor_width=6000, sensor_height=4000))
        self.assertEqual(len(lines), 20)  # 0.4 s at 50 fps: frames 1..20
        messages = [json.loads(line) for line in lines]
        self.assertEqual(messages[0]["magicString"], "GyroflowProtobuf")
        self.assertEqual(messages[0]["protocolVersion"], 1)
        self.assertIn("header", messages[0])
        self.assertNotIn("header", messages[1])
        self.assertEqual(messages[0]["header"]["clip"]["frameWidth"], 1920)
        self.assertEqual(messages[0]["header"]["clip"]["frameHeight"], 1080)
        self.assertEqual(messages[0]["header"]["clip"]["imuSampleRate"], 500)
        self.assertEqual(messages[0]["header"]["camera"]["imuOrientation"], "XYZ")
        self.assertEqual([m["frame"]["frameNumber"] for m in messages], list(range(1, 21)))
        all_samples = [s for m in messages for s in m["frame"].get("imu", [])]
        self.assertEqual(len(all_samples), 200)
        self.assertEqual([s["sampleTimestampUs"] for s in all_samples], [i * 2000.0 for i in range(200)])
        expected = self.raw[1][0] * 0.001 * 180.0 / math.pi
        self.assertAlmostEqual(all_samples[1]["gyroscopeX"], expected, places=10)
        self.assertNotIn("accelerometerX", all_samples[0])
        self.assertEqual(messages[1]["frame"]["startTimestampUs"], 20000.0)

    def test_jsonl_requires_fps(self):
        with tempfile.TemporaryDirectory() as td:
            raw = Path(td) / "x.s9gyro"
            write_raw_log(raw, build_raw_log(self.ts, self.raw, gyro_scale_rad_s_per_lsb=0.001,
                                             sample_rate_millihz=500_000))
            with self.assertRaisesRegex(ConversionError, "--fps"):
                convert_file(raw, fmt="jsonl")
            out = convert_file(raw, fmt="jsonl", fps=25.0, frame_width=640, frame_height=480)
            self.assertEqual(out.suffix, ".jsonl")
            self.assertTrue(out.exists())

    def test_cli_defaults_to_same_stem_gcsv(self):
        with tempfile.TemporaryDirectory() as td:
            raw = Path(td) / "clip.s9gyro"
            write_raw_log(raw, build_raw_log(self.ts, self.raw, gyro_scale_rad_s_per_lsb=0.001,
                                             sample_rate_millihz=500_000))
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = convert_main([str(raw)])
            self.assertEqual(code, 0)
            out = raw.with_suffix(".gcsv")
            self.assertEqual(Path(stdout.getvalue().strip()), out)
            self.assertTrue(out.read_text(encoding="utf-8").startswith("GYROFLOW IMU LOG\n"))

    def test_cli_bad_input_returns_two(self):
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "bad.s9gyro"
            bad.write_bytes(b"not a raw log")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(convert_main([str(bad)]), 2)

    def test_synthetic_demo_roundtrip(self):
        blob = synthetic_capture(duration_s=2.0, rate_hz=500)
        log = parse_raw_log(blob)
        self.assertEqual(len(log.records), 1000)
        self.assertEqual(log.header.sample_rate_millihz, 500_000)
        self.assertEqual(log.duration_us, 1_998_000)
        self.assertEqual(log.header.clock, "DEMO")


@unittest.skipIf(telemetry_parser is None, "telemetry-parser is not installed")
class TelemetryParserIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.ts = [900_000 + i * 2_000 for i in range(300)]
        self.raw = [(i - 100, 2 * i - 50, -3 * i + 20) for i in range(300)]
        self.scale = 0.000571909489
        self.log = parse_raw_log(build_raw_log(
            self.ts, self.raw, gyro_scale_rad_s_per_lsb=self.scale,
            sample_rate_millihz=500_000, orientation="XYZ"))
        self.rad_to_deg = 180.0 / math.pi

    def test_real_gyroflow_parser_reads_gcsv(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "clip.gcsv"
            path.write_text(to_gcsv(self.log), encoding="utf-8")
            parser = telemetry_parser.Parser(str(path))
            telemetry = parser.telemetry()
            self.assertEqual(len(telemetry), 1)
            self.assertEqual(telemetry[0]["Gyroscope"]["Orientation"], "XYZ")
            normalized = parser.normalized_imu()
            self.assertEqual(len(normalized), 300)
            self.assertEqual(len(telemetry[0]["Accelerometer"]["Data"]), 0)
            for i in (0, 1, 137, 299):
                expected = [v * self.scale * self.rad_to_deg for v in self.raw[i]]
                self.assertAlmostEqual(normalized[i]["timestamp_ms"], i * 2.0, places=6)
                for got, want in zip(normalized[i]["gyro"], expected):
                    self.assertAlmostEqual(got, want, places=6)

    def test_real_gyroflow_parser_reads_jsonl(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "clip.jsonl"
            path.write_text("".join(iter_jsonl(self.log, fps=60.0, frame_width=1920, frame_height=1080)),
                            encoding="utf-8")
            parser = telemetry_parser.Parser(str(path))
            telemetry = parser.telemetry()
            self.assertEqual(len(telemetry), 36)  # 0.598 s at 60 fps -> 36 frames
            self.assertEqual(telemetry[0]["Gyroscope"]["Orientation"], "XYZ")
            normalized = parser.normalized_imu()
            self.assertEqual(len(normalized), 300)
            for i in (0, 1, 137, 299):
                expected = [v * self.scale * self.rad_to_deg for v in self.raw[i]]
                self.assertAlmostEqual(normalized[i]["timestamp_ms"], i * 2.0, places=4)
                for got, want in zip(normalized[i]["gyro"], expected):
                    # JSONL values are float32 on the parser side.
                    self.assertAlmostEqual(got, want, delta=2e-3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
