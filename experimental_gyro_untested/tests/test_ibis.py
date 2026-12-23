from __future__ import annotations

import contextlib
import io
import json
import math
import struct
import tempfile
import unittest
from pathlib import Path

from experimental_gyro_untested.convert import (
    ConversionError, convert_file, iter_jsonl, main as convert_main, to_gcsv,
)
from experimental_gyro_untested.demo import synthetic_capture
from experimental_gyro_untested.rawlog import (
    FLAG_GYRO_ONLY, FLAG_HAS_IBIS, HEADER2_SIZE, HEADER_SIZE, IBIS_NEGATE_ROLL,
    IBIS_NEGATE_X, IBIS_NEGATE_Y, MAGIC_V2, RECORD_SIZE, RawLogError,
    build_raw_log_v2, parse_raw_log, write_raw_log,
)

try:
    import telemetry_parser
except ImportError:  # pragma: no cover
    telemetry_parser = None


class IbisRawLogTests(unittest.TestCase):
    def setUp(self):
        self.gyro_ts = [100_000, 102_000, 104_000, 106_000]
        self.gyro = [(1, 2, 3), (4, 5, 6), (7, 8, 9), (10, 11, 12)]
        self.ibis_ts = [100_000, 104_000, 108_000]
        self.ibis = [(100, -200, 300), (400, -500, 600), (700, -800, 900)]
        self.flags = IBIS_NEGATE_X | IBIS_NEGATE_ROLL
        self.blob = build_raw_log_v2(
            self.gyro_ts, self.gyro, self.ibis_ts, self.ibis,
            gyro_scale_rad_s_per_lsb=0.001, sample_rate_millihz=500_000,
            ibis_sample_rate_millihz=250_000, ibis_shift_nm_per_lsb=0.5,
            ibis_roll_deg_per_lsb=0.001, ibis_flags=self.flags,
            orientation="XYZ", clock="MONO", dropped_samples=7, ibis_dropped_samples=3,
        )

    def test_v2_layout(self):
        self.assertEqual(HEADER2_SIZE, 160)
        self.assertEqual(RECORD_SIZE, 24)
        self.assertEqual(len(self.blob), 160 + 4 * 24 + 3 * 24)
        self.assertEqual(self.blob[:8], MAGIC_V2)
        self.assertEqual(struct.unpack_from("<H", self.blob, 8)[0], 2)
        self.assertEqual(struct.unpack_from("<H", self.blob, 10)[0], 160)
        self.assertEqual(struct.unpack_from("<H", self.blob, 14)[0],
                         FLAG_GYRO_ONLY | FLAG_HAS_IBIS)
        # IBIS block follows all declared gyro records, not interleaved.
        off = 160 + 4 * 24
        self.assertEqual(struct.unpack_from("<QiiiI", self.blob, off),
                         (*[self.ibis_ts[0]], *self.ibis[0], 0))

    def test_v2_roundtrip_preserves_gyro_ibis_scales_and_flags(self):
        log = parse_raw_log(self.blob)
        self.assertEqual(log.header.version, 2)
        self.assertEqual(log.header.header_size, 160)
        self.assertEqual(log.header.flags, FLAG_GYRO_ONLY | FLAG_HAS_IBIS)
        self.assertEqual(log.header.gyro_scale_rad_s_per_lsb, 0.001)
        self.assertEqual(log.header.dropped_samples, 7)
        self.assertEqual([r.raw_gyro() for r in log.records], self.gyro)
        self.assertEqual([r.raw_ibis() for r in log.ibis], self.ibis)
        self.assertEqual([r.timestamp_us for r in log.ibis], self.ibis_ts)
        self.assertEqual([r.sequence for r in log.ibis], [0, 1, 2])
        meta = log.ibis_meta
        self.assertIsNotNone(meta)
        self.assertEqual((meta.flags, meta.sample_rate_millihz, meta.shift_nm_per_lsb,
                          meta.roll_deg_per_lsb, meta.record_count, meta.dropped_samples),
                         (self.flags, 250_000, 0.5, 0.001, 3, 3))
        self.assertEqual((meta.first_timestamp_us, meta.last_timestamp_us),
                         (self.ibis_ts[0], self.ibis_ts[-1]))
        self.assertEqual(log.issues, [])

    def test_v2_invalid_flags_and_scales(self):
        common = dict(gyro_scale_rad_s_per_lsb=0.001, sample_rate_millihz=500_000,
                      ibis_sample_rate_millihz=100_000)
        with self.assertRaisesRegex(ValueError, "ibis_flags"):
            build_raw_log_v2(self.gyro_ts, self.gyro, self.ibis_ts, self.ibis,
                             ibis_flags=8, **common)
        with self.assertRaisesRegex(ValueError, "ibis_shift_nm_per_lsb"):
            build_raw_log_v2(self.gyro_ts, self.gyro, self.ibis_ts, self.ibis,
                             ibis_shift_nm_per_lsb=float("nan"), **common)
        with self.assertRaisesRegex(ValueError, "non-empty"):
            build_raw_log_v2(self.gyro_ts, self.gyro, [], [], **common)

    def test_v2_truncated_ibis_block_can_be_salvaged(self):
        truncated = self.blob[:-5]
        with self.assertRaisesRegex(RawLogError, "IBIS block truncated|header count|trailing"):
            parse_raw_log(truncated)
        log = parse_raw_log(truncated, strict=False)
        self.assertEqual(len(log.records), 4)
        self.assertEqual(len(log.ibis), 2)
        self.assertTrue(any("IBIS block truncated" in issue or "trailing IBIS" in issue
                            for issue in log.issues))
        self.assertTrue(any("IBIS header count" in issue for issue in log.issues))

    def test_v2_ibis_sequence_gap_is_evidence_not_loss_of_data(self):
        bad = bytearray(self.blob)
        off = 160 + 4 * 24 + 1 * 24 + 20  # second IBIS record's sequence
        struct.pack_into("<I", bad, off, 11)
        log = parse_raw_log(bytes(bad))
        self.assertEqual(len(log.ibis), 3)
        self.assertTrue(any("IBIS record 1: sequence jumps" in issue for issue in log.issues))

    def test_v2_ibis_timestamp_backwards_is_error(self):
        bad = bytearray(self.blob)
        off = 160 + 4 * 24 + 1 * 24
        struct.pack_into("<Q", bad, off, 90_000)
        with self.assertRaisesRegex(RawLogError, "IBIS record 1: timestamp goes backwards"):
            parse_raw_log(bytes(bad), strict=False)

    def test_v2_bad_ibis_record_size_or_reserved(self):
        bad = bytearray(self.blob)
        struct.pack_into("<H", bad, 96, 32)
        with self.assertRaisesRegex(RawLogError, "IBIS record size"):
            parse_raw_log(bytes(bad))
        bad = bytearray(self.blob)
        bad[159] = 1
        with self.assertRaisesRegex(RawLogError, "reserved IBIS"):
            parse_raw_log(bytes(bad))


