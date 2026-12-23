# DC-S9 on-camera test log — COM4, 2026-12-21

**Scope:** first read-only and bounded RAM-only reconnaissance on the physical DC-S9. No Flash/eMMC/EEPROM writes. The camera-side capture logger is not installed; these are discovery probes only.

## Connection

- Camera enumerated in service mode, then after RAM-only console enable + USB reconnect appeared as `USB\VID_04DA&PID_FFFE` / USB 串行设备 **(COM4)**.
- `mlconsole.py --port COM4 probe` → **DC-S9 identified**.
- `mlconsole.py --port COM4 cmd version` → `Version: 0210`, `Date: 0825`, `Time: 0314`, `Modelname: DC-S9`, `FirmModelname: S9___`.
- COM3 is the unrelated LG USB VCom; COM5 is the unrelated CH340. COM4 is the camera.

## Static/live anchor

Read via `dq` on COM4 and compared with the locally verified/unpacked P06:

| VA | live qwords | matches P06 |
| --- | --- | --- |
| `0x11CAABE40` | `91401863f9413083 79400041F90013FE` | yes |
| `0x11CAABE50` | `12003C2111000421 795FCC6379000041` | yes |
| `0x11CAABE60` | `F94013FE36000083 D65F03C0A8C553F3` | yes |
| `0x11CAABE30` | `B0000014A9BB53F3 B0000004F9412E82` | yes |

This confirms the live P06 code bytes at the `issf_imu_main.c` handler entry (`0x11CAABE30`) and its following instructions match the offline image.

## Bounded RAM-only entry probe

Purpose: learn the argument pointer passed to the IMU handler without modifying its behaviour.

1. Read baseline hook qword and scratch at `0x11E5B6000` (all `FF`).
2. Put a 16-byte stub at `0x11E5B6000`:

   ```asm
   stp  x19, x20, [sp, #-0x50]!   ; original first instruction
   adrp x9, #0x11E5B6000
   str  x0, [x9, #0x40]           ; mailbox at 0x11E5B6040
   b    #0x11CAABE34              ; continue original handler
   ```

3. Temporarily replace only the low 32 bits at `0x11CAABE30` with the branch `0x146c2874` (`b 0x11E5B6000`), preserving the next instruction in the high 32 bits (`0xB0000014`).
4. Wait for calls, read mailbox, then immediately restore the original qword `0xB0000014A9BB53F3` and restore scratch to `FF`.
5. Read-back after restore matched the original hook qword and scratch. Temporary writes were only the 16-byte stub, mailbox and one instruction-word hook in RAM.

Result:

- First captured `x0 = 0x10FF2DB28`.
- Sampling over successive calls showed the handler alternates its context pointer between:
  - **A = `0x10FF2DB28`**
  - **B = `0x10FF3886C`** (`A + 0xAD44`)
- Global word at `0x1166D0D20` (loaded by the handler) increments once per call; observed e.g. `0xB8..0xBE`. The handler is live and executing.
- First dword at each context pointer is the incrementing handler counter (A/B each observed increasing, alternating calls).

### Initial context observations — not yet identified as gyro/IBIS

At rest, first 63 dwords after the counter in both A and B were values roughly `0x000CB000..0x000F8000`; they look noisy and are **not decoded yet**. We also observed fields the handler reads:

- `x0 + 0x8A50`: changing values (e.g. `30`, `3`, `18`, `30`) across snapshots.
- `x0 + 0x8A58`: `0` in those snapshots.
- `x0 + 0x93C8`: `0`.
- `x0 + 0xAD30`: `0`.

These offsets come from static disassembly of the handler; they have not been matched to physical motion. No unit or sign is claimed.

## Next

- Correlate candidate fields with a controlled physical rotation/translation; identify raw gyro and the in-body correction (`BIS_X/BIS_Y/BISRoll`) fields.
- Stop after each short probe and restore hooks/mailboxes before any further experiment.
- Keep Flash/eMMC/EEPROM untouched; battery removal 5–10 s is the reset path if the camera misbehaves.

## Motion screening (read-only, user moved camera)

User gently yawed/tilted/rolled the camera for about 10 s while a read-only COM4 sampler polled both context pointers. Host-side 16-sample JSONL is kept only in `%TEMP%\lv-s9-motion.jsonl` during testing.

- Idle dwords at `x0+4..` in both contexts were around `0x000D0000..0x000F0000` (unsigned view).
- During the user's motion many of the first 13 dwords after the counter changed dramatically: e.g. context A at one sample went from idle ~`0x000E....` to signed values `+26,463,897`, eventually `-11,490,066`; context B changed from idle ~`0x000E....` to `-40,848,229`.
- This proves at least the first 13 dwords following the handler counter in each alternating context are **motion-sensitive live data**. It does not yet prove which is unfused raw gyro, accelerometer, filtered/integrated value, or the actual IBIS correction. No unit, axis or sign is assigned yet.
- Sampling was serial and slow (~3 s per full row), so values across a row were not atomic. A faster RAM-only snapshot probe is needed to get coherent samples.

## Failed atomic-snapshot probe (camera watchdog reset; recovered)

A second RAM-only stub was placed at `0x11E5B8000` with a 64-slot ring at `0x11E5B8100`; it was meant to copy the first 16 context dwords atomically. Its logic was first checked in Unicorn and ran correctly there. The hook write to `0x11CAABE30` was followed immediately by COM4 dropping; Windows re-enumerated USB 串行设备 on COM4 after a few seconds. The version probe confirms the service console is back. Read-back after recovery:

- hook at `0x11CAABE30` is original `B0000014A9BB53F3 B0000004F9412E82` again;
- ring header `0x11E5B80C0` low qword was zero and the first slot at `0x11E5B8100` did not contain the pointer, so no slot was written;
- the stub bytes remained at `0x11E5B8000` across the reset.

This is a bounded RAM-only test failure, not a Flash write. The most likely missing step is instruction-cache maintenance after placing new code at B8000; P06 has a full flush routine at `0x11C339188` (`ic iallu; dsb sy; isb; ret`), used by existing RAM patch tools. No further execution of the B8000 code is attempted until that is handled. Do not repeat this hook blindly.

### Recovery / working snapshot method

The cache hypothesis was confirmed by using a small bootstrap at the previously proven executable scratch page `0x11E5B6000`. It saves the original prologue state, calls P06 `0x11C339188` to invalidate the instruction cache, restores its temporary frame and branches into the snapshot stub at `0x11E5B8004`. This worked: the ring counter advanced and slots contained valid alternating A/B pointers and context data. The hook was restored after each capture. Original hook qwords were verified after every successful capture.

Working scratch layout (RAM only, stock scratch area `0x11E5B6000..0x11E5BFFFF`):

- `0x11E5B6000`: 32-byte cache-flush bootstrap.
- `0x11E5B8000`: ring snapshot stub (80 bytes).
- `0x11E5B80C0`: ring sequence counter (low 32 bits).
- `0x11E5B8100`: 64 slots, 0x50 bytes each; each slot is an 8-byte context pointer plus the first 16 dwords of that context copied atomically.
- The snapshot stub increments the sequence and wraps at 64 slots. The scratch bytes remain after restoring the hook but the hook is inert; no camera Flash was touched.

### Atomic motion captures

User clearly confirmed "Done" before each readout; the hook was restored immediately after each answer. Data was downloaded only after restoring the original instruction.

1. **Yaw-only**: 29 sequential snapshots (context counters 274..302). Both A and B showed large motion-correlated excursions, e.g. A +58.3M…+52.5M and B +54.0M…+49.1M in one snapshot, with smooth ramps across the 15 context dwords. Idle samples remained near +0.9M.
2. **Pitch-only**: 51 sequential snapshots. Both A and B responded again, but with smaller observed magnitude (A up to ~5.7M mean, B up to ~8.7M mean) versus the user's larger yaw swing (tens of millions). Both returned to the idle noise band after motion.
3. **Roll-only**: 53 sequential snapshots. Both A and B again responded, intermediate magnitude: A up to ~14.6M mean, B up to ~15.2M mean; both returned to idle. The three-axis responses overlap in both contexts, so neither context can yet be labelled as a particular physical gyro axis from this evidence alone.

Interpretation so far: the first 15 dwords after each context's counter are live motion time series; the two context addresses are used on alternating handler invocations. The current evidence does **not** yet establish whether A/B are two physical axes, two sensors, or two ping-pong sample buffers for one signal. The yaw and pitch tests show coupling/response in both, so do not assign axis names or units yet. No raw gyro/IBIS claim is being promoted to production data.

## Static follow-up: six per-channel sample buffers identified

Disassembly of the helper called at `0x11caaae30` from the IMU handler shows the context is a batch buffer of six signed-32-bit sample arrays, each converted to double using a `1e-6` scale. In `x0` these are spaced `0x960` bytes apart (capacity 600 dwords each):

| Context offset | Rest reading × 1e-6 (A) | Inferred channel |
| --- | ---: | --- |
| `0x04` | +0.9366 | angular-rate array 0 |
| `0x964` | -0.1767 | angular-rate array 1 |
| `0x12c4` | +0.3847 | angular-rate array 2 |
| `0x1c24` | -0.0112 | acceleration array 0 |
| `0x2584` | -9.8492 | acceleration array 1 (gravity) |
| `0x2ee4` | +0.1536 | acceleration array 2 |

The batch count at `x0 + 0x3844` read 501 for A and 500 for B at rest. The second group reads like acceleration in m/s² (one axis near -9.85), and the first group reads like angular rate in degrees/s (rest biases around 0.94/-0.18/0.38), but internal unit labels and axis orientation are not yet proven. Earlier snapshot evidence only copied the first array (`0x04`), so it was one gyro component, not the whole vector. The two alternating context pointers are now consistent with double-buffered IMU batches, not established as separate axis sensors.

## Disconnect while three-axis capture was armed

An expanded RAM-only snapshot stub copies 32 samples from each of the three angular-rate arrays plus the batch count and `0x8a50` field. It was emulated first, then smoke-tested on-camera: ring counter incremented and the first slot contained pointer/count/flags and plausible three-channel data. The original hook was restored after the smoke test.

