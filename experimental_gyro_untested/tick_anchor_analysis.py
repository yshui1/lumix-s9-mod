#!/usr/bin/env python3
"""Where does video frame 0 fall relative to the frame-clock ticks around record start?

Inputs per clip: the logger's tick ring (`gyro_logger ticks --out X.json`), the camera-written GCSV and
the MOV.  Frame 0 is located on the camera's 24 MHz clock from the GCSV (first kept sample's time from
the first batch's cntvct and the 2 ms grid) plus the optical-flow offset of the GCSV against the video.
It is then expressed relative to the recording-flag edge, the 16.7 -> 33.4 ms clock switch, and the
nearest tick.  If frame 0 sits a fixed number of ticks after the switch on every clip, the switch is a
better anchor than the flag.

Any constant delay between a batch's last sample and its handler call shifts every clip equally, so
it does not hide or fake a fixed tick relation; it only offsets the absolute numbers.
"""
from __future__ import annotations

import os
import argparse
import json
from pathlib import Path

import numpy as np

from . import calibration_fit as cf
from . import optical_flow

COUNTER_HZ = 24_000_000
SAMPLE_TICKS = COUNTER_HZ // 500
FPS = 30000 / 1001


def load_gcsv(path: Path) -> np.ndarray:
    lines = path.read_text(encoding="ascii").splitlines()
    start = lines.index("t,gx,gy,gz") + 1
    return np.array([[float(x) for x in ln.split(",")] for ln in lines[start:]])[:, 1:4]


def frame0_ticks(ticks: dict, best_offset_s: float) -> float:
    """cntvct of video frame 0. best_offset_s = video time of GCSV t=0 (negative: t=0 before frame 0)."""
    first_kept = ticks["first_batch"] - (ticks["first_batch_samples"] - 1 - ticks["skip_samples"]) * SAMPLE_TICKS
    return first_kept - best_offset_s * COUNTER_HZ


def relate(ticks: dict, f0: float) -> dict:
    times = np.array(ticks["times"], dtype=float)
    rise, switch = ticks["rise_index"], ticks["switch_index"]
    out = {"frame0_minus_rise_s": (f0 - times[rise]) / COUNTER_HZ if rise is not None else None}
    if switch is not None:
        out["frame0_minus_switch_s"] = (f0 - times[switch]) / COUNTER_HZ
        out["switch_after_rise_ticks"] = switch - rise
        out["switch_after_rise_s"] = (times[switch] - times[rise]) / COUNTER_HZ
    k = int(np.argmin(np.abs(times - f0)))
    out["nearest_tick_index"] = k
    out["nearest_tick_minus_frame0_ms"] = (times[k] - f0) * 1000 / COUNTER_HZ
    if switch is not None:
        out["nearest_tick_after_switch"] = k - switch
    if rise is not None:
        lo = max(rise - 3, 0)
        out["intervals_ms_from_rise_minus_3"] = [round(float(x), 2) for x in np.diff(times[lo:rise + 40]) * 1000 / COUNTER_HZ]
    return out


def analyse(clip: str, ticks_json: Path, folder: Path, analysis: Path) -> dict:
    ticks = json.loads(ticks_json.read_text(encoding="utf-8"))
    affine_path = analysis / f"{clip}_affine.npy"
    if not affine_path.exists():
        optical_flow.main([str(folder / f"{clip}.MOV"), "--out", str(affine_path)])
    raw = load_gcsv(folder / f"{clip}.GCSV")
    opt = cf.optical_rates(np.load(affine_path), FPS, 480 * 24 / 36)
    best, curve = cf.search_offset(raw, 0.0, opt, FPS, -1.0, 1.0, 0.001)
    rr = cf.integrate_per_frame(raw, best[0], FPS, len(opt))
    _, r2, _, _ = cf.fit(rr, opt)
    f0 = frame0_ticks(ticks, best[0])
    res = {"clip": clip, "best_offset_s": best[0], "r2": [round(float(x), 3) for x in r2],
           "lag_ms_used": ticks["lag_ms"], "skip_samples": ticks["skip_samples"], **relate(ticks, f0)}
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("clip", help="e.g. P1037713")
    ap.add_argument("ticks_json", type=Path)
    ap.add_argument("--folder", type=Path, default=Path(os.environ.get("S9_CLIPS", "clips")))
    ap.add_argument("--analysis", type=Path, default=Path(__file__).parent / "analysis")
    ap.add_argument("--append", type=Path, default=Path(__file__).parent / "analysis" / "tick_anchor.jsonl")
    args = ap.parse_args(argv)
    res = analyse(args.clip, args.ticks_json, args.folder, args.analysis)
    with args.append.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(res) + "\n")
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