class IbisConverterTests(unittest.TestCase):
    def setUp(self):
        # 1 second of gyro at 500 Hz and IBIS at 100 Hz, same camera clock.
        self.t0 = 2_000_000
        self.gyro_ts = [self.t0 + i * 2_000 for i in range(500)]
        self.gyro = [(i, -i, 2 * i) for i in range(500)]
        self.ibis_ts = [self.t0 + i * 10_000 for i in range(100)]
        self.ibis = [(100 + i, -200 - i, 1000 * i) for i in range(100)]
        self.blob = build_raw_log_v2(
            self.gyro_ts, self.gyro, self.ibis_ts, self.ibis,
            gyro_scale_rad_s_per_lsb=0.001, sample_rate_millihz=500_000,
            ibis_sample_rate_millihz=100_000, ibis_shift_nm_per_lsb=0.5,
            ibis_roll_deg_per_lsb=1e-6, ibis_flags=0,
        )
        self.log = parse_raw_log(self.blob)

    def test_gcsv_cannot_silently_drop_ibis(self):
        with self.assertRaisesRegex(ConversionError, "GCSV cannot represent IBIS"):
            to_gcsv(self.log)
        text = to_gcsv(self.log, allow_ibis_drop=True)
        self.assertIn("IBIS explicitly omitted from GCSV", text)
        self.assertNotIn("ibis,", text.lower())
        self.assertIn("t,gx,gy,gz\n", text)

    def test_jsonl_emits_scaled_signed_ibis_in_matching_frames(self):
        lines = list(iter_jsonl(
            self.log, fps=10.0, frame_width=1920, frame_height=1080,
            ibis_flags=IBIS_NEGATE_X | IBIS_NEGATE_Y | IBIS_NEGATE_ROLL))
        self.assertEqual(len(lines), 10)  # 1.0 s at 10 fps -> 10 frames
        messages = [json.loads(line) for line in lines]
        ibis = [(frame_index + 1, sample) for frame_index, message in enumerate(messages)
                for sample in message["frame"].get("ibis", [])]
        self.assertEqual(len(ibis), 100)
        # 10 IBIS samples per 100 ms frame; first sample is in frame 1 at t=0.
        frame1, first = ibis[0]
        self.assertEqual(frame1, 1)
        self.assertEqual(first["sampleTimestampUs"], 0.0)
        self.assertEqual(first["shiftXNm"], -(100 * 0.5))
        self.assertEqual(first["shiftYNm"], -(-200 * 0.5))
        self.assertEqual(first["rollAngleDegrees"], 0.0)  # negative zero is numerically zero
        frame1_second = ibis[1][1]
        self.assertEqual(frame1_second["sampleTimestampUs"], 10_000.0)
        self.assertEqual(frame1_second["shiftXNm"], -(101 * 0.5))
        self.assertEqual(frame1_second["shiftYNm"], -(-201 * 0.5))
        self.assertAlmostEqual(frame1_second["rollAngleDegrees"], -(1000 * 1e-6), places=12)
        self.assertEqual(set(first), {"sampleTimestampUs", "shiftXNm", "shiftYNm", "rollAngleDegrees"})

    def test_ibis_flags_and_scale_overrides(self):
        lines = list(iter_jsonl(self.log, fps=10.0, ibis_flags=IBIS_NEGATE_X))
        messages = [json.loads(line) for line in lines]
        first = messages[0]["frame"]["ibis"][0]
        self.assertEqual(first["shiftXNm"], -50.0)
        self.assertEqual(first["shiftYNm"], -100.0)
        # The per-axis signs are independent; unscaled values stay positive here.
        self.assertEqual(first["rollAngleDegrees"], 0.0)
        lines = list(iter_jsonl(self.log, fps=10.0, ibis_shift_nm_per_lsb=2.0,
                                ibis_roll_deg_per_lsb=0.001, ibis_flags=0))
        first = json.loads(lines[0])["frame"]["ibis"][0]
        self.assertEqual(first["shiftXNm"], 200.0)
        self.assertEqual(first["shiftYNm"], -400.0)
        second = json.loads(lines[0])["frame"]["ibis"][1]
        self.assertAlmostEqual(second["rollAngleDegrees"], 1.0, places=12)
        with self.assertRaisesRegex(ConversionError, "IBIS flags"):
            list(iter_jsonl(self.log, fps=10.0, ibis_flags=8))

    def test_ibis_unknown_scale_refuses_until_overridden(self):
        blob = build_raw_log_v2(
            self.gyro_ts[:4], self.gyro[:4], self.ibis_ts[:2], self.ibis[:2],
            gyro_scale_rad_s_per_lsb=0.001, sample_rate_millihz=500_000,
            ibis_sample_rate_millihz=100_000, ibis_shift_nm_per_lsb=0.0,
            ibis_roll_deg_per_lsb=0.0)
        log = parse_raw_log(blob)
        with self.assertRaisesRegex(ConversionError, "IBIS shift scale is unknown"):
            list(iter_jsonl(log, fps=10.0))
        text = "".join(iter_jsonl(log, fps=10.0, ibis_shift_nm_per_lsb=1.0,
                                  ibis_roll_deg_per_lsb=1e-6))
        self.assertEqual(json.loads(text)["frame"]["ibis"][0]["shiftXNm"], 100.0)

    def test_cli_ibis_drop_and_overrides(self):
        with tempfile.TemporaryDirectory() as td:
            raw = Path(td) / "clip.s9gyro"
            write_raw_log(raw, self.blob)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(convert_main([str(raw)]), 2)  # GCSV must refuse IBIS
            out = convert_file(raw, fmt="gcsv", allow_ibis_drop=True)
            self.assertEqual(out.read_text(encoding="utf-8").count("\n"),
                             500 + 8)  # 8 header lines + 500 rows; trailing newline
            out = convert_file(raw, fmt="jsonl", fps=10.0, frame_width=640,
                               frame_height=480, ibis_flags=IBIS_NEGATE_X)
            first = json.loads(out.read_text(encoding="utf-8").splitlines()[0])
            self.assertEqual(first["frame"]["ibis"][0]["shiftXNm"], -50.0)

    def test_frame_grid_covers_late_ibis_sample(self):
        # Gyro ends at 108 ms; last IBIS extends to 200 ms. Frame grid must cover both.
        gyro_ts = [1_000_000 + i * 2000 for i in range(5)]
        ibis_ts = [1_000_000, 1_200_000]
        blob = build_raw_log_v2(
            gyro_ts, [(1, 2, 3)] * 5, ibis_ts, [(100, 200, 300), (400, 500, 600)],
            gyro_scale_rad_s_per_lsb=0.001, sample_rate_millihz=500_000,
            ibis_sample_rate_millihz=5_000)
        lines = list(iter_jsonl(parse_raw_log(blob), fps=10.0))
        self.assertEqual(len(lines), 3)  # 0, 100, 200 ms frames
        last = json.loads(lines[-1])
        self.assertEqual(last["frame"]["ibis"][0]["sampleTimestampUs"], 200_000.0)

    def test_demo_default_is_v2_with_ibis_and_can_opt_out(self):
        blob = synthetic_capture(duration_s=1.0, rate_hz=500)
        log = parse_raw_log(blob)
        self.assertEqual(log.header.version, 2)
        self.assertEqual(len(log.records), 500)
        self.assertEqual(len(log.ibis), 100)
        self.assertEqual(log.ibis_meta.sample_rate_millihz, 100_000)
        v1 = parse_raw_log(synthetic_capture(duration_s=1.0, rate_hz=500, with_ibis=False))
        self.assertEqual(v1.header.version, 1)
        self.assertIsNone(v1.ibis_meta)
        self.assertEqual(v1.ibis, [])


