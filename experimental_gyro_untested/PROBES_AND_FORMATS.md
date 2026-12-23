# Earlier probes, offline converter and S9GYRO formats (history)

> Superseded by the in-camera logger: start with [README.md](README.md). Kept because the logger reuses parts of these modules (hook bootstrap, console access) and because it documents the raw evidence files.

**Status: bounded on-camera prototypes are implemented and motion-tested, including a simultaneous timestamped capture of complete gyro batches and high-rate raw BIS while the stock camera recorded a real clip. This is still NOT a final logger: it is not in the web/CLI activator, has no persistent/deployable camera hook, and writes no SD sidecar.** `camera_probe.py` captures a compact 32-sample gyro window plus raw BIS X/Y/roll integers per handler call. `full_batch_probe.py` latches on motion and records five consecutive **complete** gyro batches plus raw BIS/body state and a 64-bit ARM-counter timestamp per batch, then freezes. `highrate_bis_probe.py` samples raw BIS X/Y/roll on a verified ~500 Hz P06 routine with the same counter and freezes after512 samples. `combined_probe.py` runs both timestamped hooks at once in disjoint RAM, with the compact BIS capture gated on the gyro latch; a captured BIS window falls inside the first gyro-batch interval. A shadow recording test on COM4 captured both streams during a normal SD recording; the user confirmed the clip played normally. An explicitly uncalibrated gyro-only Gyroflow GCSV preview is available at [previews/com4_recording_shadow_PREVIEW.gcsv](previews/com4_recording_shadow_PREVIEW.gcsv); it is for import/inspection only. All probes were validated on a physical DC-S9 FW 0210. The original instructions are restored after every run; no Flash/eMMC/EEPROM is written. These are RAM research buffers, not final sidecars. See [ON_CAMERA_TEST_LOG.md](ON_CAMERA_TEST_LOG.md) and the `evidence/` files. Default signs/units, recording-mode filter delay, and timer calibration still require confirmation.

This directory is the host- and emulator-tested part of a proposed raw motion-data pipeline:

```text
raw gyro (3 axes) + camera-clock tick          raw IBIS X/Y/roll + camera-clock tick
        │                                                     │
        ▼  same 116-byte append core                          ▼
gyro RAM ring, 24-byte records                IBIS RAM ring, 24-byte records
        └──────────────────────┬──────────────────────────────┘
                               ▼  AArch64 v2 finaliser (264 bytes, emulated)
         clip.s9gyro = 160-byte S9GYRO2 header + gyro block + IBIS block
                               │
                    convert.py (implemented and tested)
                     ├──► clip.jsonl → GyroflowProtobuf JSONL: imu[] + ibis[]
                     └──► clip.gcsv  → gyro only; IBIS cannot be represented
```

The PC side works with a raw file in the documented format. The camera side now has on-camera-validated RAM **probes** for compact windows, consecutive complete gyro batches, a timestamped high-rate raw BIS stream, and one simultaneous paired capture. They are deliberately bounded and temporary. A production producer hook, persistent capture across the full recording, exact per-sample alignment with gyro/frames/readout, independent SD writer and frame-drop regression still have to be implemented; see [RESEARCH.md](RESEARCH.md), [ON_CAMERA_TEST_LOG.md](ON_CAMERA_TEST_LOG.md), and [ON_CAMERA_TEST_PLAN.md](ON_CAMERA_TEST_PLAN.md).

## Integrated RAM-only probe — implementation milestone

Commands below target a camera already on the **FW 0210 service console** at `COM4`. They operate only on the validated scratch addresses and known IMU/BIS pointers. Stop and reconnect if COM4 disappears; `disarm` restores only our exact hook pattern, never an unknown instruction.

```powershell
# Read-only verification of firmware, hook state, code bytes and capture count
python -X utf8 -m experimental_gyro_untested.camera_probe --port COM4 status

# Install scratch code and arm the bounded probe (only if the original hook is present)
python -X utf8 -m experimental_gyro_untested.camera_probe --port COM4 arm

# After a short physical motion, restore original code and download the newest completed slots
python -X utf8 -m experimental_gyro_untested.camera_probe --port COM4 disarm
python -X utf8 -m experimental_gyro_untested.camera_probe --port COM4 dump --last 16 `
    --out evidence\com4_integrated_motion.jsonl