The hook was then re-armed with a fresh counter for a yaw-only confirmation. The user reported the camera disconnected/reset before completing that motion. A fresh host check at 09:06:18 found no `VID_04DA` device and only COM3/COM5; it did not auto-return after waiting. Because the hook was armed at disconnect, the safe recovery is a true camera power cycle (battery out 5–10 s) before re-entering service mode; that clears the RAM hook and the temporary console flag. The original hook has not been re-verified after this latest disconnect until the camera returns. No capture from the expanded three-axis run is saved yet.

### Recovery correction and successful three-axis captures

After user reconnect, the host found **COM4 again with the hook still active** (`0x11CAABE30 = B0000014146C2874`; ring counter 605, later 608). Thus the reported disconnect had not reset the camera's RAM. The original instruction was restored immediately through COM4 and read back unchanged (`B0000014A9BB53F3 B0000004F9412E82`). The same happened once more after a delayed response: COM4 was still present when checked, the hook was active (counter 228), and it was again restored via console before continuing. No boot battery pull was actually required. The host can observe transient USB drops while the camera keeps running on battery.

With the three-channel capture armed (32 samples per angular-rate channel in each slot), the user completed three fresh separate motions. These supersede the earlier single-channel axis guesses:

| Motion requested | Peak absolute mean rate (X / Y / Z, scaled ×1e-6) | Dominant channel | Evidence |
| --- | --- | --- | --- |
| Left/right yaw around vertical | **96.7** / 1.8 / 2.4 | offset `0x04`, array 0 | `com4_three_yaw.jsonl`, 31 slots, full 32-sample channels |
| Up/down pitch around horizontal left–right axis | 46.9 / **61.4** / 11.0 | offset `0x964`, array 1 | `com4_three_pitch_screening.jsonl`, 62 slots, first 4 samples/channel |
| Clockwise/counterclockwise roll around lens | 21.8 / 9.2 / **87.7** | offset `0x12c4`, array 2 | `com4_three_roll_screening.jsonl`, 53 slots, first 4 samples/channel |

The yaw-only capture had the remaining two channels near bias, pitch clearly loads Y (with some cross-coupling), and roll clearly loads Z. This identifies the three angular-rate channels:

- array 0 (`x0+0x04`): **yaw** angular-rate channel;
- array 1 (`x0+0x964`): **pitch** angular-rate channel;
- array 2 (`x0+0x12c4`): **roll** angular-rate channel.

The arrays are signed int32. Converting with the helper's `1e-6` yields rest-rate values around `+0.94/-0.18/+0.38` for yaw/pitch/roll and rotation peaks around ±60–100. This is consistent with **degrees/second** (rad/s would imply implausible thousands of degrees/s during gentle motion); the raw capture does not need to assume the unit. For Gyroflow GCSV a provisional rad/s scale would be `1e-6 × π/180 per LSB`, but keep it overridable pending explicit downstream-unit validation/bench calibration. The three axes are consistent across the two alternating buffers A/B.

The second group (six consecutive dwords starting at `x0+0x1c24`, `0x2584`, `0x2ee4`) reads near `-0.01/-9.85/+0.15` at rest, strongly consistent with acceleration in m/s². Those accelerometer channels were not mapped to physical axes or motion-tested here.

**Current state after the roll capture:** original hook read back as two original qwords; COM4 still identifies DC-S9. The last two screening files store only the first 4 samples of each channel per slot (sufficient to prove the dominant channel); the yaw evidence stores 32 samples/channel. Scratch snapshot stub remains in unused RAM but the hook is restored. No final sidecar format has been written from these internal captures yet.

## Built-in BIS diagnostic — direct on-camera evidence

The service shell has a read-only diagnostic command `bis_info <index>`. Indices were enumerated read-only through COM4 (`com4_bis_info_index.json`). Useful entries include:

- `bis_info 8` `GyroZero`, `11` `GyroLog`, `25` `Accel`: rest readings and raw/zero-referenced values.
- `bis_info 14` `TMODE:STABILIZER`, `15` `BIF`, `16` `BIMC`, `21` EIS timing/shift, `22` perspective correction.
- **`bis_info 20`**: the richest body-stabilization record. Example at rest:

  ```text
  Body X: 2.82 Y: 2.95 R: 1.65deg
    886um  929um  1650mdeg
  ...
  Gyro    1.00   0.05   0.29
  Acc     0.09  -9.86   0.26
  ...
  BIS    0.00  0.00  0.00
  OIS    0.00  0.00  0.00
  EIS    0.00  0.00  0.00
  ```

The `Gyro` line in this diagnostic matches the scaled values from the three raw angular-rate arrays (e.g. around +0.94/-0.09/+0.37 at rest and ±60–130 during motion), independently validating the gyro-channel identification and ×1e-6 scaling.

A read-only polling capture `com4_bis_info20_live.jsonl` (75 samples, ~0.4 s apart, host monotonic timestamps) was taken while the user gently panned, tilted and twisted the camera. The RAM hook was **not armed** for this test. Observed:

- `Gyro` tracked motion in all three axes, e.g. X `+31.13…-65.06`, Y `+74.42…-76.08`, Z `+97.43…-121.88`.
- **`BIS` is live and motion-responsive**, e.g. `BIS 2.32 0.04 -0.06`, later `-1.27 -0.08 0.29`, `0.04 -1.09 0.02`, `-0.56 …`, and for twist `1.18 1.31 1.65` / `-0.61 -1.20 -1.65`; returned near zero at rest. `OIS` and `EIS` stayed `0.00` while `BIS` moved.
- **`Body X/Y/R` are motion-responsive** too, e.g. X around 1.53–2.82, Y 1.32–2.95, R 0.13–1.65 deg; the following micron/mdeg line tracks them (e.g. `481um 416um 1650mdeg`, `830um 858um 225mdeg`). These are computed/output-side quantities in the diagnostic (not yet verified which are raw residual/offset angles versus applied shift).

Polling stopped with a USB `WriteFile failed` at host t≈29.7 s; no hook had been armed, so there is no pending code patch to restore. The camera was absent from PnP immediately after and had not auto-returned on a 4 s recheck.

This is the first direct on-camera confirmation of live **in-body stabilization** values. The exact memory addresses/raw integer representation behind the `BIS` numbers are not yet traced; the printed decimal values are not yet a raw capture. Next static step: trace the code referencing the `Body X:` / `BIS` diagnostic strings and identify its source structure.

## Raw BIS integer fields traced and captured

That next step succeeded. Disassembly of the function around `0x11C7BDF60..0x11C7BE520` (it references format pointers near `0x11C7C1960`) shows `bis_info 20` reads:

- `x20 = *(u64*)0x11C7C0F48 = 0x116347640`; live `S = *(u64*)0x116347640 = 0x1E009300` (read again after reconnect; stable).
- `gyro display = signed32 S[0x428,0x42C,0x430] × 1e-6`.
- `BIS display X = signed32 S[0x2FC] × (1048576 / u32 S[0x4FC]) × 1e-6`; Y uses `S[0x300]`, roll uses `S[0x304] × 1e-6` (no 1048576 divisor for roll).
- `OIS` fields: `S[0x308,0x30C,0x310]`; `EIS`: `S[0x314,0x318,0x31C]`, same scaling.
- Body raw: `S[0x5A8,0x5AC,0x5B0]`, at rest `886000,929000,1650000`; the diagnostic's micron/mdeg line prints these divided by 1000, and its degrees line applies the angle conversion. These are therefore raw body/tilt quantities, not rate samples.

Runtime checks on COM4 (read-only `dq`):

- at rest `S[0x4FC] = 343003`, `K = 1048576 / 343003 = 3.057046…`.
- all `BIS/OIS/EIS` raw fields at rest were `0`; body raw fields matched the diagnostic; the live S pointer was consistent across reconnects in the same service session.
- direct host polling during a fresh user motion (`com4_raw_bis_live.jsonl`, 29 samples ~1.2 s apart, no hook) read signed int32 values:

  | host t (s) | raw BIS X (`S+0x2FC`) | raw BIS Y (`S+0x300`) | raw BIS roll (`S+0x304`) | formula output |
  | ---: | ---: | ---: | ---: | --- |
  | 17.74 | 413789 | 2634 | -49616 | 1.26, 0.01, -0.05 |
  | 20.16 | -112468 | -753599 | 665266 | -0.34, -2.30, 0.67 |
  | 25.00 | -15923 | -18444 | 1303246 | -0.05, -0.06, 1.30 |
  | 31.04 | -1051619 | 1154479 | 655959 | -3.21, 3.53, 0.66 |
  | 34.66 | -3101 | 1737 | -80160 | -0.01, 0.01, -0.08 |

  These values change with the user's pans/tilts/twists and return near zero; the formula reproduces the numbers printed by `bis_info 20`. `OIS` and `EIS` raw fields stayed zero throughout. This is a direct RAM capture of the body-stabilization values, not just formatted text.

Units/sign: roll raw `665266 × 1e-6 = 0.665266°`, i.e. raw roll is naturally interpreted as **microdegrees** and matches the P05 `BISRoll(udeg)` label. The normalized X/Y magnitude `413789 × 3.057 = 1,265,000` matches **nanometres** (1.265 mm) and the P05 `BIS_X(nm)` / `BIS_Y(nm)` header, while the `%5.2f` diagnostic line displays the normalized value divided by 1e6 (millimetre-like number). The diagnostic itself prints no unit; the nm interpretation is strongly supported by the P05 labels and scale but is not yet calibrated against a physical displacement. Sign relative to sensor motion/image content is also not yet calibrated, so store these raw ints with configurable signs rather than assuming Gyroflow's convention.

**Two separate bounded RAM-only capture methods are now validated on hardware:** gyro via the scratch snapshot hook on the alternating IMU batch contexts (original instruction restored after every run), and BIS via direct reads of the stable `S` structure behind `bis_info 20`. They have not yet been combined in one push-button capture or written into the final `.s9gyro` sidecar on the camera; that integration remains. The camera was reachable on COM4 after the raw-poll capture and the original IMU instruction was verified.

## Implementation: integrated guarded probe (`camera_probe.py`)

Started implementing the camera-side capture stage rather than only ad-hoc host snippets. `camera_probe.py` now owns the complete bounded experiment:

