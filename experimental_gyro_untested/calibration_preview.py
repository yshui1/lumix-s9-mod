#!/usr/bin/env python3
"""Build time-aligned, explicitly provisional Gyroflow GCSV previews from a calibration clip.

Unlike preview_export.py (recording-shadow clip, unknown clip offset), this uses
the controlled clip P1037692 whose clip-minus-gyro time offset was estimated
from high-speed horizontal pan optical flow.  Axis ordering/sign candidates are
still hypotheses: the raw RAM probe channels are not yet fully mapped.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path

from . import convert, rawlog
from . import preview_export as base

COUNTER_HZ = base.COUNTER_HZ
GRID_TICKS = base.GRID_TICKS
SCALE = math.radians(1e-6)
# clip_time_seconds = normalized_preview_time_seconds + C; first sample
# normalized preview time is chosen_delta/HZ. P1037692 best raw0-vs-dx corr.
YAW_CLIP_OFFSET_S = 2.772
EPS = 1e-9
# Source indices refer to raw tuples (yaw_array0, pitch_array1, roll_array2).
AXIS_CANDIDATES = {
    "identity": ((0, 1, 2), (1, 1, 1)),
    "swap_xy": ((1, 0, 2), (1, 1, 1)),
    "perm_021": ((0, 2, 1), (1, 1, 1)),
    "perm_120": ((1, 2, 0), (1, 1, 1)),
    "perm_201": ((2, 0, 1), (1, 1, 1)),
    "perm_210": ((2, 1, 0), (1, 1, 1)),
}
for _gxsign, _gysign, _gzsign in ((1, 1, 1), (-1, 1, 1), (1, -1, 1), (-1, -1, 1),
                                  (1, 1, -1), (-1, 1, -1), (1, -1, -1), (-1, -1, -1)):
    _name = f"swap_sign_{_gxsign:+d}_{_gysign:+d}_{_gzsign:+d}".replace("+1", "p").replace("-1", "n")
    AXIS_CANDIDATES[_name] = ((1, 0, 2), (_gxsign, _gysign, _gzsign))
    _iname = f"id_sign_{_gxsign:+d}_{_gysign:+d}_{_gzsign:+d}".replace("+1", "p").replace("-1", "n")
    AXIS_CANDIDATES[_iname] = ((0, 1, 2), (_gxsign, _gysign, _gzsign))
    for _prefix, _perm in (("p021", (0, 2, 1)), ("p120", (1, 2, 0)),
                           ("p201", (2, 0, 1)), ("p210", (2, 1, 0))):
        _sname = f"{_prefix}_sign_{_gxsign:+d}_{_gysign:+d}_{_gzsign:+d}".replace("+1", "p").replace("-1", "n")
        AXIS_CANDIDATES[_sname] = (_perm, (_gxsign, _gysign, _gzsign))
# Diagnostic one-channel inputs: does raw channel 0 alone stabilize when
# placed on each Gyroflow input axis with either sign?
for _axis, _tag in enumerate(("x", "y", "z")):
    for _sign in (1, -1):
        _signs = [0, 0, 0]
        _signs[_axis] = _sign
        AXIS_CANDIDATES[f"only0_to_{_tag}_{'p' if _sign > 0 else 'n'}"] = ((0, 0, 0), tuple(_signs))


def make_preview(evidence: Path, out_gcsv: Path, clip_name: str, clip_offset_s: float,
                 candidate: str, meta_out: Path | None = None, gain: float = 1.0):
    if candidate not in AXIS_CANDIDATES:
        raise ValueError(f"unknown candidate {candidate}")
    lines = [json.loads(x) for x in evidence.read_text(encoding="utf-8").splitlines()]
    if not lines or lines[0].get("format") != "S9FULLBATCH1":
        raise ValueError("expected S9FULLBATCH1 evidence")
    rows = lines[1:]
    delta = base.choose_preview_delta(rows)
    ts_abs, raw0 = base.flatten_preview(rows, delta)
    idxs, signs = AXIS_CANDIDATES[candidate]
    raw = [tuple(signs[j] * raw0[i][idxs[j]] for j in range(3)) for i in range(len(raw0))]
    # Gyroflow normalizes a GCSV's first timestamp to video time zero.  A bare
    # GCSV starting at the capture time therefore loses its clip offset.
    # Prepend zero-gyro samples at 500 Hz from t=0 so the first timestamp is
    # genuinely zero and the real samples retain their clip-relative times.
    step_us = 2000
    ideal_first_us = (clip_offset_s + delta / COUNTER_HZ) * 1_000_000
    first_us = int(round(ideal_first_us / step_us)) * step_us
    lead_count = first_us // step_us
    rel_us = [x - ts_abs[0] for x in ts_abs]
    full_ts = [i * step_us for i in range(lead_count)] + [first_us + x for x in rel_us]
    full_raw = [(0, 0, 0)] * lead_count + raw
    scale = SCALE * gain
    blob = rawlog.build_raw_log(full_ts, full_raw, gyro_scale_rad_s_per_lsb=scale,
                                sample_rate_millihz=500_000, orientation="XYZ", clock="MONO")
    parsed = rawlog.parse_raw_log(blob, strict=True)
    text = convert.to_gcsv(parsed, gyro_scale_rad_s_per_lsb=scale, orientation="XYZ",
                           video_name=clip_name)
    out_lines = text.splitlines()
    text = "\n".join(out_lines) + "\n"
    text = text.replace("id,Panasonic_DC-S9_S9GYRO1", "id,Panasonic_DC-S9_RAM_PROBE_PREVIEW")
    old = next(line for line in out_lines if line.startswith("note,"))
    note = (f"UNCALIBRATED CALIBRATION PREVIEW; timed to clip via optical-flow offset {clip_offset_s:.3f}s; "
            f"candidate={candidate}; provisional raw axes/signs and scale; not final sidecar")
    text = text.replace(old, "note," + note, 1)
    out_gcsv.parent.mkdir(parents=True, exist_ok=True)
    out_gcsv.write_text(text, encoding="utf-8", newline="\n")
    info = {"format": "S9GYRO_CAL_PREVIEW1", "status": "uncalibrated timed preview candidate; not final",
            "candidate": candidate, "clip": clip_name, "clip_offset_s": clip_offset_s,
            "first_gcsv_timestamp_us": 0, "lead_zero_samples": lead_count,
            "real_gyro_start_timestamp_us": first_us,
            "real_gyro_start_ideal_us": ideal_first_us,
            "sample_count": len(full_raw), "real_sample_count": len(raw),
            "sample_interval_us": 2000, "last_gcsv_timestamp_us": full_ts[-1],
            "clip_feasible_phase_ticks": [min(base.count_feasible_phases(rows)), max(base.count_feasible_phases(rows))],
            "chosen_phase_delta_ticks_after_T0": delta,
            "axis_source_indices_for_gx_gy_gz": list(idxs),
            "axis_signs_for_gx_gy_gz": list(signs),
            "axis_names_provisional": ["array0 (old yaw label)", "array1 (old pitch label)", "array2 (old roll label)"],
            "gyro_scale_rad_s_per_lsb": scale, "gain_multiplier_vs_provisional": gain,
            "gyro_scale_assumption": f"raw * {gain} * 1e-6 deg/s provisional",
            "orientation": "XYZ (raw mapped above; camera frame not yet physically calibrated)",
            "timing_assumption": f"clip-time offset from raw0-vs-horizontal optical-flow correlation; c={clip_offset_s}s; residual uncertainty ~tens of ms",
            "source": str(evidence), "source_sha256": hashlib.sha256(evidence.read_bytes()).hexdigest(),
            "gcsv_sha256": hashlib.sha256(out_gcsv.read_bytes()).hexdigest()}
    if meta_out is not None:
        meta_out.parent.mkdir(parents=True, exist_ok=True)
        meta_out.write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    return info


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--evidence", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--clip-name", default="P1037692.MOV")
    ap.add_argument("--clip-offset-s", type=float, default=YAW_CLIP_OFFSET_S)
    ap.add_argument("--candidate", choices=sorted(AXIS_CANDIDATES), required=True)
    ap.add_argument("--meta-out", type=Path, default=None)
    ap.add_argument("--gain", type=float, default=1.0)
    args = ap.parse_args(argv)
    info = make_preview(args.evidence, args.out, args.clip_name, args.clip_offset_s, args.candidate, args.meta_out, args.gain)
    print(json.dumps(info, indent=2))


if __name__ == "__main__":
    main()
