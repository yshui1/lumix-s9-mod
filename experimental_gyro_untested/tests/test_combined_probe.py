"""Offline layout/emulation checks for the simultaneous gyro + BIS probe."""
from __future__ import annotations

import importlib.util
import struct
import unittest

from experimental_gyro_untested import combined_probe as c
from experimental_gyro_untested import full_batch_probe as full
from experimental_gyro_untested import highrate_bis_probe as rate
from experimental_gyro_untested import camera_probe as small

HAS_UNICORN = importlib.util.find_spec("unicorn") is not None
HAS_KEYSTONE = importlib.util.find_spec("keystone") is not None


class CombinedLayoutTests(unittest.TestCase):
    def test_code_states_and_rings_do_not_overlap(self):
        self.assertEqual(c.GYRO_CODE_ADDR + len(c.GYRO_CODE), 0x11E5B6AB4)
        self.assertLessEqual(c.GYRO_CODE_ADDR + len(c.GYRO_CODE), c.RATE_CODE_ADDR)
        self.assertEqual(c.RATE_CODE_ADDR, 0x11E5B6AE0)
        self.assertEqual(c.RATE_CODE_ADDR + len(c.RATE_CODE), 0x11E5B6BB4)
        self.assertLessEqual(c.RATE_CODE_ADDR + len(c.RATE_CODE), c.RATE_STATE_ADDR)
        self.assertEqual(c.RATE_STATE_ADDR, 0x11E5B6BC0)
        self.assertEqual(c.RATE_RING_ADDR, c.RATE_STATE_ADDR + 0x100)
        self.assertEqual(c.RATE_END_ADDR, c.RATE_RING_ADDR + 128 * 24)
        self.assertLessEqual(c.RATE_END_ADDR, full.FULL_STATE_ADDR)
        self.assertEqual(c.GYRO_RING_ADDR, full.FULL_RING_ADDR)
        self.assertLessEqual(c.GYRO_RING_ADDR, full.FULL_END_ADDR)
        self.assertLessEqual(full.FULL_END_ADDR, 0x11E5C0000)
        # Full gyro code timestamped+accelerometer 692 bytes; rate code212 bytes.
        self.assertEqual(len(c.GYRO_CODE), 692)
        self.assertEqual(len(c.RATE_CODE), 212)

    def test_relocated_rate_branch_and_constants(self):
        self.assertEqual(c.TARGET_HOOK_QWORD, 0xF94264281485E5BC)
        self.assertEqual(c.TARGET_HOOK_QWORD >> 32, rate.TARGET_ORIGINAL_QWORD >> 32)
        self.assertEqual(c.TARGET_HOOK_QWORD & 0xFFFFFFFF, 0x1485E5BC)
        self.assertNotEqual(c.RATE_CODE, rate.RATE_CODE)
        self.assertIn("mov w10, #0x0bc0", c.RATE_SOURCE)
        self.assertIn("and w8, w8, #0x7f", c.RATE_SOURCE)
        self.assertIn("cmp w11, #128", c.RATE_SOURCE)
        self.assertIn("full gyro state latch at B7F04", c.RATE_SOURCE)


@unittest.skipUnless(HAS_KEYSTONE, "keystone needed to verify relocated code bytes")
class CombinedAssemblyTests(unittest.TestCase):
    def test_code_matches_transformed_source(self):
        self.assertEqual(c.assemble_rate_source(), c.RATE_CODE)
        self.assertEqual(len(c.RATE_CODE), 212)
        self.assertEqual(c.GYRO_CODE, full.assemble_probe_source())
        self.assertEqual(c.BOOTSTRAP_CODE, full.assemble_bootstrap_source())