- `status`: verifies DC-S9/0210, hook state, scratch code readback and snapshot counter.
- `arm`: refuses any hook other than the original; writes the I-cache flush bootstrap, the new probe and zero counter; checks all readbacks before installing the hook.
- `disarm`: restores the original qword only if the hook is exactly our armed value.
- `dump`: refuses to read while armed; downloads completed slots and decodes them to JSONL.

New integrated probe code is 324 bytes at `0x11E5B8000`, with state counter at `0x11E5B8180` and a 64-slot ring at `0x11E5B8200` (448-byte slots, end `0x11E5BF200`, inside scratch C). Guards before publication: `x0` must equal live context A or B; producer batch count must be 32..600; BIS pointer must equal `0x1E009300` and normalizer must be nonzero. It copies all three gyro arrays' first 32 samples **and** raw BIS/body integers in the same handler invocation. Each completed slot has the `"BSI1"` marker at offset `0x1B0`. The host decoder, slot layout and CLI are documented in README.md. Unicorn tests cover valid capture, both contexts, guards, ring wrap and byte decoding; Keystone re-assembly equals the embedded bytes; full suite now 57 tests.

### Hardware validation

1. CLI `status` read live camera: model DC-S9, version 0210, original hook, bootstrap already present, old gyro-only code failed new code comparison.
2. CLI `arm` succeeded. Live `status` showed hook `B0000014146C2874`, `code_matches:true`, `bootstrap_matches:true`; counter advanced from 0 to 6 while reading status and later to 17. `disarm` restored the original hook and direct readback confirmed it. `dump --last 4` produced `evidence/com4_integrated_smoke.jsonl` with sequences 13..16 at idle: each entry simultaneously contained all three gyro arrays, batch count 500/501, raw BIS `(0,0,0)`, normalizer 343003, body raw `(886000,929000,1650000)`, BIS pointer `0x1E009300`. This is the first successful combined capture from the real camera.
3. Fresh `arm` + user motion + restore was attempted. User reported "camera disconnected" after moving; host COM4 was still present when immediately checked and CLI `disarm` restored the hook. This is consistent with prior transient USB drops: the camera kept running and the ring counter reached 80 (`0x50`).
4. After disarm, screens showed active motion slots among wrapped sequences 64..79 (ring slots 0..15). `evidence/com4_integrated_motion.jsonl` is the downloaded last 16 slots. Examples (means of the 32 captured gyro samples, before ×1e-6 unit scaling):
   - seq68 A: gyro `(0.94,-0.11,0.38)`, raw BIS `(6170,-765230,672777)`, normalized display-like `(0.02,-2.34,0.67)`.
   - seq69 B: gyro `(0.99,-8.52,1.80)`, raw BIS `(-3445,9306,-228262)`.
   - seq70 A: gyro `(0.93,-0.21,0.40)`, raw BIS `(569799,22615,-115081)`.
   - seq73 B: gyro `(-103.15,-0.55,2.33)`, raw BIS `(43,4758,-13131)`.
   - seq75 B: gyro `(-43.21,-0.50,1.47)`, raw BIS `(-65,18818,-14837)`.
   - After motion, seq76..79 gyro returns near rest and BIS decays toward zero.
   Every row includes the raw BIS normalizer 343003 and pointer; entries pass the decoder. **Both gyro motion and live BIS state were recorded in the same integrated ring.**

Important unresolved alignment caveat: the probe samples current BIS/body integers at handler *entry* but copies the first 32 entries of the incoming gyro batch. At seq68 BIS is strongly nonzero while that gyro window still looks at rest; at seq73 the first gyro window is strongly moving while BIS reads near zero. This could be filter lag, batch ordering, or an update-rate difference; it proves co-capture in one slot but **not** per-sample time alignment. We must next inspect full batch order and BIS update cadence/timestamps before feeding Gyroflow fusion. Current integrated probe is a real implementation milestone, not yet the final capture path: only 32 of ~500 samples/channel per call are saved, no sidecar is written from camera, no frame clock captured. The camera is on COM4 with original hook verified after the run.

## Next stage implemented: trigger-on-motion full-batch probe

Added `full_batch_probe.py` (separate from the smaller `camera_probe.py`). It addresses the 32-sample limitation and the host-response latency problem:

- 544-byte probe at `0x11E5B6800`; 32-byte I-cache bootstrap still at `0x11E5B6000` but now branches to `0x11E5B6804`.
- State qword at `0x11E5B7F00`: low u32 = published-slot count (0..5), high u32 = latch (0 waiting, 1 triggered/capturing, 2 frozen).
- Five 6400-byte slots at `0x11E5B8000..0x11E5BFD00`. Each stores metadata (`x0` pointer, actual sample count, flags, BIS raw X/Y/roll, normalizer, body raw XYZ, BIS pointer, `"BSI2"` marker, ordinal) followed by three fixed-stride signed-int32 arrays for up to 520 samples per axis. Full layout is in `full_batch_probe.py` and README.
- It validates context A/B, count 32..520, BIS pointer/normalizer. In waiting state it scans the first 32 samples of each of the three incoming gyro arrays for signed `|raw| > 0x200000` (2,097,152 raw LSB ≈ 2.097 after ×1e-6). On trigger it latches, copies **that complete batch** and the next four calls regardless of rest, publishes each only after BIS metadata succeeds, then sets latch 2. Later calls are ignored; the event survives host delays and ring contents do not get overwritten.
- Host CLI `python -X utf8 -m experimental_gyro_untested.full_batch_probe --port COM4 status|arm|disarm|dump --out ...` uses the same strict original-hook disarm check. `dump` refuses while armed and decodes all completed slots.
- Offline tests: 12 new tests for slot encode/decode, guards, strict threshold signed behavior on all three axes, full 500/501/520-sample copies, latch/freeze, bogus BIS, exact assembly bytes, and Unicorn ARM64 emulation. Full suite now **69 tests passed**. Two bugs found during emulator bring-up (destination register overwrote count; threshold constant mismatch) were fixed before hardware use.

### On-camera validation of full batches

1. `full_batch_probe status` on COM4: DC-S9 / 0210, hook original. `arm` succeeded. After 2 seconds at rest state was `0000000000000000` (`count=0, latch=0`): no false trigger from noise. Hook was `B0000014146C2874`.
2. User gently rotated/tilted/twisted. `disarm` restored original hook; state read `0000000200000005`: exactly **five completed slots, latch frozen**. Original instruction verified `B0000014A9BB53F3 B0000004F9412E82` before long download.
3. Downloaded all five slots to `evidence/com4_full_batch_motion.jsonl` (72,111 B). Counts/context order: ordinal0 B/500, ordinal1 A/501, ordinal2 B/500, ordinal3 A/501, ordinal4 B/500. All rows validated marker, pointer, normalizer343003, and passed decoder.

### What the complete batches prove

**Memory order and batch order.** In every gyro axis the array is chronological **oldest at index 0 → newest at the last index**, and ordinals 0→1→2→3→4 are consecutive in time. Evidence is boundary continuity on all three axes:

| Axis | abs(last ordinal i → first ordinal i+1), four boundaries | Typical adjacent-sample abs diff inside batches |
| --- | --- | --- |
| yaw | 21,657; 449,712; 26,818; 805,619 | median 33,921 (quiet 0); 523k–751k (moving batches) |
| pitch | 11,286; 64,341; 48,236; 165,875 | median 105,918–265,086 |
| roll | 16,849; 49,303; 29,278; 44,023 | median ~57k–65k |

Example yaw: ordinal1 ends `-112,294,275`, ordinal2 begins `-111,844,563` (449,712 step, smaller than typical within-batch step), whereas the opposite boundary pairing is ~93,565 only for that one reversal but the other reversals are 113,286,052 / -165,009,434 / 89,880,561 raw counts. Pitch/roll forward boundaries are likewise small, reverse alternatives often 0.7–17 million. The coherent continuation across context switches B→A→B→A→B rules out interpreting the arrays as newest-first or as unrelated axis snapshots. Together with earlier single-axis motion this gives: yaw,pitch,roll arrays are the complete per-call rate histories.

**Raw BIS sampled with each full batch.** Per ordinal (raw X,Y,roll): 0 `(-31343,65664,-49862)`; 1 `(-423699,-42950,332957)`; 2 `(41307,28097,-248226)`; 3 `(367349,-10344,90571)`; 4 `(-416158,-28734,248858)`. Normalizer was 343003 each time, body raw X/Y/roll changed alongside (e.g. ordinal0 `856072,891111,1649978`). These are current BIS/body values at each handler entry, one snapshot per complete gyro batch.

**Handler cadence measurement.** After saving the full ring, re-armed the small counter probe and sampled its wrapped u32 state with host timestamps: count went from 4 to 15 in 10.386 s = **11 calls / 10.386 s ≈ 1.059 Hz**, average ~0.944 s/call. Raw timing list saved as `evidence/com4_handler_cadence.txt`. Typical individual increments ~0.90–0.95 s apart. With ~500.4 samples/call this is roughly **530 samples/s aggregate** (provisional estimate, host polling quantized and context A/B may have minor count variation); it is not yet an on-camera timestamp/clock calibration. Hook was restored via `eq` after measurement and verified original.

**BIS update cadence.** A read-only fast poll (no hook) sampled `S+0x2FC`, `S+0x300`, `S+0x304` at ~3.2 Hz using two `dq` reads per sample, idle 0.03 s. First 35 s attempt saw only zeros; extended 90 s run with user's clear motion captured 58 consecutive nonzero samples from host t=72.171 to89.833 s, median host spacing 0.3097 s. Every consecutive nonzero sample was a different `(X,Y,roll)` triple; examples `(798229,10565,-91230)`, `(-551331,-12921,164837)`, `(240171,928168,55240)`, `(-193520,638630,-272009)`, `(772377,276457,353936)`. Values do not update only when the IMU handler runs (~1.06 Hz): **BIS changes faster than the 3.2 Hz sampling resolution of this test**. Actual update frequency is ≥3.2 Hz and could be higher; a camera-side higher-rate capture at the writer is still needed to resolve it. Evidence `evidence/com4_bis_fast_poll.jsonl` (291 samples, first 72 s zero then motion window). During this test no code hook was armed; final original hook check passed.

### Consequence for sidecar design

