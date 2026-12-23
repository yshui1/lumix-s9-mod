# Full-height 4:3 / 6:5 prototype — 4:3 recorded at 23.98p, the rest **not camera-tested**

This folder accompanies `tools/mlmode_s9_fullheight_exp.py`. It is an
experimental attempt to record **full-frame-height** crops at approximately 4:3
or 6:5 without falling back to the stock APS-C 3328×2496 4:3 mode.

Only 4:3 at 23.98p has recorded on a camera (see below). None of it is in the web activator,
`mlmood.py`, or `data/verified_modes_manifest.json`.

## Candidate modes

| Mode | Output | Ratio | 2-column TILE split | Live-View ratio |
| --- | --- | --- | --- | --- |
| `cs6k_full_43` | 5280×3968 | 1.33065:1 (~4:3, 0.20% narrow) | 2688 + 2592 (84 + 81 × 32 px) | 165:124 → 1440×1080 |
| `cs6k_full_65` | 4768×3968 | 1.20161:1 (~6:5, 0.13% wide) | 2400 + 2368 (75 + 74 × 32 px) | 149:124 → 1296×1080 |

Both keep the full 3968-row height of the stock 6K 3:2 Open Gate. 3968 is not
divisible by 3 or 5, so exact 4:3 / 6:5 needs a non-integer width. The widths
above are 32-pixel aligned candidates chosen for the existing 2-column CTU
layout, not claimed exact ratios. (Exact 4:3 or 6:5 would need e.g. 5280×3960
or 4752×3960, losing 8 rows; that variant is not implemented.)

## Camera results

- **2026-12-23, `cs6k_full_43`, first split 2624 + 2656, 23.98p, no Live View
  hooks:** recorded, stopped and played back. `P1037824.MOV` is HEVC Main 10
  5280×3968, 120 frames, no decode errors. **Defect:** 8 wrong columns at
  x=2624–2631, and everything to the right is 8 px late. A stock 6K clip has no
  such seam.
- The left tile is now a multiple of 96 (2688 and 2400). The packing explanation
  in the code is a hypothesis.
- **2026-12-23, `cs6k_full_43`, split 2688 + 2592, 23.98p, no Live View hooks:
  works.** `P1037825.MOV` is HEVC Main 10 5280×3968, 276 frames (11.5 s), about
  192 Mbps, no decode errors, no strip or shift at x=2624 or x=2688 in 7 sampled
  frames. The viewfinder stays 3:2.
- Not tested yet: 24/25/29.97p, longer clips, `cs6k_full_65`, `--with-lv`, and
  running together with the gyro logger (both use `0x11E5B6000`; the installer
  does not check for the logger, so clear it with a battery pull first).

## What the prototype changes

It follows the verified `cs6k_25p` donor path in `tools/mlmode_s9.py`:

1. **ISP crop** at `ISP_CROP_BLK6_3_2_VA` (`0x11E3D7A38`) becomes `W×3968`.
2. **P06 geometry immediates**:
   - `0x11C7844F0` and `0x11CA8E04C`: width → candidate width.
   - `0x11C7844F8` and `0x11CA8E054`: height → 3968 (already stock; written so
     both paths stay explicitly consistent).
   - `0x11CA8E05C` / `0x11CA8E064`: Live-View geometry → 1440×1080 or
     1296×1080.
   - The two **width** addresses are inferred direct siblings of the two
     height addresses already proven by `cs6k_25p`. No verified mode has
     exercised them yet. Preflight expects the stock `mov w0,#5952` encoding
     there and aborts on mismatch before writing.
3. **HEVC descriptors**: all four stock 6K Open Gate descriptors
   (23.98/24/25/29.97p) get the new width, height, slice and macroblock fields.
4. **HEVC TILE**: `TILE_6KOG_2T_4R` widths and width-array change. The
   column-count array is written to scratch RAM at `SCR_4K_COLS_VA`; the row
   partition remains the stock 6K 3968-row pointer `0x11D62ECA8`.