```

`arm` guards model/FW and refuses to layer onto an unknown hook. It writes the 32-byte cache-flush bootstrap at `0x11E5B6000`, the 324-byte probe at `0x11E5B8000`, a zero u32 state counter at `0x11E5B8180`, and finally the branch at `0x11CAABE30`; readback is checked. The bootstrap runs I-cache maintenance at `0x11C339188` before entering the probe. `disarm` only restores `0xB0000014A9BB53F3` when the observed hook matches our exact armed qword. `dump` refuses to read a moving ring while the hook is armed.

Each 448-byte slot (64-slot ring at `0x11E5B8200`, inside 40 KiB stock scratch C) contains:

| Slot offset | Meaning |
| ---: | --- |
| `0x000` | 8-byte context pointer A `0x10FF2DB28` or B `0x10FF3886C` |
| `0x008` | u32 producer batch count (observed 500/501; validated range 32..600) |
| `0x00C` | u32 status word from context `+0x8A50` |
| `0x010` | 32 signed int32 yaw samples (raw context `x0+0x04`) |
| `0x090` | 32 signed int32 pitch samples (`x0+0x964`) |
| `0x110` | 32 signed int32 roll samples (`x0+0x12C4`) |
| `0x190` | signed int32 raw BIS X (`S+0x2FC`) |
| `0x194` | signed int32 raw BIS Y (`S+0x300`) |
| `0x198` | signed int32 raw BIS roll (`S+0x304`) |
| `0x19C` | u32 BIS normalizer (`S+0x4FC`, observed 343003) |
| `0x1A0..0x1A8` | raw body X/Y/roll (`S+0x5A8/5AC/5B0`) |
| `0x1AC` | low 32 bits of BIS struct pointer (observed `0x1E009300`) |
| `0x1B0` | marker `0x31495342` (`"BSI1"`), proving the extended slot was written |

The probe verifies the context pointer is A or B, batch count is within range, the live BIS pointer equals the validated structure, and its normalizer is nonzero before publishing a slot. Yaw/pitch/roll arrays and raw BIS are read in the same handler invocation. The BIS X/Y/roll words are separate loads, so true simultaneous sampling of all sensors is not claimed; compare timestamps/sample phases before fusion. Gyro values use ×1e-6 per LSB; the diagnostic-compatible BIS display is `raw_x × (1048576/norm) × 1e-6`, `raw_y × (1048576/norm) × 1e-6`, `raw_roll × 1e-6`. Raw integers are preserved in the JSONL; no final Gyroflow sign/scale choice is made by the probe.

`python -X utf8 -m unittest discover -s experimental_gyro_untested/tests -t . -v` covers the probes’ encoding/decoding, guards, exact assembled bytes (Keystone), and Unicorn ARM64 emulation for both contexts, invalid pointers/counts/normalizer, and ring wraparound. **92 tests passed** in the verification environment. The actual camera runs are logged in ON_CAMERA_TEST_LOG.md; the probes remain temporary RAM experiments, not production features.

## Full-batch trigger probe — next implementation stage

`full_batch_probe.py` adds a self-triggering bounded full-batch recorder. It is the current choice for on-camera collection; re-arming it overwrites the small probe code/ring at `0x11E5B8000`, so use `full_batch_probe status/arm/disarm`.

```powershell
python -X utf8 -m experimental_gyro_untested.full_batch_probe --port COM4 status
python -X utf8 -m experimental_gyro_untested.full_batch_probe --port COM4 arm
# move the camera; capture freezes automatically after five batches
python -X utf8 -m experimental_gyro_untested.full_batch_probe --port COM4 disarm
python -X utf8 -m experimental_gyro_untested.full_batch_probe --port COM4 dump `
    --out evidence\com4_full_batch_motion.jsonl
```

- 552-byte code at `0x11E5B6800`, caller-flush bootstrap at `0x11E5B6000`, state at `0x11E5B7F00`, five 6400-byte slots at `0x11E5B8000..0x11E5BFD00`.
- State qword: low u32 published count, high u32 latch (`0` waiting, `1` latched, `2` frozen).
- Before latching, it scans the incoming batch's first 32 samples in all three axes. Signed raw magnitude above `0x200000` (2,097,152 LSB ≈ 2.097 after ×1e-6) triggers. It then copies the complete batch that triggered plus the next four consecutive calls, regardless of rest, and freezes at five. Unknown contexts, count outside 32..520, wrong BIS pointer/normalizer are rejected. A slot is published only after its BIS metadata is stored.
- Each slot has metadata + up to 520 signed-int32 samples per axis at fixed strides: pointer `+0x00`, count `+0x08`, flags `+0x0C`, raw BIS X/Y/roll `+0x10/+0x14/+0x18`, normalizer `+0x1C`, raw body XYZ `+0x20/+0x24/+0x28`, BIS pointer low32 `+0x2C`, marker `"BSI2"` `+0x30`, ordinal `+0x34`, **`cntvct_el0` timestamp `+0x38`**; data arrays yaw `+0x40`, pitch `+0x860`, roll `+0x1080`, slot size `0x1900`. See the module docstring/constants for exact decoding. The timestamp is taken at handler entry just before copying; it is not a per-sample hardware timestamp.

On-camera result: after rest showed no false trigger, a motion run froze exactly five slots in order **B/500, A/501, B/500, A/501, B/500**. Boundary continuity across every axis proves the arrays are chronological oldest→newest and the five ordinals are consecutive. All five full batches plus BIS state are preserved in [the untimestamped evidence](evidence/com4_full_batch_motion.jsonl).

The timestamp extension was then run again on COM4: [timestamped full-batch evidence](evidence/com4_full_batch_timestamped.jsonl) has order B/501,A/500,B/501,A/500,B/501 and stamps `4049509490 → 4073530970 → 4097556032 → 4121578766 → 4145602950` ticks. They are strictly increasing, with intervals24,021,480 /24,025,062 /24,022,734 /24,024,184 ticks; at provisional24MHz that is **1000.895–1001.044 ms** per call (mean1000.974ms). This agrees with500/501 samples at500Hz and independently supports the timer interpretation. `counter_ticks` is emitted in JSON and covered by roundtrip/emulation tests; the suite was79 tests at that stage.