The full-batch probe is sufficient to recover every gyro sample for the five latched calls in correct order. It also proves that one current BIS snapshot per handler call is **not** a complete IBIS sample stream: BIS updates at least ~3× faster than the batch call cadence. The next implementation must either (a) hook the actual BIS writer/filter update or a high-rate timer callback and append `{timestamp/counter, X, Y, roll}` on each update, or (b) prove a BIS history ring exists inside S and read it. Then align with gyro by a camera counter (ARM virtual count / hardware sample counter) plus readout timing. The current full-batch slot is a bounded research buffer, not the final S9GYRO2 writer; no per-sample timestamp is stored yet.

## Timestamped high-rate BIS stream implemented

Added `highrate_bis_probe.py` (third RAM-only implementation stage; temporary, research only). It samples the verified raw BIS X/Y/roll fields on every invocation of P06 function **`0x11C43D3F0`** and timestamps each sample with the ARM virtual counter `cntvct_el0`.

### Finding a safe high-rate sampling point

- Static scan found candidate result-copy functions near `0x11C867170`/`0x11C867A00`, but a branch tracer showed the wrapper was never called at rest or during user motion in service mode. Restored its qword exactly; not used.
- P06 `0x11C43D3F0` is a stock high-rate record writer. A branch trace showed 201→529→857→1180→1508 calls at host times 0.403→1.054→1.704→2.356→3.005 s, about **500 calls/s**. Its incoming `x0` was constant `0x118CD8668`, return address `0x11C7B8858`. This function is used only as a high-rate sampling clock; its own large stock telemetry ring was inspected but is not claimed to contain BIS.
- The probe replaces only the low 32 bits at `0x11C43D3F0`, logs, then executes original `adrp x1,#0x11c43d000` and resumes `0x11C43D3F4`. Original qword `0xF942642890000001` was restored and read back after every run.

### Probe layout and guarded behaviour

- Code `0x11E5B8008..0x11E5B80D4` (204 bytes), state `0x11E5B8F00`, ring `0x11E5B9000` with 512 × 24-byte records (12,288 bytes).
- Needs I-cache flush after writing new code. Reused the validated tiny bootstrap once via one real IMU-handler call; scratch `0x11E5B8004` was a one-instruction trampoline back to original IMU continuation. IMU hook restored before installing the P06 target hook.
- Each record `<QiiiI>`: `cntvct_el0` 64-bit ticks, signed raw BIS X, Y, roll, u32 normalizer. State control: write index, total calls, latch (0 wait/1 capture/2 frozen), captured count, counter-frequency field.
- Trigger waits for first nonzero raw `(X,Y,R)`, latches, captures exactly 512 consecutive high-rate invocations regardless of later values, then freezes. IDLE zeros do not consume slots. Wrong BIS pointer skips capture. `disarm_rate_probe` restores only this exact hooked qword and also checks the IMU hook. CLI `highrate_bis_probe.py status|arm|disarm|dump`.
- Nine new tests cover assembly bytes, decode, counter-tick cadence report, pointer guard, latch on first nonzero, continued capture of zeros, freeze at512/no overwrite, partial downloads. Suite was **78 tests passed at that stage**.

### Hardware results

1. First hardware arm: `cntvct_el0` increments, but the target's `cntfrq_el0` reads **0** in this service context. Forced latch at rest captured 512 zero raw triples; timestamps were nonzero and monotonic. This validates timestamp recording independently of motion.
2. Rearmed for motion. User reported USB disconnected but COM4 was still present; `highrate_bis_probe status` showed target armed, latch2, count512, total_calls291168. `disarm` restored originals. Final status: IMU hook original, target original, frozen state retained.
3. Dumped `evidence/com4_highrate_bis.jsonl`: 512 records. Every sample was nonzero; `(X,Y,R)` changed on **all 511 consecutive transitions** (run lengths all 1). Example start `(-2077,-22,369)`, `(-18614,-107,3499)`, `(-35025,-141,6277)`; mid `(272353,23350,-5209)`, `(283635,23000,-6166)`; end `(7151,-5735,-13810)`. Raw ranges X `-877943..559564`, Y `-8604..25269`, roll `-59650..154958`.
4. `normalizer` was constantly **355247** during this capture, not the earlier 343003. It must be read per sample; diagnostic display X/Y scale uses `1048576 / norm`.
5. Counter deltas over 511 intervals: min46398, median47992, mean47999.205, max49986 ticks; strictly positive. `cntfrq_el0=0` means the host must calibrate. Using the observed ~500 Hz call rate gives ~24 MHz; at the **provisional 24,000,000 Hz** calibration: mean interval **1999.97 µs**, min1933.25 µs, max2082.75 µs, capture span **1.021983 s**, sampled rate500.008 Hz. The mean tick interval ~48000 with 500 Hz scheduler is the basis; flag as provisional calibration, raw ticks are preserved for re-analysis. `highrate_bis_probe.py` now uses 24 MHz as observed default when target reports zero and records provenance in JSONL; `--counter-hz` can override. Evidence metadata was updated to the calibrated report.

This is the first **timestamped 500 Hz raw BIS stream** from the camera. It captures a 512-sample active window rather than one value per ~1 Hz gyro batch. Remaining limits: the sampling site is a stock500Hz routine, not proven identical to the final BIS writer; values might update even faster, a single 32-bit snapshot can be inconsistent if a write occurs mid-read, and the counter frequency is inferred rather than reported. We have not yet recorded `cntvct_el0` alongside the full gyro batches in one combined run, so absolute gyro↔BIS phase and frame-readout alignment still need validation. No camera-side sidecar writer yet.

## Shared ARM-counter timestamps on complete gyro batches

Extended `full_batch_probe.py` without changing its slot geometry or trigger logic. The 8 bytes previously unused at slot `+0x38` now store `cntvct_el0` read immediately before writing a captured batch. Source grew 544→552 bytes, decoder/encoder and JSON now carry `counter_ticks`; tests increased from78→**79 passed** (roundtrip plus nonzero monotonic emulated timer).

On-camera run on COM4:

- `full_batch_probe arm` succeeded, state stayed zero at rest, user motion triggered, `disarm` restored original IMU qword. State `0000000200000005` (five slots, latch2).
- Downloaded `evidence/com4_full_batch_timestamped.jsonl` (five complete batches). Context/count order again B/501, A/500, B/501, A/500, B/501.
- Per-slot ticks: **4,049,509,490 → 4,073,530,970 → 4,097,556,032 → 4,121,578,766 → 4,145,602,950**. Strictly increasing. Four inter-call intervals: 24,021,480; 24,025,062; 24,022,734; 24,024,184 ticks. At the provisional24MHz frequency these are **1000.895, 1001.044, 1000.947, 1001.008 ms**, mean **1000.974 ms**. With500/501 samples per batch at nominally2ms/sample, this is a very strong independent consistency check of both the24MHz timer interpretation and500Hz gyro sampling. It does not yet identify the absolute time of each individual sample inside the batch: the timestamp is the handler-entry stamp, not a per-sample hardware capture timestamp, so approximating per-sample time as a linear grid is a hypothesis still needing cross-correlation against high-rate BIS / frame readout.
- BIS state in these slots: norm341932; raw BIS triples and body values vary with motion. `evidence/com4_full_batch_motion.jsonl` from the prior stage remains the older untimestamped archive.

### Same-boot clock continuity with high-rate BIS

The first timestamped BIS file was from an earlier boot epoch (ticks ~88.6 billion). The new gyro stamps were ~4.05 billion, proving **`cntvct_el0` resets/re-bases across a camera reset**; absolute ticks must be treated as per-session, not universal wall time. After the gyro capture, without power-cycling, re-armed `highrate_bis_probe.py` and captured motion again. `disarm` restored both original instructions.

New evidence `evidence/com4_highrate_bis_after_gyro.jsonl`: state total_calls130044, latch2, captured512. Ticks **25,060,932,812 → 25,085,459,800** (span24,526,988 ticks; at24MHz1.021958s, mean interval1999.917µs, sampled500.021Hz). All512 nonzero; all511 consecutive triples changed; normalizer351559 in this run (again different: must always use per-sample norm). Gyro stamps4.049–4.146b and BIS stamps25.061–25.085b are on the same monotonic counter in the same boot: all5 gyro stamps precede the BIS window with gap871.472s from last gyro stamp to first captured BIS sample. This confirms the two hooks share the camera's virtual counter; it is not yet a simultaneous gyro+BIS motion capture because the two RAM rings overlap in scratch and were run sequentially.

Current camera state after final disarm: original IMU hook and original P06 high-rate target verified. No Flash/eMMC/EEPROM written. Next remaining implementation: either run both timestamps concurrently with non-overlapping compact rings, or add a session identifier/clock epoch to final schema; associate each gyro sample inside its batch to a time interval with validated direction; capture frame/display readout markers to map to video rows; then final sidecar writer.

## Simultaneous dual-hook timestamped capture (same motion, overlapping time)

Added `combined_probe.py` as the fourth RAM-only prototype plus offline `combined_analysis.py`. It runs the timestamped full gyro-batch hook and a relocated compact high-rate BIS hook at once. Unit tests for disjoint layout, relocated code reassembly, and latch-gated emulation increased the suite to **84 tests passed**.

### Non-overlapping layout (fixed scratch `11E5B6000..11E5BFFFF`)

- Gyro side unchanged: bootstrap `11E5B6000`, 552-byte code `11E5B6800..11E5B6A28`, state `11E5B7F00`, five6400-byte slots `11E5B8000..11E5BFD00`.
- Compact BIS side placed in formerly unused gap: 212-byte stub `11E5B6A80..11E5B6B54`, state `11E5B6B80`, state+0x100 ring `11E5B6C80..11E5B7880`, **128 ×24-byte records**. Code/states/rings do not overlap.
- Stub source is the verified highrate source with state offset0x0b80, mask0x7f, limit128 and waiting trigger replaced. The new trigger reads the full gyro probe's latch at `B7F04` (offset0x1384 from rate state); before that latch is nonzero it records nothing. Once latched it captures128 consecutive500Hz invocations (~0.256s), then freezes. A branch opcode to relocated entry is `0x1485E5A4`, preserving original high32; `TARGET_HOOK_QWORD=0xF94264281485E5A4`.
- `arm_combined` writes both code/state images and validates bytes, runs one real IMU call through shared bootstrap to flush I-cache, restores original IMU hook, then installs the P06 target hook and finally the IMU hook. `disarm_combined` restores target then IMU and reads both original qwords back. No flash access.

