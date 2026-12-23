#!/usr/bin/env python3
"""Export an explicitly uncalibrated Gyroflow-preview GCSV from probe evidence.

This is NOT the final sidecar exporter and NOT calibrated stabilization data.
It flattens the five recording-shadow gyro batches onto the uniform 500 Hz
grid constrained by their counts.  The per-run timing correlation failed to
support an instantaneous gyro->BIS mapping, so this preview deliberately uses
only the count-feasible phase window (ignoring the rejected BIS correlation)
and a provisional raw yaw/pitch/roll -> GX/GY/GZ mapping and scale.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path

from . import convert, rawlog

COUNTER_HZ = 24_000_000
GRID_TICKS = 48_000
TICKS_PER_US = COUNTER_HZ // 1_000_000
# Earlier probe reconnaissance established the display conversion as raw * 1e-6
# deg/s (provisional; not bench-calibrated).  S9GYRO expects rad/s per LSB.
PROVISIONAL_SCALE_RAD_S_PER_LSB = math.radians(1e-6)
PREVIEW_NOTE = ("UNCALIBRATED PREVIEW; flattened from RAM-probe evidence; "
                "time=midpoint of count-feasible grid phase; raw axes yaw/pitch/roll mapped to gx/gy/gz; "
                "scale assumed 1e-6 deg/s per raw LSB; recording-mode delay/scale/orientation not calibrated")


def count_feasible_phases(rows: list[dict], period: int = GRID_TICKS) -> list[int]:
    """Integer-tick first-sample offsets after T0 that fit all following counts.

    Assumes a single continuous uniform grid with one period P. For each
    interval (T[i-1],T[i]] the number of grid points is constrained exactly by
    the observed batch_count. Only following batches are constrained (ordinal 0
    has no preceding handler stamp in this bounded capture).
    """
    if len(rows) < 2:
        return []
    t = [int(r["counter_ticks"]) for r in rows]
    target = [int(r["batch_count"]) for r in rows[1:]]
    if any(y <= x for x, y in zip(t, t[1:])):
        raise ValueError("non-monotonic handler stamps")
    feasible = []
    for delta in range(1, period + 1):
        counts = []
        for i in range(1, len(rows)):
            a = t[i - 1] - t[0]
            b = t[i] - t[0]
            counts.append((b - delta) // period - (a - delta) // period)
        if counts == target:
            feasible.append(delta)
    if feasible and feasible != list(range(feasible[0], feasible[-1] + 1)):
        raise ValueError("unexpected non-contiguous feasible phase set")
    return feasible


def choose_preview_delta(rows: list[dict], period: int = GRID_TICKS,
                         ticks_per_us: int = TICKS_PER_US) -> int:
    """Pick the feasible phase nearest midpoint that gives whole-us stamps.

    The choice is a rendering convenience, not a measured timestamp. Absolute
    sample ticks T0+delta+k*P then convert exactly to integer microseconds.
    """
    feasible = count_feasible_phases(rows, period)
    if not feasible:
        raise ValueError("no continuous uniform-grid phase fits all counts")
    t0 = int(rows[0]["counter_ticks"])
    aligned = [d for d in feasible if (t0 + d) % ticks_per_us == 0]
    if not aligned:
        raise ValueError("no feasible phase gives integer-microsecond grid")
    mid = (feasible[0] + feasible[-1]) / 2.0
    return min(aligned, key=lambda d: (abs(d - mid), d))


def flatten_preview(rows: list[dict], delta_ticks: int, period: int = GRID_TICKS,
                    counter_hz: int = COUNTER_HZ):
    """Return timestamps_us and raw (gx,gy,gz) for the continuous sample grid."""
    if not rows:
        raise ValueError("no gyro batches")
    ticks_per_us = counter_hz // 1_000_000
    t = [int(r["counter_ticks"]) for r in rows]
    t0 = t[0]
    # ord0's samples are the contiguous grid block immediately before T0.
    k = -int(rows[0]["batch_count"])
    timestamps_us, raw = [], []
    for i, row in enumerate(rows):
        count = int(row["batch_count"])
        for name in ("gyro_yaw", "gyro_pitch", "gyro_roll"):
            if len(row[name]) != count:
                raise ValueError(f"axis length mismatch in ordinal {row['ordinal']}")
        for j in range(count):
            tick = t0 + delta_ticks + k * period
            if tick % ticks_per_us:
                raise ValueError("sample tick is not an integer microsecond")
            ts = tick // ticks_per_us
            timestamps_us.append(ts)
            # Raw order preserved; XYZ is identity orientation, not a validated camera frame mapping.
            raw.append((int(row["gyro_yaw"][j]), int(row["gyro_pitch"][j]), int(row["gyro_roll"][j])))
            k += 1
        if i + 1 < len(rows):
            # Verify the chosen uniform grid phase reproduces this interval's count.
            a = t[i] - t0
            b = t[i + 1] - t0
            count_fit = (b - delta_ticks) // period - (a - delta_ticks) // period
            if count_fit != int(rows[i + 1]["batch_count"]):
                raise ValueError("phase does not reproduce following batch count")
    if any(y <= x for x, y in zip(timestamps_us, timestamps_us[1:])):
        raise ValueError("preview timestamps not strictly increasing")
    if any(y - x != period // ticks_per_us for x, y in zip(timestamps_us, timestamps_us[1:])):
        raise ValueError("preview timestamps not on a uniform 2 ms grid")
    return timestamps_us, raw


def export_preview(gyro_evidence: Path, out_gcsv: Path, *, raw_out: Path | None = None,
                   meta_out: Path | None = None, gyro_scale: float = PROVISIONAL_SCALE_RAD_S_PER_LSB):
    records = [json.loads(line) for line in gyro_evidence.read_text(encoding="utf-8").splitlines()]
    if not records or records[0].get("format") != "S9FULLBATCH1":
        raise ValueError("expected S9FULLBATCH1 gyro evidence")
    rows = records[1:]
    feasible = count_feasible_phases(rows)
    delta = choose_preview_delta(rows)
    ts, raw = flatten_preview(rows, delta)
    blob = rawlog.build_raw_log(
        ts, raw, gyro_scale_rad_s_per_lsb=gyro_scale, sample_rate_millihz=500_000,
        orientation="XYZ", clock="MONO")
    parsed = rawlog.parse_raw_log(blob, strict=True)
    if len(parsed.records) != len(ts):
        raise ValueError("raw roundtrip count mismatch")
    text = convert.to_gcsv(parsed, gyro_scale_rad_s_per_lsb=gyro_scale, orientation="XYZ")
    # Give the preview unmistakable headers in the GCSV itself without commas
    # inside note (the GCSV note field is plain text).
    text = text.replace("id,Panasonic_DC-S9_S9GYRO1", "id,Panasonic_DC-S9_RAM_PROBE_PREVIEW")
    old_note = ("note,raw S9GYRO capture; gyro-only (no horizon lock); "
                "camera-clock ticks relative to first sample")
    if old_note not in text:
        raise ValueError("unexpected GCSV note format")
    text = text.replace(old_note, "note," + PREVIEW_NOTE, 1)
    out_gcsv.parent.mkdir(parents=True, exist_ok=True)
    out_gcsv.write_text(text, encoding="utf-8", newline="\n")
    if raw_out is not None:
        raw_out.parent.mkdir(parents=True, exist_ok=True)
        raw_out.write_bytes(blob)
    t0_s = int(rows[0]["counter_ticks"])
    t_last = int(rows[-1]["counter_ticks"])
    info = {
        "format": "S9GYRO_PREVIEW_META1",
        "status": "UNCALIBRATED PREVIEW - not final sidecar; not suitable for judging stabilization quality",
        "source_evidence": gyro_evidence.name,
        "source_sha256": hashlib.sha256(gyro_evidence.read_bytes()).hexdigest(),
        "files": {"gcsv": out_gcsv.name, "gcsv_sha256": hashlib.sha256(out_gcsv.read_bytes()).hexdigest()},
        "sample_count": len(ts), "gyro_batch_count": len(rows),
        "batch_counts": [int(r["batch_count"]) for r in rows],
        "batch_ticks": [int(r["counter_ticks"]) for r in rows],
        "assumed_counter_hz": COUNTER_HZ, "assumed_period_ticks": GRID_TICKS,
        "assumed_period_us": GRID_TICKS // TICKS_PER_US,
        "count_feasible_phase_ticks_inclusive": [feasible[0], feasible[-1]],
        "chosen_preview_delta_ticks_after_T0": delta,
        "chosen_preview_delta_ms": delta / COUNTER_HZ * 1000,
        "phase_choice": "midpoint of count-feasible window adjusted to nearest whole-microsecond alignment; not a measured offset",
        "first_sample_timestamp_us": ts[0], "last_sample_timestamp_us": ts[-1],
        "duration_ms": (ts[-1] - ts[0]) / 1000,
        "gyro_scale_rad_s_per_lsb": gyro_scale,
        "gyro_scale_assumption": "provisional raw * 1e-6 degrees/s; not bench calibrated",
        "orientation": "XYZ", "axis_mapping": {"gx": "gyro_yaw array", "gy": "gyro_pitch array", "gz": "gyro_roll array"},
        "axis_mapping_status": "identity order only; camera-frame orientation and signs uncalibrated",
        "timing_status": "count-grid feasible only; cross-stream BIS phase correlation was rejected for the recording run",
        "not_included": ["IBIS/BIS block", "frame/readout timestamps", "in-camera session epoch", "calibrated orientation/filter delay"],
    }
    if raw_out is not None:
        info["files"]["s9gyro"] = raw_out.name
        info["files"]["s9gyro_sha256"] = hashlib.sha256(blob).hexdigest()
    if meta_out is not None:
        meta_out.parent.mkdir(parents=True, exist_ok=True)
        meta_out.write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    return info


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--gyro", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True, help="output .gcsv")
    ap.add_argument("--raw-out", type=Path, default=None)
    ap.add_argument("--meta-out", type=Path, default=None)
    args = ap.parse_args(argv)
    info = export_preview(args.gyro, args.out, raw_out=args.raw_out, meta_out=args.meta_out)
    print(json.dumps(info, indent=2))


if __name__ == "__main__":
    main()
