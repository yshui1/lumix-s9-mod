#!/usr/bin/env python3
"""One-shot SD-card write test for DC-S9 FW0210 (Phase 2 milestone).

Proves the chain the whole-clip logger needs: IMU hook -> firmware deferred-job
queue -> worker task -> firmware write_file() -> file on the SD card.

On the first IMU handler call after `arm`, the probe posts one job via
JOB_POST(func=writer, arg=0, completion=NULL, &zero).  The worker task later
calls writer(0), which issues `dsb sy` and then
WRITE_FILE("a:\\GYROTST.TXT", payload, len).  Results land in the state page.
Every later call only checks the one-shot flag and resumes the original handler.

Firmware contract (static analysis, see PHASE2_SD_LOGGER_RESEARCH.md §2-3):
  JOB_POST   0x11CBE9810(func, arg, pair*|NULL, int*)  -> 0 / -1 (ISR-safe)
             worker: result = func(arg); pair->fn(pair->arg, &result) if set
  WRITE_FILE 0x11CB245C0(path, buf, len): open(mode 1)/write/close, <0 on error

RAM-only code; the only persistent effect is the one test file on the card.
The hook and bootstrap are the validated full_batch_probe ones.
"""
from __future__ import annotations

import argparse
import json
import struct
import sys

from . import camera_probe as small
from . import full_batch_probe as fbp

BOOTSTRAP_ADDR = fbp.FULL_BOOTSTRAP_ADDR      # 0x11E5B6000, jumps to PROBE_ADDR+4
BOOTSTRAP_CODE = fbp.FULL_BOOTSTRAP_CODE
PROBE_ADDR = fbp.FULL_PROBE_ADDR              # 0x11E5B6800
STATE_ADDR = fbp.FULL_STATE_ADDR              # 0x11E5B7F00 (256-byte page tail)
JOB_POST_ADDR = 0x11CBE9810
WRITE_FILE_ADDR = 0x11CB245C0

# State page layout (u32 unless noted)
ST_STATUS = 0x00        # 0 armed, 1 job posted, 2 writer finished
ST_POST_RET = 0x04      # JOB_POST return (0 ok, -1 failed)
ST_WRITE_RET = 0x08     # WRITE_FILE return
ST_ZERO = 0x0C          # int passed by pointer as the job's priority selector (0 = initial)
# 0x10: payload length (ST_DATA_LEN, defined below)
ST_PATH = 0x40          # NUL-terminated path, <= 63 bytes
ST_DATA = 0x80          # payload, <= 128 bytes
STATE_SIZE = 0x100

DEFAULT_PATH = b"a:\\GYROTST.TXT"
DEFAULT_DATA = b"S9 gyro logger: job-queue SD write test OK\r\n"

PROBE_SOURCE = """
    stp x19, x20, [sp, #-0x50]!        // displaced original instruction (bootstrap skips it)
    adrp x9, #0x11E5B7000
    add x9, x9, #0xf00                 // state page
    ldr w10, [x9]
    cbnz w10, resume                   // one-shot: already posted
    mov w10, #1
    str w10, [x9]
    sub sp, sp, #0x60                  // preserve handler args and LR across the call
    stp x0, x1, [sp]
    stp x2, x3, [sp, #0x10]
    stp x4, x5, [sp, #0x20]
    stp x6, x7, [sp, #0x30]
    stp x8, x30, [sp, #0x40]
    adr x0, writer                     // func
    mov x1, #0                         // arg
    mov x2, #0                         // no completion pair
    add x3, x9, #0xc                   // &zero
    movz x16, #0x9810
    movk x16, #0x1cbe, lsl #16
    movk x16, #1, lsl #32
    blr x16                            // JOB_POST
    adrp x9, #0x11E5B7000
    add x9, x9, #0xf00
    str w0, [x9, #4]
    ldp x0, x1, [sp]
    ldp x2, x3, [sp, #0x10]
    ldp x4, x5, [sp, #0x20]
    ldp x6, x7, [sp, #0x30]
    ldp x8, x30, [sp, #0x40]
    add sp, sp, #0x60
resume:
    b #0x11CAABE34
writer:
    stp x29, x30, [sp, #-0x10]!
    dsb sy
    adrp x9, #0x11E5B7000
    add x9, x9, #0xf00
    add x0, x9, #0x40                  // path
    add x1, x9, #0x80                  // payload
    ldr w2, [x9, #0x10]                // payload length
    movz x16, #0x45c0
    movk x16, #0x1cb2, lsl #16
    movk x16, #1, lsl #32
    blr x16                            // WRITE_FILE
    adrp x9, #0x11E5B7000
    add x9, x9, #0xf00
    str w0, [x9, #8]
    mov w1, #2
    str w1, [x9]
    ldp x29, x30, [sp], #0x10
    mov w0, #0
    ret
"""
ST_DATA_LEN = 0x10

# Checked byte-for-byte against PROBE_SOURCE by the Keystone test.
PROBE_CODE = bytes.fromhex(
    "f353bba9090000b029013c912a0140b94a0300352a0080522a0100b9ff8301d1e00700a9"
    "e20f01a9e41702a9e61f03a9e87b04a940020010010080d2020080d223310091100293d2"
    "d097a3f23000c0f200023fd6090000b029013c91200500b9e00740a9e20f41a9e41742a9"
    "e61f43a9e87b44a9ff8301916fd59317fd7bbfa99f3f03d5090000b029013c9120010191"
    "21010291221140b910b888d25096a3f23000c0f200023fd6090000b029013c91200900b9"
    "41008052210100b9fd7bc1a800008052c0035fd6"
)
WRITER_ADDR = PROBE_ADDR + 0x7C   # `writer:` label; checked by the assembly test


