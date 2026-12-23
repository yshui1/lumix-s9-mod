"""Offset of a camera GCSV against optical flow (900 px, cached), IBIS off. offset = video time of the GCSV's t=0; 0 is ideal."""
import os
import sys, numpy as np
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from experimental_gyro_untested import tick_anchor_analysis as ta, calibration_fit as cf, optical_flow as of
A = Path(__file__).parent; F = Path(os.environ.get("S9_CLIPS", "clips")); clip = sys.argv[1]
lo, hi = (float(v) for v in sys.argv[2:4]) if len(sys.argv) > 3 else (-.08, .08)
p = A / f"{clip}_affine900.npy"
if not p.exists():
    import cv2; cv2.setNumThreads(3)
    f = of.decode_gray(F / f"{clip}.MOV", 900, 600); np.save(p, np.array([of.pair_motion(a, b) for a, b in zip(f, f[1:])]))
fl = np.load(p)[:, :3]; n = len(fl); g = ta.load_gcsv(F / f"{clip}.GCSV") * 4096e-6
out = {j: [] for j in range(3)}
for t0 in np.arange(lo, hi + 1e-9, .001 if hi - lo < 1 else .004):
    X0 = cf.integrate_per_frame(g, t0, ta.FPS, n) / ta.FPS; ok = np.isfinite(X0).all(1) & np.isfinite(fl).all(1) & (np.abs(np.nan_to_num(X0)).max(1) < 1.2)
    if ok.sum() < 60: continue
    X = np.column_stack([X0, np.ones(n)])[ok]
    for j in range(3):
        y = fl[ok, j]; k = np.ones(len(y), bool)
        for _ in range(3):
            c = np.linalg.lstsq(X[k], y[k], rcond=None)[0]; r = y - X @ c; k = np.abs(r) < 4 * 1.4826 * np.median(np.abs(r)) + 1e-9
        out[j].append((np.median(np.abs(r)) / max(np.median(np.abs(y - np.median(y))), 1e-9), t0, c[[2, 0, 1][j]]))
s = []
for j, l in enumerate(("roll", "x", "y")):
    b = min(out[j]); near = [v[1] for v in out[j] if v[0] < 1.05 * b[0]]
    s.append(f"{l} {b[1] * 1e3:+.0f} ms [{min(near) * 1e3:+.0f}..{max(near) * 1e3:+.0f}] err {b[0]:.2f} gain {b[2]:.2f}")
print(clip, "frames", n + 1, "gyro", len(g), "|", " | ".join(s))
