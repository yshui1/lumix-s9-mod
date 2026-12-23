#!/usr/bin/env python3
"""Read-only look at the firmware's 4 kHz GyroEIS ring (GyroEIS_cpu1.c, 0x10FC10000).  Only `dq` reads.

Entry (52 bytes): four int32 triplets A,B,C,D and a sample counter; 9,600 entries (2.4 s).  Control words at
+0x79E00: write index, fill count, latched index, latched counter, latch calls, latched fill.
Each poll reads the newest index, then one just-written entry (stable for ~2.4 s), then BIS and the two IMU batches' last samples.
"""
from __future__ import annotations

import argparse
import json
import struct
import time

from . import camera_probe as small

RING, CTRL, N, SIZE = 0x10FC10000, 0x10FC89E00, 9600, 52
FAST = dict(fast=True)


def ctrl(c):
    return struct.unpack("<6I", small._read_bytes(c, CTRL, 32, **FAST)[:24])


def poll(c, batches: bool) -> dict:
    t0 = time.time(); ct = ctrl(c); t1 = time.time()
    k = (ct[0] - 2) % N
    e = struct.unpack("<12iI", small._read_bytes(c, RING + k * SIZE, SIZE, **FAST))
    row = {"t": (t0 + t1) / 2, "ctrl": ct, "index": k, "A": e[0:3], "B": e[3:6], "C": e[6:9], "D": e[9:12], "counter": e[12]}
    if batches:
        for name, ctx in (("ctxA", small.IMU_CONTEXT_A), ("ctxB", small.IMU_CONTEXT_B)):
            row[name] = [struct.unpack("<i", small._read_bytes(c, ctx + o + 4 * 498, 4, **FAST))[0] for o in (4, 0x964, 0x12C4)]
    row["t_end"] = time.time()
    return row


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", default="COM4")
    ap.add_argument("--seconds", type=float, default=30)
    ap.add_argument("--batches", action="store_true")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    c = small._console(a.port)
    rows = []
    try:
        end = time.time() + a.seconds
        while time.time() < end:
            rows.append(poll(c, a.batches))
    finally:
        c.close()
    json.dump(rows, open(a.out, "w"))
    print(len(rows), "polls,", round(rows[-1]["t"] - rows[0]["t"], 1), "s")
    for r in rows[:: max(1, len(rows) // 14)]:
        print(round(r["t"] - rows[0]["t"], 2), r["ctrl"], r["counter"], r["A"], r["B"], r["C"], r["D"], r.get("ctxA"), r.get("ctxB"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