### Development run: hooks concurrent but windows did not overlap

First attempt used the standalone highrate trigger (first nonzero raw BIS triple) in the relocated stub. Both probes captured, but BIS window `47144197326..47150291778` ended before the first timestamped gyro `47172592150` (first gyro stamp was1.183s after BIS start). The hooks were concurrently active, but the128-sample/0.254s BIS window froze before the ~1Hz gyro handler latched. That run was not sufficient for paired phase evidence. Changed the relocated trigger to follow the gyro latch as described above and reran; the ungated evidence was overwritten by the final gated run.

### Final gated simultaneous run

Rest state: gyro count0/latch0; BIS total_calls2912, latch0, count0 while high-rate hook ran. Both hooks armed and both reported code matches. User moved; `combined_probe disarm` restored target and IMU. Frozen final state: gyro `0000000200000005`; BIS total_calls42903, latch2, captured_count128. Final `status`: original IMU, original P06 target, all three code images matching.

Downloaded evidence:

- [evidence/com4_combined_gyro.jsonl](evidence/com4_combined_gyro.jsonl): five complete batches, lanes/counts A/501,B/500,A/501,B/500,A/501.
- [evidence/com4_combined_bis.jsonl](evidence/com4_combined_bis.jsonl):128 records, metadata `trigger="nonzero full-gyro latch at 0x11E5B7F04"`.
- [evidence/com4_combined_summary.json](evidence/com4_combined_summary.json): produced by `python -X utf8 -m experimental_gyro_untested.combined_analysis --gyro ... --bis ... --out ...`; exit0 means containment checked.

Gyro timestamps (ticks): **74368158900, 74392183972, 74416206978, 74440231004, 74464255868**. Intervals24025072/24023006/24024026/24024864 ticks; at provisional24MHz **1001.0447/1000.9586/1001.0011/1001.0360 ms**, mean1001.0101ms.

BIS timestamps (ticks): **74368164576..74374259872**, strictly monotonic. First is **0.2365 ms after gyro stamp T0**; last is at **254.2072ms after T0**; next gyro stamp T1 is **746.8375ms after BIS end**. All128 BIS stamps satisfy `T0 < t_BIS < T1`, so the high-rate window lies inside the first measured gyro handler interval. This is true same-run time overlap.

BIS quality:128 nonzero, every one of127 consecutive triples changed, mean tick interval47994.4567 (~1999.769µs at24MHz), min46700/max49330 ticks, total6095296 ticks (~0.253971s). Raw ranges X140542..466186, Y−6589..17783, roll−258915..−202088. Normalizer **383185** in both the five gyro slots and all128 BIS records (same run state).

Cross-stream BIS consistency: gyro slot0 snapshot at T0 `(466190,17621,−237611)`; first high-rate sample only0.2365ms later `(466186,17600,−237682)`, delta `(−4,−21,−71)`. This near-match directly supports both hooks sampling the same live BIS source struct. BIS values continue varying smoothly through128 high-rate samples.

### What this does and does not establish

The hooks now run together, use the same `cntvct_el0`, and produce overlapping timestamped data from the same motion. The BIS window occupies the first25.4% of the T0..T1 interval. If gyro ord1 samples actually span approximately T0→T1, the BIS samples correspond to its first quarter, but that per-sample boundary/direction hypothesis is not yet validated. Exploratory correlations against candidate gyro axes/offsets were inconsistent and not treated as calibration. Remaining: determine per-sample gyro timestamps and sensor filtering/structural delay, confirm axes/signs for IBIS, add persistent session/epoch id and frame/readout markers, then production hook + sidecar writer. Camera left with both original instructions and no armed probe.

## Offline follow-up: quantitative per-sample gyro timing hypothesis

No new camera writes or motion in this stage. Camera still had original IMU and P06 instructions when rechecked. Extended `combined_analysis.py` (NumPy) and added `tests/test_combined_analysis.py` with three evidence regressions. Full suite in a fresh environment with numpy + optional ARM/parser packages: **87 tests passed**. Regenerated `evidence/com4_combined_summary.json` and emitted `evidence/com4_combined_gyro_timing_hypothesis.jsonl` (2,503 sample rows, explicitly `hypothesis`).

### Grid model and phase constraint

- Gyro handler stamps T0..T4 and batch counts A/501,B/500,A/501,B/500,A/501 fit one continuous **500 Hz grid** with provisional period48,000 ticks =2.000ms.
- Batch atT1 has500 samples in interval T0→T1 of24,025,072 ticks. For a continuous period-P grid, the first-sample phaseδ afterT0 must satisfy δ > interval−N·P = **25,072 ticks=1.044667ms**, δ≤P=48,000ticks2ms, and δ≤interval−(N−1)P=73,072ticks. Counts atT2=501,T3=500,T4=501 all fit the same phase. Grid indices are:
  - ord0: −501..−1 (501 samples, beforeT0)
  - ord1: 0..499 (500, afterT0 beforeT1)
  - ord2: 500..1000 (501)
  - ord3: 1001..1500 (500)
  - ord4: 1501..2001 (501)
- There is no gap or duplicate at any boundary: index increments by exactly one and estimated tick increment is always48,000. This is a strong structural argument for a fixed-rate buffer grid, though not direct hardware per-sample timestamps.

### Cross-stream derivative correlation localizes δ

Compared the127 differences between consecutive high-rate BIS raw triples with the following gyro batch arrays (the window afterT0 belongs to the active next batch):

- **BIS Y difference vs gyro pitch**: Pearson +0.9564 at integer lag0 (+0.9512 lag+1, +0.9118 lag−1); detrended +0.9696. Fractional interpolation of gyro at i+s peaks at **s=+0.43 sample**, corr0.9630, implying first gyro sample **26,316 ticks=1.0965ms afterT0**.
- **BIS roll difference vs gyro roll**: Pearson +0.9866 lag0 (+0.9829 lag+1,+0.9523 lag−1); detrended +0.9399. Fractional peak **s=+0.40 sample**, corr0.9896, implying **24,876ticks=1.0365ms afterT0**.
- First BIS high-rate sample itself is atT0+5,676ticks=0.2365ms. Consensus of the two derivative-phase estimates is **25,596ticks=1.0665ms afterT0**, within the count-derived interval. The lower roll/roll estimate differs from the strict bound by196ticks=0.0082ms, within interpolation/search/filter uncertainty; this is honestly flagged `correlation_estimates_within_count_bound:false` in JSON because one individual estimate is slightly below the strict lower edge, while their mean is inside.
- Estimated tick for sample(ordinal i,index j)=T0+25,596+grid_index·48,000. Estimated microseconds=`3,098,674,354 + grid_index*2,000µs` at provisional24MHz. All predicted samples of batches1–4 lie inside their preceding handler intervals, margins0.022–1.978ms.
- BIS X difference is not a clean instantaneous gyro match: correlations with gyro_yaw +0.913 raw/+0.771 detrended and gyro_roll −0.932 raw/−0.779 detrended; may reflect axis mixing/roll rotation/dynamics. Only Y/pitch and roll/roll same-sign correspondence is reported. Correlation proves temporal association of the derivative signals, not internal filter transfer function, exact hardware phase, or final calibration. Per-sample table must not be consumed as measured timestamps yet.

Artifacts: [summary](evidence/com4_combined_summary.json), [hypothesis timing rows](evidence/com4_combined_gyro_timing_hypothesis.jsonl). Each row carries raw yaw/pitch/roll, grid index, inferred tick/us, uncertainty label. Next: validate phase across another paired run/rates, calibrate axes/sign/scale/filter response using controlled rotations, identify session epoch and frame/readout timing, then final raw sidecar writer.

## Real-recording shadow test (first footage coexistence result)

The user prepared the DC-S9 and a ready SD card. They recorded a stock **baseline before arming**. COM4 status showed original instructions, FW0210. `combined_probe arm` was run while camera idle; status immediately showed both hooks armed, gyro count/latch0, BIS latch0 with rate counter advancing. The user then recorded a second, short **shadow clip with the RAM-only paired probe armed during recording**, moving the camera. They confirmed the clip **recorded and played normally**. No persistent install, no SD writes by our probe, no sidecar embedded in the clip.

Probe result: when checked after recording, gyro state count5/latch2 and BIS latch2/count128 (total_calls70059 at that read,81179 at dump); neither hook was lost or reset by recording. `combined_probe disarm` restored the P06 target and IMU hook; direct qword readback confirmed both originals. COM4 was present for all reads/dumps, then disappeared after the test (only COM3/COM5 were listed when rechecked after verification); restoration had already been confirmed before disconnection.

Evidence downloaded after disarming:

- `evidence/com4_recording_shadow_gyro.jsonl` — five complete timestamped batches, lanes/counts A/500,B/501,A/501,B/500,A/501.
- `evidence/com4_recording_shadow_bis.jsonl` —128 high-rate records with metadata `recording_shadow:true`.
- `evidence/com4_recording_shadow_summary.json` — regenerated analysis with stricter all-count feasibility and explicit support/rejection flag.

### Recording-run measurements

- Gyro handler stamps: **115160909436, 115184933870, 115208960316, 115233005710, 115257028002** ticks. Intervals24024434/24026446/24045394/24022292 ticks = **1001.0181/1001.1020/1001.8914/1000.9297ms**, mean1001.2351ms. Still ~1Hz; one interval ~0.9ms longer than its neighbors, more jitter than non-recording run.
- BIS window **115160916474..115167011886** ticks, first0.29325ms afterT0, last254.26875ms, next gyro stamp746.7493ms after BIS end. Again all128 stamps lie inside T0..T1. All128 nonzero,127/127 consecutive triples changed, mean interval1999.807µs, duration0.2539755s. Raw norm346992.
- Same live BIS state: gyro snapshot atT0 `(172448,18948,971272)` vs first high-rate sample0.29325ms later `(173110,19147,970665)`, delta `(662,199,−607)`.
- Normalizer varied during the run: gyro slot norms `[346992,346992,346992,350535,355044]`, while BIS window norm346992. It matched the overlap but not later slots. This invalidates assuming one normalizer snapshot per multi-sample gyro batch when lens/zoom state changes; per-sample norm capture would be required for final scaling.