@unittest.skipIf(telemetry_parser is None, "telemetry-parser is not installed")
class IbisTelemetryParserIntegrationTests(unittest.TestCase):
    def test_real_parser_reads_jsonl_ibis_and_applies_generated_sign_handling(self):
        # Raw values are intentionally already in Gyroflow's proto convention:
        # shiftX/Y in nm, roll in degrees with 1e-6 scale; flags=0.
        t0 = 3_000_000
        gyro_ts = [t0 + i * 2_000 for i in range(250)]  # 0.5 s at 500 Hz
        gyro = [(i, -i, 0) for i in range(250)]
        ibis_ts = [t0 + i * 10_000 for i in range(50)]   # 0.5 s at 100 Hz
        ibis = [(1000 + i, -2000 - i, 1000 * i) for i in range(50)]
        blob = build_raw_log_v2(
            gyro_ts, gyro, ibis_ts, ibis,
            gyro_scale_rad_s_per_lsb=0.001, sample_rate_millihz=500_000,
            ibis_sample_rate_millihz=100_000, ibis_shift_nm_per_lsb=1.0,
            ibis_roll_deg_per_lsb=1e-6, ibis_flags=0,
        )
        log = parse_raw_log(blob)
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "clip.jsonl"
            path.write_text("".join(iter_jsonl(log, fps=30.0, frame_width=1920,
                                               frame_height=1080)), encoding="utf-8")
            parser = telemetry_parser.Parser(str(path))
            frames = parser.telemetry()
            self.assertEqual(len(frames), 15)
            ibis_frames = [f["IBIS"] for f in frames if "IBIS" in f]
            self.assertEqual(len(ibis_frames), 15)
            shifts = [s for f in ibis_frames for s in f["Data"]]
            angles = [s for f in ibis_frames for s in f["Data2"]]
            self.assertEqual(len(shifts), 50)
            self.assertEqual(len(angles), 50)
            # telemetry-parser flips proto image-content shifts to its internal
            # sensor-displacement sign and converts degrees to millidegrees.
            self.assertEqual(shifts[0]["x"], -1000)
            self.assertEqual(shifts[0]["y"], 2000)
            self.assertEqual(angles[0]["z"], 0)
            self.assertEqual(angles[1]["z"], 1)  # 0.001 degrees = 1 millidegree
            self.assertEqual(shifts[-1]["x"], -1049)
            self.assertEqual(shifts[-1]["y"], 2049)
            self.assertEqual(angles[-1]["z"], 49)
            # Confirm every timestamp is frame-relative like telemetry-parser expects.
            first_frame = frames[0]["IBIS"]
            self.assertEqual(first_frame["Data"][0]["t"], 0)
            self.assertEqual(first_frame["Data"][1]["t"], 10000)


if __name__ == "__main__":
    unittest.main(verbosity=2)
