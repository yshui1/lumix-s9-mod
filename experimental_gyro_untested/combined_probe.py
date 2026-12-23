#!/usr/bin/env python3
"""Simultaneous gyro-batch + high-rate BIS timestamp capture on DC-S9 FW0210.

Fourth RAM-only prototype.  It runs the timestamped full-batch gyro probe and
a relocated, compact (128-record) version of the timestamped high-rate BIS
probe at the same time.  Both use cntvct_el0 and store it per observation.
All memory used is documented DRAM scratch; original instructions are restored
by disarm.  No Flash/eMMC/EEPROM access, no camera-side file writer.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import struct
import sys
import time

from . import camera_probe as small
from . import full_batch_probe as full
from . import highrate_bis_probe as rate

# Full gyro side keeps its proven timestamped layout: code B6800.., state
# B7F00, ring B8000..BFD00 (five 6400-byte slots).
BOOTSTRAP_ADDR = full.FULL_BOOTSTRAP_ADDR
BOOTSTRAP_CODE = full.FULL_BOOTSTRAP_CODE
GYRO_CODE_ADDR = full.FULL_PROBE_ADDR
GYRO_CODE = full.FULL_PROBE_CODE
GYRO_STATE_ADDR = full.FULL_STATE_ADDR
GYRO_RING_ADDR = full.FULL_RING_ADDR

# Relocated compact BIS sampler in the unused gap between gyro code and state.
RATE_CODE_ADDR = 0x11E5B6AE0
RATE_STATE_ADDR = 0x11E5B6BC0
RATE_RING_ADDR = 0x11E5B6CC0
RATE_RECORD_LIMIT = 128
RATE_RECORD_SIZE = 24
RATE_END_ADDR = RATE_RING_ADDR + RATE_RECORD_LIMIT * RATE_RECORD_SIZE
RATE_STATE_SIZE = 32
# Relocated constants: state offset0x0b80 from B6000, mask0x7f, limit128.
_OLD_RATE_TRIGGER = """    ldr w10, [x9, #8]
    cbnz w10, capture
    orr w11, w14, w15
    orr w11, w11, w16
    cbz w11, original                 // idle zeros do not consume ring slots
    mov w11, #1
    str w11, [x9, #8]                 // latch on first nonzero output
capture:
"""
_NEW_RATE_TRIGGER = """    ldr w10, [x9, #8]
    cbnz w10, capture
    mov w10, #0x1344                  // full gyro state latch at B7F04
    add x10, x9, x10
    ldr w10, [x10]
    cbnz w10, gyro_latched
    b original
gyro_latched:
    mov w11, #1
    str w11, [x9, #8]                 // BIS capture follows gyro trigger
capture:
"""
assert _OLD_RATE_TRIGGER in rate.RATE_SOURCE
RATE_SOURCE = (
    rate.RATE_SOURCE
    .replace("mov w10, #0x2f00", "mov w10, #0x0bc0")
    .replace("and w8, w8, #0x1ff", "and w8, w8, #0x7f")
    .replace("cmp w11, #512", "cmp w11, #128")
    .replace(_OLD_RATE_TRIGGER, _NEW_RATE_TRIGGER)
)
RATE_CODE = bytes.fromhex(
    "090000900a78815229010a8b4de03bd50ee03bd52e0900f9"
    "2a0540b94b0500112b0500b92b0940b97f09007100050054"
    "8cecfbb08c2143f90e6092d20ec0a3f29f010eeb41040054"
    "8efd42b98f0143b9900543b991fd44b92a0940b90a010035"
    "8a6882522a010a8b4a0140b94a000035170000142b008052"
    "2b0900b9280140b90b05080b6b711d532a0104914a010b8b"
    "4d0100f94e0900b94f0d00b9501100b9511500b908050011"
    "08190012280100b92b0d40b96b0500112b0d00b97f010271"
    "6b0000544a0080522a0900b921f4fef0111a7a17"
)
RATE_CODE_LEN = 212
TARGET_HOOK_QWORD = (rate.TARGET_ORIGINAL_QWORD & 0xFFFFFFFF00000000) | 0x1485E5BC
assert RATE_CODE_LEN == 212
if RATE_CODE:
    assert len(RATE_CODE) == RATE_CODE_LEN


def assemble_rate_source() -> bytes:
    try:
        from keystone import Ks, KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("keystone-engine needed only for source verification") from exc
    enc, _ = Ks(KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN).asm(RATE_SOURCE, addr=RATE_CODE_ADDR)
    return bytes(enc)


def _read_state(c):
    return rate.decode_state(small._read_bytes(c, RATE_STATE_ADDR, RATE_STATE_SIZE))


def combined_status(c) -> dict:
    model, version = small._camera_identity(c)
    imu = small._read_qwords(c, small.IMU_HOOK_ADDR, 1)[0]
    target = small._read_qwords(c, rate.TARGET_ADDR, 1)[0]
    gs = small._read_qwords(c, GYRO_STATE_ADDR, 1)[0]
    rs = _read_state(c)
    return {"model": model, "version": version, "fw_ok": model == "DC-S9" and version == "0210",
            "imu_hook_original": imu == small.IMU_HOOK_ORIGINAL_QWORD,
            "imu_hook_armed": imu == small.armed_hook_qword(),
            "target_original": target == rate.TARGET_ORIGINAL_QWORD,
            "target_armed": target == TARGET_HOOK_QWORD,
            "gyro_state_count": gs & 0xFFFFFFFF, "gyro_state_latch": (gs >> 32) & 0xFFFFFFFF,
            "gyro_code_matches": small._read_bytes(c, GYRO_CODE_ADDR, len(GYRO_CODE)) == GYRO_CODE,
            "rate_code_matches": small._read_bytes(c, RATE_CODE_ADDR, len(RATE_CODE)) == RATE_CODE,
            "bootstrap_matches": small._read_bytes(c, BOOTSTRAP_ADDR, len(BOOTSTRAP_CODE)) == BOOTSTRAP_CODE,
            "rate_state": dataclasses.asdict(rs)}


def arm_combined(c) -> dict:
    """Write both timestamps probes, flush I-cache via bootstrap, arm both."""
    st = combined_status(c)
    if not st["fw_ok"]:
        raise small.ProbeSafetyError("expected DC-S9/0210")
    if not st["imu_hook_original"] or not st["target_original"]:
        raise small.ProbeSafetyError("both hooks must be original before arm_combined")
    # Stage all static data before the I-cache flush.
    small._write_bytes(c, BOOTSTRAP_ADDR, BOOTSTRAP_CODE)
    small._write_bytes(c, GYRO_CODE_ADDR, GYRO_CODE)
    small._write_bytes(c, GYRO_STATE_ADDR, b"\0" * 8)
    # Fallback trampoline inside future gyro ring, only used if the first
    # flushed bootstrap fetch comes from a stale cached old bootstrap.
    small._write_bytes(c, GYRO_RING_ADDR, struct.pack("<Q", 0xD503201F | (rate.TRAMPOLINE_WORD << 32)))
    small._write_bytes(c, RATE_CODE_ADDR, RATE_CODE)
    small._write_bytes(c, RATE_STATE_ADDR, b"\0" * RATE_STATE_SIZE)
    if small._read_bytes(c, GYRO_CODE_ADDR, len(GYRO_CODE)) != GYRO_CODE:
        raise small.ProbeSafetyError("combined gyro code readback mismatch")
    if small._read_bytes(c, RATE_CODE_ADDR, len(RATE_CODE)) != RATE_CODE:
        raise small.ProbeSafetyError("combined rate code readback mismatch")
    try:
        # Run bootstrap once through real IMU handler. New bootstrap normally
        # executes original STP + flush then enters gyro probe; a stale copy
        # may flush and use the fallback trampoline. Either path resumes IMU.
        small._write_bytes(c, small.IMU_HOOK_ADDR, struct.pack("<Q", small.armed_hook_qword()))
        time.sleep(2.4)
    finally:
        small._write_bytes(c, small.IMU_HOOK_ADDR, struct.pack("<Q", small.IMU_HOOK_ORIGINAL_QWORD))
    if small._read_qwords(c, small.IMU_HOOK_ADDR, 1)[0] != small.IMU_HOOK_ORIGINAL_QWORD:
        raise small.ProbeSafetyError("flush phase did not restore IMU hook")
    # Now code lines are clean. Arm high-rate sampler, then full gyro probe.
    small._write_bytes(c, rate.TARGET_ADDR, struct.pack("<Q", TARGET_HOOK_QWORD))
    if small._read_qwords(c, rate.TARGET_ADDR, 1)[0] != TARGET_HOOK_QWORD:
        raise small.ProbeSafetyError("combined rate hook readback mismatch")
    small._write_bytes(c, small.IMU_HOOK_ADDR, struct.pack("<Q", small.armed_hook_qword()))
    if small._read_qwords(c, small.IMU_HOOK_ADDR, 1)[0] != small.armed_hook_qword():
        raise small.ProbeSafetyError("combined IMU hook readback mismatch")
    return {"armed": True, "gyros": True, "rate_samples_limit": RATE_RECORD_LIMIT,
            "gyro_slots_limit": full.FULL_SLOT_COUNT}


def disarm_combined(c) -> dict:
    """Restore both original instructions and read them back."""
    target = small._read_qwords(c, rate.TARGET_ADDR, 1)[0]
    if target == rate.TARGET_ORIGINAL_QWORD:
        target_result = "already_original"
    elif target == TARGET_HOOK_QWORD:
        small._write_bytes(c, rate.TARGET_ADDR, struct.pack("<Q", rate.TARGET_ORIGINAL_QWORD))
        if small._read_qwords(c, rate.TARGET_ADDR, 1)[0] != rate.TARGET_ORIGINAL_QWORD:
            raise small.ProbeSafetyError("combined target restore mismatch")
        target_result = "restored"
    else:
        raise small.ProbeSafetyError(f"unexpected high-rate hook {target:#018x}")
    imu = small.disarm_probe(c)
    return {"rate_target": target_result, "imu": imu}


def dump_gyro(c):
    # full.dump checks original IMU hook and reads its own state/ring.
    return full.dump_full_probe(c)


def dump_rate(c):
    st = _read_state(c)
    n = st.captured_count
    raw = small._read_bytes(c, RATE_RING_ADDR, n * RATE_RECORD_SIZE)
    rows = rate.decode_samples(st, raw, record_limit=RATE_RECORD_LIMIT)
    return st, rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Simultaneous timestamped gyro batch + high-rate BIS probes")
    ap.add_argument("--port", default="COM4")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("arm")
    sub.add_parser("disarm")
    dp = sub.add_parser("dump")
    dp.add_argument("--gyro-out", default=None)
    dp.add_argument("--bis-out", default=None)
    args = ap.parse_args(argv)
    try:
        c = small._console(args.port)
        try:
            if args.cmd == "status":
                print(json.dumps(combined_status(c), indent=2))
            elif args.cmd == "arm":
                print(json.dumps(arm_combined(c)))
            elif args.cmd == "disarm":
                print(json.dumps(disarm_combined(c)))
            elif args.cmd == "dump":
                gm, gs = dump_gyro(c) if args.gyro_out else (None, [])
                bs, br = dump_rate(c) if args.bis_out else (None, [])
                if args.gyro_out:
                    full.write_full_jsonl(args.gyro_out, gm, gs)
                if args.bis_out:
                    rate.write_rate_jsonl(args.bis_out, bs, br, extra={
                        "trigger": "nonzero full-gyro latch at 0x11E5B7F04",
                        "paired_with": str(args.gyro_out) if args.gyro_out else "companion gyro JSONL from the same paired capture",
                        "relocated_record_limit": RATE_RECORD_LIMIT})
                print(json.dumps({"gyro_out": args.gyro_out, "gyro_rows": len(gs),
                                  "gyro_count": (gm or {}).get("state_count"),
                                  "bis_out": args.bis_out, "bis_rows": len(br),
                                  "rate_state": dataclasses.asdict(bs) if bs else None,
                                  "bis_cadence": rate.cadence_report(br, rate.effective_counter_hz(bs)) if bs else None}))
        finally:
            c.close()
    except (OSError, small.ProbeSafetyError, ValueError) as exc:
        print(f"combined_probe: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