@unittest.skipUnless(HAS_UNICORN, "unicorn needed for relocated sampler test")
class CombinedRateEmulationTests(unittest.TestCase):
    SCRATCH = 0x11E5B0000
    S_GLOBAL_PAGE = 0x116347000
    S_PAGE = 0x1E009000
    TARGET_PAGE = 0x11C43D000

    def setUp(self):
        from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_PROT_ALL
        from unicorn.arm64_const import UC_ARM64_REG_SP, UC_ARM64_REG_PC
        self.pc = UC_ARM64_REG_PC
        self.uc = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        for a, n in ((self.SCRATCH, 0x10000), (self.S_GLOBAL_PAGE, 0x1000),
                     (self.S_PAGE, 0x2000), (self.TARGET_PAGE, 0x1000)):
            self.uc.mem_map(a, n, UC_PROT_ALL)
        self.uc.reg_write(UC_ARM64_REG_SP, 0x20000000)
        self.uc.mem_write(c.RATE_CODE_ADDR, c.RATE_CODE)
        self.uc.mem_write(c.RATE_STATE_ADDR, b"\0" * c.RATE_STATE_SIZE)
        self.uc.mem_write(full.FULL_STATE_ADDR, b"\0" * 8)
        self.uc.mem_write(self.S_GLOBAL_PAGE + 0x640, struct.pack("<Q", small.BIS_STRUCT_ADDR))
        self.uc.mem_write(small.BIS_STRUCT_ADDR + 0x4FC, struct.pack("<I", 355247))
        self.uc.mem_write(rate.TARGET_RESUME_ADDR, bytes.fromhex("c0035fd6"))
        self.uc.mem_write(c.RATE_RING_ADDR, b"\xcc" * (128 * 24))

    def call(self):
        self.uc.emu_start(c.RATE_CODE_ADDR, rate.TARGET_RESUME_ADDR, count=2000)
        self.assertEqual(self.uc.reg_read(self.pc), rate.TARGET_RESUME_ADDR)
        return rate.decode_state(bytes(self.uc.mem_read(c.RATE_STATE_ADDR, 32)))

    def test_relocated_sampler_freezes_at_128_and_uses_new_ring(self):
        for _ in range(3):
            st = self.call()
        self.assertEqual((st.captured_count, st.latch, st.total_calls, st.write_index), (0, 0, 3, 0))
        for off, value in ((0x2FC, 1234), (0x300, -5678), (0x304, 91011)):
            self.uc.mem_write(small.BIS_STRUCT_ADDR + off, struct.pack("<i", value))
        # Raw BIS values alone no longer trigger the paired sampler.
        st = self.call()
        self.assertEqual((st.captured_count, st.latch), (0, 0))
        # Gyro latch is the trigger; capture then proceeds every high-rate call.
        self.uc.mem_write(full.FULL_STATE_ADDR, struct.pack("<II", 1, 1))
        st = self.call()
        self.assertEqual((st.captured_count, st.latch, st.total_calls, st.write_index), (1, 1, 5, 1))
        for _ in range(128):
            st = self.call()
        self.assertEqual((st.captured_count, st.latch, st.total_calls, st.write_index), (128, 2, 133, 0))
        raw = bytes(self.uc.mem_read(c.RATE_RING_ADDR, 128 * 24))
        rows = rate.decode_samples(st, raw, record_limit=128)
        self.assertEqual(len(rows), 128)
        self.assertEqual(rows[0].triple, (1234, -5678, 91011))
        self.assertEqual(rows[0].norm, 355247)
        before = raw
        for _ in range(5):
            st2 = self.call()
        self.assertEqual((st2.captured_count, st2.latch, st2.total_calls), (128, 2, 138))
        self.assertEqual(bytes(self.uc.mem_read(c.RATE_RING_ADDR, 128 * 24)), before)

    def test_relocated_sampler_does_not_touch_gyro_ring_or_state(self):
        self.uc.mem_write(c.RATE_STATE_ADDR, b"\0" * 32)
        before = bytes(self.uc.mem_read(full.FULL_STATE_ADDR, 8))
        self.call()
        self.assertEqual(bytes(self.uc.mem_read(full.FULL_STATE_ADDR, 8)), before)
        # Last byte of BIS ring is below full state; no spill into gyro area.
        self.assertLess(c.RATE_END_ADDR, full.FULL_STATE_ADDR)


if __name__ == "__main__":
    unittest.main(verbosity=2)
