#!/usr/bin/env python3
"""Counting hook on the bis_debug tick (DC-S9 FW0210): measure its call rate and record-edge timing.

Purpose: decide whether the bis_sync -> bis_debug tick (0x11C7C1DB0) runs per video frame.
If it does, a tick-side hook can timestamp record start/stop to within one frame, the S9 analogue
of fpSup's rec_trigger/VD hooks (PHASE2_SD_LOGGER_RESEARCH.md §7).

Patch: the first instruction at TICK_ADDR (`sub sp, sp, #0x550`) becomes `b TRAMP`. The trampoline
runs the displaced instruction, flushes the I-cache once (`ic iallu; dsb sy; isb`, as P06 0x11C339188 does),
updates counters in CTRL and branches back to TICK_ADDR+4.  It uses only x9-x15, which are scratch at
function entry; x0-x8, x30 and the stack are untouched apart from the displaced `sub`.

Counters (CTRL page):
  +0x00 calls  +0x04 flushed  +0x08 last_flag  +0x0C calls_while_recording
  +0x10 t_last (u64 cntvct)   +0x18 t_rise (u64)   +0x20 t_fall (u64)
  +0x28 calls_at_rise  +0x2C calls_at_fall  +0x30 min_dt (ticks)  +0x34 max_dt (ticks)
  +0x38 rises  +0x3C falls
The recording flag is the measured byte at 0x116AEA800 (gyro_logger.REC_SIGNAL).
RAM-only; disarm restores the original qword.
"""
from __future__ import annotations

import argparse
import json
import struct
import sys
import time

from . import camera_probe as small

TICK_ADDR = 0x11C7C1DB0
TICK_ORIGINAL_QWORD = 0xA90C53F3D11543FF        # sub sp,sp,#0x550 ; stp x19,x20,[sp,#0xc0]
TRAMP_ADDR = 0x11E5BF000
CTRL_ADDR = 0x11E5BF800
CTRL_SIZE = 0x40
REC_FLAG_ADDR = 0x116AEA800
COUNTER_HZ = 24_000_000


def branch_word(src: int, dst: int) -> int:
    off = (dst - src) >> 2
    if not -(1 << 25) <= off < (1 << 25):
        raise ValueError("branch out of range")
    return 0x14000000 | (off & 0x3FFFFFF)


ARMED_QWORD = (TICK_ORIGINAL_QWORD & 0xFFFFFFFF00000000) | branch_word(TICK_ADDR, TRAMP_ADDR)

TRAMP_SOURCE = f"""
    sub sp, sp, #0x550                 // displaced instruction
    movz x9, #{CTRL_ADDR & 0xFFFF:#x}
    movk x9, #{(CTRL_ADDR >> 16) & 0xFFFF:#x}, lsl #16
    movk x9, #{CTRL_ADDR >> 32:#x}, lsl #32
    ldr w10, [x9, #4]
    cbnz w10, flushed
    ic iallu                           // one-time I-cache maintenance (same as P06 0x11C339188)
    dsb sy
    isb
    mov w10, #1
    str w10, [x9, #4]
flushed:
    ldr w10, [x9]
    add w10, w10, #1
    str w10, [x9]                      // calls
    mrs x11, cntvct_el0
    ldr x12, [x9, #0x10]
    str x11, [x9, #0x10]               // t_last
    cbz x12, no_dt
    sub x12, x11, x12
    ldr w13, [x9, #0x30]
    cbz w13, set_min
    cmp w12, w13
    b.hs min_ok
set_min:
    str w12, [x9, #0x30]
min_ok:
    ldr w13, [x9, #0x34]
    cmp w12, w13
    b.ls no_dt
    str w12, [x9, #0x34]
no_dt:
    movz x12, #{REC_FLAG_ADDR & 0xFFFF:#x}
    movk x12, #{(REC_FLAG_ADDR >> 16) & 0xFFFF:#x}, lsl #16
    movk x12, #{REC_FLAG_ADDR >> 32:#x}, lsl #32
    ldrb w12, [x12]
    ldr w13, [x9, #8]
    str w12, [x9, #8]                  // last_flag
    cbz w12, not_rec
    ldr w14, [x9, #0xc]
    add w14, w14, #1
    str w14, [x9, #0xc]
    cbnz w13, done                     // still recording
    str x11, [x9, #0x18]               // rising edge
    str w10, [x9, #0x28]
    ldr w14, [x9, #0x38]
    add w14, w14, #1
    str w14, [x9, #0x38]
    b done
not_rec:
    cbz w13, done
    str x11, [x9, #0x20]               // falling edge
    str w10, [x9, #0x2c]
    ldr w14, [x9, #0x3c]
    add w14, w14, #1
    str w14, [x9, #0x3c]
done:
    b #{TICK_ADDR + 4:#x}
"""

TRAMP_CODE = bytes.fromhex(
    "ff4315d109009fd269cba3f22900c0f22a0540b9ca0000351f7508d59f3f03d5df3f03d5"
    "2a0080522a0500b92a0140b94a0500112a0100b94be03bd52c0940f92b0900f96c0100b4"
    "6c010ccb2d3140b96d0000349f010d6b420000542c3100b92d3540b99f010d6b49000054"
    "2c3500b90c0095d2ccd5a2f22c00c0f28c0140392d0940b92c0900b96c0100342e0d40b9"
    "ce0500112e0d00b9ad0100352b0d00f92a2900b92e3940b9ce0500112e3900b907000014"
    "cd0000342b1100f92a2d00b92e3d40b9ce0500112e3d00b93a0b8817"
)


