"""Offline validation of the bis_debug tick counting hook."""
from __future__ import annotations

import importlib.util
import struct
import unittest

from experimental_gyro_untested import camera_probe as small
from experimental_gyro_untested import gyro_logger as g
from experimental_gyro_untested import tick_probe as t

HAS_UNICORN = importlib.util.find_spec("unicorn") is not None
HAS_KEYSTONE = importlib.util.find_spec("keystone") is not None


class StaticTests(unittest.TestCase):
    def test_layout_and_patch_word(self):
        self.assertLessEqual(t.TRAMP_ADDR + len(t.TRAMP_CODE), t.CTRL_ADDR)
        self.assertLessEqual(t.CTRL_ADDR + t.CTRL_SIZE, 0x11E5C0000)          # below the logger control page
        self.assertGreaterEqual(t.TRAMP_ADDR, g.TEXT_ADDR + g.TEXT_SIZE)      # above the logger text buffer
        self.assertEqual(t.ARMED_QWORD >> 32, t.TICK_ORIGINAL_QWORD >> 32)   # second instruction untouched
        self.assertEqual(t.ARMED_QWORD & 0xFFFFFFFF, 0x1477F494)              # b 0x11E5BF000 from 0x11C7C1DB0
        self.assertEqual(t.REC_FLAG_ADDR, g.REC_SIGNAL[0])

    def test_decode(self):
        raw = struct.pack("<IIIIQQQIIIIII", 300, 1, 0, 120, 999, 24_000_000, 72_000_000, 10, 130,
                          400_000, 401_000, 1, 1)
        d = t.decode_ctrl(raw)
        self.assertAlmostEqual(d["min_interval_ms"], 16.6667, places=3)
        self.assertEqual(d["recording_span_s"], 2.0)


@unittest.skipUnless(HAS_KEYSTONE, "keystone is needed to re-assemble")
class AssemblyTests(unittest.TestCase):
    def test_embedded_code_equals_assembly(self):
        self.assertEqual(t.assemble_source(), t.TRAMP_CODE)


@unittest.skipUnless(HAS_UNICORN, "unicorn is needed for the arm64 emulator")
class EmulationTests(unittest.TestCase):
    def setUp(self):
        from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_PROT_ALL
        from unicorn import arm64_const as R
        self.R = R
        self.uc = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        for a, n in ((0x11E5BF000, 0x1000), (0x116AEA000, 0x1000), (0x11C7C1000, 0x1000), (0x20000000, 0x20000)):
            self.uc.mem_map(a, n, UC_PROT_ALL)
        self.uc.mem_write(t.TRAMP_ADDR, t.TRAMP_CODE)
        self.set_flag(0)

    def set_flag(self, v):
        self.uc.mem_write(t.REC_FLAG_ADDR, struct.pack("<I", 0x00010000 | v))

    def ctrl(self):
        return t.decode_ctrl(bytes(self.uc.mem_read(t.CTRL_ADDR, t.CTRL_SIZE)))

    def tick(self):
        R = self.R
        regs = {i: 0x700 + i for i in range(9)}
        for i, v in regs.items():
            self.uc.reg_write(getattr(R, f"UC_ARM64_REG_X{i}"), v)
        self.uc.reg_write(R.UC_ARM64_REG_X30, 0x3030)
        sp0 = 0x20018000
        self.uc.reg_write(R.UC_ARM64_REG_SP, sp0)
        self.uc.emu_start(t.TRAMP_ADDR, t.TICK_ADDR + 4, count=1000)
        self.assertEqual(self.uc.reg_read(R.UC_ARM64_REG_PC), t.TICK_ADDR + 4)
        self.assertEqual(self.uc.reg_read(R.UC_ARM64_REG_SP), sp0 - 0x550)
        for i, v in regs.items():
            self.assertEqual(self.uc.reg_read(getattr(R, f"UC_ARM64_REG_X{i}")), v, f"x{i}")
        self.assertEqual(self.uc.reg_read(R.UC_ARM64_REG_X30), 0x3030)

    def test_counts_and_flushes_once(self):
        for _ in range(5):
            self.tick()
        d = self.ctrl()
        self.assertEqual((d["calls"], d["flushed"], d["rises"], d["falls"]), (5, True, 0, 0))
        self.assertGreater(d["t_last"], 0)
        self.assertLessEqual(d["min_interval_ms"], d["max_interval_ms"])
        self.assertGreater(d["max_interval_ms"], 0)

    def test_record_edges(self):
        self.tick(); self.tick()
        self.set_flag(1)
        self.tick(); self.tick(); self.tick()
        d = self.ctrl()
        self.assertEqual((d["rises"], d["calls_at_rise"], d["calls_while_recording"], d["recording_now"]), (1, 3, 3, True))
        self.set_flag(0)
        self.tick()
        d = self.ctrl()
        self.assertEqual((d["falls"], d["calls_at_fall"], d["recording_now"]), (1, 6, False))
        self.assertGreater(d["t_fall"], d["t_rise"])
        self.tick()
        self.assertEqual(self.ctrl()["falls"], 1)


class HostWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.mem = {}
        orig = (small._camera_identity, small._read_qwords, small._read_bytes, small._write_bytes)
        small._camera_identity = lambda c: ("DC-S9", "0210")
        small._read_qwords = lambda c, a, n, fast=False: [int.from_bytes(self.get(a + 16 * i, 8), "little")
                                                          for i in range(n)]
        small._read_bytes = lambda c, a, n, fast=False: self.get(a, n)
        small._write_bytes = lambda c, a, d: self.put(a, d)

        def restore():
            (small._camera_identity, small._read_qwords, small._read_bytes, small._write_bytes) = orig
        self.addCleanup(restore)
        self.put(t.TICK_ADDR, struct.pack("<Q", t.TICK_ORIGINAL_QWORD))

    def get(self, a, n):
        return bytes(self.mem.get(a + i, 0) for i in range(n))

    def put(self, a, d):
        for i, b in enumerate(d):
            self.mem[a + i] = b

    def test_arm_status_disarm(self):
        self.assertTrue(t.arm(None)["armed"])
        st = t.status(None)
        self.assertTrue(st["hook_armed"] and st["code_matches"])
        with self.assertRaises(small.ProbeSafetyError):
            t.arm(None)
        self.assertEqual(t.disarm(None), {"restored": True, "already_original": False})
        self.assertTrue(t.status(None)["hook_original"])

    def test_refuses_unknown_bytes(self):
        self.put(t.TICK_ADDR, struct.pack("<Q", 0x1122334455667788))
        with self.assertRaises(small.ProbeSafetyError):
            t.arm(None)
        with self.assertRaises(small.ProbeSafetyError):
            t.disarm(None)


if __name__ == "__main__":
    unittest.main()
