"""Delay between the live gyro in P*.IBS and the batch gyro in P*.GCSV, whole clip and per 3 s window."""
import os
import sys, struct, numpy as np
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from experimental_gyro_untested import ibis_log, tick_anchor_analysis as ta, ibis_calibration as ic
F = Path(os.environ.get("S9_CLIPS", "clips"))
for clip in sys.argv[1:]:
    data = (F / f"{clip}.IBS").read_bytes(); meta, rows = ibis_log.parse(data)
    t = np.array([r.t_s for r in rows]) - ibis_log.LEAD_S[b"S9IBIS1\0"]; live = np.array([r.gyro for r in rows])
    b = ta.load_gcsv(F / f"{clip}.GCSV") * ic.GSCALE_DEG; tb = np.arange(len(b)) * .002
    def scan(lo, hi, D):
        m = (tb >= lo) & (tb < hi); err = []
        for d in D:                                   # batch sample at tb was live at tb - d
            y = np.column_stack([np.interp(tb[m] - d, t, live[:, k]) for k in range(3)]); err.append(((b[m] - y) ** 2).mean())
        k = int(np.argmin(err)); return D[k], np.sqrt(err[k]), y
    D = np.arange(-.02, .08, .0005); end = min(tb[-1], t[-1]) - .1
    d, e, _ = scan(.2, end, D); fine, e, _ = scan(.2, end, np.arange(d - .001, d + .001, .00005))
    y = np.column_stack([np.interp(tb - fine, t, live[:, k]) for k in range(3)]); m = (tb > .2) & (tb < end)
    gain = [np.polyfit(y[m, k], b[m, k], 1) for k in range(3)]
    print(clip, "samples", len(rows), "invalid", meta["invalid_samples"], "gap %.2f ms" % meta["max_call_gap_ms"],
          "| delay %.2f ms rms err %.3f dps (signal %.1f)" % (fine * 1e3, e, np.sqrt((b[m] ** 2).mean())),
          "gain", [round(float(g[0]), 4) for g in gain], "offset", [round(float(g[1]), 3) for g in gain], "R2", [round(float(1 - (b[m, k] - np.polyval(gain[k], y[m, k])).var() / b[m, k].var()), 5) for k in range(3)])
    print("   per 3 s ms:", [round(scan(w, w + 3, np.arange(fine - .008, fine + .008, .00025))[0] * 1e3, 2) for w in np.arange(.2, end - 3, 3)])
    q = lambda o: struct.unpack_from("<Q", data, o)[0]; u = lambda o: struct.unpack_from("<I", data, o)[0]
    print("   first batch after edge %.4f s, n_first %d" % ((q(0x38) - q(0x30)) / 24e6, u(0x48)), "unchanged live samples", int((np.abs(np.diff(live, axis=0)).sum(1) == 0).sum()))
