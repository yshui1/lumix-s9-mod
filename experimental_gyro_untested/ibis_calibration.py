#!/usr/bin/env python3
"""Fit video motion = gyro part + IBIS part (P*.MOV optical flow, P*.GCSV, P*.IBS) to calibrate IBIS.

Per frame pair, the optical translation/rotation is regressed on the gyro angle and the change of sensor
position over the same interval, scanning the IBIS delay.  Sensor-geometry prediction for the X/Y terms at
480 px preview width: 1 / 74.2 px per um.  ibis_log already applies its LEAD_S, so the best shift should be near 0.
"""
from __future__ import annotations

import os
import argparse
import json
from pathlib import Path

import numpy as np

from . import calibration_fit as cf
from . import ibis_log
from . import tick_anchor_analysis as ta

UM_PER_PX = 35.6e3 / 480
GSCALE_DEG = 4096e-6


def load(clip: str, folder: Path, analysis: Path):
    gyro = ta.load_gcsv(folder / f"{clip}.GCSV") * GSCALE_DEG
    flow = np.load(analysis / f"{clip}_affine.npy")[:, :3]                 # rot deg, dx px, dy px per pair
    meta, rows = ibis_log.parse((folder / f"{clip}.IBS").read_bytes())
    ib = np.array([[r.t_s, r.x_nm / 1000, r.y_nm / 1000, r.roll_deg, r.normalizer] for r in rows])
    return gyro, flow, ib, meta


def ibis_delta(ib: np.ndarray, n: int, shift_s: float) -> np.ndarray:
    t = np.arange(n + 1) / ta.FPS + shift_s
    pos = np.column_stack([np.interp(t, ib[:, 0], ib[:, k], left=np.nan, right=np.nan) for k in (1, 2, 3)])
    return np.diff(pos, axis=0)


def design(gyro, ib, n, gyro_t0, shift):
    g = cf.integrate_per_frame(gyro, gyro_t0, ta.FPS, n) / ta.FPS          # deg per frame
    return np.column_stack([g, ibis_delta(ib, n, shift), np.ones(n)])


def solve(X, Y):
    """Per output column: coefficients and R2, with one outlier-trimming pass."""
    ok = np.isfinite(X).all(1) & np.isfinite(Y).all(1)
    X, Y = X[ok], Y[ok]
    out, r2, err = [], [], []
    for j in range(3):
        keep = np.ones(len(X), bool)
        for _ in range(3):
            c, *_ = np.linalg.lstsq(X[keep], Y[keep, j], rcond=None)
            res = Y[:, j] - X @ c
            keep = np.abs(res) < 4 * 1.4826 * np.median(np.abs(res[keep])) + 1e-9
        s2 = (res[keep] ** 2).sum() / max(keep.sum() - X.shape[1], 1)
        out.append(c); r2.append(1 - res[keep].var() / Y[keep, j].var())
        err.append(np.sqrt(np.diag(np.linalg.pinv(X[keep].T @ X[keep]) * s2)))
    return np.array(out), np.array(r2), np.array(err)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("clip")
    ap.add_argument("--folder", type=Path, default=Path(os.environ.get("S9_CLIPS", "clips")))
    ap.add_argument("--analysis", type=Path, default=Path(__file__).parent / "analysis")
    args = ap.parse_args(argv)
    gyro, flow, ib, _ = load(args.clip, args.folder, args.analysis)
    n = len(flow)
    shifts = np.arange(-0.060, 0.0601, 0.002)
    best = max(((solve(design(gyro, ib, n, g0, s), flow)[1].sum(), g0, s) for s in shifts
                for g0 in (-0.004, 0.0, 0.004)), key=lambda v: v[0])
    for g0 in (0.0, best[1]):
        for s in (0.0, best[2]):
            c, r2, _ = solve(design(gyro, ib, n, g0, s), flow)
            print(f"gyro_t0 {g0 * 1e3:+.0f} ms, ibis shift {s * 1e3:+.0f} ms: R2 rot/dx/dy {np.round(r2, 3)}")
    c, r2, err = solve(design(gyro, ib, n, best[1], best[2]), flow)
    names = ["gx", "gy", "gz", "ibis_x_um", "ibis_y_um", "ibis_roll", "const"]
    for j, out in enumerate(("rot_deg", "dx_px", "dy_px")):
        print(out, {k: f"{v:+.5f}+-{e:.5f}" for k, v, e in zip(names, c[j], err[j])})
    print("expected |ibis x/y| px per um", round(1 / UM_PER_PX, 5))
    X0 = design(gyro, ib, n, best[1], best[2]); X0[:, 3:6] = 0
    print("R2 without IBIS terms", np.round(solve(X0, flow)[1], 3))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