Timing reconnaissance: a wrapped u32 handler counter sampled from the host advanced from 4→15 in 10.386 s, about **1.06 handler calls/s** (≈0.944 s/call), implying roughly **530 gyro samples/s** across the alternating contexts. A separate read-only fast poll sampled raw BIS at ~3.2 Hz and found every consecutive nonzero triple different during motion, so **BIS updates faster than the handler calls** and one BIS snapshot per gyro batch is incomplete. The next stage is a camera-side high-rate BIS stream and shared timestamp/counter; see the detailed evidence and caveats in ON_CAMERA_TEST_LOG.md.

## High-rate timestamped BIS probe — implementation stage

`highrate_bis_probe.py` implements the first high-rate raw BIS stream. It hooks the stock high-rate P06 routine at `0x11C43D3F0` (observed ~500 calls/s via branch tracing and `cntvct` intervals) and samples the validated BIS structure on each invocation.

```powershell
python -X utf8 -m experimental_gyro_untested.highrate_bis_probe --port COM4 status
python -X utf8 -m experimental_gyro_untested.highrate_bis_probe --port COM4 arm
# brief camera motion; latch starts at first nonzero raw BIS triple and freezes at 512 samples
python -X utf8 -m experimental_gyro_untested.highrate_bis_probe --port COM4 disarm
python -X utf8 -m experimental_gyro_untested.highrate_bis_probe --port COM4 dump `
    --out evidence\com4_highrate_bis.jsonl
```

- 204-byte sampling stub at `0x11E5B8008`, state `0x11E5B8F00`, ring `0x11E5B9000` (512 records ×24 B). Each record is `<QiiiI>`: 64-bit `cntvct_el0` ticks, signed raw BIS X/Y/roll, current normalizer.
- It replaces only the first instruction at `0x11C43D3F0`; the stub records, then executes the original `adrp` and resumes at `0x11C43D3F4`. State latch: waiting→first nonzero raw triple→capture512 consecutive calls→frozen. Idle zeros do not consume slots; wrong BIS pointer skips.
- New code is made visible with the validated one-shot `ic iallu` bootstrap via a temporary original-IMU-handler call; then the IMU hook is restored before hooking P06. `disarm` restores and verifies both original qwords.
- Hardware validation: 512 records, all nonzero and strictly counter-monotonic; every one of 511 consecutive transitions changed the raw triple. Counters span24,527,594 ticks. Target `cntfrq_el0` reads **0** in service mode; provisional calibration24 MHz from the ~500 Hz schedule gives mean interval **1999.97 µs**, min1933.25/max2082.75 µs, duration **1.021983 s**. Raw ticks are preserved for recalibration and `--counter-hz` overrides the analysis frequency. Normalizer was355247 in this capture (earlier343003), so it is recorded per sample and must not be hardcoded.
- Evidence: [first high-rate BIS JSONL](evidence/com4_highrate_bis.jsonl) and [same-boot post-gyro capture](evidence/com4_highrate_bis_after_gyro.jsonl). Tests cover assembly equality, state/sample decode, transition cadence report, latch behavior, full512 freeze/no overwrite, partial dump, pointer guard. **92 tests passed overall.**

This records high-rate BIS alone with camera timer ticks. The high-rate sampling point is a stock500Hz routine, not yet proven to be the final BIS writer; updates could be faster than the sampling rate and 32-bit field reads are not atomic as a group. In one boot, gyro stamps4.049–4.146b preceded a high-rate BIS window at25.061–25.085b on the same monotonic counter (about871s later); an older BIS capture at88.6b was from a prior boot, showing that the counter epoch resets on camera reset. The dedicated simultaneous paired probe is described next.

## Simultaneous paired gyro + high-rate BIS capture

`combined_probe.py` is the fourth RAM prototype. It runs the full timestamped gyro-batch probe and a compact relocated high-rate BIS sampler at the same time. The layouts intentionally do not overlap:

- Full gyro: 552-byte code at `0x11E5B6800..0x11E5B6A28`, state `0x11E5B7F00`, five 6400-byte slots at `0x11E5B8000..0x11E5BFD00`.
- Compact BIS: 212-byte relocated stub at `0x11E5B6A80..0x11E5B6B54`, state `0x11E5B6B80`, ring `0x11E5B6C80..0x11E5B7880` (128 ×24-byte records).
- The shared tiny bootstrap at `0x11E5B6000` flushes I-cache then enters the gyro probe. Both hooks are installed/verified after the flush. `disarm` restores both original instructions.
- The compact BIS stub triggers on a **nonzero full-gyro latch at `0x11E5B7F04`**, not merely its own first nonzero BIS value. That couples the windows: BIS starts within microseconds after the first captured gyro call and records its 128 samples (~0.256 s) well before the next gyro handler call (~1.001 s). It still records each of the128 invocations after latching, including zeros if motion stops.

```powershell
python -X utf8 -m experimental_gyro_untested.combined_probe --port COM4 status
python -X utf8 -m experimental_gyro_untested.combined_probe --port COM4 arm
# motion; both buffers freeze automatically
python -X utf8 -m experimental_gyro_untested.combined_probe --port COM4 disarm
python -X utf8 -m experimental_gyro_untested.combined_probe --port COM4 dump `
  --gyro-out evidence\com4_combined_gyro.jsonl `
  --bis-out evidence\com4_combined_bis.jsonl
