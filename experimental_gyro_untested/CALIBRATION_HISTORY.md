# Gyro calibration history (2026-12-21)

> History. The axis and scale results below are what the logger uses; its timing conclusions were replaced later. Current state: [HANDOFF_REMAINING_WORK.md](HANDOFF_REMAINING_WORK.md).

## CALIBRATION RESULT (2026-12-21, end of session) — current state

All three raw channels are now calibrated against video *and* the accelerometer, which is focal-independent. There is **no axis mixing**; the legacy labels are correct, and the provisional **1e-6 deg/s per LSB scale is correct to within a few %**:

| raw array | axis | scale (deg/s per LSB) | sign (positive raw =) | evidence |
|---|---|---|---|---|
| ch0 (`gyro_yaw`) | yaw, camera vertical axis | ≈1.0e-6 (optical 1.05–1.19 at assumed f, see note) | camera pans **right** (image content moves left) | P1037697 R² 0.990, traj r 0.994; P1037699 R² 0.991; gravity-invariant in P1037696/98 |
| ch1 (`gyro_pitch`) | pitch | **1.02e-6** (accel, r 0.89) | camera tilts **up** (content moves down) | P1037699 R² 0.990 |
| ch2 (`gyro_roll`) | roll, optical axis | **1.006e-6** (accel, r 0.992) / 1.057e-6 (optical rotation, r 0.995) | +cv2 in-plane rotation, +accel roll | P1037702 R² 0.993–0.995 |

Note: the optical yaw/pitch gains run ~1.1–1.5× higher than the accel values at the assumed 18 mm (f_px 240 at 480 px). The roll and accel gains don't depend on focal length and agree at ≈1.0, so the excess is the focal assumption (true f_px ≈ 270–290), not the gyro. Accel frame: +Y down at rest, and ch1>0 gives accel pitch<0, so accel +Z probably points backward.

Clip offsets (gyro first sample normalized time + c = clip time): P1037697 c=97.992, P1037699 c=22.3135, P1037701 c=22.9485, P1037702 c=21.2145. Each capture covers only ~5 s.

**GYROFLOW MAPPING, MEASURED (render test, 2026-12-21): identity order, signs `n_n_p` → gx = −ch0, gy = −ch1, gz = +ch2, gain 1.0** (= file `*_sign_n_n_p.gcsv` with orientation `XYZ`, or the raw identity file with orientation `xyZ`). This is a proper rotation, as the physical analysis requires: in the OpenCV camera frame, ω = (ch1, ch0, −ch2) is right-handed, so only 0 or 2 flips are possible. Method: Gyroflow(NiYien) 1.6.3 CLI renders at 960×640 (`-s` auto-sync off, zero-lead GCSV, ~11 s each; outputs deleted, MOVs untouched). cv2 flow on the output over the gyro window (c+0.1 … c+4.9 s); per-frame RMS (deg, px at 480 px):

| candidate | P1037702 rot / dx / dy | P1037699 rot / dx / dy |
|---|---|---|
| original (no stab) | 0.896 / 0.85 / 1.33 | 0.146 / 5.62 / 2.47 |
| p_p_p | 0.682 / 1.94 / 2.05 | 0.140 / 8.75 / 4.42 |
| **n_n_p** | **0.651 / 0.38 / 0.98** | **0.128 / 4.52 / 1.56** |
| n_p_n | 1.151 / 0.47 / 2.09 | 0.176 / 4.46 / 4.42 |
| p_n_n | 1.143 / 1.92 / 1.06 | 0.183 / 8.71 / 1.60 |

Each axis is decided independently: yaw − wins dx, pitch − wins dy, roll + wins rot, consistently on both clips. Residual RMS drops 20–55% vs the original. The remaining motion is mostly the deliberate pans, which Gyroflow's default smoothing follows; the output also has ~1.13× crop zoom. The user's GUI auto-estimate on P1037699 (`p_p_n` file + `xyz` = n_n_p) agrees. The earlier P1037702 GUI estimate `XYz` was wrong (improper). Calibrated preview GCSVs: `previews/sign_candidates/P1037702_sign_n_n_p.gcsv`, `P1037699_sign_n_n_p.gcsv`. Script: scratch `render_signs.py` (not durable; logic is ~60 lines, CLI flags: `-f -t <suffix> -g <gcsv> -s <sync json> -p {"codec":"H.264/AVC","bitrate":20,"output_width":960,"output_height":640,"audio":false,"use_gpu":true}`; output always lands next to the source clip).

