# On-camera gyro + IBIS logger validation — frame-drop gate

**Status: NOT RUN.** These are acceptance gates for the future hardware-backed logger. Passing the offline tests in this directory says nothing about SD contention, recording cadence, or camera stability. No supported S9 is currently attached to this workstation.

## Purpose

Writing gyro and in-body stabilization (IBIS) records to the same SD card during recording may compete for card bandwidth and can delay the recording pipeline. A logger that improves post-stabilization potential but drops one video frame, stalls a take, or produces a corrupt clip is a net loss. The logger must therefore be A/B tested against the same camera and settings with logging **off** before it is trusted.

Measure the two independent failure modes separately:

- **video health:** encoded frame timestamps/count, audio continuity, recording start/stop, camera responsiveness, readable output;
- **motion-data health:** for both gyro and IBIS, accepted sample count, monotonic clock, sample spacing, sequence gaps, dropped-at-ring-full count, finalised file matches RAM;
- **IBIS semantics:** units, image-vs-sensor sign, axes, validity and sample timing correspond to the correction actually applied to recorded frames, not merely to plausible-looking debug values.

## Preconditions

- [ ] A spare **DC-S9 on firmware 0210** and a non-critical card; never the only copy of footage.
- [ ] A logger build whose exact code/addresses were first validated by bounded RAM-only probes; no Flash/eMMC/EEPROM writes.
- [ ] Stock recovery understood: stop recording, power off, remove battery 5–10 s, reinstall. Keep the official firmware package and existing recovery procedure available.
- [ ] Card(s) prepared for testing; record the card model, advertised class, measured write speed if available, and free space. Use a known-good card first, not the slowest card in the drawer.
- [ ] `ffprobe` (or an equivalent reliable container inspector) available on the host for PTS analysis.
- [ ] Camera clock and settings fixed across A/B runs in which practical. Use manual exposure/focus if it reduces run-to-run variability, and the same target recording mode on both arms.

## Test ladder

Do not jump to a long shoot because a single short clip looked fine.

1. **RAM-only dry run (no SD write):** record a short baseline clip with both append probes enabled but discarding to RAM only. Read back both rings through the debug path. Confirm gyro axes/rate/signs with a known rotation. With stabilization enabled, apply a controlled translation and roll; confirm which candidate IBIS fields track it, their sample cadence, units, zero/valid markers, and whether values are mechanical sensor motion or image-content displacement. Check both streams against the same camera clock.
2. **Finalisation smoke test:** short 5–10 s clips on the spare card. Confirm the 160-byte v2 header, both block counts, gyro and IBIS first/last timestamps, filename association, and that the video is readable and plays normally. A failed motion log must never make the video unreadable.
3. **Baseline A/B, short:** target 1080p/matched fixed frame-rate mode, fresh or same-condition card, 10+ alternating runs each: OFF, ON, ON, OFF (ABBA), then repeat. Do not change recording quality, lens, stabilization mode, or card during a pair.
4. **Stress A/B at the intended production mode:** highest bitrate/resolution/frame rate intended for use, repeated takes long enough to cross any cache/buffer/thermal boundaries. Start with 2–5 min, then 10 min, then 30–60 min if earlier tiers are clean. Use the same ABBA pattern.
5. **Adverse cases only after the above pass:** near-full card, slower spare card, high ambient temperature, normal stop vs stop-immediately-after-start, leaving the logger buffer full, and abrupt power loss. These probe failure recovery; they are not the primary throughput A/B.

## Measurements

### Video and audio

Container inspection, for example:

```powershell
ffprobe -v error -select_streams v:0 -count_frames `
  -show_entries stream=nb_read_frames,duration,r_frame_rate,avg_frame_rate `
  -of json P1000123.MOV

ffprobe -v error -select_streams v:0 -show_entries frame=best_effort_timestamp_time `
  -of csv=p=0 P1000123.MOV > frames.csv