### Timing model rejected for recording run

The previous non-recording per-sample hypothesis does **not** transfer automatically. Added strict enumeration of integer-tick phases reproducing all four inter-handler counts. Recording counts still fit a continuous uniform500Hz grid, but only phase `δ∈[275,2880]` ticks = **0.01142–0.120ms afterT0** (2606 possible integer ticks), vs1.0447–2.0ms in the prior non-recording capture. Cross-stream derivative correlation peaks moved to **+6.58 samples** for BIS Y vs gyro pitch (corr0.904) and **+7.40 samples** for BIS roll vs gyro roll (corr0.827), i.e. about13.45–15.09ms delay if interpreted as gyro→BIS lag. Those peaks lie far outside any count-feasible instantaneous sample phase.

Conclusion: the timing/correlation relationship changed under recording (possible recording filter/delay or different association). `combined_analysis.py` now computes the strict count-feasible range, sets `timing_hypothesis_supported:false` and reports the disagreement for this capture; `timed_gyro_rows` refuses to export unsupported timing. The automatically-created invalid recording timing JSONL was deleted; only `com4_recording_shadow_summary.json` preserves the rejected result. The non-recording timing table remains explicitly labeled hypothesis for that capture only. Added a regression test locking recording rejection + normalizer variation. Full suite now **88 tests passed**.

What the shadow test establishes: both RAM hooks and stock recording coexisted for a short clip that played normally; timestamped gyro+BIS data was captured from that recording. What it does not establish: that recording is unaffected in every metric (no independent clip frame/duration/audio check yet), full-clip continuous logging, calibrated recording-mode delay/scale/axes, frame-readout alignment, or persistence. Next work should be controlled recording-mode calibration (single-axis/known-rate motion), continuous buffering/sidecar architecture, and clip integrity comparison.

## Offline uncalibrated Gyroflow preview export

The user tried `evidence/com4_recording_shadow_gyro.jsonl` in Gyroflow and got unsupported file format. That is expected: it is nested research evidence (metadata + five batch records with gyro arrays), not GCSV/Gyroflow telemetry. Added `preview_export.py` and `tests/test_preview_export.py`; no camera access or new camera writes.

Generated `previews/com4_recording_shadow_PREVIEW.gcsv` (Gyroflow IMU LOG v1.3, gyro-only), `previews/com4_recording_shadow_PREVIEW.s9gyro` (v1 intermediate) and `previews/com4_recording_shadow_PREVIEW.meta.json`. GCSV header itself says `UNCALIBRATED PREVIEW`, id `Panasonic_DC-S9_RAM_PROBE_PREVIEW`, scale1.7453292519943295e-08 rad/s/LSB and orientationXYZ. It has8 header lines +2503 sample lines.

- Phase chosen for rendering:1572 ticks afterT0=0.0655ms, within count-feasible inclusive interval275..2880 ticks and chosen nearest its midpoint with whole-µs alignment. It is a formatting choice, not measurement and deliberately ignores the rejected recording-run BIS correlation.
- Timestamps relative first sample0..5,004,000µs, exactly2,000µs apart, with no missing/duplicate sample across the five batch boundaries. Absolute provisional timestamps4797371292..4802375292µs at24MHz.
- Raw mapping `gx←gyro_yaw`, `gy←gyro_pitch`, `gz←gyro_roll`, identity XYZ. Scale assumed raw×1e-6deg/s. These are provisional, not calibrated camera axes/sign/scale.
- Gyro-only: no IBIS/BIS, no frame/readout timing, no recording-mode delay correction. Preview must not be used to evaluate stabilization quality.
- Real `telemetry-parser` accepts generated GCSV: telemetry gyroscope orientationXYZ,2503 normalized samples0..5004ms; first `(26.944629,1.404283,−0.101436)deg/s` matches raw first `(26944629,1404283,−101436)` times provisional scale. Four new tests cover feasible phase window, chosen0.0655ms, flat raw/timestamps and boundary continuity, GCSV warning/header/raw roundtrip, and real parser units/timing. Full suite:**92 tests passed**.

If the app accepts this `.gcsv`, it validates only import/render plumbing for an uncalibrated gyro-only preview. It does not calibrate recording behaviour or produce a final sidecar.

## Clip inspection: P1037686.MOV paired with recording-shadow probe data

User supplied `P1037686.MOV`. Read-only ffprobe/exiftool/ffmpeg inspection; report saved `evidence/P1037686_clip_analysis.json`, clip reference added to preview metadata. SHA256 `3b1908d586e74b4b0ee37212e954684e950004c0186ba3ac6291c91cf7dce000`,596244035 bytes.

- MOV, Panasonic DC-S9 metadata XML, creation `2026-12-21T20:28:22Z`, timecode start13:26:50;15. Neighbor `P1037685.MOV` is4.5045s/135frames, created20:25:18Z; consistent with stock baseline then24.5245s shadow clip P1037686 after arm.
- Video stream HEVC (`hvc1`)5952×3968, yuv420p10le,30000/1001=29.97002997fps,735 frames, duration24.5245s, ~194.5Mbit/s. All735 frame PTS intervals equal1001/30000s (0.0333667s), first0 last24.491133s,49 I/686 P pictures.
- Audio PCM s24be48kHz2ch, duration24.5245s. Full ffmpeg decode of video+audio with `-xerror -f null` exited0/no errors.
- Camera metadata: LUMIX S18-40/F4.5-6.3 at18.0mm, f/4.5,1/60s mechanical shutter, ISO4000, V-Log/V-Gamut, auto continuous AF, **ImageStabilization On Body-only**. Normalizer varied during capture even with recorded focal metadata18mm—cannot assume a fixed scale.
- Streams: only video, audio, data tag `tmcd` (timecode). **No gyro/IMU time-series track exposed.** Exiftool shows static Panasonic `AccelerometerX/Y/Z` fields4/41/279 but no gyro/angular-velocity data. The captured probe evidence is still separate.
- Preview GCSV is not shifted to clip time. Exploratory correlation of low-res frame-difference energy vs log gyro magnitude had a broad maximum at a constant clip-minus-gyro offset~14.66s (Pearson0.646) but split-half correlations0.03 vs0.77 and scene/autofocus motion confound it. This is recorded only as speculative in the clip report, not applied to the GCSV and not validated sync. Controlled motion or frame-level optical-flow alignment needed.

## Controlled calibration — first yaw clip with IBIS off

User set ImageStabilization **Off**, recorded `P1037687.MOV`, and copied it to PC. Exiftool confirms ImageStabilization Off; video still HEVC5952×3968 ~29.97fps at18mm f/4.5 ISO4000. ffprobe:405frames,13.5135s,PCM audio,tmcd only. Full motion-energy inspection shows two horizontal pan bursts around clip2.2–3.9s and6.6–7.9s; phase correlation gives image content shifts dx≈+80px then−71px at120px preview width (opposite pan directions).

RAM paired probe armed onCOM4 while idle, latched on user motion, and captured for clip **P1037687**: gyro state count5/latch2, BIS latch2/count128. `combined_probe disarm` restored both original qwords. Evidence `com4_cal_yaw_ibisoff_gyro.jsonl`, `..._bis.jsonl`, `..._summary.json`. Counts/lanes B/501,A/500,B/501,A/500,B/501. Stamps4096762438,4120785980,4144809148,4168832652,4192857242 ticks; intervals1000.981/1000.965/1000.979/1001.025ms. Norm constant311563 in all gyro slots and BIS. BIS window4096793632..4102888810;128 nonzero.

Calibration signal: only ordinal0 contains the deliberate rotation. Raw ranges ordinal0 yaw **−10,029,067..+10,024,229**, pitch−941,401..983,468, roll9,795..789,169. Following batches at rest: max yaw ~1.1M,max pitch~1.09M,max roll~0.79M. Thus deliberate yaw is overwhelmingly raw array0 (`gyro_yaw`), confirming the channel identity. Ordinal0 chronological waveform starts positive~+10M, crosses zero~sample50, reaches negative~−10M aroundsample112, returns to baseline~+0.95M by~sample140, then flat; likely captured tail of second pan. Coarse phase-correlation direction vs yaw suggests clip-time mapping near7.3s for preview start and same sign, but signed flow during the burst is not clean enough yet to declare axis/sign calibration. Need controlled pitch and roll clips using the same settings; COM4 disappeared shortly after clip copy, so camera/USB must be reconnected before next arm. Original instructions were restored/read back before disconnection.

## Controlled calibration — pitch-intended clip surprises channel mapping

After reconnecting COM4 with originals intact, armed paired probe, user recorded `P1037688.MOV` with IBIS Off (verified via exiftool; still5952×3968 29.97fps,405frames13.5135s,PCM audio). Capture latched5 gyro slots/latch2 and128 BIS. Both originals restored/read back. Evidence `com4_cal_pitch_ibisoff_gyro.jsonl`, `..._bis.jsonl`, `..._summary.json`.