def assemble_probe_source() -> bytes:
    try:
        from keystone import Ks, KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("keystone-engine is needed only for source re-assembly") from exc
    enc, _ = Ks(KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN).asm(PROBE_SOURCE, addr=PROBE_ADDR)
    return bytes(enc)


def build_state(path: bytes = DEFAULT_PATH, data: bytes = DEFAULT_DATA) -> bytes:
    if not path or len(path) > 63 or b"\0" in path:
        raise ValueError("path must be 1..63 bytes without NUL")
    if not data or len(data) > 128:
        raise ValueError("payload must be 1..128 bytes")
    st = bytearray(STATE_SIZE)
    struct.pack_into("<IiiII", st, 0, 0, 0x7FFFFFFF, 0x7FFFFFFF, 0, len(data))
    st[ST_PATH:ST_PATH + len(path)] = path
    st[ST_DATA:ST_DATA + len(data)] = data
    return bytes(st)


def decode_state(raw: bytes) -> dict:
    status, post_ret, write_ret, zero, length = struct.unpack_from("<IiiII", raw, 0)
    path = raw[ST_PATH:ST_PATH + 64].split(b"\0")[0]
    return {"status": status,
            "status_text": {0: "armed_waiting", 1: "job_posted", 2: "writer_done"}.get(status, "invalid"),
            "post_ret": None if post_ret == 0x7FFFFFFF else post_ret,
            "write_ret": None if write_ret == 0x7FFFFFFF else write_ret,
            "zero_ok": zero == 0, "payload_len": length,
            "path": path.decode("ascii", "replace")}


# ---- hardware workflow -----------------------------------------------------
def sd_status(c) -> dict:
    model, version = small._camera_identity(c)
    hook = small._read_qwords(c, small.IMU_HOOK_ADDR, 1)[0]
    code_ok = small._read_bytes(c, PROBE_ADDR, len(PROBE_CODE)) == PROBE_CODE
    boot_ok = small._read_bytes(c, BOOTSTRAP_ADDR, len(BOOTSTRAP_CODE)) == BOOTSTRAP_CODE
    st = decode_state(small._read_bytes(c, STATE_ADDR, STATE_SIZE))
    return {"model": model, "version": version, "fw_ok": model == "DC-S9" and version == "0210",
            "hook_original": hook == small.IMU_HOOK_ORIGINAL_QWORD,
            "hook_armed": hook == small.armed_hook_qword(),
            "code_matches_sd_probe": code_ok, "bootstrap_matches": boot_ok, **st}


def arm_sd_probe(c, path: bytes = DEFAULT_PATH, data: bytes = DEFAULT_DATA) -> dict:
    model, version = small._camera_identity(c)
    if (model, version) != ("DC-S9", "0210"):
        raise small.ProbeSafetyError(f"expected DC-S9/0210, got {model}/{version}")
    hook = small._read_qwords(c, small.IMU_HOOK_ADDR, 1)[0]
    if hook != small.IMU_HOOK_ORIGINAL_QWORD:
        raise small.ProbeSafetyError("hook is not original; disarm first, refusing to layer")
    state = build_state(path, data)
    small._write_bytes(c, BOOTSTRAP_ADDR, BOOTSTRAP_CODE)
    small._write_bytes(c, PROBE_ADDR, PROBE_CODE)
    small._write_bytes(c, STATE_ADDR, state)
    if small._read_bytes(c, PROBE_ADDR, len(PROBE_CODE)) != PROBE_CODE:
        raise small.ProbeSafetyError("sd probe code readback mismatch")
    if small._read_bytes(c, BOOTSTRAP_ADDR, len(BOOTSTRAP_CODE)) != BOOTSTRAP_CODE:
        raise small.ProbeSafetyError("bootstrap readback mismatch")
    if small._read_bytes(c, STATE_ADDR, STATE_SIZE) != state:
        raise small.ProbeSafetyError("state page readback mismatch")
    small._write_bytes(c, small.IMU_HOOK_ADDR, struct.pack("<Q", small.armed_hook_qword()))
    if small._read_qwords(c, small.IMU_HOOK_ADDR, 1)[0] != small.armed_hook_qword():
        raise small.ProbeSafetyError("hook readback mismatch after arm")
    return {"armed": True, "path": path.decode(), "payload_len": len(data),
            "note": "posts one job at the next IMU batch; poll status, then disarm"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="One-shot job-queue SD write test (RAM-only probe)")
    ap.add_argument("--port", default="COM4")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("arm")
    sub.add_parser("disarm")
    args = ap.parse_args(argv)
    try:
        c = small._console(args.port)
        try:
            if args.cmd == "status":
                print(json.dumps(sd_status(c), indent=2))
            elif args.cmd == "arm":
                print(json.dumps(arm_sd_probe(c)))
            else:
                print(json.dumps(small.disarm_probe(c)))
        finally:
            c.close()
    except (OSError, small.ProbeSafetyError, ValueError) as exc:
        print(f"sd_write_probe: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