python -X utf8 -m experimental_gyro_untested.combined_analysis `
  --gyro evidence\com4_combined_gyro.jsonl --bis evidence\com4_combined_bis.jsonl `
  --out evidence\com4_combined_summary.json
```

On-camera paired run (DC-S9 FW0210 COM4):

- Both hooks were armed simultaneously; rest showed gyro count/latch0 and BIS count/latch0. After motion both froze: gyro state `0000000200000005`, BIS state total_calls42903/latch2/count128. Both original instructions were restored and read back original.
- Gyro handler stamps: `74368158900, 74392183972, 74416206978, 74440231004, 74464255868` ticks, intervals **1001.045, 1000.959, 1001.001, 1001.036 ms** at provisional24MHz. Counts/lanes are A/501, B/500, A/501, B/500, A/501.
- Simultaneous BIS window: `74368164576 .. 74374259872` ticks. Its first sample is **0.2365 ms after the first captured gyro stamp**, its last at **254.2072 ms**, and the next gyro stamp is another **746.8375 ms later**. Thus all128 BIS stamps lie inside the first gyro interval `[T0,T1)`. This is a real same-run temporal overlap, not two sequential captures.
- BIS:128 nonzero samples,127/127 consecutive triples changed, mean interval **1999.769 µs** at24MHz, duration **0.253971 s**. Raw ranges X140542..466186, Y−6589..17783, roll−258915..−202088. Normalizer was **383185** in both streams (consistent shared state).
- At T0, gyro slot BIS snapshot `(466190,17621,−237611)`; first high-rate BIS sample0.2365ms later `(466186,17600,−237682)`, delta `(−4,−21,−71)`. The close values confirm both hooks read the same live BIS state.
- Evidence: [paired gyro](evidence/com4_combined_gyro.jsonl), [paired high-rate BIS](evidence/com4_combined_bis.jsonl), [machine-checked summary](evidence/com4_combined_summary.json). `combined_analysis.py` verifies monotonic ticks, the containment relation, intervals, changed samples, and shared normalizer; it exits3 if the BIS window is not inside the first gyro interval.

This establishes simultaneous timestamped capture. The following offline analysis adds a quantitative per-sample timing hypothesis supported by both sample counts and BIS-derivative phase, but it is still a hypothesis rather than a hardware per-sample stamp. Frame/readout markers, persistent session identity, and the calibrated sidecar writer remain.

## Per-sample timing hypothesis and reproducible alignment analysis

`combined_analysis.py` now includes `alignment_hypothesis` (NumPy) in the machine-checked summary and can emit a provisional per-sample table:

```powershell
python -X utf8 -m experimental_gyro_untested.combined_analysis `
  --gyro evidence\com4_combined_gyro.jsonl --bis evidence\com4_combined_bis.jsonl `
  --out evidence\com4_combined_summary.json `
  --timed-gyro-out evidence\com4_combined_gyro_timing_hypothesis.jsonl
```

Findings on the final paired run:

- **Uniform-grid count model.** Assuming the captured gyro samples lie on one continuous 500 Hz grid with period48,000 ticks =2.000 ms, the following batch at `T1` has500 samples in the1001.0447 ms `T0→T1` interval. A fixed grid then requires its first sample phase `δ` afterT0 to satisfy `δ > 25072 ticks` (**1.044667 ms**) and `δ ≤ 48000 ticks` (2 ms). The next observed counts500/501/500/501 continue to fit the same grid: indices for the five batches are −501..−1, 0..499, 500..1000, 1001..1500, 1501..2001, with **no gap or duplicate** at any boundary.
- **Independent BIS derivative phase.** Differentiating the128 high-rate `(X,Y,roll)` samples across127 intervals and comparing against the following gyro batch: `dBIS_Y/dsample` correlates with gyro **pitch**, Pearson **+0.956** at zero integer lag and **+0.970** after linear detrending; `dBIS_roll/dsample` correlates with gyro **roll**, Pearson **+0.987** at zero integer lag and **+0.940** detrended. Both same-sign. Fractional interpolation peaks at gyro offsets **+0.43 sample** (Y/pitch, corr0.963) and **+0.40 sample** (roll/roll, corr0.990), placing the first gyro sample at **26,316** / **24,876 ticks** afterT0.
- **Consensus phase.** Averaging the two correlation estimates gives **25,596 ticks afterT0 = 1.0665 ms** (inside the count-derived phase interval; the individual roll/roll estimate is only196 ticks≈0.008 ms below the strict lower edge, within the search/interpolation uncertainty). With this phase, all samples of batches1–4 fall inside their preceding handler intervals with margins0.022–1.978 ms, and boundaries remain exactly48,000 ticks apart.
- **Estimated per-sample model.** `estimated_tick = T0 + 25596 + grid_index * 48000`; equivalently `estimated_us = 3,098,674,354 + grid_index*2000 µs`. [The provisional 2,503-row timing table](evidence/com4_combined_gyro_timing_hypothesis.jsonl) records `ordinal`, `sample_index`, `grid_index`, estimated ticks/µs, and raw yaw/pitch/roll. Every row is labeled `"timing_status":"hypothesis"` and the metadata carries a warning. [The summary](evidence/com4_combined_summary.json) records correlations, phase bounds, per-batch grid ranges, residuals, and axis caveats.
- **Axis observations.** BIS Y derivative follows gyro pitch with the same sign; BIS roll derivative follows gyro roll same-sign. BIS X derivative is not a clean single-axis match (it correlates negatively with gyro roll and positively with gyro yaw), consistent with coupling/rotation or a different filter path; no calibrated X mapping is claimed. Correlation is strong evidence of temporal association, not proof of the internal filter transfer function. Scale factors, phase delay beyond this ~sub-sample estimate, and hardware per-sample capture remain uncalibrated.

