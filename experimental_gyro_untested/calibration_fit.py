#!/usr/bin/env python3
"""Align probe gyro evidence to a clip's optical flow and fit a raw->camera mixing matrix.

Analysis only (needs numpy).  Optical flow comes from optical_flow.py.

Model: optical frame-pair motion i (frame i -> i+1) is compared with the raw
gyro rate integrated over the clip interval [i/fps, (i+1)/fps].  Gyro sample k
sits at clip time ``c + delta/HZ + k*0.002`` (the same convention as
calibration_preview.py).  For each candidate clip offset c the three optical
angular rates (rotation, and pinhole angles atan(dx/f), atan(dy/f)) are
regressed on the three integrated raw channels plus an intercept; the c with the
best summed R^2 is kept.  The fitted matrix is expressed in deg/s per raw LSB.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

from . import preview_export as base

STEP_S = 0.002


def load_rows(evidence: Path):
    lines = [json.loads(x) for x in evidence.read_text(encoding="utf-8").splitlines()]
    if not lines or lines[0].get("format") != "S9FULLBATCH1":
        raise ValueError("expected S9FULLBATCH1 evidence")
    return lines[1:]


def gyro_series(rows):
    """(delta_s, raw[N,3]) on the uniform 2 ms count-feasible grid."""
    delta = base.choose_preview_delta(rows)
    _, raw = base.flatten_preview(rows, delta)
    return delta / base.COUNTER_HZ, np.asarray(raw, dtype=np.float64)


def optical_rates(affine: np.ndarray, fps: float, f_px: float):
    """deg/s for [rot, yaw-like from dx, pitch-like from dy] per frame pair."""
    rot = affine[:, 0]
    ax = np.degrees(np.arctan2(affine[:, 1], f_px))
    ay = np.degrees(np.arctan2(affine[:, 2], f_px))
    return np.column_stack([rot, ax, ay]) * fps


def integrate_per_frame(raw: np.ndarray, t0: float, fps: float, n_pairs: int):
    """Mean raw rate over each frame interval (NaN where not fully covered)."""
    n = len(raw)
    # cumulative integral at sample boundaries; sample k covers [t0+k*STEP - STEP/2, +STEP/2]
    cum = np.vstack([np.zeros(3), np.cumsum(raw, axis=0) * STEP_S])
    edges = t0 - STEP_S / 2 + np.arange(n + 1) * STEP_S

    def at(t):
        out = np.empty((len(t), 3))
        for j in range(3):
            out[:, j] = np.interp(t, edges, cum[:, j], left=np.nan, right=np.nan)
        return out

    a = np.arange(n_pairs) / fps
    b = a + 1.0 / fps
    return (at(b) - at(a)) * fps


def fit(raw_rates: np.ndarray, opt_rates: np.ndarray, mask: np.ndarray | None = None):
    ok = np.isfinite(raw_rates).all(1) & np.isfinite(opt_rates).all(1)
    if mask is not None:
        ok &= mask
    X = np.column_stack([raw_rates[ok], np.ones(ok.sum())])
    Y = opt_rates[ok]
    coef, *_ = np.linalg.lstsq(X, Y, rcond=None)
    pred = X @ coef
    ss_res = ((Y - pred) ** 2).sum(0)
    ss_tot = ((Y - Y.mean(0)) ** 2).sum(0)
    return coef, 1 - ss_res / ss_tot, int(ok.sum()), np.linalg.cond(X[:, :3])


def search_offset(raw, delta_s, opt_rates, fps, lo, hi, step=0.001):
    best = None
    curve = []
    for c in np.arange(lo, hi + step / 2, step):
        rr = integrate_per_frame(raw, c + delta_s, fps, len(opt_rates))
        if np.isfinite(rr).all(1).sum() < 30:
            continue
        _, r2, n, _ = fit(rr, opt_rates)
        score = float(r2.sum())
        curve.append((float(c), score))
        if best is None or score > best[1]:
            best = (float(c), score)
    return best, curve


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--evidence", type=Path, required=True)
    ap.add_argument("--affine", type=Path, required=True)
    ap.add_argument("--fps", type=float, default=30000 / 1001)
    ap.add_argument("--focal-mm", type=float, required=True)
    ap.add_argument("--width-px", type=float, default=480.0)
    ap.add_argument("--sensor-width-mm", type=float, default=36.0)
    ap.add_argument("--search", type=float, nargs=2, default=None, metavar=("LO", "HI"))
    ap.add_argument("--offset", type=float, default=None, help="fixed clip offset (skip search)")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)

    rows = load_rows(args.evidence)
    delta_s, raw = gyro_series(rows)
    affine = np.load(args.affine)
    f_px = args.width_px * args.focal_mm / args.sensor_width_mm
    opt = optical_rates(affine, args.fps, f_px)
    clip_s = (len(affine) + 1) / args.fps
    if args.offset is None:
        lo, hi = args.search if args.search else (-1.0, clip_s - len(raw) * STEP_S + 1.0)
        best, curve = search_offset(raw, delta_s, opt, args.fps, lo, hi, 0.004)
        best, curve2 = search_offset(raw, delta_s, opt, args.fps, best[0] - 0.01, best[0] + 0.01, 0.0005)
        c = best[0]
    else:
        c, curve = args.offset, []
    rr = integrate_per_frame(raw, c + delta_s, args.fps, len(opt))
    coef, r2, n, cond = fit(rr, opt)
    M = coef[:3].T  # rows: optical [rot, ax(dx), ay(dy)] ; cols raw ch0..2 ; deg/s per LSB
    covered = np.where(np.isfinite(rr).all(1))[0]
    result = {
        "evidence": args.evidence.name, "affine": args.affine.name,
        "fps": args.fps, "f_px": f_px, "delta_s": delta_s, "raw_samples": len(raw),
        "clip_offset_s": c, "frames_used": n,
        "covered_frame_pairs": [int(covered[0]), int(covered[-1])] if len(covered) else None,
        "r2": {"rot": r2[0], "ax_dx": r2[1], "ay_dy": r2[2]},
        "matrix_deg_s_per_lsb_rows_rot_ax_ay": M.tolist(),
        "matrix_x1e6": (M * 1e6).round(4).tolist(),
        "intercept_deg_s": coef[3].tolist(),
        "cond_raw": cond,
        "raw_corr": np.corrcoef(rr[np.isfinite(rr).all(1)].T).round(3).tolist(),
    }
    if curve:
        top = sorted(curve, key=lambda x: -x[1])[:5]
        result["offset_search_top"] = top
    text = json.dumps(result, indent=2, default=float)
    print(text)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
