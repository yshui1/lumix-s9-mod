"""Offline validation of the one-shot job-queue SD write probe."""
from __future__ import annotations

import importlib.util
import struct
import unittest

from experimental_gyro_untested import camera_probe as small
from experimental_gyro_untested import full_batch_probe as fbp
from experimental_gyro_untested import sd_write_probe as sd

HAS_UNICORN = importlib.util.find_spec("unicorn") is not None
HAS_KEYSTONE = importlib.util.find_spec("keystone") is not None
RET = struct.pack("<I", 0xD65F03C0)
SENTINEL = 0xABCD0000


class LayoutTests(unittest.TestCase):
    def test_reuses_validated_bootstrap_and_fits_scratch(self):
        self.assertEqual(sd.BOOTSTRAP_CODE, fbp.FULL_BOOTSTRAP_CODE)
        self.assertEqual(sd.PROBE_ADDR, 0x11E5B6800)
        self.assertLessEqual(sd.PROBE_ADDR + len(sd.PROBE_CODE), sd.STATE_ADDR)
        self.assertEqual(sd.STATE_ADDR + sd.STATE_SIZE, fbp.FULL_RING_ADDR)

    def test_state_roundtrip_and_validation(self):
        st = sd.build_state()
        self.assertEqual(len(st), sd.STATE_SIZE)
        d = sd.decode_state(st)
        self.assertEqual((d["status"], d["post_ret"], d["write_ret"], d["zero_ok"]), (0, None, None, True))
        self.assertEqual(d["path"], "a:\\GYROTST.TXT")
        self.assertEqual(d["payload_len"], len(sd.DEFAULT_DATA))
        self.assertEqual(st[sd.ST_PATH + len(sd.DEFAULT_PATH)], 0)  # NUL-terminated
        for bad in (dict(path=b""), dict(path=b"x" * 64), dict(path=b"a\0b"),
                    dict(data=b""), dict(data=b"x" * 129)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                sd.build_state(**bad)


@unittest.skipUnless(HAS_KEYSTONE, "keystone is needed to re-assemble")
class AssemblyTests(unittest.TestCase):
    def test_embedded_code_equals_assembly_and_writer_label(self):
        self.assertEqual(sd.assemble_probe_source(), sd.PROBE_CODE)
        # `adr x0, writer` must resolve to WRITER_ADDR, and writer starts with its prologue.
        off = sd.WRITER_ADDR - sd.PROBE_ADDR
        self.assertEqual(sd.PROBE_CODE[off:off + 4], bytes.fromhex("fd7bbfa9"))  # stp x29,x30,[sp,#-16]!


@unittest.skipUnless(HAS_UNICORN, "unicorn is needed for the arm64 emulator")
class EmulationTests(unittest.TestCase):
    def setUp(self):
        from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_PROT_ALL, UC_HOOK_CODE
        from unicorn import arm64_const as R
        self.R = R
        self.uc = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        for addr, size in ((0x11E5B0000, 0x10000), (0x11CBE9000, 0x1000), (0x11CB24000, 0x1000),
                           (0x11CAAB000, 0x1000), (0x20000000, 0x20000), (SENTINEL, 0x1000)):
            self.uc.mem_map(addr, size, UC_PROT_ALL)
        self.uc.mem_write(sd.PROBE_ADDR, sd.PROBE_CODE)
        self.uc.mem_write(sd.STATE_ADDR, sd.build_state())
        self.uc.mem_write(sd.JOB_POST_ADDR, RET)
        self.uc.mem_write(sd.WRITE_FILE_ADDR, RET)
        self.calls = []
        self.post_ret = 0
        self.write_ret = len(sd.DEFAULT_DATA)
        self.uc.hook_add(UC_HOOK_CODE, self._stub, begin=sd.JOB_POST_ADDR, end=sd.JOB_POST_ADDR)
        self.uc.hook_add(UC_HOOK_CODE, self._stub, begin=sd.WRITE_FILE_ADDR, end=sd.WRITE_FILE_ADDR)

    def _stub(self, uc, address, size, user):
        R = self.R
        args = [uc.reg_read(getattr(R, f"UC_ARM64_REG_X{i}")) for i in range(4)]
        name = "post" if address == sd.JOB_POST_ADDR else "write"
        extra = {}
        if name == "post":
            extra["zero"] = struct.unpack("<i", uc.mem_read(args[3], 4))[0]
            ret = self.post_ret
        else:
            extra["path"] = bytes(uc.mem_read(args[0], 64)).split(b"\0")[0]
            extra["data"] = bytes(uc.mem_read(args[1], args[2] & 0xFFFFFFFF))
            ret = self.write_ret
        # clobber caller-saved registers like a real callee would
        for i in range(1, 18):
            uc.reg_write(getattr(R, f"UC_ARM64_REG_X{i}"), 0xDEAD0000 + i)
        uc.reg_write(R.UC_ARM64_REG_X0, ret & 0xFFFFFFFFFFFFFFFF)
        self.calls.append((name, args, extra))

    def state(self):
        return sd.decode_state(bytes(self.uc.mem_read(sd.STATE_ADDR, sd.STATE_SIZE)))

    def run_handler(self):
        """Enter like the bootstrap path does and stop at the original handler's resume point."""
        R = self.R
        regs = {i: 0x1000 + i for i in range(9)}
        for i, v in regs.items():
            self.uc.reg_write(getattr(R, f"UC_ARM64_REG_X{i}"), v)
        self.uc.reg_write(R.UC_ARM64_REG_X19, 0x1919)
        self.uc.reg_write(R.UC_ARM64_REG_X20, 0x2020)
        self.uc.reg_write(R.UC_ARM64_REG_X30, 0x30303030)
        sp0 = 0x20018000
        self.uc.reg_write(R.UC_ARM64_REG_SP, sp0)
        self.uc.emu_start(sd.PROBE_ADDR, small.IMU_RESUME_ADDR, count=10000)
        self.assertEqual(self.uc.reg_read(R.UC_ARM64_REG_PC), small.IMU_RESUME_ADDR)
        # handler sees its own arguments, LR and the displaced-instruction stack frame
        for i, v in regs.items():
            self.assertEqual(self.uc.reg_read(getattr(R, f"UC_ARM64_REG_X{i}")), v, f"x{i}")
        self.assertEqual(self.uc.reg_read(R.UC_ARM64_REG_X30), 0x30303030)
        self.assertEqual(self.uc.reg_read(R.UC_ARM64_REG_SP), sp0 - 0x50)
        self.assertEqual(struct.unpack("<QQ", self.uc.mem_read(sp0 - 0x50, 16)), (0x1919, 0x2020))

    def run_writer(self):
        R = self.R
        sp0 = 0x2001C000
        self.uc.reg_write(R.UC_ARM64_REG_SP, sp0)
        self.uc.reg_write(R.UC_ARM64_REG_X0, 0)
        self.uc.reg_write(R.UC_ARM64_REG_X30, SENTINEL)
        self.uc.reg_write(R.UC_ARM64_REG_X29, 0x2929)
        self.uc.emu_start(sd.WRITER_ADDR, SENTINEL, count=10000)
        self.assertEqual(self.uc.reg_read(R.UC_ARM64_REG_SP), sp0)
        self.assertEqual(self.uc.reg_read(R.UC_ARM64_REG_X29), 0x2929)
        return self.uc.reg_read(R.UC_ARM64_REG_X0) & 0xFFFFFFFF

    def test_first_call_posts_one_job_with_exact_contract(self):
        self.run_handler()
        self.assertEqual(len(self.calls), 1)
        name, args, extra = self.calls[0]
        self.assertEqual(name, "post")
        self.assertEqual(args[0], sd.WRITER_ADDR)
        self.assertEqual(args[1:3], [0, 0])
        self.assertEqual(args[3], sd.STATE_ADDR + sd.ST_ZERO)
        self.assertEqual(extra["zero"], 0)
        st = self.state()
        self.assertEqual((st["status"], st["post_ret"], st["write_ret"]), (1, 0, None))

    def test_later_calls_are_one_shot_and_side_effect_free(self):
        self.run_handler()
        before = bytes(self.uc.mem_read(sd.STATE_ADDR, sd.STATE_SIZE))
        for _ in range(3):
            self.run_handler()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(bytes(self.uc.mem_read(sd.STATE_ADDR, sd.STATE_SIZE)), before)

    def test_post_failure_is_recorded(self):
        self.post_ret = -1
        self.run_handler()
        self.assertEqual(self.state()["post_ret"], -1)

    def test_writer_calls_write_file_and_records_result(self):
        self.run_handler()
        self.assertEqual(self.run_writer(), 0)
        name, args, extra = self.calls[1]
        self.assertEqual(name, "write")
        self.assertEqual(args[0], sd.STATE_ADDR + sd.ST_PATH)
        self.assertEqual(args[1], sd.STATE_ADDR + sd.ST_DATA)
        self.assertEqual(args[2] & 0xFFFFFFFF, len(sd.DEFAULT_DATA))
        self.assertEqual(extra["path"], sd.DEFAULT_PATH)
        self.assertEqual(extra["data"], sd.DEFAULT_DATA)
        st = self.state()
        self.assertEqual((st["status"], st["status_text"], st["write_ret"]),
                         (2, "writer_done", len(sd.DEFAULT_DATA)))

    def test_writer_records_negative_error(self):
        self.write_ret = -0x7FFFFFF1
        self.run_handler()
        self.run_writer()
        self.assertEqual(self.state()["write_ret"], -0x7FFFFFF1)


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
        self.put(small.IMU_HOOK_ADDR, struct.pack("<Q", small.IMU_HOOK_ORIGINAL_QWORD))

    def get(self, a, n):
        return bytes(self.mem.get(a + i, 0) for i in range(n))

    def put(self, a, d):
        for i, b in enumerate(d):
            self.mem[a + i] = b

    def test_arm_writes_code_state_then_hook(self):
        out = sd.arm_sd_probe(None)
        self.assertTrue(out["armed"])
        st = sd.sd_status(None)
        self.assertTrue(st["hook_armed"] and st["code_matches_sd_probe"] and st["bootstrap_matches"])
        self.assertEqual(st["status_text"], "armed_waiting")

    def test_arm_refuses_non_original_hook(self):
        self.put(small.IMU_HOOK_ADDR, struct.pack("<Q", small.armed_hook_qword()))
        with self.assertRaises(small.ProbeSafetyError):
            sd.arm_sd_probe(None)


if __name__ == "__main__":
    unittest.main()