**Superseded — Gyroflow sign choice (user visual check in the Gyroflow GUI, P1037702, 2026-12-21):** orientation **`XYz`** on the identity file, i.e. gx=+ch0, gy=+ch1, gz=−ch2 at gain 1.0, the same as `previews/sign_candidates/P1037702_sign_p_p_n.gcsv` with orientation `XYZ`. The eight candidate GCSVs (+meta) for P1037702 (c=21.2145, zero lead to 21.216 s, gyro until 26.22 s) are in `previews/sign_candidates/`. Visual only so far, assuming the user loaded the p_p_p file; not yet quantified or confirmed on P1037699 (pan/tilt). Gyroflow CLI `-p output_folder` was ignored (it wrote a `.tmp` into the clip folder), so render outputs must be cleaned from `the clip folder`.

**Next (superseded by the line above once confirmed):** choose Gyroflow input signs. With identity order (ch0,ch1,ch2) at gain 1.0, there are 8 sign combos. Render P1037702 (roll, c=21.2145) and P1037699 (pan/tilt, c=22.3135) with `calibration_preview.py --candidate id_sign_*` (zero-lead GCSV, auto-sync off) and measure residual motion over the covered window. Expect the earlier "gz positive" finding to map to ch2, not ch0.

**P1037702 (continuous roll, on-command):** evidence `evidence/com4_oncommand_contRoll_accel_P1037702_gyro.jsonl`, `hook_original=true` after disarm; `analysis/P1037702_fit.json`. The continuous-motion protocol (start moving immediately after "go" and keep going ~12 s) solved the reply-latency problem.

## UPDATE 2026-12-21 (later session) — history; superseded by the table above

New durable tools: `optical_flow.py` (ffmpeg→cv2 per-frame `[rot_deg, center_dx, center_dy, scale]`, 480×320) and `calibration_fit.py` (2 ms grid → per-frame integrated raw rates, clip-offset search, free 3×3 regression). `tests/test_calibration_fit.py` added; suite now **97 OK**. Outputs in `analysis/`: `P1037696_affine.npy`, `P1037696_fit.json` (fit is spurious, see below). `calibration_fit.py` reproduces the old P1037695 result (c=7.6725 s, rot←ch0 1.649e-6, R² 0.935).

1. **P1037696's gyro capture does not overlap the recorded footage.** Gyro integrates ch0≈+180° (gain 1.65) / ch1≈−62° / ch2≈−40° and accel shows a ~41° pitch excursion; the video (1-fps contact sheet) stays framed on the same speaker the whole clip, optical cumulative ≤~10° on any axis. Best offset c=2.14 s has R² 0.60/0.25/0.14 and gains ~15× too small: spurious. Most likely the 21M threshold fired on motion **before recording started** (arming then moving the camera into position). Captures need a protocol that guarantees overlap (see next steps).
2. **Gyro↔accel self-consistency (needs no video alignment) says ch0 rotates about body Y = the gravity/vertical axis**, not roll. Accel frame: at rest Y≈−9.8, so accel Y = camera vertical. Gravity-prediction RMS error (deg) placing ch0 alone at gain 1.65:

   | capture | no rotation | ch0→X | ch0→Y | ch0→Z |
   |---|---:|---:|---:|---:|
   | P1037693 | 3.0 | 13.6 | 3.1 | 16.6 |
   | P1037694 | 1.0 | 5.1 | 1.0 | 5.0 |
   | P1037695 | 3.9 | 7.4 | 4.1 | 5.2 |
   | P1037696 | 19.9 | 97.5 | 21.6 | 99.0 |

   Joint free fit across all four (rows body X,Y,Z in accel frame; deg/s per 1e6 LSB; cols ch0..2): X ≈ [−0.02, **−0.96**, −0.02]; Y ≈ [**−1.04**, −1.2, −4.3] (Y weakly observable: rotation about gravity barely moves the accel); Z ≈ [0.04, 0.34, **0.59**] (weak). Fit RMS 2.5/1.1/3.0/4.6°. Jacobian singular values drop to 0.14, so only the X row is solid. **Reading: legacy labels ch0=yaw, ch1=pitch, ch2=roll at ≈1e-6 deg/s/LSB are probably right**, consistent with P1037692 (long pan: ch0 trajectory r≈0.998, scale 0.987 at gain 1.0).