5. **Optional Live View hooks** (`--with-lv` only): remap the 3:2 Open Gate
   aspect through the same `disp_letterbox_wrapper` path used by `cs6k_25p`.
   Default is **off**, matching the project's recommendation for new geometry
   experiments. The preview may therefore not show the final crop until post.

Sensor LUT slots, readout timing, 4:2:2 tables and P09/VCL switches are not
changed. The hypothesis is that the 6K branch takes width/height from the P06
geometry and descriptors, as `cs6k_25p` does for height. That is unproven for a
width-only change and may fail (see next section).

## Reality checks before claiming success

- `python -X utf8 tools/mlmode_s9_fullheight_exp.py selftest` needs the P06 and
  P09 partition images (see `firmware/README.md`). It should pass the stock
  qword preflight on all writes.
- If it fails at `0x11C7844F0` or `0x11CA8E04C` with a stock mismatch, **stop**:
  the inferred width instruction/register is wrong for this firmware. Do not
  bypass the check. Re-derive those sites from P06 disassembly and update the
  constants.
- Even a passing offline selftest does not prove encoder/VCL acceptance. A
  wrong geometry can freeze the viewfinder, lock recording at start/stop, or
  reset the camera. All changes are RAM-only: remove the battery for ~5 s to
  return to stock.
- `--with-lv` was historically capable of triggering USB-CDC re-enumeration
  when hot-written. Test only after a successful no-LV recording.

## Commands

Run these from the repo root. `P06_PATH` / `P09_PATH` may point to the vendor
partition images; `firmware/` is the default lookup directory.

```powershell
# Offline only:
python -X utf8 tools/mlmode_s9_fullheight_exp.py list
python -X utf8 experimental_fullheight_untested/test_fullheight_modes.py -v
python -X utf8 tools/mlmode_s9_fullheight_exp.py selftest

# Inspect the compiled qword plan (still offline; requires P06/P09):
python -X utf8 tools/mlmode_s9_fullheight_exp.py install cs6k_full_43 --dry-run

# Deliberate on-camera experiment, Live View hooks OFF by default:
python -X utf8 tools/mlmode_s9_fullheight_exp.py install cs6k_full_43 --force --port COM3
# Select in camera: MOV · 6K (5952x3968) 25p / 24p / 29.97p · HEVC 4:2:0 10-bit
# Switch away and back once, then record a short clip.

# Inspect / restore:
python -X utf8 tools/mlmode_s9_fullheight_exp.py status cs6k_full_43 --port COM3
python -X utf8 tools/mlmode_s9_fullheight_exp.py restore cs6k_full_43 --port COM3

# Only after the no-LV test works, try Live View hooks:
python -X utf8 tools/mlmode_s9_fullheight_exp.py install cs6k_full_43 --with-lv --force --port COM3
python -X utf8 tools/mlmode_s9_fullheight_exp.py restore cs6k_full_43 --with-lv --port COM3
```

Install/restore only one mode at a time and restore before switching candidates.
`--no-lv` exists on the main engine for historical reasons; this experimental
script uses the inverse, `--with-lv` (off by default).

## Acceptance criteria for a real PASS

1. Offline `selftest` passes and the camera writes/reads back the plan.
2. Viewfinder/recording starts; a 3–5 s clip records and stops normally.
3. `ffprobe` reports the intended width × **3968**, 10-bit HEVC 4:2:0, expected
   frame rate.
4. Playback is normal and there is no unexpected crop, stretch, green frame or
   rolling restart. Only then update `data/verified_modes_manifest.json`, add an
   evidence folder under `已过实拍/`, and consider exposing it in the web UI.

## Files

- `tools/mlmode_s9_fullheight_exp.py` — mode builders + experimental CLI.
- `experimental_fullheight_untested/test_fullheight_modes.py` — offline unit
  tests using a synthetic stock image built from `data/_mode_qwords.pkl`.