```

For each run record:

- nominal recording fps and target duration;
- actual video stream duration and number of decoded video packets/frames;
- count and magnitude of frame-interval deviations from the nominal cadence, with timestamps of outliers;
- duplicate/zero-delta or large-gap PTS entries (container- or stream-specific inspection may also be needed to distinguish repeated frames);
- audio stream duration and any gaps/glitches, if audio was recorded;
- whether REC stopped by itself, the camera reset/froze, a thermal/card warning appeared, or playback failed.

The primary comparison is **logger ON versus OFF at the same mode/card**, not simply “the file has N frames” (stock VFR/container details can affect absolute counts). Capture frame timestamps at the same time if available. Report raw counts so someone else can audit them.

### Motion-data sidecar (S9GYRO2)

- file magic/version/header size (S9GYRO2 / 2 / 160), gyro flags and IBIS-present flag;
- header gyro count and IBIS count, and final file length relation `160 + 24 * (gyro_count + ibis_count)`;
- count of missing sequence numbers and ring-full dropped samples, separately for gyro and IBIS;
- measured average interval and min/max interval; report the distribution rather than hiding outliers in a mean;
- monotonicity (no backwards timestamps), duplicate timestamps, gaps;
- compare wall-clock video duration with both gyro and IBIS spans: both should cover the intended clip interval, allowing for a deliberate start/stop offset; state the actual IBIS-to-gyro clock relationship;
- optional sanity check with a known rotation: expected rate, signs, and axes; a visually valid-looking waveform with wrong scale is not a pass.
- IBIS sanity: zero-motion/stabilizer-off baseline should not show large fake shifts; controlled translation and camera roll should move X/Y/roll in the expected direction and magnitude. Verify whether sign bits are needed by comparing against Gyroflow output. Check the raw IBIS sequence for gaps at its own cadence. Verify invalid/dropped camera samples are not emitted as apparently valid corrections.
- Gyroflow-side check: convert to JSONL and inspect emitted `frame.ibis[]` (`shiftXNm`, `shiftYNm`, `rollAngleDegrees`, `sampleTimestampUs`) and `frame.imu[]`. Compare with raw block and header scale/sign flags. Confirm the IBIS samples are aligned to the correct frame/row timing, not just monotonic internally.

The PC converter reports sequence/timestamp problems as warnings/errors, but that is not a substitute for collecting the measurements directly. A fully finalised file read back via a second path should match the emulator-tested layout and count.

## Acceptance rule for calling it usable

All of these must hold:

- **No new recording failures:** no unreadable clip, spontaneous stop, hang/reset, playback problem, or missing video frames attributable to logging in the tested modes.
- **No increased video-frame loss:** frame-timestamp and duration comparisons across repeated ABBA pairs show no logger-on regression against the logger-off baseline. Publish the measured values; “looks smooth” is not a pass.
- **Gyro and IBIS evidence is complete or explicitly quantified:** zero unexplained sequence gaps and zero ring-full drops for normal-target takes in both streams. Any gap makes that run a quantified failure until root-caused.
- **Correct timing and calibration:** both timestamps are monotonic and meet the intended sample cadences on a common camera clock; IBIS samples refer to when the correction was valid. Later Gyroflow validation uses calibrated gyro scale/axis mapping and IBIS scale/sign values, not guessed S5 values or unverified debug labels.
- **Safe stop/recovery:** normal stop finalises the sidecar; an interrupted capture is detectable (not silently truncated) and the recording/card remains recoverable.

If any target mode fails, disable logging, return to stock/RAM-only baseline, and do not roll it into a production pack. More buffering or fewer writes may help, but each change restarts this validation gate.

## Run log template

| Run | UTC time | FW/build | Mode + fps + bitrate | IS mode | Card | Logger | Target / actual length | Video frames / expected | PTS outliers | Gyro accepted / dropped / gaps | IBIS accepted / dropped / gaps | Result / notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 01 |  | 0210 /  |  |  |  | OFF |  |  |  | n/a | n/a |  |
| 02 |  | 0210 /  |  |  |  | ON |  |  |  |  |  |  |
| 03 |  | 0210 /  |  |  |  | ON |  |  |  |  |  |  |
| 04 |  | 0210 /  |  |  |  | OFF |  |  |  | n/a | n/a |  |

Add the exact build hash, raw statistics, and test clips or their checksums if the result will be used as project evidence. This directory currently has no rows filled because the camera-side logger does not exist yet.
