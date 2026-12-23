#!/usr/bin/env python3
"""Generate a SYNTHETIC S9GYRO capture for exercising the PC-side pipeline.

The values, scale, timestamp origin, and rate are made up for the demo.  They
are not S9 hardware calibration and this does not claim any camera capture.
"""
from __future__ import annotations

import argparse
import math
from pathlib import Path

from .rawlog import build_raw_log, build_raw_log_v2, write_raw_log


def synthetic_capture(*, duration_s: float = 2.0, rate_hz: int = 500,
                      start_timestamp_us: int = 5_000_000,
                      with_ibis: bool = True, ibis_rate_hz: int = 100) -> bytes:
    if duration_s <= 0 or rate_hz <= 0:
        raise ValueError("duration_s and rate_hz must be positive")
    count = int(round(duration_s * rate_hz))
    scale = 0.001  # arbitrary demo scale, rad/s per LSB; NOT an S9 calibration value
    timestamps = []
    rows = []
    for i in range(count):
        t_us = start_timestamp_us + int(round(i * 1_000_000 / rate_hz))
        t = i / rate_hz
        wx = 0.55 * math.sin(2 * math.pi * 0.37 * t)
        wy = 0.22 * math.cos(2 * math.pi * 0.23 * t + 0.4)
        wz = 0.10 * math.sin(2 * math.pi * 0.13 * t) + 0.03
        timestamps.append(t_us)
        rows.append((round(wx / scale), round(wy / scale), round(wz / scale)))
    if not with_ibis:
        return build_raw_log(
            timestamps, rows, gyro_scale_rad_s_per_lsb=scale,
            sample_rate_millihz=rate_hz * 1000, orientation="XYZ", clock="DEMO",
        )
    ibis_timestamps = []
    ibis_rows = []
    ibis_count = int(round(duration_s * ibis_rate_hz))
    for i in range(ibis_count):
        t = i / ibis_rate_hz
        ibis_timestamps.append(start_timestamp_us + int(round(i * 1_000_000 / ibis_rate_hz)))
        # Synthetic raw values: nm for X/Y (scale 1.0), microdegrees for roll
        # (scale 1e-6). These are NOT measured S9 IBIS values or signs.
        shift_x_nm = round(4000.0 * math.sin(2 * math.pi * 0.37 * t + 0.5))
        shift_y_nm = round(2500.0 * math.cos(2 * math.pi * 0.23 * t - 0.2))
        roll_microdeg = round(1800.0 * math.sin(2 * math.pi * 0.13 * t))
        ibis_rows.append((shift_x_nm, shift_y_nm, roll_microdeg))
    return build_raw_log_v2(
        timestamps, rows, ibis_timestamps, ibis_rows,
        gyro_scale_rad_s_per_lsb=scale, sample_rate_millihz=rate_hz * 1000,
        ibis_sample_rate_millihz=ibis_rate_hz * 1000,
        ibis_shift_nm_per_lsb=1.0, ibis_roll_deg_per_lsb=1e-6,
        ibis_flags=0, orientation="XYZ", clock="DEMO",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("synthetic.s9gyro"))
    parser.add_argument("--duration", type=float, default=2.0)
    parser.add_argument("--rate", type=int, default=500)
    parser.add_argument("--gyro-only", action="store_true",
                        help="emit v1 S9GYRO1 instead of v2 with synthetic IBIS")
    args = parser.parse_args(argv)
    blob = synthetic_capture(duration_s=args.duration, rate_hz=args.rate,
                             with_ibis=not args.gyro_only)
    write_raw_log(args.out, blob)
    kind = "gyro-only v1" if args.gyro_only else "gyro + IBIS v2"
    print(f"wrote {args.out} ({len(blob)} bytes, SYNTHETIC {args.rate} Hz {kind} demo data)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
