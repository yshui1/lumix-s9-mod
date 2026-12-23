"""Offline ARM64 emulation test for the RAM-ring append routine.

This proves only the tiny register/RAM routine.  It is not an on-camera test
and contains no hardware addresses or sensor-discovery logic.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import struct
import unittest

from experimental_gyro_untested.capture_core import (
    CODE, CODE_ADDR, CTX_MAGIC, CTX_SIZE, FINALIZE_CODE, FINALIZE_CODE_ADDR,
    FINALIZE2_CODE, FINALIZE2_CODE_ADDR, assemble_finalize_source,
    assemble_finalize2_source, assemble_source, emulated_ring_to_raw_log,
    emulated_rings_to_raw_log_v2, make_header_template, make_header_template_v2,
    pack_context, unpack_context,
)
from experimental_gyro_untested.convert import iter_jsonl, to_gcsv
from experimental_gyro_untested.rawlog import parse_raw_log
import json

HAS_UNICORN = importlib.util.find_spec("unicorn") is not None
HAS_KEYSTONE = importlib.util.find_spec("keystone") is not None


@unittest.skipUnless(HAS_UNICORN, "unicorn is not installed")
class CaptureCoreEmulationTests(unittest.TestCase):
    CTX = 0x30000000
    IBIS_CTX = 0x30000400
    RING = 0x31000000
    IBIS_RING = 0x31008000
    DST = 0x32000000
    STACK = 0x20000000
    SENTINEL = CODE_ADDR + 0x800

    def setUp(self):
        from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_PROT_ALL
        from unicorn.arm64_const import (UC_ARM64_REG_SP, UC_ARM64_REG_W0, UC_ARM64_REG_W2,
                                         UC_ARM64_REG_W3, UC_ARM64_REG_W4, UC_ARM64_REG_X0,
                                         UC_ARM64_REG_X1, UC_ARM64_REG_X2, UC_ARM64_REG_X3,
                                         UC_ARM64_REG_X4, UC_ARM64_REG_X5, UC_ARM64_REG_X30)
        self.reg = dict(SP=UC_ARM64_REG_SP, W0=UC_ARM64_REG_W0, W2=UC_ARM64_REG_W2,
                        W3=UC_ARM64_REG_W3, W4=UC_ARM64_REG_W4, X0=UC_ARM64_REG_X0,
                        X1=UC_ARM64_REG_X1, X2=UC_ARM64_REG_X2, X3=UC_ARM64_REG_X3,
                        X4=UC_ARM64_REG_X4, X5=UC_ARM64_REG_X5, X30=UC_ARM64_REG_X30)
        self.uc = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        self.uc.mem_map(CODE_ADDR, 0x3000, UC_PROT_ALL)
        self.uc.mem_map(self.STACK, 0x10000, UC_PROT_ALL)
        self.uc.mem_map(self.CTX, 0x1000, UC_PROT_ALL)
        self.uc.mem_map(self.RING, 0x10000, UC_PROT_ALL)
        self.uc.mem_map(self.DST, 0x1000, UC_PROT_ALL)
        self.uc.mem_write(CODE_ADDR, CODE)
        self.uc.mem_write(FINALIZE_CODE_ADDR, FINALIZE_CODE)
        self.uc.mem_write(FINALIZE2_CODE_ADDR, FINALIZE2_CODE)
        # A stop target for the routine's RET.  The routine itself uses no stack.
        self.uc.mem_write(self.SENTINEL, bytes.fromhex("c0035fd6"))  # ret
        self.uc.reg_write(self.reg["SP"], self.STACK + 0xF000)

    def reset_ring(self, capacity, ctx=None, ring=None):
        ctx = self.CTX if ctx is None else ctx
        ring = self.RING if ring is None else ring
        self.uc.mem_write(ctx, pack_context(ring, capacity))
        self.uc.mem_write(ring, b"\xcc" * (capacity * 24 + 8))

    def append(self, ts, gx, gy, gz, ctx=None):
        self.uc.reg_write(self.reg["X0"], self.CTX if ctx is None else ctx)
        self.uc.reg_write(self.reg["X1"], ts)
        # Writing Wn truncates to 32 bits, matching the signed-int32 ABI.
        self.uc.reg_write(self.reg["W2"], gx & 0xFFFFFFFF)
        self.uc.reg_write(self.reg["W3"], gy & 0xFFFFFFFF)
        self.uc.reg_write(self.reg["W4"], gz & 0xFFFFFFFF)
        self.uc.reg_write(self.reg["X30"], self.SENTINEL)
        self.uc.emu_start(CODE_ADDR, self.SENTINEL, count=1000)
        self.assertEqual(self.uc.reg_read(self.reg["X30"]), self.SENTINEL)
        return self.uc.reg_read(self.reg["W0"])

    def context(self):
        return unpack_context(bytes(self.uc.mem_read(self.CTX, CTX_SIZE)))

    def finalize(self, template):
        template_addr = self.CTX + 0x100
        self.uc.mem_write(template_addr, template)
        self.uc.reg_write(self.reg["X0"], self.DST)
        self.uc.reg_write(self.reg["X1"], self.CTX)
        self.uc.reg_write(self.reg["X2"], self.RING)
        self.uc.reg_write(self.reg["X3"], template_addr)
        self.uc.reg_write(self.reg["X30"], self.SENTINEL)
        self.uc.emu_start(FINALIZE_CODE_ADDR, self.SENTINEL, count=10000)
        return self.uc.reg_read(self.reg["X0"])

    def finalize_v2(self, template):
        template_addr = self.CTX + 0x300
        self.uc.mem_write(template_addr, template)
        for key, value in (("X0", self.DST), ("X1", self.CTX), ("X2", self.RING),
                           ("X3", self.IBIS_CTX), ("X4", self.IBIS_RING),
                           ("X5", template_addr), ("X30", self.SENTINEL)):
            self.uc.reg_write(self.reg[key], value)
        self.uc.emu_start(FINALIZE2_CODE_ADDR, self.SENTINEL, count=10000)
        return self.uc.reg_read(self.reg["X0"])

    def test_constant_code_size(self):
        self.assertEqual(len(CODE), 116)
        self.assertEqual(CODE[-4:], bytes.fromhex("c0035fd6"))  # final RET

    @unittest.skipUnless(HAS_KEYSTONE, "keystone is not installed")
    def test_constant_matches_assembler(self):
        self.assertEqual(assemble_source(), CODE)
        self.assertEqual(assemble_finalize_source(), FINALIZE_CODE)
        self.assertEqual(assemble_finalize2_source(), FINALIZE2_CODE)

    def test_finalize_code_size(self):
        self.assertEqual(len(FINALIZE_CODE), 152)
        self.assertEqual(FINALIZE_CODE[-4:], bytes.fromhex("c0035fd6"))
        self.assertEqual(len(FINALIZE2_CODE), 264)
        self.assertEqual(FINALIZE2_CODE[-4:], bytes.fromhex("c0035fd6"))

    def test_appends_24_byte_records_to_emulated_ram(self):
        self.reset_ring(4)
        samples = [(0x1_0000_0000, 123, -456, 789), (0x1_0000_07D0, -2147483648, 2147483647, -1)]
        for ts, gx, gy, gz in samples:
            self.assertEqual(self.append(ts, gx, gy, gz), 0)
        ctx = self.context()
        self.assertEqual(ctx["accepted"], 2)
        self.assertEqual(ctx["dropped"], 0)
        self.assertEqual(ctx["write_index"], 2)
        self.assertEqual(ctx["next_sequence"], 2)
        raw = bytes(self.uc.mem_read(self.RING, 48))
        expected = b"".join(struct.pack("<QiiiI", *s, i) for i, s in enumerate(samples))
        self.assertEqual(raw, expected)
        self.assertEqual(self.uc.mem_read(self.RING + 48, 8), b"\xcc" * 8)  # nothing beyond count

    def test_full_ring_drops_new_samples_and_keeps_old_records(self):
        self.reset_ring(2)
        self.assertEqual(self.append(10, 1, 2, 3), 0)
        self.assertEqual(self.append(20, 4, 5, 6), 0)
        before = bytes(self.uc.mem_read(self.RING, 48))
        self.assertEqual(self.append(30, 7, 8, 9), 1)
        self.assertEqual(self.append(40, 10, 11, 12), 1)
        ctx = self.context()
        self.assertEqual((ctx["accepted"], ctx["dropped"], ctx["write_index"], ctx["next_sequence"]),
                         (2, 2, 2, 2))
        self.assertEqual(bytes(self.uc.mem_read(self.RING, 48)), before)

    def test_zero_capacity_is_safe(self):
        self.reset_ring(0)
        self.assertEqual(self.append(100, 1, 2, 3), 1)
        self.assertEqual(self.context()["dropped"], 1)
        self.assertEqual(self.context()["write_index"], 0)
        self.assertEqual(self.context()["magic"], CTX_MAGIC)

    def test_emulated_ring_finalises_and_converts_end_to_end(self):
        self.reset_ring(2)
        self.assertEqual(self.append(0x10000, 12, -34, 56), 0)
        self.assertEqual(self.append(0x107D0, -78, 90, -12), 0)
        self.assertEqual(self.append(0x10FA0, 1, 2, 3), 1)  # dropped, not overwriting
        ctx = bytes(self.uc.mem_read(self.CTX, CTX_SIZE))
        ring = bytes(self.uc.mem_read(self.RING, 48))
        blob = emulated_ring_to_raw_log(
            ctx, ring, gyro_scale_rad_s_per_lsb=0.001, sample_rate_millihz=500_000,
            orientation="XYZ", clock="MONO")
        log = parse_raw_log(blob)
        self.assertEqual(len(log.records), 2)
        self.assertEqual(log.header.dropped_samples, 1)
        self.assertEqual(log.header.sample_rate_millihz, 500_000)
        self.assertEqual([r.raw_gyro() for r in log.records], [(12, -34, 56), (-78, 90, -12)])
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertIn("0,12,-34,56\n", to_gcsv(log))

    def test_emulated_a64_finaliser_matches_python_finaliser(self):
        self.reset_ring(2)
        self.assertEqual(self.append(0x10000, 12, -34, 56), 0)
        self.assertEqual(self.append(0x107D0, -78, 90, -12), 0)
        self.assertEqual(self.append(0x10FA0, 1, 2, 3), 1)
        template = make_header_template(
            gyro_scale_rad_s_per_lsb=0.001, sample_rate_millihz=500_000,
            orientation="XYZ", clock="MONO")
        total = self.finalize(template)
        self.assertEqual(total, 96 + 2 * 24)
        got = bytes(self.uc.mem_read(self.DST, total))
        want = emulated_ring_to_raw_log(
            bytes(self.uc.mem_read(self.CTX, CTX_SIZE)),
            bytes(self.uc.mem_read(self.RING, 48)),
            gyro_scale_rad_s_per_lsb=0.001, sample_rate_millihz=500_000)
        self.assertEqual(got, want)
        log = parse_raw_log(got)
        self.assertEqual(log.header.dropped_samples, 1)
        self.assertEqual([r.raw_gyro() for r in log.records], [(12, -34, 56), (-78, 90, -12)])

    def test_emulated_a64_finaliser_rejects_empty_ring(self):
        self.reset_ring(2)
        template = make_header_template(
            gyro_scale_rad_s_per_lsb=0.001, sample_rate_millihz=500_000)
        self.assertEqual(self.finalize(template), (1 << 64) - 1)

    def test_emulated_a64_v2_finaliser_matches_python_and_keeps_ibis(self):
        self.reset_ring(2)
        self.reset_ring(2, self.IBIS_CTX, self.IBIS_RING)
        self.assertEqual(self.append(0x10000, 12, -34, 56), 0)
        self.assertEqual(self.append(0x107D0, -78, 90, -12), 0)
        self.assertEqual(self.append(0x10FA0, 1, 2, 3), 1)  # gyro dropped, not overwriting
        self.assertEqual(self.append(0x10000, 1000, -2000, 3000, ctx=self.IBIS_CTX), 0)
        self.assertEqual(self.append(0x11000, 1100, -2100, 4000, ctx=self.IBIS_CTX), 0)
        self.assertEqual(self.append(0x12000, 9, 9, 9, ctx=self.IBIS_CTX), 1)  # IBIS dropped
        template = make_header_template_v2(
            gyro_scale_rad_s_per_lsb=0.001, sample_rate_millihz=500_000,
            ibis_sample_rate_millihz=100_000, ibis_shift_nm_per_lsb=0.5,
            ibis_roll_deg_per_lsb=1e-6, ibis_flags=5, orientation="XYZ", clock="MONO")
        total = self.finalize_v2(template)
        self.assertEqual(total, 160 + 2 * 24 + 2 * 24)
        got = bytes(self.uc.mem_read(self.DST, total))
        want = emulated_rings_to_raw_log_v2(
            bytes(self.uc.mem_read(self.CTX, CTX_SIZE)),
            bytes(self.uc.mem_read(self.RING, 48)),
            bytes(self.uc.mem_read(self.IBIS_CTX, CTX_SIZE)),
            bytes(self.uc.mem_read(self.IBIS_RING, 48)),
            gyro_scale_rad_s_per_lsb=0.001, sample_rate_millihz=500_000,
            ibis_sample_rate_millihz=100_000, ibis_shift_nm_per_lsb=0.5,
            ibis_roll_deg_per_lsb=1e-6, ibis_flags=5,
        )
        self.assertEqual(got, want)
        log = parse_raw_log(got)
        self.assertEqual(log.header.version, 2)
        self.assertEqual(log.header.dropped_samples, 1)
        self.assertEqual(log.ibis_meta.dropped_samples, 1)
        self.assertEqual(log.ibis_meta.flags, 5)
        self.assertEqual([r.raw_gyro() for r in log.records], [(12, -34, 56), (-78, 90, -12)])
        self.assertEqual([r.raw_ibis() for r in log.ibis], [(1000, -2000, 3000), (1100, -2100, 4000)])
        message = json.loads(next(iter_jsonl(log, fps=10.0)))
        self.assertEqual(message["frame"]["ibis"][0]["shiftXNm"], -500.0)  # negate X from flags=1
        self.assertEqual(message["frame"]["ibis"][0]["shiftYNm"], -1000.0)
        self.assertEqual(message["frame"]["ibis"][1]["shiftXNm"], -550.0)
        self.assertAlmostEqual(message["frame"]["ibis"][1]["rollAngleDegrees"], -0.004, places=12)

    def test_emulated_a64_v2_finaliser_rejects_empty_ibis_ring(self):
        self.reset_ring(2)
        self.reset_ring(2, self.IBIS_CTX, self.IBIS_RING)
        self.assertEqual(self.append(0x10000, 1, 2, 3), 0)
        template = make_header_template_v2(
            gyro_scale_rad_s_per_lsb=0.001, sample_rate_millihz=500_000,
            ibis_sample_rate_millihz=100_000, ibis_shift_nm_per_lsb=1.0,
            ibis_roll_deg_per_lsb=1e-6)
        self.assertEqual(self.finalize_v2(template), (1 << 64) - 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