### Real-recording shadow test: probe survived, timing model changed

On COM4, after a stock baseline clip, the user armed the RAM-only paired probe and recorded another short clip while moving the camera. The user confirmed the shadow clip **recorded and played normally**. The probe did not write to SD. Both hooks survived recording and latched: gyro state count5/latch2, BIS latch2/count128. `disarm` restored both original instructions (readback verified). Evidence: [recording gyro](evidence/com4_recording_shadow_gyro.jsonl), [recording BIS](evidence/com4_recording_shadow_bis.jsonl), [recording summary](evidence/com4_recording_shadow_summary.json).

- Gyro lanes/counts: A/500, B/501, A/501, B/500, A/501. Ticks `115160909436, 115184933870, 115208960316, 115233005710, 115257028002`; intervals **1001.018, 1001.102, 1001.891, 1000.929 ms**, mean1001.235ms. Handler cadence remains ~1Hz, but one interval was about0.9ms longer than the others, showing more scheduling jitter than the non-recording capture.
- BIS window `115160916474..115167011886` ticks: first **0.29325ms after T0**, last254.26875ms, next gyro stamp746.7493ms later; all128 stamps again inside T0..T1. All128 samples nonzero,127 transitions changed, mean interval1999.807µs, duration0.2539755s, norm346992. At T0 gyro slot snapshot `(172448,18948,971272)`; first high-rate sample `(173110,19147,970665)`, delta `(662,199,−607)`.
- **Normalizer is no longer constant across the full capture:** gyro slots were `346992,346992,346992,350535,355044`; BIS window was346992. It matched throughout the overlap but changed in later gyro slots, showing it can vary during recording/use and a single snapshot cannot safely scale a whole multi-sample batch.
- **Timing hypothesis does NOT transfer to recording mode.** Enumerating all integer-tick phases over all four intervals still admits a continuous500Hz grid, but only `δ∈[275,2880]` ticks = **0.0114–0.120ms after T0**, versus1.045–2.0ms in the earlier non-recording run. Derivative correlations are weaker and peak far outside that phase: BIS Y vs pitch peaks at **+6.58 samples** (corr0.904), BIS roll vs roll at **+7.40 samples** (corr0.827), implying ~13–15ms lag relative to an instantaneous gyro sample. Thus the earlier25,596-tick per-sample table is valid only as a hypothesis for that earlier non-recording capture and must **not** be applied to recording evidence. `combined_analysis.py` now enumerates all-count feasible phases, reports `timing_hypothesis_supported:false` for the recording capture, and refuses to emit per-sample timestamps when unsupported. Likely recording-path filter/processing delay or changed association; needs controlled calibration. The false/unsupported summary is the authoritative result.

This is the first real-video coexistence result: stock recording and both RAM hooks worked together without an observed clip problem. It is not yet a calibrated recording-mode gyro→BIS transfer function or a continuous full-clip logger.

### Uncalibrated Gyroflow preview GCSV

The evidence JSONL is not directly accepted by the Gyroflow app. `preview_export.py` adds a deliberately limited offline exporter for the recording-shadow gyro capture:

```powershell
python -X utf8 -m experimental_gyro_untested.preview_export `
  --gyro evidence\com4_recording_shadow_gyro.jsonl `
  --out previews\com4_recording_shadow_PREVIEW.gcsv `
  --raw-out previews\com4_recording_shadow_PREVIEW.s9gyro `
  --meta-out previews\com4_recording_shadow_PREVIEW.meta.json
```

- Flattens all2,503 raw gyro samples onto the continuous2.000ms grid. It uses **only** the count-feasible phase window `[275,2880]` ticks afterT0, selects the midpoint-nearest whole-microsecond-aligned phase **1572 ticks=0.0655ms** for rendering, and deliberately ignores the recording-mode BIS correlation (which was rejected). This chosen phase is not a measurement.
- Uses provisional identity axis mapping `gx←gyro_yaw`, `gy←gyro_pitch`, `gz←gyro_roll`, orientation `XYZ`, and provisional scale `1e-6 deg/s per raw LSB = 1.7453292519943295e-08 rad/s per LSB`. Neither orientation/sign nor absolute scale is bench calibrated.
- Writes gyro-only GCSV v1.3 with relative timestamps0..5,004,000µs in2,000µs steps, plus a roundtrippable `.s9gyro` v1 intermediate and `.meta.json` warning/provenance. It omits IBIS, cannot correct recording-mode delay, and has no frame/readout timing. It is **not** final and must not be used to judge stabilization quality.
- Real `telemetry-parser` accepted the GCSV:2503 normalized gyro samples, orientationXYZ, timestamps0..5004ms, first sample `(26.944629,1.404283,−0.101436) deg/s`; raw roundtrip/header/timing tests added. Suite now **92 tests passed**.
- The supplied shadow clip `P1037686.MOV` was inspected read-only: HEVC5952×3968 at29.97fps,735 frames/24.5245s, PCM audio; full ffmpeg decode clean. [Clip report](evidence/P1037686_clip_analysis.json). Exposed streams are video/audio/`tmcd` timecode only—no gyro telemetry track. Preview timestamps are **not yet shifted to clip time**; a coarse video-motion/gyro-envelope offset estimate was too inconsistent to treat as sync.