3. **The P1037695 "ch0 = roll, gain 1.64" result is now suspect.** In its capture the accel roll angle stays 2.1–3.4° while ch0 integrates −6.7°. Video roll is +26° from ~2.3 s to ~7 s, then back to ~4° by 8.0 s, then a ~9° tilt at 8.4–9.0 s. At c=7.672 the camera should still be rolled ~10–14° at capture start; the accel says level. The R² 0.93 came from one burst under a free offset search, which is easy to overfit. The accel tilt also never matches the video rolls in P1037693/94/95 (accel roll std 0.2–1.1° vs video ~8–11°). Treat the §2 P1037695 calibration and the §4 "gz positive" render result as unconfirmed.
4. A diagonal-model offset scan (dx←ch0, dy←ch1, rot←ch2) on P1037693/94/95 finds no clean alignment either (best P1037695 c=8.67: dx R² 0.90 but gains ~0.25). Video↔gyro overlap is therefore uncertain for every accel-era roll clip.

**Overlap capture (armed during recording, 2026-12-21 ~22:10):** `evidence/com4_overlap_pan_accel_P1037697_gyro.jsonl` (counts 500/501/500/501/500, lanes A/B). Disarmed and restored (`hook_original=true`). The window holds only a pan: ch0 +24° (0–0.7 s), held, back to −4° (2.8–3.8 s); ch1/ch2 within ±3.7° drift; accel level throughout (±2°). Gravity unchanged under a 24° ch0 swing supports ch0 = yaw. No tilt or roll in the window. Clip: `P1037697.MOV`.

**P1037697 result (first capture with verified video overlap):** 114.6 s clip, still until ~96 s; flow shows pan 96–98.5 s, pan 101–104 s, tilt 104.5–106.5 s, roll 108–110.5 s. Outputs `analysis/P1037697_affine.npy`, `analysis/P1037697_fit.json`. The probe triggered on the return leg of pan 1: **c = 97.992 s** (dx~ch0 correlation −0.995, same peak from the free 3×3 fit). The gyro covers clip 98.0–103.0 s (pan 1 return, hold, pan 2), not the tilt or roll. Single-channel fits (deg/s per 1e6 LSB, f_px 240 at 18 mm assumed):
- **yaw (dx) ~ ch0: R² 0.990, gain −1.19**; cumulative trajectory r = −0.994, scale −1.08. First leg −24.7° optical vs +23.5° ch0 (ratio 1.05). The second leg reads larger optically (+38.7 vs −28.4); suspect parallax or blur. **ch0 = yaw confirmed, gain ≈1.0–1.2, positive ch0 = image content moves left (camera pans right).**
- **pitch (dy) ~ ch1: R² 0.855, gain +1.48**, but only ~4° of motion in the window (ch2 cross-fit R² 0.46 is drift/collinearity). ch1 = pitch is likely, but the gain is weakly determined.
- **roll ~ ch2: R² 0.31** on only ~2° of roll; inconclusive.
Together with the gravity fit, this supports the legacy labels (ch0 yaw, ch1 pitch, ch2 roll) at ≈1e-6 deg/s/LSB. Next: a roll and tilt capture triggered by the roll itself (arm while still, roll first), then Gyroflow sign selection by render.

**P1037698 (roll-first attempt), no overlap:** `evidence/com4_overlap_rollTilt_accel_P1037698_gyro.jsonl`, disarmed and restored (`hook_original=true`). The video (14.5 s) shows a +21° roll 3.4–4.1 s held until 6.8 s then back by 7.5 s, and a ~21° tilt at 9.7–12.3 s. The gyro shows instead ch0 −105° over 1.5 s, a +12° correction, then flat, with ch1/ch2 flat and accel level. The offset search (`analysis/P1037698_fit.json`, c=6.57) is spurious (R² 0.61/0.18/0.03, ch2 gain −19.5). Most likely the probe fired on the ~95° turn toward the scene after arming, before recording. It is one more gravity-consistent ch0 = yaw sample. **Protocol fix:** aim the camera, start recording and hold still, *then* arm (as with P1037697), then roll. Alternatively, add a manual-trigger mode to the probe.

