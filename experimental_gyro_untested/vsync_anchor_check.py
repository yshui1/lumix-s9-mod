#!/usr/bin/env python3
"""Frame 0 vs the first recording vsync (enc_event_probe) and the flag edge (logger tick ring), per clip."""
from __future__ import annotations

import os
import json
import sys
from pathlib import Path

import numpy as np

from . import calibration_fit as cf
from . import tick_anchor_analysis as ta

HZ = 24e6


def check(clip: str, folder=Path(os.environ.get("S9_CLIPS", "clips")), base=Path(__file__).parent) -> dict:
    tk = json.loads((base / "evidence" / f"ticks_{clip}.json").read_text())
    ev = json.loads((base / "evidence" / f"events_{clip}.json").read_text())
    raw = ta.load_gcsv(folder / f"{clip}.GCSV")
    opt = cf.optical_rates(np.load(base / "analysis" / f"{clip}_affine.npy"), ta.FPS, 320)
    best, _ = cf.search_offset(raw, 0.0, opt, ta.FPS, -1.0, 1.0, 0.001)
    rr = cf.integrate_per_frame(raw, best[0], ta.FPS, len(opt))
    _, r2, _, _ = cf.fit(rr, opt)
    f0 = ta.frame0_ticks(tk, best[0])
    rise = tk["times"][tk["rise_index"]]
    vs = [e["t"] for e in ev["first128"]["events"] if e["site"] == 2]
    return {"clip": clip, "gcsv_offset_s": best[0], "r2": [round(float(x), 3) for x in r2],
            "flag_to_frame0_s": (f0 - rise) / HZ, "flag_to_first_vsync_s": (vs[0] - rise) / HZ,
            "frame0_minus_first_vsync_ms": (f0 - vs[0]) / HZ * 1e3,
            "vsync_count": ev["ctrl"]["counts"]["Rec.notifyFirstVsync"],
            "enc_start_minus_frame0_s": (ev["ctrl"]["enc_start"]["t"] - f0) / HZ,
            "first_vsync_skip": [{k: e.get(k) for k in ("skip_limit", "skip_count", "skip_done", "flag712")}
                                 for e in ev["first128"]["events"] if e["site"] == 2][:4]}


if __name__ == "__main__":
    for clip in sys.argv[1:]:
        print(json.dumps(check(clip)))