## Try the complete offline path

From the repository root, with Python 3.10+:

```powershell
# v2 capture: synthetic gyro + synthetic IBIS (explicitly fake data)
python -X utf8 -m experimental_gyro_untested.demo --out synthetic.s9gyro

# JSONL is the only converter output that retains IBIS.
python -X utf8 -m experimental_gyro_untested.convert synthetic.s9gyro --format jsonl `
    --fps 59.94 --frame-width 3840 --frame-height 2160

# GCSV cannot carry IBIS. It errors by default for v2; dropping IBIS must be explicit.
python -X utf8 -m experimental_gyro_untested.convert synthetic.s9gyro --format gcsv `
    --allow-ibis-drop

# Legacy v1 gyro-only demo and GCSV:
python -X utf8 -m experimental_gyro_untested.demo --out synthetic-v1.s9gyro --gyro-only
python -X utf8 -m experimental_gyro_untested.convert synthetic-v1.s9gyro --format gcsv
```

All synthetic values are fake: gyro scale `0.001 rad/s per LSB`, IBIS shift scale `1.0 nm/LSB`, IBIS roll scale `1e-6 deg/LSB`, zero sign flags, fake motion, fake timestamp origin. Do not treat them as S9 calibration.

For an in-camera raw file, calibrate on the bench and override header values only when needed:

```powershell
python -X utf8 -m experimental_gyro_untested.convert P1000123.s9gyro --format jsonl `
    --fps 59.94 --frame-width 3840 --frame-height 2160 `
    --gyro-scale-rad-s-per-lsb 0.000571909489 --orientation Zxy `
    --ibis-shift-nm-per-lsb 1.0 --ibis-roll-deg-per-lsb 0.000001 --ibis-flags 3