**On-command capture mode (built, offline-tested, not yet used on camera):** no ARM code change; the embedded probe bytes are identical. `arm --on-command` installs the hook with state `count=0,status=2`: the handler skips, so motion never triggers. `trigger` checks that the hook and code are armed and the state is exactly idle, then stores `count=0,status=1`; the handler then captures the next five batches (~5 s from the next handler call, ≤~1 s latency) and freezes. `status` now reports `state_mode` (`waiting_for_motion` / `idle_on_command` / `capturing` / `frozen`). Workflow: `arm --on-command` (any time) → aim and start recording → hold still ~1 s → `trigger` → move → stop → `disarm` → verify `hook_original=true` → `dump`. Tests: host fake-console arm/trigger/refusal, plus emulator tests (idle ignores 100M motion; trigger captures rest batches B,A,B,A,B then freezes). Suite **110 OK**.

**P1037699, first on-command capture (works on hardware):** the idle state held (trigger's idle check passed), and the trigger readback already showed 1 slot captured. Evidence `evidence/com4_oncommand_rollTilt_accel_P1037699_gyro.jsonl`; disarmed, `hook_original=true`. Clip ~44 s: pans ~20.5–29.5 s, a tilt at ~25 s, roll 31.8–34 s, tilt 35.5–38 s. **c = 22.3135 s**, so the window covers 22.3–27.3 s (pans and the 25 s tilt; the roll was missed). Free 3×3 fit (`analysis/P1037699_fit.json`, deg/s per 1e6 LSB at f_px 240): dx row [−1.14, 0.02, −0.11] **R² 0.991**; dy row [0.02, **+1.22**, −0.03] **R² 0.990**; rot row [0.03, 0.13, 0.53] R² 0.34 (only ~4° of roll). **The diagonal structure is confirmed: ch0 = yaw, ch1 = pitch.** Positive ch0 → image content moves left (camera pans right); positive ch1 → content moves down (camera tilts up). Accel check, which is focal-independent: accel pitch = **−1.02** × ch1 angle at gain 1 (r −0.89, n 39). The absolute ch1 scale is therefore ≈1.0e-6 deg/s/LSB, and the common ~1.2× optical excess points to f_px ≈ 290 (≈21–22 mm, or a crop), not the gyro. Note that ch1>0 gives accel pitch<0 while the image tilts up, so the accel +Z is probably toward the back of the camera. **Remaining:** ch2 = roll gain and sign (roll gain is focal-independent, which would also confirm scale), then Gyroflow sign selection by render. Use on-command and roll *immediately* after the trigger.

**P1037701 (roll-only, on-command), roll missed:** evidence `evidence/com4_oncommand_roll_accel_P1037701_gyro.jsonl`, `hook_original=true`. c = 22.9485 s, window 22.95–27.95 s. The video roll (+14°) is at 28.1–31.0 s, just after the window: the operator waited for the assistant's reply, which lags the actual trigger by several seconds. The window's small pan again fits diagonally (dx~ch0 −1.36 R² 0.98, dy~ch1 +1.08 R² 0.93; `analysis/P1037701_fit.json`). **Protocol fix:** after saying "go", repeat roll left/hold/right/hold continuously for ~12 s so any 5 s window contains roll; alternatively add a delayed or longer capture.

**Revised next steps:** (a) new capture with guaranteed overlap: start recording first, hold still 2 s, *then* `arm`, hold still 1 s, then do a deliberate held sequence of pan → tilt → roll within ~4 s (all inside the 5 s ring), each held ≥0.5 s so the accel sees tilt/roll; confirm accel tilt matches video before trusting any gyro fit. (b) Re-run `optical_flow.py` + `calibration_fit.py` on it; expect a diagonal matrix if 2. holds. (c) Only then pick Gyroflow signs (8 sign combos of the identity permutation) and render with zero-lead GCSV.

Updated: 2026-12-21 (America/Los_Angeles), immediately after extracting `P1037696.MOV`.

## 0. One-paragraph status

The extended, RAM-only full-batch probe now captures timestamped gyro plus accelerometer samples and has been restored to the camera's original instructions. The newest clip, `P1037696.MOV` (regular mixed-axis handheld motion), is extracted to `evidence/com4_handheld_mixed_accel_P1037696_gyro.jsonl`. It is rich (all three gyro channels move by tens of millions of raw units and gravity changes strongly) but **has not yet been analyzed against optical flow**. Earlier controlled clips establish raw channel 0 as a positive roll-rate signal with gain about `1.64e-6 deg/s per LSB`, and empirically put it on Gyroflow input `gz`. The input-axis/sign/gain mapping and mixing of raw channels 1 and 2 remain unresolved. No final calibrated preview is validated yet.

All work is under `experimental_gyro_untested/` and is untracked. Do not touch pre-existing unrelated working-tree changes (`README.md`, `tools/README.md`, `experimental_fullheight_untested/`, `tools/mlmode_s9_fullheight_exp.py`). Shell cwd may be `latent-venus`; always use workdir `lumix-s9-mod` or absolute paths.

## 1. Latest extraction — `P1037696`

- Video: `P1037696.MOV`; 464,861,427 bytes; 19.019 s; 570 frames; 5952×3968 HEVC; 30000/1001 fps; 18 mm, f/4.5, 1/60 s, ISO 4000.
- Evidence: `evidence/com4_handheld_mixed_accel_P1037696_gyro.jsonl` (78,659 bytes, header + five slots).
- Probe state at extraction: `state_count=5`, `state_latch=2`, frozen, all five slots downloaded. `disarm` returned `restored=true`; subsequent status showed `hook_original=true`, `hook_armed=false`. Probe still holds old ring data while disarmed; do not interpret `state_count=5` as an active capture.
- Slot counts/lanes: `501 A`, `500 B`, `501 A`, `500 B`, `501 A`.
- `counter_ticks`: `8925557682`, `8949579824`, `8973594304`, `8997622778`, `9021653928` (≈1.0009 s between handler calls; provisional 24 MHz).
- Every slot has eight `accel_samples` triplets `[X,Y,Z]` in raw signed int32 units (≈1e-6 m/s²).
- Max absolute raw gyro by slot (units before provisional scaling):
  - slot 0: array0 119.07M, array1 42.26M, array2 46.42M
  - slot 1: 69.23M, 52.75M, 50.16M
  - slot 2: 77.32M, 87.34M, 34.87M
  - slot 3: 52.42M, 52.77M, 35.28M
  - slot 4: 35.44M, 50.20M, 18.27M
- Gravity actually moves in this capture: accel Z ranges up to ≈+6.05 m/s² and Y changes from ≈−9.8 toward−6.8; accel X spans about−1.2..+2.3. Norms vary 7.9–11.3 because hand acceleration contributes. This is much more useful for orientation than P1037693–95.
- Not yet done: low-res decode, optical flow, clip-time alignment, multivariate fit, Gyroflow render.

JSONL schema: first line `{"type":"meta",...}`; remaining lines are decoded slots. Fields include `ordinal`, `lane`, `batch_count`, `gyro_yaw`, `gyro_pitch`, `gyro_roll` (lists of signed int32), `accel_samples` (8 triplets), `counter_ticks`, `bis_*` (often zero/stale with IBIS off), and `normalized_bis`. **Treat the names yaw/pitch/roll as legacy labels only; they are not trusted physical axes.**

## 2. Established calibration facts

### Raw channel 0, controlled roll `P1037695.MOV`

- Video facts: 14.014 s, 18 mm; optical flow shows a roll burst around clip≈1.7–3.1 s and another negative roll around≈7.0–8.1 s. Probe triggered on the second one.
- Evidence: `evidence/com4_cal_roll_ibisoff_accel_P1037695_gyro.jsonl`.
- Alignment: raw preview time 0 maps to clip **7.672 s** (search range 7.0–8.2 s; Pearson r of array0 versus optical rotation rate peaks **0.9628** there).
- Multivariate regression of per-frame optical `[rotation_deg, dx_px, dy_px]` on all three raw channels (units: raw/1e6, intercept included, n=150 frames in raw window):
  - rotation **R²=0.937**; R² for dx=0.087, dy=0.102.
  - rotation coefficients per 1e6 raw units: array0 **+0.0547 deg/frame**, array1 −0.0072, array2 −0.0131.
  - At 29.97 fps, +0.0547 deg/frame / 1e6 raw = **1.639e-6 deg/s per LSB**. Provisional gain **1.64** relative to assumed 1e-6.
  - Sign: positive array0 → positive optical in-plane rotation.
- Interpretation: array0 is a roll angular-rate signal; it is **not** pure yaw as first guessed. Arrays 1/2 contribute little to roll.

### Earlier clips

- `P1037692.MOV`: 9.5095 s, 285 frames, 20 mm. Horizontal pan. Integrating array0 minus baseline 0.984M × 1e-6 deg/s gave −23.53°; predicted pinhole pixel shift at f_px≈266.67 = −109.5px vs measured cumulative dx −104.9px, trajectory correlation ≈0.998 and fitted actual/pred scale ≈0.987. So array0 also strongly responds to horizontal/yaw-like motion. This apparent cross-axis response is why a simple label permutation was not enough. Clip-offset estimate c≈2.7–2.77 s.
- `P1037688.MOV`: intended tilt, 13.51 s. Optical flow pure vertical translation but array0 again dominated (range −16M..+52.5M); raw mapping remained puzzling.
- `P1037690.MOV`: intended roll, 13.013 s; array0 also dominated strongly. IBIS was requested Off for controls; not independently re-verified from metadata.

## 3. Probe implementation (all RAM-only, reversible)

Main file: `experimental_gyro_untested/full_batch_probe.py`.

- FW0210 layout: full bootstrap `0x11E5B6000`; probe `0x11E5B6800`; state `0x11E5B7F00`; ring `0x11E5B8000..0x11E5BFCFF` = five slots × 0x1900.
- Each slot header +0x00..0x3F includes context pointer, count, flags, BIS values, ordinal, 64-bit `cntvct_el0` timestamp at +0x38. Gyro arrays at +0x40/+0x860/+0x1080, fixed stride 0x820, up to520 signed int32.
- **Accelerometer extension:** eight triplets sampled at gyro indices 0,64,...,448 are copied into spare bytes +0x18A0..0x18FF (interleaved X,Y,Z). Sources are context `x0+0x1C24`, `+0x2584`, `+0x2EE4`. Decoder returns empty `accel_samples` for count<449/legacy zero data. Probe now 692 bytes ending `0x11E5B6AB4`.
- Threshold was raised to **0x1400000 = 20,971,520 raw abs** and this was verified in the embedded bytes for **all three axis loops**. Earlier mistakes: only yaw loop was first changed, and a startup/pitch-handling spike of ~11.4M false-triggered captures. 21M threshold worked on P1037695 and P1037696. Startup/settle spikes can still trigger; if no capture despite obvious motion, inspect threshold/capture state.
- Combined-probe layout was relocated for the larger full probe: `combined_probe.py` rate code `0x11E5B6AE0..0x11E5B6BB4`, state `0x11E5B6BC0`, ring `0x11E5B6CC0..0x11E5B78C0`, target branch word `0xF94264281485E5BC`. Combined probe was tested in emulator but is not what produced latest evidence.
- Status/arm/dump:
  - `python -B -X utf8 -m experimental_gyro_untested.full_batch_probe --port COM4 status`
  - `... --port COM4 arm` / `disarm`
  - `... --port COM4 dump --out <jsonl>` (slow-ish qword reads but acceptable).
- Temp venv with keystone/capstone/unicorn/telemetry-parser/numpy/scipy/cv2: `%TEMP%\lv-s9-cv-venv\Scripts\python.exe`. Use `-B` and preferably `PYTHONDONTWRITEBYTECODE=1`. **Important:** same-size/same-mtime edits to embedded hex code can leave stale `__pycache__`; tests caught stale old threshold. Delete `experimental_gyro_untested/__pycache__/full_batch_probe*.pyc` after regenerating embedded code.
- Full suite command: `<venv python> -B -X utf8 -m unittest discover -s experimental_gyro_untested/tests -t .` → **95 tests OK**.
- Camera: DC-S9 FW0210 COM4. COM3/5 unrelated. No Flash/SD/EEPROM writes. Hooks restored now; if re-arming is desired, status first then `arm`, dump after capture, `disarm`, verify `hook_original=true`.

## 4. Gyroflow / preview facts and pitfalls

- Gyroflow executable: `%LOCALAPPDATA%\Programs\Gyroflow(NiYien)\Gyroflow.exe`; command-line renders used 960×640 output (took several seconds for 9–14 s clips). Logs under `%LOCALAPPDATA%\NiYien\GyroflowNiYien\logs`.
- Original uncalibrated preview: `previews/com4_recording_shadow_PREVIEW.gcsv` (+`.s9gyro`, `.meta.json`). Do not call it corrected. It is the first preview that looked worse.
- Exporter `calibration_preview.py` accepts `--evidence --out --clip-name --clip-offset-s --candidate --meta-out --gain`. Candidates include identity/permutations/sign variants and single-channel `only0_to_{x,y,z}_{p,n}`. `--gain` multiplies the provisional 1e-6 deg/s/LSB scale in rawlog/gcsv.
- **Critical timestamp behavior:** Gyroflow normalizes a GCSV's first timestamp to zero. Merely shifting all GCSV timestamps by c loses the offset. Exporter now prepends zero-gyro samples at500Hz from t=0 and starts real samples at `round((c+delta/HZ)/2000)*2000µs`; metadata records `lead_zero_samples`, `real_gyro_start_timestamp_us`, `real_gyro_start_ideal_us`, hashes. On P1037695 c=7.672 it gives zero lead then real start around7.672 s. Without lead zeros all early render comparisons were confounded.
- CLI auto-sync: by default it attempted low-confidence offsets (~169ms/924ms on P1037692). For controlled tests pass `-s '{"auto_sync_points":false,"search_size":10,"initial_offset":0,"max_sync_points":0}'` (the shell quoting used was escaped-double JSON for PowerShell). `search_size` is in seconds internally despite some old docs; invalid small values produce `sync_params_invalid`. `initial_offset` did not visibly change exported orientation in our metadata tests; lead-in zeros are the reliable fix.
- CLI may write default outputs into the source clip folder. Use `-t <suffix>` and explicit low-res `-p` JSON. Temporary render outputs were removed; originals intact. Rendering H.264/AVC at 960×640 roughly 70–106MB per clip. Check and remove generated `P103*_*.mp4` only; never delete original MOVs.
- `--export-metadata "3:<json>"` gives per-frame `org_euler`, `stab_euler`, `stab_quat`, `fov_scale`; type2 gives parsed `raw_imu`. Useful to verify whether gyro is integrated at right time; without `-s` auto-sync may shift data.

### Roll-only render result (P1037695, gain1.64, c7.672, zero lead)

Measured with same cv2 LK/affine flow on 960×640 render reduced to480×320, window original frames223..245 (optimistic in-sample; only active second-roll portion covered):

| mapping | signed rot sum | rot meanabs | rot RMS | trans RMS |
|---|---:|---:|---:|---:|
| original | −17.15° | 0.784 | 1.011 | 1.162 |
| array0→gx positive | −17.08° | 0.781 | 1.007 | 3.478 |
| array0→gy positive | −16.93° | 0.775 | 0.998 | 3.041 |
| **array0→gz positive** | **−13.50°** | **0.613** | **0.857** | **1.291** |

So `gz` positive is the best Gyroflow placement for the roll signal, reducing rotation terms ~15–22% but worsening translation RMS ~11%. This is **not yet a validated overall preview**. The `gz` GCSV is `previews/P1037695_roll_z_CANDIDATE.gcsv` (no separate meta file was generated for z; header note says candidate only0_to_z_p, provisional raw axes/signs and scale). `P1037695_roll_axis_gain1p64_CANDIDATE.gcsv` is the gx variant with metadata, not best. `P1037692_aligned_yawonly_xpositive_CANDIDATE.gcsv` was a gx candidate that user visually said “looks good” but motion was gentle; do not treat anecdote as validation.
- Gyroflow source facts fetched online: `imu_transforms.rs orient()` maps first orientation char to gx, second gy, third gz; lowercase negates. `imu_integration/mod.rs` passes `[-g[1], g[0], g[2]]` to filter; exact physical axis naming inside Gyroflow is not fully documented here. Empirical render is stronger evidence than guessing axis names.
- all 48 permutations/signs were rendered under the earlier mis-timed export; those results are invalid/confounded and should not be cited as ruling out mappings. After timing fix only single-channel diagnostics and a few gx/gz probes were run.

## 5. Immediate next work (recommended order)

1. **Decode P1037696 optical flow.** Use `ffmpeg -i P1037696.MOV -an -vf scale=480:320:flags=area,format=gray -f rawvideo -pix_fmt gray <temp raw>` then cv2 goodFeaturesToTrack + LK forward/backward + `estimateAffinePartial2D` per adjacent frame. Save `%TEMP%\p1037696_affine.npy`, columns `[rotation_deg, center_dx_px, center_dy_px, scale]`. Earlier files `p1037692_affine.npy..p1037695_affine.npy` may remain in `%TEMP%` only; don't rely on temp for final evidence. Existing analysis inline, no dedicated durable flow script yet.
2. **Build sample grid and clip offset.** For counts [501,500,501,500,501], use `preview_export.choose_preview_delta`/`count_feasible_phases` (500Hz nominal; 24MHz counter provisional). Then search integer-tick phase feasible with counts; interpolate raw channels at frame centers. Search clip-minus-gyro offset c over clip duration maximizing correlation/regression. Validate c by integrating candidate channels to angles/pixel shifts, not just peak r. P1037696 trigger likely first strong motion after recording start; actual offset unknown. Lanes alternate A/B. Minor ~1ms gaps between handler batches may matter at high precision.
3. **Analyze accel orientation.** P1037696 accel spans meaningful directions. Raw accel likely includes hand translation/dynamics; gravity direction at rest gives reference. Compare normalized accel directions over time with integrated gyro candidates/camera orientation; solve mapping signs. Could use quaternion integration / optimization of predicted gravity versus observed (allow linear acceleration). P1037695 accel had little orientation change because roll was brief/not held; P1037696 is more promising.
4. **Fit full mixing matrix.** Regress optical angular-velocity proxies (`rot_dot`, pitch/yaw from dx/dy with f_px; 480px preview focal px = 480*focal_mm/36mm → 240px at18mm) against raw channels over the covered window. Include intercept/bias per slot and perhaps lags. Rich mixed handheld excitation should break raw0 dominance. Check whether channels1/2 are orthogonal gyros, linear mixtures, or scalar-like. Compare per-axis R², residual, condition number, physical sign conventions. Use P1037695/P1037692 as constrained checks; avoid overfitting one short window.
5. **Choose Gyroflow mapping/gains.** Likely array0→gz positive is roll. Determine which raw channels →gx/gy and signs/gains. Generate GCSV with zero lead and aligned c using `calibration_preview.py --gain`. Render with Gyroflow CLI and measure original vs render over captured window and full clip. Accept if rotation and translation/roughness improve, not rotation alone; prior gz gain1.64 worsened translation ~11%, so tune gains/smoothing or check axis mixing.
6. **Produce final deliverables only after validation:** clear calibrated preview filename (not old shadow), metadata with mapping, sign, per-axis gains, c, coverage interval, test metrics and limitations. Update `README.md`, `ON_CAMERA_TEST_LOG.md` (currently detailed log through P1037694/round notes; latest P1037695/96 details may be only in chat/this doc) and tests. Report honestly that gyro covers only first~5s after trigger, not full19s, unless longer logger is built.

## 6. Useful files

- `full_batch_probe.py`: extended gyro+accel probe, dump/arm/status; embedded code regenerated via `assemble_probe_source()` with temp venv keystone.
- `calibration_preview.py`: aligned preview exporter; all sign/permutation candidates plus `--gain`.
- `preview_export.py`: flattening, feasible phase, old uncalibrated preview exporter.
- `combined_analysis.py`, `highrate_bis_probe.py`, `combined_probe.py`: earlier BIS/combined work; tests rely on relocated layout; BIS was often zero during IBIS-off calibration.
- `tests/`: 95 tests. Run in temp venv with `-B`.
- Evidence latest: `evidence/com4_handheld_mixed_accel_P1037696_gyro.jsonl`; roll controls `...P1037695_gyro.jsonl`, earlier `...P1037694`, `...P1037693`; original calibrated gyros named `com4_cal_*`.
- Previews: old uncalibrated shadow preview; aligned candidates listed above. No final calibrated preview yet.

## 7. What not to repeat

- Don't guess axis mapping from legacy labels or raw magnitude envelopes alone; roll array0 also responds to yaw-like motion.
- Don't render without checking GCSV timestamps survive normalization; zero lead-in required.
- Don't let Gyroflow auto-sync silently choose offsets when testing calibration.
- Don't treat mean displacement alone as quality: smoothing changes path; compare rotation, translation, roughness, and active-window metrics plus visual plausibility.
- Don't raise probe threshold only in first axis loop; all three embedded constants must match.
- Don't ask for more motion until P1037696 is analyzed; it is already rich.
- No commits/persistent camera writes.
