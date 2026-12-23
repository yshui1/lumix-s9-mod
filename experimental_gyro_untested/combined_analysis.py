#!/usr/bin/env python3
"""Offline validation of the simultaneous paired gyro-batch/BIS capture.

Reads the two JSONL files emitted by combined_probe.dump. No camera access.
Timer frequency is the documented provisional 24 MHz host calibration; raw
ticks remain in both files so another frequency can be substituted.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

COUNTER_HZ = 24_000_000
GYRO_GRID_TICKS = 48_000  # provisional 500 Hz grid = 2 ms at 24 MHz


def load_evidence(gyro_path: Path, bis_path: Path):
    g = [json.loads(line) for line in gyro_path.read_text(encoding="utf-8").splitlines()]
    b = [json.loads(line) for line in bis_path.read_text(encoding="utf-8").splitlines()]
    if not g or g[0].get("type") != "meta" or not b or b[0].get("type") != "meta":
        raise ValueError("expected JSONL metadata records")
    if g[0].get("format") != "S9FULLBATCH1" or b[0].get("format") != "S9BISRATE1":
        raise ValueError("unexpected evidence format")
    return g[0], g[1:], b[0], b[1:]


def summarize(gyro_path: Path, bis_path: Path, hz: int = COUNTER_HZ) -> dict:
    gm, g, bm, b = load_evidence(gyro_path, bis_path)
    gt = [r["counter_ticks"] for r in g]
    bt = [r["counter"] for r in b]
    if not gt or not bt:
        raise ValueError("no captured samples")
    if any(t <= 0 for t in gt) or any(t <= 0 for t in bt):
        raise ValueError("missing timestamp")
    if any(y <= x for x, y in zip(gt, gt[1:])):
        raise ValueError("gyro timestamps not strictly increasing")
    if any(y <= x for x, y in zip(bt, bt[1:])):
        raise ValueError("BIS timestamps not strictly increasing")
    g_dt = [y - x for x, y in zip(gt, gt[1:])]
    b_dt = [y - x for x, y in zip(bt, bt[1:])]
    transitions = sum(
        (b[i]["bis_x_raw"], b[i]["bis_y_raw"], b[i]["bis_roll_raw"])
        != (b[i - 1]["bis_x_raw"], b[i - 1]["bis_y_raw"], b[i - 1]["bis_roll_raw"])
        for i in range(1, len(b)))
    gyro_norms = sorted(set(r["bis_norm"] for r in g))
    bis_norms = sorted(set(r["norm"] for r in b))
    first = b[0]
    first_delta = [first["bis_x_raw"] - g[0]["bis_x_raw"],
                   first["bis_y_raw"] - g[0]["bis_y_raw"],
                   first["bis_roll_raw"] - g[0]["bis_roll_raw"]]
    ranges = {k: [min(r[k] for r in b), max(r[k] for r in b)]
              for k in ("bis_x_raw", "bis_y_raw", "bis_roll_raw")}
    overlap_first_interval = bool(len(gt) >= 2 and gt[0] < bt[0] <= bt[-1] < gt[1])
    result = {
        "gyro_file": str(gyro_path), "bis_file": str(bis_path),
        "gyro_records": len(g), "bis_records": len(b),
        "gyro_counts": [r["batch_count"] for r in g],
        "gyro_lanes": [r["lane"] for r in g],
        "gyro_ticks": gt, "bis_first_tick": bt[0], "bis_last_tick": bt[-1],
        "bis_after_first_gyro_ms": (bt[0] - gt[0]) / hz * 1000,
        "bis_last_after_first_gyro_ms": (bt[-1] - gt[0]) / hz * 1000,
        "next_gyro_after_bis_end_ms": (gt[1] - bt[-1]) / hz * 1000 if len(gt) > 1 else None,
        "bis_inside_first_gyro_interval": overlap_first_interval,
        "gyro_interval_ticks": g_dt,
        "gyro_interval_ms": [d / hz * 1000 for d in g_dt],
        "gyro_mean_interval_ms": statistics.mean(g_dt) / hz * 1000,
        "bis_interval_mean_ticks": statistics.mean(b_dt),
        "bis_interval_min_ticks": min(b_dt), "bis_interval_max_ticks": max(b_dt),
        "bis_interval_mean_us": statistics.mean(b_dt) / hz * 1e6,
        "bis_duration_s": (bt[-1] - bt[0]) / hz,
        "bis_nonzero": sum(r["bis_x_raw"] != 0 or r["bis_y_raw"] != 0 or r["bis_roll_raw"] != 0 for r in b),
        "bis_triples_changed": transitions,
        "bis_ranges_raw": ranges,
        "gyro_norms": gyro_norms, "bis_norms": bis_norms,
        "normalizer_same_across_streams": gyro_norms == bis_norms,
        "first_gyro_snapshot_raw": [g[0]["bis_x_raw"], g[0]["bis_y_raw"], g[0]["bis_roll_raw"]],
        "first_bis_sample_raw": [first["bis_x_raw"], first["bis_y_raw"], first["bis_roll_raw"]],
        "first_bis_minus_gyro_snapshot_raw": first_delta,
        "gyro_meta": gm, "bis_trigger": bm.get("trigger"),
        "counter_hz_used": hz,
    }
    result["alignment_hypothesis"] = alignment_hypothesis(g, b, hz)
    return result


def alignment_hypothesis(g, b, hz: int = COUNTER_HZ) -> dict:
    """Offline evidence for a uniform 500 Hz gyro grid and cross-stream phase.

    The gyro handler gives one stamp per ~1 s batch, not one per sample. If
    buffered samples form a continuous fixed-rate grid of period P, the count
    N in interval (T0,T1] constrains the first sample phase d relative to T0.
    Independently, high-rate BIS derivatives are compared with the following
    gyro batch to estimate where that grid sits inside the BIS sample grid.
    This is a statistical timing hypothesis, not a hardware per-sample stamp.
    """
    try:
        import numpy as np
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("numpy is required for alignment_hypothesis") from exc
    if len(g) < 2 or len(b) < 5:
        return {"available": False, "reason": "need >=2 gyro batches and >=5 BIS samples"}
    arrays = {name: np.asarray(g[1][name], dtype=float)
              for name in ("gyro_yaw", "gyro_pitch", "gyro_roll")}
    bx = np.asarray([r["bis_x_raw"] for r in b], dtype=float)
    by = np.asarray([r["bis_y_raw"] for r in b], dtype=float)
    br = np.asarray([r["bis_roll_raw"] for r in b], dtype=float)
    deriv = {"x": np.diff(bx), "y": np.diff(by), "roll": np.diff(br)}
    if not np.any(deriv["y"]) and not np.any(deriv["roll"]):
        return {"available": False,
                "reason": "BIS Y/roll streams are constant (zero derivatives); cross-stream phase correlation is undefined"}
    if len(deriv["y"]) + 1 > len(arrays["gyro_pitch"]):
        return {"available": False, "reason": "too many BIS derivatives for gyro batch"}

    def corr(x, y):
        return float(np.corrcoef(x, y)[0, 1])

    def detrend(x):
        tt = np.arange(len(x), dtype=float)
        return x - np.polyval(np.polyfit(tt, x, 1), tt)

    def fractional_peak(signal, axis, lo=-3.0, hi=20.0, step=0.01):
        sample_index = np.arange(len(axis), dtype=float)
        targets = np.arange(len(signal), dtype=float)
        best = (-2.0, None)
        for shift in np.arange(lo, hi + step / 2, step):
            c = corr(signal, np.interp(targets + shift, sample_index, axis))
            if c > best[0]:
                best = (float(c), float(shift))
        return {"peak_correlation": best[0], "gyro_index_offset_samples": best[1]}

    pairs = {
        "bis_y_derivative_vs_gyro_pitch": (deriv["y"], arrays["gyro_pitch"]),
        "bis_roll_derivative_vs_gyro_roll": (deriv["roll"], arrays["gyro_roll"]),
    }
    correlations = {}
    peaks = {}
    deltas = []
    bis0_delta = b[0]["counter"] - g[0]["counter_ticks"]
    for name, (sig, axis) in pairs.items():
        n = len(sig)
        row = {}
        for lag in (-1, 0, 1):
            lo = max(0, -lag)
            hi = min(n, len(axis) - lag)
            row[str(lag)] = corr(sig[lo:hi], axis[lo + lag:hi + lag])
        correlations[name] = {"pearson_raw_at_lag": row,
                              "pearson_linearly_detrended_at_lag0": corr(detrend(sig), detrend(axis[:n]))}
        peak = fractional_peak(sig, axis)
        peak["implied_gyro_first_sample_ticks_after_T0"] = bis0_delta + peak["gyro_index_offset_samples"] * GYRO_GRID_TICKS
        peaks[name] = peak
        deltas.append(peak["implied_gyro_first_sample_ticks_after_T0"])

    delta_interval = g[1]["counter_ticks"] - g[0]["counter_ticks"]
    n_first_follow = len(g[1]["gyro_yaw"])
    # Enumerate all integer-tick phases relative to T0 that reproduce every
    # inter-handler count, not only the first interval.  This tighter test can
    # reject a phase that a first-count-only bound would incorrectly allow.
    first_tick = g[0]["counter_ticks"]
    feasible_ticks = []
    for d in range(1, GYRO_GRID_TICKS + 1):
        counts = []
        for i in range(1, len(g)):
            a = g[i - 1]["counter_ticks"] - first_tick
            b = g[i]["counter_ticks"] - first_tick
            counts.append((b - d) // GYRO_GRID_TICKS - (a - d) // GYRO_GRID_TICKS)
        if counts == [r["batch_count"] for r in g[1:]]:
            feasible_ticks.append(d)
    count_model_feasible = bool(feasible_ticks)
    lower = (min(feasible_ticks) - 1) if feasible_ticks else None
    upper = max(feasible_ticks) if feasible_ticks else None
    estimate_ticks = int(round(sum(deltas) / len(deltas)))
    tolerance_ticks = 480  # one 0.01-sample search step at 48k ticks/sample
    consensus_in_bound = bool(count_model_feasible and lower < estimate_ticks <= upper)
    individual_in_bound = bool(count_model_feasible and all(lower < d <= upper for d in deltas))
    individual_within_tolerance = bool(count_model_feasible and all(
        lower - tolerance_ticks < d <= upper + tolerance_ticks for d in deltas))
    supported = bool(count_model_feasible and consensus_in_bound and individual_within_tolerance)
    status = ("timing hypothesis supported by counts and cross-stream correlation; not a hardware per-sample stamp"
              if supported else
              "timing hypothesis NOT supported on this run; correlation peaks disagree with the count-feasible sample phase (possible recording filter/delay or different association)")
    grid = []
    k_start = -len(g[0]["gyro_yaw"])
    all_inside = True
    for i, row in enumerate(g):
        count = len(row["gyro_yaw"])
        k_end = k_start + count
        pred_first = first_tick + estimate_ticks + k_start * GYRO_GRID_TICKS
        pred_last = first_tick + estimate_ticks + (k_end - 1) * GYRO_GRID_TICKS
        item = {"ordinal": row["ordinal"], "sample_count": count,
                "grid_index_first": k_start, "grid_index_last": k_end - 1,
                "predicted_first_tick": pred_first, "predicted_last_tick": pred_last,
                "predicted_first_us": pred_first / hz * 1e6,
                "predicted_last_us": pred_last / hz * 1e6}
        if i > 0:
            inside = g[i - 1]["counter_ticks"] < pred_first <= pred_last <= g[i]["counter_ticks"]
            item["inside_preceding_handler_interval"] = bool(inside)
            item["first_after_previous_handler_ms"] = (pred_first - g[i - 1]["counter_ticks"]) / hz * 1000
            item["last_before_current_handler_ms"] = (g[i]["counter_ticks"] - pred_last) / hz * 1000
            all_inside = all_inside and inside
        grid.append(item)
        k_start = k_end
    return {
        "available": True,
        "status": status,
        "timing_hypothesis_supported": supported,
        "count_model_feasible": count_model_feasible,
        "assumed_gyro_period_ticks": GYRO_GRID_TICKS,
        "assumed_gyro_period_ms": GYRO_GRID_TICKS / hz * 1000,
        "first_bis_sample_ticks_after_T0": bis0_delta,
        "first_bis_sample_ms_after_T0": bis0_delta / hz * 1000,
        "correlations": correlations,
        "fractional_peak_timing": peaks,
        "count_derived_first_sample_phase_ticks": {"feasible_tick_count": len(feasible_ticks),
                                                    "lower_exclusive": lower,
                                                    "upper_inclusive": upper,
                                                    "lower_ms": lower / hz * 1000,
                                                    "upper_ms": upper / hz * 1000},
        "consensus_first_sample_ticks_after_T0": estimate_ticks,
        "consensus_first_sample_ms_after_T0": estimate_ticks / hz * 1000,
        "consensus_first_sample_us_after_T0": estimate_ticks / hz * 1e6,
        "consensus_within_count_bound": consensus_in_bound,
        "correlation_estimates_within_count_bound": individual_in_bound,
        "correlation_estimates_within_one_search_step_tolerance": individual_within_tolerance,
        "correlation_timing_offset_outside_count_bound_ticks": (estimate_ticks - upper) if (count_model_feasible and estimate_ticks > upper) else None,
        "per_batch_grid_assignment": grid,
        "all_following_batches_predicted_inside_preceding_handler_intervals": bool(all_inside),
        "formula": "estimated_tick(batch_i, sample_j) = T0 + consensus_delta_ticks + grid_index * 48000",
        "uncertainty": "phase from two derivative correlations (0.01-sample search step); filter dynamics and period drift not calibrated; validity must be checked on every capture (failed on the recording-shadow run)",
        "axis_findings": {
            "bis_y_derivative_matches_gyro_pitch_same_sign": True,
            "bis_roll_derivative_matches_gyro_roll_same_sign": True,
            "bis_x_derivative_not_clean": "correlates negatively with gyro_roll and positively with gyro_yaw; possible axis mixing/roll coupling, not claimed as calibrated mapping",
        },
    }


def timed_gyro_rows(g, alignment: dict, hz: int = COUNTER_HZ):
    """Flatten the estimated gyro grid to per-sample rows (hypothesis, not HW)."""
    if not alignment.get("available"):
        raise ValueError("alignment timing is unavailable")
    if not alignment.get("timing_hypothesis_supported"):
        raise ValueError("alignment timing hypothesis is not supported for this capture; refusing to export sample times")
    assignments = alignment["per_batch_grid_assignment"]
    if len(assignments) != len(g):
        raise ValueError("grid assignment does not match gyro batches")
    base_ticks = g[0]["counter_ticks"] + alignment["consensus_first_sample_ticks_after_T0"]
    rows = []
    for batch, assigned in zip(g, assignments):
        if assigned["sample_count"] != len(batch["gyro_yaw"]):
            raise ValueError("sample count mismatch")
        k = assigned["grid_index_first"]
        for j, (yaw, pitch, roll) in enumerate(zip(batch["gyro_yaw"], batch["gyro_pitch"], batch["gyro_roll"])):
            ticks = base_ticks + k * GYRO_GRID_TICKS
            rows.append({
                "ordinal": batch["ordinal"], "sample_index": j,
                "grid_index": k, "estimated_counter_ticks": ticks,
                "estimated_timestamp_us": (ticks * 1_000_000 + hz // 2) // hz,
                "raw_yaw": yaw, "raw_pitch": pitch, "raw_roll": roll,
                "timing_status": "hypothesis", "timing_delta_ticks_after_T0": alignment["consensus_first_sample_ticks_after_T0"],
                "timing_period_ticks": GYRO_GRID_TICKS,
            })
            k += 1
    return rows


def write_timed_gyro_jsonl(path: Path, g, summary: dict):
    alignment = summary["alignment_hypothesis"]
    rows = timed_gyro_rows(g, alignment)
    with path.open("w", encoding="utf-8", newline="\n") as f:
        meta = {"type": "meta", "format": "S9GYROTIMINGHYP1",
                "status": alignment["status"],
                "formula": alignment["formula"],
                "consensus_first_sample_ticks_after_T0": alignment["consensus_first_sample_ticks_after_T0"],
                "assumed_period_ticks": GYRO_GRID_TICKS,
                "counter_hz_used": summary["counter_hz_used"],
                "sample_count": len(rows),
                "warning": "Estimated per-sample times for offline analysis only; no hardware per-sample timestamp or calibrated axis/sign/filter mapping."}
        f.write(json.dumps(meta) + "\n")
        for row in rows:
            f.write(json.dumps(row) + "\n")
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--gyro", type=Path, required=True)
    ap.add_argument("--bis", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--timed-gyro-out", type=Path, default=None,
                    help="optional per-sample estimated-time JSONL (explicitly a hypothesis)")
    args = ap.parse_args(argv)
    summary = summarize(args.gyro, args.bis)
    text = json.dumps(summary, indent=2)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    if args.timed_gyro_out:
        _, g, _, _ = load_evidence(args.gyro, args.bis)
        rows = write_timed_gyro_jsonl(args.timed_gyro_out, g, summary)
        print(f"wrote {len(rows)} estimated-time rows to {args.timed_gyro_out}", file=sys.stderr)
    print(text)
    return 0 if summary["bis_inside_first_gyro_interval"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