```

The numbers above are **illustrative, not S9 measurements**. The gyro scale is rad/s per raw LSB. IBIS shifts are converted to nanometers using `ibis_shift_nm_per_lsb`; roll is converted to degrees using `ibis_roll_deg_per_lsb`. `--ibis-flags` has three independent sign bits: `1` negates X, `2` negates Y, `4` negates roll. Do not guess them; verify direction against bench motion.

### Converter options

| Option | Applies to | Meaning |
| --- | --- | --- |
| `-o/--output PATH` | both | Output path; default changes `.s9gyro` to `.gcsv` or `.jsonl` |
| `--gyro-scale-rad-s-per-lsb F` | both | Override the header gyro scale |
| `--orientation XYZ` | both | Validate a Gyroflow axis permutation for gyro (`X/Y/Z`, lowercase inverts) |
| `--ibis-shift-nm-per-lsb F` | JSONL | Override the IBIS X/Y scale in nm per raw LSB |
| `--ibis-roll-deg-per-lsb F` | JSONL | Override the IBIS roll scale in degrees per raw LSB |
| `--ibis-flags N` | JSONL | Override header IBIS sign bits: `1` flip X, `2` flip Y, `4` flip roll |
| `--allow-ibis-drop` | GCSV | Explicitly allow a gyro-only GCSV from a v2 capture; IBIS is discarded |
| `--video-name NAME` | GCSV | Optional `videofilename` metadata line |
| `--salvage` | both | Accept an unfinalised raw capture; reports every inconsistency as a warning |
| `--fps F` | JSONL | Required; places samples on a **synthetic** constant-rate frame grid |
| `--frame-width/--frame-height`, `--sensor-width/--sensor-height`, `--pixel-pitch-nm` | JSONL | Caller-supplied geometry, not measured by this converter. Defaults are placeholders |
| `--readout-us`, `--frame-origin-us` | JSONL | Synthetic rolling-shutter/frame-origin hints; default readout 0 = unknown |

### What the Gyroflow JSONL contains

Each line is a real GyroflowProtobuf `Main` message as documented by Gyroflow's JSONL format. Per-frame `frame.imu[]` entries have `sampleTimestampUs`, `gyroscopeX/Y/Z` in **degrees/second**. Per-frame `frame.ibis[]` entries have:

- `sampleTimestampUs` — same camera clock, microseconds relative to frame 1 in this synthetic grid;
- `shiftXNm`, `shiftYNm` — image-content displacement in **nanometers**, sensor-native `+X right / +Y down`;
- `rollAngleDegrees` — degrees, positive CCW viewed from lens toward sensor.

These fields follow Gyroflow's unified stabilizer sign convention: `IBISData` reports **image-content displacement**, the negative of the sensor's mechanical displacement. The header's IBIS scale and sign bits convert the recorded raw fields into those values. A negative raw sign from the camera does not need to be pre-corrected if the header flags capture that fact. `telemetry-parser` 0.4.0 was used to verify the mapping: it flips the proto shifts again to its internal sensor-displacement table and converts roll to millidegrees (so a positive proto `shiftXNm` shows as negative `x` in its internal `IBIS.Data`). That is expected, not a unit/sign error.

**JSONL timing is still synthetic:** raw motion data has no encoded-video timestamps. Its frame start/end times are inferred from `--fps`, not recorded frame timing. It carries IBIS correctly but is not yet production-ready rolling-shutter-sidecar data. True per-frame timing is a remaining camera-integration task.

**GCSV limitation:** GCSV is a gyroscope/accelerometer text format and has no IBIS/OIS field. It cannot preserve in-body stabilization. The converter refuses to make GCSV from a v2 capture unless `--allow-ibis-drop` is supplied. For any v2 capture intended for stabilization correction, use JSONL.

## S9GYRO raw formats

All fields are little-endian and tightly packed. Raw values are kept in the camera's raw domain; header scales and sign bits are metadata so they can be recalibrated without another capture.

### v1: S9GYRO1, gyro only

Header = **96 bytes**; each gyro record = **24 bytes**: `u64 timestamp_us`, `i32 gx`, `i32 gy`, `i32 gz`, `u32 sequence`.

| Offset | Size | Type | Field |
| ---: | ---: | --- | --- |
| `0x00` | 8 | bytes | `S9GYRO1\0` |
| `0x08` | 2 | u16 | version = 1 |
| `0x0A` | 2 | u16 | header size = 96 |
| `0x0C` | 2 | u16 | record size = 24 |
| `0x0E` | 2 | u16 | flags: bit 0 = gyro-only payload (required) |
| `0x10` | 4 | u32 | nominal gyro rate in **milli-Hz** (500 Hz → `500000`) |
| `0x14` | 4 | u32 | nominal gyro period in microseconds (500 Hz → `2000`) |
| `0x18` | 8 | u64 | camera-clock timestamp of first gyro record, µs |
| `0x20` | 8 | u64 | camera-clock timestamp of last gyro record, µs |
| `0x28` | 8 | u64 | gyro record count |
| `0x30` | 8 | f64 | gyro scale in **rad/s per raw LSB**; `0` = unknown, conversion refuses it |
| `0x38` | 4 | ASCII | gyro axis permutation, e.g. `XYZ\0` |
| `0x3C` | 4 | ASCII | clock label, e.g. `MONO\0` (descriptive) |
| `0x40` | 8 | u64 | gyro samples dropped because its RAM ring was full |
| `0x48` | 24 | bytes | reserved, must be zero |

### v2: S9GYRO2, gyro + in-body stabilization (IBIS)

Header = **160 bytes**. The first 96 bytes use the v1 layout with these differences:

- magic `S9GYRO2\0`, version `2`, header size `160`;
- flags = `3`: bit 0 gyro present, bit 1 IBIS present;
- the first-record / last-record / count / dropped fields at `0x18..0x47` describe the **gyro** block.

The 64-byte IBIS extension starts immediately after the first 96 bytes:

| Absolute offset | Size | Type | Field |
| ---: | ---: | --- | --- |
| `0x60` | 2 | u16 | IBIS record size = 24 |
| `0x62` | 2 | u16 | IBIS sign flags: `1` negate X, `2` negate Y, `4` negate roll; other bits reserved/zero |
| `0x64` | 4 | u32 | nominal IBIS sample rate in milli-Hz (100 Hz → `100000`) |
| `0x68` | 8 | f64 | IBIS shift scale in **nm per raw LSB**; `0` = unknown, conversion refuses it |
| `0x70` | 8 | f64 | IBIS roll scale in **degrees per raw LSB**; `0` = unknown, conversion refuses it |
| `0x78` | 8 | u64 | IBIS record count |
| `0x80` | 8 | u64 | IBIS samples dropped because the IBIS RAM ring was full |
| `0x88` | 8 | u64 | first IBIS timestamp, µs |
| `0x90` | 8 | u64 | last IBIS timestamp, µs |
| `0x98` | 8 | bytes | reserved, must be zero |

Body layout: first all `gyro_count × 24` gyro records, then all `ibis_count × 24` IBIS records. An IBIS record has the same 24-byte shape but different meanings:

| Offset | Size | Type | Field |
| ---: | ---: | --- | --- |
| `0x00` | 8 | u64 | timestamp on the **same camera clock** as gyro, µs |
| `0x08` | 4 | i32 | raw shift X |
| `0x0C` | 4 | i32 | raw shift Y |
| `0x10` | 4 | i32 | raw roll |
| `0x14` | 4 | u32 | IBIS sequence, starts at 0 independently of the gyro sequence |

Only valid IBIS samples should be appended; this v2 prototype has no per-sample validity bit. The gyro and IBIS blocks have separate rings, counters and dropped counters because they may run at different rates. Both streams must use a coherent camera timebase; timestamps should represent when the correction/sample was valid, not when a later processing task happened to finish. Two independent rings let the IBIS producer run at e.g. 100 Hz while gyro runs at 500 Hz.

`parse_raw_log()` accepts both v1 and v2 and reports version 2 via `header.version == 2`, the optional block via `log.ibis`, `log.ibis_meta`, while `log.records` remains the gyro stream. Strict parsing checks block sizes, counts, first/last timestamps, monotonicity, sign bits, scales and reserved bytes. `strict=False`/`--salvage` preserves a truncated tail and records what is missing.

### Storage math

At 24 bytes per record: **43.2 MB/hour** for 500 Hz gyro; IBIS at 100 Hz adds **8.64 MB/hour**, at 200 Hz **17.28 MB/hour**. A 500 Hz gyro + 100 Hz IBIS 30-minute take is about 25.9 MB plus the 160-byte header. These are format arithmetic, not an S9 memory-budget guarantee.

## What is implemented and what is verified

| Piece | State | Verification |
| --- | --- | --- |
| `rawlog.py`: v1 + v2 encode/decode, strict validation, salvage, atomic write | Implemented | Raw roundtrip/layout/truncation/sequence/scale/sign tests, including both streams |
| `convert.py`: GCSV + GyroflowProtobuf JSONL + CLI | Implemented | Unit tests; real `telemetry-parser` 0.4.0 accepts outputs and exposes both Gyroflow gyro and IBIS data |
| `demo.py`: deterministic fake gyro + IBIS v2 capture | Implemented | Tested; scale/motion explicitly fake; `--gyro-only` makes v1 |
| `capture_core.py`: 116-byte AArch64 generic append core + 152-byte v1 finaliser + 264-byte v2 finaliser | Implemented as hardware-independent cores | Unicorn ARM64 emulation; v2 finaliser bytes are byte-identical to Python reference and preserve both streams; Keystone confirms source/bytes match |
| `camera_probe.py`: guarded integrated gyro-window + raw BIS RAM probe and host CLI | **Implemented and on-camera smoke/motion tested** | Keystone source match, Unicorn guards/ring, live DC-S9 COM4: 324-byte code, A/B contexts, all three gyro channels and raw BIS fields captured together; hook restored and verified |
| `full_batch_probe.py`: trigger-on-motion, frozen five-slot complete gyro-batch recorder + BIS state | **Implemented and on-camera tested** | Keystone exact code, Unicorn guards/latch/freeze/full-length copies, live DC-S9: five consecutive 500/501-sample batches downloaded and chronological boundary continuity verified; original hook restored |
| `highrate_bis_probe.py`: cntvct-timestamped ~500Hz raw BIS recorder | **Implemented and on-camera tested** | Hooked P06 routine restored; 512 nonzero samples all changed per consecutive pair; ticks monotonic, provisional24MHz calibration; Unicorn latch/freeze/timer tests |
| `combined_probe.py`: simultaneous full gyro batches + gated 500Hz BIS, both cntvct stamped | **Implemented and on-camera tested** | Disjoint code/state/ring checks, relocated stub assembly/emulation, live run:128 BIS stamps all inside T0..T1 of gyro capture, shared normalizer383185; both hooks restored |
| `combined_probe.py` real-recording shadow test | **Passed one short on-camera run** | Stock clip recorded and played normally per user; both hooks latched during recording and were restored; no SD sidecar writes |
| `combined_analysis.py`: paired overlap validation + per-sample gyro timing hypothesis | **Implemented offline and tested on real evidence** | Non-recording capture: continuous grid + plausible phase hypothesis. Recording capture: all-count phase feasible but correlation peaks ~6.6–7.4 samples later, so timing hypothesis explicitly rejected and no table emitted |
| `preview_export.py`: uncalibrated gyro-only Gyroflow GCSV preview from recording evidence | **Implemented offline; accepted by real telemetry-parser** | 2,503 samples, uniform2ms timestamps, provisional raw-axis order and scale, explicit uncalibrated note/meta; not final sidecar |
| Production producer hook, persistent full-recording capture, real frame wiring, SD writer and clip lifecycle glue | **Not implemented** | Per-sample times are estimated only, filter/axis/sign/scale calibration incomplete, session epoch + frame/readout phase unresolved |
| Frame-drop / recording regression test | **Not run** | Procedure in [ON_CAMERA_TEST_PLAN.md](ON_CAMERA_TEST_PLAN.md) |

Run all tests (real-parser and emulator cases skip if optional modules are absent):

```powershell
python -X utf8 -m unittest discover -s experimental_gyro_untested/tests -t . -v
```

Optional packages used for the full run: `telemetry-parser`, `unicorn`, `capstone`, `keystone-engine`, `numpy`. Verification tools are not needed by the converter itself. On the development run: **92 tests passed**.

## Camera integration contract

`capture_core.py` documents the 32-byte RAM context and the AAPCS64 call. The same append routine serves both streams, each with its own context/ring:

```text
s9gyro_append(ctx, timestamp_us, axis0_raw, axis1_raw, axis2_raw) -> 0 accepted / 1 dropped
```

- gyro: pass raw `gx, gy, gz`;
- IBIS: pass raw `shift_x, shift_y, roll` in a second context/ring.

The v2 finaliser is a RAM-only routine with six arguments:

```text
s9gyro_finalize_v2(dst, gyro_ctx, gyro_ring, ibis_ctx, ibis_ring, v2_header_template)
    -> 160 + 24*(gyro_count + ibis_count) bytes, or -1 on empty/inconsistent rings
```

`make_header_template_v2(...)` builds its 160-byte static header. The finaliser fills first/last/count/dropped for both streams and copies both blocks. It performs no SD I/O. It was validated only in Unicorn emulation, not on the S9.

The future camera glue must supply genuine camera-clock timestamps and raw values, allocate/protect both rings, and write the finalised sidecar from a point proved safe for the recording pipeline. Passing a rough timer tick, a later task's processing time, or already-fused values as raw IBIS would invalidate the result. The unresolved hardware work and candidate code paths are in [RESEARCH.md](RESEARCH.md).