- Counts/lanes A/501,B/500,A/501,B/501,A/500. Stamps4649270550,4673294502,4697316346,4721369428,4745388264; intervals1000.998/1000.910/1002.212/1000.785ms. Norms `[303102,303102,355349,353865,354381]`, again dynamic. BIS window all128 triples **zero** with norm303102; alignment reports unavailable (constant stream), no BIS response during this motion.
- Video affine optical flow (480×320 grayscale, Lucas-Kanade + partial affine): first motion around1.5–2.8s **center dy+106px**, dx≈+5px, cumulative rotation+1.33° (coupled); second around5.3–6.5s **dy−104px**,dx≈−6px,rotation−1.07°. Visually frame45→70 shows camera tilting upward; direction is vertical translation from pitch rotation. This is not roll (rotation small) or yaw.
- Raw gyro: **array0 (`gyro_yaw` label) massive**: ordinal0 −16,029,640..52,542,268; ordinal1 −37,048,475..52,717,142; ordinal2 −38,718,323..1,082,224; then quiet. Array1 (`gyro_pitch` label) max abs per ordinal [1.18M,2.29M,1.12M,0.71M,0.54M]; array2 (`gyro_roll`) [0.91M,1.30M,1.20M,0.74M,0.53M]. So the vertical-tilt rotation physically loads channel0, not channel1. This conflicts with the earlier informal yaw/pitch labels.
- Re-examined earlier screening: old pitch screening had x absmax47.0M mean1.83M AND yabs62.2M mean7.13M (both loaded, uncontrolled); old yaw screening had x117.5M, y5.0M,z3.1M. New clean IBIS-off video-coupled tilts show channel0 responding strongly. Therefore do **not** trust the old human-readable "yaw/pitch" names for gyro arrays. Likely sensor X axis (tilt) is array0; array2 is clearly roll; array1 is likely the other horizontal axis but must be confirmed by a clean in-place yaw clip. Current preview identity mapping gx←array0 may therefore have accidentally placed tilt on gx but vertical sign still needs determination (flow dy positive vs raw yaw sign).
- Yaw calibration clip1037687 is suspect as a gyro-axis test: while video showed large horizontal translation(+314 then−268px), optical-flow rotational component was only~4.5° cumulative and raw channel0 excursion was only±10M (saturated-looking) vs pitch clip52M. User may have translated sideways rather than purely rotating in place. Keep data but do not use it as clean yaw-axis proof. Need redo yaw as true in-place rotation around vertical.

Arm roll clip next; then a clean yaw rotation clip.

## Roll calibration attempt — video+BIS saved, gyro snapshot lost to camera power-off

Armed paired probe; user recorded `P1037689.MOV` (IBIS Off confirmed, 5952×3968 29.97,405frames13.5135s) rotating counterclockwise first as requested. Capture status before disarm: gyro count5/latch2, BIS latch2/count128. `combined_probe disarm` restored both original qwords. BIS evidence saved `com4_cal_roll_ibisoff_bis.jsonl`: all128 triples zero,norm constant; no useful BIS in this pure-roll clip. The roundtrip gyro dump failed with `WriteFile failed` because COM4 disappeared mid-read; user confirmed the camera had been powered off/reset, so frozen RAM slots are gone. No complete `com4_cal_roll_ibisoff_gyro.jsonl` exists. Original firmware was already restored before loss. Need rerecord roll.

Camera optical-flow check of P1037689: strong pure image rotation runs~1.00–2.87s summing **+37.07°** (cv2 positive affine angle; user says counterclockwise first) and~5.84–8.14s summing **−36.89°**; center translation small (~−11/−19 then−23/+18px due slight pivot offset), scale~1. This confirms a clean roll-axis excitation for correlation once gyro is rerecorded.

Serial dump acceleration for next attempt: `_read_qwords/_read_bytes` accept `fast=True` (poll idle0.03s after first output with normal timeout retry on miss); `full_batch_probe` slot downloads use it. Default slow behavior unchanged for safety. Unit suite passes (93 run on system Python, optional modules skipped there). Ask user to stay powered/connected and disable auto-power-off until download confirms.

## Roll retry recovered; yaw retry once again behaved like roll

After reconnect/power-on, originals intact; rearmed and recorded `P1037690.MOV` with IBIS Off. Status count5/latch2,BIScount128; disarmed originals. Accelerated gyro dump succeeded (`com4_cal_roll_ibisoff_retry_gyro.jsonl`,71437 bytes) together with `..._retry_bis.jsonl` all-zero BIS. Clip:13.013s390frames5952×3968 29.97, but lens metadata **19mm f/4.6 1/50s** (handling changed zoom ring vs18mm calibration). Optical flow: first roll run0.434–2.803s sum **+46.74°**, second5.372–6.940s **−41.62°**, center translation small. Gyro raw ranges again surprising: array0 maxabs172.7M (range−172.7M..+100.7M), array1 9.85M,array2 17.18M. So the old simple labels remain unreliable and need resolution from all controls; do not build calibrated preview yet.

Then armed another "clean yaw" attempt. User recorded `P1037691.MOV` IBIS Off, focal20mm f/4.7 1/50,360frames12.012s. Probe count5/latch2,BIScount128. All dump completed via fast path; originals restored/readback. Evidence `com4_cal_yaw_ibisoff_retry_gyro.jsonl`, `..._bis.jsonl` (BIS again all-zero). **Optical flow shows this was still roll-like:** first image rotation +17.70° cumulative frames24–48 (0.80–1.64s), return−19.38° frames171–183 (5.71–6.14s); horizontal center translation only about−4px and−7px, so not a yaw in-place pan. Raw magnitudes during this clip: ord0 laneB yaw19.7M,pitch114.3M,roll84.7M; ord1 laneA yaw32.2M,pitch2.36M,roll0.82M; ord2 laneB yaw21.4M,pitch1.4M,roll0.88M; ord3 laneA quiet; ord4 laneB yaw46.3M,pitch6.8M,roll4.6M. This complex multi-channel loading may help solve sensor axes/orientation but it is not a clean single-axis yaw test.

Need another attempt at true in-place yaw: horizontal scene translation with vertical lines staying vertical. Camera still connected with originals; after saving evidence it was rearmed. User guidance should stress turning whole body/camera around vertical axis, ideally tripod pan head; avoid twisting around lens axis. Do not claim channel labels/calibration until clean yaw obtained.

## Clean yaw retry succeeded (P1037692)

User reported reboot but COM4 still contained the previous armed qwords; `disarm` restored originals, `arm` freshly reset state count/latch0. Both hooks verified before new clip. User recorded `P1037692.MOV` with IBIS Off, focal20mm,f/4.7,1/50,285frames9.5095s. Capture count5/latch2,BIS latch2/count128; originals restored and dump completed in full using fast path.

Evidence `com4_cal_yaw_ibisoff_retry2_gyro.jsonl`, `..._bis.jsonl` (BIS all zero again,norm varied through run), `..._summary.json`. Counts/lanes A/500,B/501,A/501,B/500,A/501. Ticks5706345714,5730375100,5754419522,5778444534,5802468444; intervals1001.224/1001.851/1001.042/1000.996ms. Norms gyro [342765,353411,441516,441516,483801].

Optical flow now confirms **true yaw** this time: first horizontal content translation +113.9px (plus short continuation+8px) around0.90–2.07s, return−78.3px then−26.2px around6.24–6.91s; vertical motion only ~−5/+4px, cumulative in-plane affine rotation small. Raw gyro response dominated channel0 `gyro_yaw`: ordinal0 quiet near0.9–1.1M (pitch had a small initial spike7.2M); ordinal1 negative excursion−12.97M; ordinal2 quiet; ordinal3 huge negative−50.82M; ordinal4 negative−21.57M. Other channels mostly <1.6M. Cross-correlation of raw channel0 against optical-flow center dx peaksr=+0.831 at clip-minus-preview offset c≈2.77s; channel2 anticorrelatesr=−0.814; pitch lower0.515. This gives a usable yaw excitation for calibration. It captured the return half of yaw motion (trigger delay), enough for sign/axis relation.

Now have saved controlled data for vertical tilt (P1037688), pure image-plane roll (P1037690 and P1037691), and true horizontal yaw (P1037692), plus early ambiguous yaw attempt. Next offline: solve actual raw-channel-to-camera angular-velocity mapping (not assume old labels), align each preview via optical flow, then regenerate calibrated GCSV preview and retest in Gyroflow.

## Offline alignment experiment — time-aligned previews tested by Gyroflow CLI; mapping not yet solved

Added `calibration_preview.py` to emit clip-timed GCSV candidates for P1037692 from the count-feasible phase (chosen14310ticks afterT0) and optical-flow offset. Raw0-vs-dx correlation peaks at clip-minus-preview offset c=2.772s (r=0.832); first GCSV timestamp2,772,596µs, 2503 samples every2000µs, coverage2.773–7.776s of the9.51s clip. Added provisional sign/permutation candidates. Real Gyroflow v1.6.3 CLI accepted these GCSVs and rendered 960×640 test outputs.

Important analysis of raw-channel consistency: clean yaw raw0 dominates and correlates dx; but scalar/simple mapping of raw0 to camera axis is not resolved because tilt and roll clips also loaded raw0 heavily. Multivariate linear fits to affine optical-flow velocities explain only ~50–70% variance and coefficients do not collapse to a permutation. This is a real unresolved calibration problem, not something to paper over.

Gyroflow render evaluation (all generated `P1037692_*` outputs removed from source folder after measuring; originals untouched): source optical-flow over284 intervals had mean translation magnitude0.819px/frame, RMS2.229, max10.302, active-window RMS5.064, mean rotation0.025°/frame. All tested previews **increased** translation motion: identity1.168 mean/RMS2.543; swapXY1.174/RMS2.538; other four positive-sign permutations1.156–1.174; seven sign variants of swapXY1.165–1.182. Some slightly reduced mean rotation (0.024 vs0.025) but not a meaningful improvement. Gyroflow's automatic sync on first render found low-quality/ambiguous offsets (~169ms and924ms), so runs were repeated with sync restricted to ±10ms; results were identical/worse. Therefore no corrected preview is validated yet. Time-aligned candidate GCSV files remain explicitly uncalibrated in `previews/P1037692_timed_*.gcsv`; do not treat as final or materially better.

Next round: solve channel mixing/sign and timing against the multiple motion directions; consider Gyroflow optical-flow orientation guessing and check whether raw0 is a mixed/derived quantity. Do not ask user for more motion until existing data is exhausted.

## Round 2 — exhaustive 48 orientation/sign search in Gyroflow, still no improvement

Extended `calibration_preview.py` candidates to all6 axis permutations ×8 sign combinations (48), all with the same optical-flow clip offset2.772s. Rendered every candidate with real Gyroflow CLI at960×640 H.264 (285frames each), measured each output with cv2 LK/affine optical flow at480×320. All temporary render outputs and 54 generated preview files were removed afterwards; original clips remain. `previews/` retains only the original uncalibrated recording-shadow preview.

Baseline raw P1037692 motion: mean translation0.819 px/frame,RMS2.229,max10.302,active-window RMS5.064,mean rotation(active)0.123°/frame. Across all48 orientations, **none reduced mean or RMS translation**: best mean was about0.886–0.888 (permutations120/210 families), still worse than0.819; active-window RMS all≥~5.35 versus5.064. Some variants reduced rotation modestly (e.g identity signs -++ gave active rotation mean0.097, but translation worsened to5.409 RMS). This is not a validated stabilization improvement. Gyroflow's auto-sync on the initial candidate was low-confidence and found offsets~169/924ms; reruns with `-s {"auto_sync_points":false,"search_size":0.01,...}` confirmed auto-sync disabled and used our offset, yet still worse.