def assemble_source() -> bytes:
    try:
        from keystone import Ks, KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("keystone-engine is needed only for source re-assembly") from exc
    enc, _ = Ks(KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN).asm(TRAMP_SOURCE, addr=TRAMP_ADDR)
    return bytes(enc)


def decode_ctrl(raw: bytes) -> dict:
    (calls, flushed, last_flag, calls_rec, t_last, t_rise, t_fall, c_rise, c_fall,
     min_dt, max_dt, rises, falls) = struct.unpack_from("<IIIIQQQIIIIII", raw, 0)
    return {"calls": calls, "flushed": bool(flushed), "recording_now": bool(last_flag),
            "calls_while_recording": calls_rec, "t_last": t_last, "t_rise": t_rise, "t_fall": t_fall,
            "calls_at_rise": c_rise, "calls_at_fall": c_fall, "rises": rises, "falls": falls,
            "min_interval_ms": min_dt / COUNTER_HZ * 1e3, "max_interval_ms": max_dt / COUNTER_HZ * 1e3,
            "recording_span_s": (t_fall - t_rise) / COUNTER_HZ if t_fall > t_rise > 0 else None}


# ---- hardware workflow -------------------------------------------------------------
def _hook_qword(c) -> int:
    return small._read_qwords(c, TICK_ADDR, 1)[0]


def status(c) -> dict:
    model, version = small._camera_identity(c)
    q = _hook_qword(c)
    return {"model": model, "version": version, "hook_original": q == TICK_ORIGINAL_QWORD,
            "hook_armed": q == ARMED_QWORD,
            "code_matches": small._read_bytes(c, TRAMP_ADDR, len(TRAMP_CODE)) == TRAMP_CODE,
            **decode_ctrl(small._read_bytes(c, CTRL_ADDR, CTRL_SIZE))}


def arm(c) -> dict:
    model, version = small._camera_identity(c)
    if (model, version) != ("DC-S9", "0210"):
        raise small.ProbeSafetyError(f"expected DC-S9/0210, got {model}/{version}")
    if _hook_qword(c) != TICK_ORIGINAL_QWORD:
        raise small.ProbeSafetyError("tick site is not the original bytes; refusing to patch")
    small._write_bytes(c, TRAMP_ADDR, TRAMP_CODE)
    small._write_bytes(c, CTRL_ADDR, b"\0" * CTRL_SIZE)
    if small._read_bytes(c, TRAMP_ADDR, len(TRAMP_CODE)) != TRAMP_CODE:
        raise small.ProbeSafetyError("trampoline readback mismatch")
    if small._read_bytes(c, CTRL_ADDR, CTRL_SIZE) != b"\0" * CTRL_SIZE:
        raise small.ProbeSafetyError("counter page readback mismatch")
    small._write_bytes(c, TICK_ADDR, struct.pack("<Q", ARMED_QWORD))
    if _hook_qword(c) != ARMED_QWORD:
        raise small.ProbeSafetyError("tick hook readback mismatch")
    return {"armed": True}


def disarm(c) -> dict:
    q = _hook_qword(c)
    if q == TICK_ORIGINAL_QWORD:
        return {"restored": True, "already_original": True}
    if q != ARMED_QWORD:
        raise small.ProbeSafetyError(f"unexpected tick qword {q:#018x}; refusing blind overwrite")
    small._write_bytes(c, TICK_ADDR, struct.pack("<Q", TICK_ORIGINAL_QWORD))
    if _hook_qword(c) != TICK_ORIGINAL_QWORD:
        raise small.ProbeSafetyError("restore readback mismatch")
    return {"restored": True, "already_original": False}


def rate(c, seconds: float) -> dict:
    a = decode_ctrl(small._read_bytes(c, CTRL_ADDR, CTRL_SIZE))
    time.sleep(seconds)
    b = decode_ctrl(small._read_bytes(c, CTRL_ADDR, CTRL_SIZE))
    dt = (b["t_last"] - a["t_last"]) / COUNTER_HZ
    n = b["calls"] - a["calls"]
    return {"calls": n, "camera_seconds": dt, "calls_per_s": n / dt if dt > 0 else None,
            "recording": b["recording_now"], "min_interval_ms": b["min_interval_ms"],
            "max_interval_ms": b["max_interval_ms"]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Counting hook on the bis_debug tick (RAM-only)")
    ap.add_argument("--port", default="COM4")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for n in ("status", "arm", "disarm"):
        sub.add_parser(n)
    r = sub.add_parser("rate")
    r.add_argument("--seconds", type=float, default=10.0)
    args = ap.parse_args(argv)
    try:
        c = small._console(args.port)
        try:
            out = {"status": status, "arm": arm, "disarm": disarm}.get(args.cmd)
            res = out(c) if out else rate(c, args.seconds)
            print(json.dumps(res, indent=2))
        finally:
            c.close()
    except (OSError, small.ProbeSafetyError, ValueError) as exc:
        print(f"tick_probe: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
