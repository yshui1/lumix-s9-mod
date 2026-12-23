"""Edge-to-frame-0 time on the live clock, from live gyro (and IBIS when on) against optical flow at 900 px."""
import os
import sys, struct, numpy as np
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from experimental_gyro_untested import ibis_log, tick_anchor_analysis as ta
A = Path(__file__).parent; F = Path(os.environ.get("S9_CLIPS", "clips"))
LIM = float(sys.argv[1])          # use frames turning slower than this, deg per frame on every axis
for clip in sys.argv[2:]:
    data = (F / f"{clip}.IBS").read_bytes(); meta, rows = ibis_log.parse(data)
    t = np.array([r.t_s for r in rows]) - ibis_log.LEAD_S[b"S9IBIS1\0"] + meta["lag_ms"] / 1e3          # seconds after the recording edge
    ang = np.vstack([np.zeros(3), np.cumsum([r.gyro for r in rows], 0)[:-1] * .002])
    pos = np.array([[r.x_nm / 1e3, r.y_nm / 1e3, r.roll_deg] for r in rows]); on = np.ptp(pos) > 0
    fl = np.load(A / f"{clip}_affine900.npy")[:, :3]; n = len(fl); fr = np.arange(n + 1) / ta.FPS
    at = lambda q, L: np.diff(np.column_stack([np.interp(fr + L, t, q[:, k], left=np.nan, right=np.nan) for k in range(3)]), axis=0)
    LG = np.arange(.400, .521, .002); LI = np.arange(.420, .481, .002) if on else [0.45]
    g0 = at(ang, .46); base = np.isfinite(at(ang, .40)).all(1) & np.isfinite(at(ang, .52)).all(1) & (np.abs(g0).max(1) < LIM) & np.isfinite(fl).all(1)
    out = []
    for a in LG:
        ga = at(ang, a)[base]
        for i in LI:
            X = np.column_stack([ga] + ([at(pos, i)[base]] if on else []) + [np.ones(base.sum())]); y = fl[base, 0]; k = np.ones(len(y), bool)
            for _ in range(3):
                c = np.linalg.lstsq(X[k], y[k], rcond=None)[0]; r = y - X @ c; k = np.abs(r) < 4 * 1.4826 * np.median(np.abs(r)) + 1e-9
            out.append((np.median(np.abs(r)), a * 1e3, i * 1e3, c))
    out.sort(key=lambda v: v[0]); near = [v for v in out if v[0] < 1.04 * out[0][0]]
    print(clip, "limit", LIM, "n", base.sum(), "IS on" if on else "IS off", "edge->frame0: gyro %.0f ms (within 4%%: %.0f..%.0f)" % (out[0][1], min(v[1] for v in near), max(v[1] for v in near)),
          "ibis %.0f (%.0f..%.0f)" % (out[0][2], min(v[2] for v in near), max(v[2] for v in near)) if on else "", "res %.4f deg" % out[0][0], "gz gain %.3f" % out[0][3][2], "roll %.2f" % out[0][3][5] if on else "")