Conclusion: simple axis permutation and sign combinations are ruled out as sufficient; the bottleneck is likely raw-channel interpretation/mixing (and/or timing beyond a constant offset). No further camera motion needed yet. Next: compare raw channels against a more direct measure of angular velocity from optical flow (homography / rotation-aware flow rather than affine translation proxy), solve for a full3×3 mixing matrix per clip, inspect whether array0 is a generic motion/magnitude channel, then re-export with a calibrated linear mapping if identifiable. Goal remains active.

## Round 3 — timing export bug found and fixed; raw channel0 validated as yaw rate by integration

Breakthrough diagnostics:

1. Integrating raw channel0 (`gyro_yaw` label) of P1037692 minus baseline0.984×1e6 raw over time at500Hz and converting×1e-6 deg/s gave **−23.53°** total; pinhole prediction at20mm/480px preview (`f_px=266.67`) gives **−109.5px** cumulative horizontal shift. Actual optical-flow cumulative dx over the covered second yaw motion is **−104.9px**; path correlation **0.998** at c2.7s and fitted actual/pred scale **0.987–0.989**. So raw channel0 is a genuine horizontal-yaw angular-rate signal with the provisional1e-6deg/s/LSB scale accurate to ~1%. This is much stronger than derivative correlation.
2. The earlier Gyroflow renders ignored our absolute GCSV timestamps: exporting parsed metadata showed Gyroflow normalized `raw_imu.timestamp_ms` to0..5004 despite GCSV2.772..7.776s. Therefore all previous renders used gyro starting at video0 and were misaligned by2.77s; the negative orientation sweep was confounded. This explains the apparent mapping contradictions.
3. Fixed `calibration_preview.py`: prepend zero-gyro samples at500Hz from t=0 up to rounded real start2,772,000µs, then real samples. Now GCSV first timestamp0 → Gyroflow normalization preserves real start. New candidate has3889 samples total (1386 lead zeros +2503 real), last7,776,000µs. Setting CLI initial_offset did not change exported orientation, so lead-in zeros are the reliable way.
4. Rendered properly timed single-channel diagnostics raw0→each Gyroflow axis/sign. Over gyro-covered frames84..231: original |dx|mean0.804px, dxRMS2.224, dxmax10.297, dyRMS0.149, |rotation|mean0.0248°/frame, rotationRMS0.0715, dx roughness0.609. Best was raw0→gx positive: |dx|mean1.040 (worse), dxRMS2.336, **dxmax9.562 (7% lower)**, **dyRMS0.089 (40% lower)**, **rotmean0.0179 (28% lower)**, **rotRMS0.0493 (31% lower)**, but dx roughness0.767 worse. Opposite sign much worse (dxmax14.175, RMS2.9). Other axes worse vertical/rotation. So raw0→+gx is directionally partial but not a complete fix; likely other raw channels are cross-coupled or mixed and default smoothing retains low-frequency pan.

Preserved only the best properly timed candidate as `previews/P1037692_aligned_yawonly_xpositive_CANDIDATE.gcsv` +`.meta.json`, clearly uncalibrated diagnostic (only raw0 on gx; other channels zero). All other temporary GCSVs/renders removed. Next: add other raw channels with correct timing to see if gx-only was missing servo/cross terms; derive linear mixing against optical-flow angular velocity using fixed alignment. Goal remains active.

### Round 3 follow-up: full channels with validated timing do not materially improve

With lead-zero alignment, tried full-channel candidates keeping validated raw0→+gx and sign choices for other two channels (identity and sign variants). On gyro-covered frames original metrics were: |dx|mean0.804,dxRMS2.224,dxmax10.297,dyRMS0.149,rotmean0.0248,rotRMS0.0715,transMean0.819,RMS2.229,dxRoughness0.609. Raw0-only on gx positive gave |dx|1.040,dxRMS2.336,dxmax9.562,dyRMS0.089,rotmean0.0179,rotRMS0.0493,transMean1.048,RMS2.338,dxRoughness0.767. Full identity gave |dx|1.041,dxRMS2.338,dxmax9.564,dyRMS0.106,rotmean0.0189,rotRMS0.0474,transMean1.054,RMS2.34,roughness0.768; +/- variants nearly identical/worse. So adding other channels does not improve over raw0-only; timing discovery is real and raw0 is a genuine yaw signal with right sign on gx giving ~30% lower rotational motion, but horizontal translation mean/RMS and roughness still worse than original under default smoothing. Not a validated general stabilization preview yet. Only the aligned raw0/x-positive GCSV candidate retained.

Three consecutive goal rounds have ruled out label permutations/signs under the former timing bug, then validated raw0 as yaw with proper timing; remaining blocker is that default Gyroflow correction with available channels does not improve horizontal trajectory. Candidate useful only as a controlled diagnostic, not final. Next possibilities require either tuning Gyroflow smoothing/settings and comparing visually, or new controlled data with accelerometer/stronger pure motions. Marking goal blocked after three consecutive rounds without full validation.

## After user feedback — accelerometer extension implemented and armed

User reconnected camera and reported the aligned raw0→gx-positive candidate on P1037692 "looks good", though the movement was gentle and hard to judge. Original hook state rechecked restored; resumed goal.

Extended `full_batch_probe.py` to copy **8 accelerometer triplets at gyro indices 0,64,...,448** into previously unused96 bytes/slot (`+0x18A0..+0x18FF`, interleaved X/Y/Z int32). Source context accel arrays: `x0+0x1C24`, `+0x2584`, `+0x2EE4`; decoding guarded by `batch_count>=449`, returning empty `accel_samples` on legacy/small batches. Probe grew552→692bytes ending `0x11E5B6AB4`. Relocated combined rate code to `0x11E5B6AE0..0x11E5B6BB4`, state `0x11E5B6BC0`, ring `0x11E5B6CC0..0x11E5B78C0`; trigger relative offset updated to0x1344; target hook branch now `0xF94264281485E5BC`. Added roundtrip and emulator tests proving decimation picks exact expected index values; full suite **95 tests OK** in temp venv with keystone/capstone/unicorn/telemetry-parser/numpy/scipy/cv2.

Armed new gyro+accelerometer full probe on COM4 (read-back code+bootstrap match, originals can be restored via `full_batch_probe disarm`). Status currently count0/latch0 waiting for motion. Requested one new controlled roll clip around lens axis (~40–50° both directions, upright pause between, IBIS Off, centered, within~5s after trigger). No clip captured yet as of this round; awaiting user motion. Do not issue more motion requests until analyzing this capture.

## Accelerometer capture attempt P1037693 — real data, timing still too late

User recorded `P1037693.MOV` (450frames,15.015s,5952×3968 HEVC,21mm f/4.8 1/50 ISO4000). Probe reached count5/latch2. Disarmed (restored=true) and downloaded all five slots to `evidence/com4_cal_roll_ibisoff_accel_P1037693_gyro.jsonl`. Accelerometer fields are real: eight triplets per slot, norm≈9.3–10.0m/s², mainly along accel Y (raw≈−9.8e6), e.g. slot0 first(0.587312,−9.864399,0.380243)m/s².

Optical flow of clip: first roll starts at frame0, about+32.0° over frames0–44, peak≈+1.8°/frame around frame8; quiet frames45–228; second opposite roll≈−36.5° over frames228–278, quiet thereafter. So user moved before the requested pause. Raw gyro capture started only around clip≈0.98s (raw0 vs video rotation-rate corr−0.756 at that offset; raw0 integrates tail with opposite sign), missed most of first roll and ended before second. Gravity stayed within roughly±3°, so filtered accel did not register held orientation. Not sufficient for mapping. Probe was re-armed for a retry (count0/waiting) with explicit instruction: hold still≥2s after recording begins, roll40–50° slowly, hold tilted≈2s, return; one direction enough. No retry clip yet at end of goal round7.

## P1037694 — user timed retry correctly, but record-button impulse triggered probe too early

Downloaded five slots to `evidence/com4_cal_roll_ibisoff_accel_P1037694_gyro.jsonl` after disarming/restoring. Clip20.02s18mmf/4.5 1/60. Optical flow shows no motion until≈8.4s, roll+≈36° around8.5–10.5s, second roll−≈37° around14–15.5s. Probe, however, had already triggered at recording start: only its first samples show a small gyro impulse (raw0 min−10.5M, above old2.1M threshold), then all captured accel stays upright/norm9.8. Five slots filled withinfirst5s, entirely before deliberate motion. Not usable for orientation mapping. Cause is our trigger sensitivity, not user timing.

Raised `FULL_TRIGGER_THRESHOLD` from0x200000 to0xC00000 (12.58M raw≈12.6deg/s provisional), above the10.5M startup impulse but below actual roll rates seen in P1037693. Reassembled full probe (still692bytes), updated emulator fixture motions, **95 tests OK**. Disarmed prior hook, re-armed new threshold onCOM4: count0/waiting, code+bootstrap present. Asked user for one more same recording; new threshold should ignore record-button impulse. No new clip yet.

## Saved evidence

The small JSONL captures are preserved under `experimental_gyro_untested/evidence/`:

- `com4_motion.jsonl`: first slow, non-atomic host-polled screening (not for quantitative decoding).
- `com4_structured.jsonl`: first mixed-direction capture, 34 atomic slots.
- `com4_yaw.jsonl`: 29 atomic slots, yaw-only request.
- `com4_pitch.jsonl`: 51 atomic slots, pitch-only request.
- `com4_roll.jsonl`: 53 atomic slots, roll-only request.

Each atomic JSONL row has the slot `index`, the saved `pointer` (`...db28` = A, `...886c` = B), and `raw` — 16 little-endian dwords copied from `x0`: counter then 15 motion-sensitive values. These are internal RAM observations, not a final sidecar. Final verification after the roll capture: hook at `0x11CAABE30` read back as the original two qwords, and `mlconsole probe` still identifies DC-S9.
