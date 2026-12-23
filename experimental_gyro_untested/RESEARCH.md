# DC-S9 FW 0210 gyro + IBIS capture — firmware research notes

> **On-camera update (2026-12-21):** the earlier "no on-camera tests" statements below describe the original static-research pass. Later tests on a physical DC-S9 (FW 0210, service console COM4) identified the live gyro batch buffers and the raw integer fields behind `bis_info 20` BIS output. See [ON_CAMERA_TEST_LOG.md](ON_CAMERA_TEST_LOG.md) for verified addresses, motion evidence, temporary RAM-only probes and remaining integration/calibration work. Flash/eMMC/EEPROM were not written.

Date: 2026-12-20/21. Scope: `lumix-s9-mod` checkout at `9d9b0e4`, target **Panasonic DC-S9 / MC8259 / FW 0210**. This is offline research; no on-camera writes or recording tests were performed.

## Result in one paragraph

The official V2.10 update contains clear evidence that the image-stabilization stack receives 3-axis gyro data and has extensive BIS/EIS diagnostic code. I found several useful static entry points, including a periodic-looking `issf_imu_main.c` handler and a built-in `bis_adj_gyro.c` diagnostic path that formats a 96-byte record and can write `gyro_yaw.txt` / `gyro_pit.txt`. P05 also contains a debug-record header naming body-stabilization fields `BIS_X(nm)`, `BIS_Y(nm)`, `BISRoll(udeg)` and `DIS_X/Y`; this is evidence for the kind of IBIS data available inside the firmware and suggests units, not a proven raw producer. I did **not** prove which memory holds newly sampled raw gyro or unfused IBIS values, their layout, scale, sign, sample rate, or how timestamps relate to recorded video frames. Those missing facts are the gate for a real logger. No speculative hook or flash/eMMC modification is included in this directory.

## Firmware obtained and verified

The checkout initially had no P05/P06/P09 images (`tools/fw_locate.py` returned none). The official Panasonic download page offered `S9___V21.zip` under a license-acceptance form. The downloaded artefacts were kept only in the local ignored `firmware/` cache, not added to git.

| Check | Value |
| --- | --- |
| Official ZIP | `S9___V21.zip`, 152,907,156 B, SHA-256 `6187173be784c32bdb55258b80a01822d61606ad8e64ed12c831dc6275051052` |
| Inner UPD | `S9___V21.bin`, 172,915,712 B, SHA-256 `598585177df951c760583f05ee36c742a79eb3ace598b6a88a1f2149b2b9f294`; model `MC8259`, BCD `0x0210`, UPD encMode 3 |
| Decrypted P05 | `program`, 46,923,776 B, MD5 `a0f7e22fea6e7ac7aa0fd3cc191fb712` |
| Decrypted + LZ4-unpacked P06 | `compress_pr`, 36,127,440 B, MD5 `048533a331de577fac2bbc2210198a17` |
| Decrypted P09 | `postboot3_r` (first 8,257,536 B component of that name), MD5 `2a328565b8102ccfefa020e430c4c928` |

The SHA-256 and three MD5s match `tools/mls9upd.py` and `firmware/README.md`. This independently confirms the inspected code is the same image family used by the existing project tools. No vendor binary is checked in here.

For extraction, the UPD was treated as read-only. Selected `flags=3` components were decrypted offline with the documented encMode-3 construction (AES-128 key schedule truncated to 5 rounds, per-record IV, final plaintext checked against the TOC SHA-256). P06's decrypted container has `[output_size=0x022742d0, compressed_size=0x00dfab9e]`; the ordinary LZ4 block starts at `+0x800`. This was a local research step, not a new on-camera tool.

## Static findings in P06 (RTOS application)

P06 runtime base is `0x11C336000`; file offsets below convert to VA by adding that base.

### Named source modules and diagnostic surfaces

- `GyroEIS_cpu1.c` (file `0x11609f0`, VA `0x11D4969F0`): referenced by a function around `0x11C43Dxxx` that copies groups of gyro/EIS-related state words into 0x30-byte output records. It demonstrates a processor-side consumer of the data, not the sensor FIFO itself.
- `bis_adj_gyro.c` (file `0x1D24CB8`, VA `0x11E05ACB8`), with strings `%c:\gyro_yaw.txt` and `%c:\gyro_pit.txt`.
- `issf_imu_main.c` (file `0x1DB3CD0`, VA `0x11E0E9CD0`); assertion string `[ASSERT] readGyroSenseData` is in `lensReadCommand.c`.
- Many BIS/EIS debug labels around file `0x1D24C00..0x1D28500`: `GyroYaw`, `GyroPit`, `GyroRol`, `NotchGyro*`, `AccX/Y/Z`, `RawAccX/Y/Z`, `lRawAccel[0..2]`, `GyroDcFormTemp*`, `log_index,apu_count,...`, plus CSV headers for `PRM/BIMC/EIS` diagnostics and `%c:\gyro_yaw.txt`.
- The labels show the firmware has internal gyro/accel representations. They are **strings and references to debug code**, not a published memory map; the unit of a particular field still has to be proven from code/live data.

### IBIS / in-body stabilization evidence

P05 (`program`, base `0x10F925E00`) has an EIS-related CSV format/header at file offset `0x126540` (VA `0x10FA4C340`) naming:

```text
FocalLength(0.1mm),GyroYaw(udps),GyroPit(udps),GyroRoll(udps),
IntegYaw(udeg),IntegPit(udeg),IntegRoll(udeg),
BIS_X(nm),BIS_Y(nm),BISRoll(udeg),
DIS_X(1/64pix),DIS_Y(1/64pix),DIS_REL,LensPosYaw(0.1um),LensPosPit(0.1um)
```

This is the strongest static clue found so far for the in-body correction data: the body image-stabilizer values are plausibly named `BIS_X`, `BIS_Y`, `BISRoll`, with candidate units nanometres and microdegrees. P06 also has EIS debug labels `EIS_ShiftX:%d`, `EIS_ShiftY:%d`, `pers correct`, `SIS(gyro):%d %d um`, and `GyroDcFormTemp*`. These reinforce that BIS/EIS state exists and is consumed, but they do **not** establish:

- which live values are the actual correction applied to a given frame,
- whether a named BIS field is mechanical sensor position or already image-content displacement (the two have opposite signs in Gyroflow's schema),
- axis direction/sign or whether `BIS_X/Y/Roll` are valid for every stabilization mode,
- whether values are sampled per frame, per servo cycle, or interpolated later,
- the relation between the IBIS sample timestamp and actual sensor readout time.

The capture format therefore stores raw X/Y/roll plus explicit scale and three sign bits, and the converter emits Gyroflow `IBISData` only after applying that explicit configuration. Labels alone are not enough to bake signs or scales into camera code.

### The built-in gyro diagnostic path is not yet a usable capture API

At `0x11C7A7374` code registers callbacks through `0x11CBE9810`: one callback at `0x11C7A6F60` sets a flag, and the other at `0x11C7A7380` → `0x11C7A6F80` is a candidate diagnostic handler. The latter:

- reads a pointer from an external global (`0x1163469F8 + 2`), tests bits 6 and 7;
- walks records at `[global + 0x28]` in steps of `0x60` (1200 entries reachable in that loop);
- formats 10 dwords per entry with `%08x,%08x,...`, checks a `'Z'` terminator (0x5a), then selects `%c:\gyro_yaw.txt` or `%c:\gyro_pit.txt` and calls the internal file-output helper at `0x11F149670`.

This is compelling evidence of an existing file-logging mechanism, **but it is not validated**. The controlling global lives at a VA outside the three images I decoded, the callback registration/scheduling is not fully mapped, and the 96-byte record contents have not been matched to raw sensor axes. It may be a calibration/DFT diagnostic rather than a normal recording logger. Calling it blindly, changing its debug flags, or assuming its files are Gyroflow-compatible would be unsafe and scientifically wrong.

### `issf_imu_main.c` handler

Callers at `0x11C7E42D0` and `0x11C7E4360` invoke two substantial handlers in a dispatcher loop around `0x11C7E42C0`. One handler starts at `0x11CAABE30` and contains assertions tagged with `issf_imu_main.c`. It consumes a large caller-provided context (offsets into it reach at least `0xAD38`), uses multiple count/validity fields, converts signed 16-bit values through scale factors, and calls other fusion routines. The handler at `0x11CAABDA0` is a smaller companion.

This is a plausible **integration point for a future capture probe** because it clearly runs on new IMU-related data. It is not yet established that its input fields are unfused raw gyro at full sensor rate. Reading or hooking it now would require more static tracing and then a read-only on-camera probe; our PC-side 116-byte append routine is intentionally independent of this unresolved ABI.

### Nearby precedent does not transfer directly

The open-source [S5 Unlocker](https://github.com/rileydeacon/s5-unlocker) v3.0 `GYROFLOW.S5P` plugin proves that in-camera GCSV sidecars are practical on LUMIX hardware **but only for the original S5/S5D FW 2.9**. Its core:

- reads a stock 500.0 Hz IMU ring *passively*, without changing stock read indices;
- uses 64 slots × 96 bytes, a write index at `+0x1800`, and separate read index at `+0x1804` in that S5 structure;
- names its raw words as gyro `[Yaw,Pitch,Roll]` in micro-deg/s and accel at 16384 LSB/g, then maps them to a right-handed camera frame;
- derives a per-sample microsecond timestamp as `sample_index * 2000` rather than reading a wall clock; the plugin's host writes GCSV in RAM and commits the sidecar after clip stop.

That is a good design reference for what S9 needs (and why our raw format records sequence and timestamp separately). Its addresses, 500 Hz rate, 96-byte layout, scaling, orientation, and SD APIs belong to S5 FW 2.9. **They cannot be copied into an S9 payload and are not encoded in this directory.**

## What remains unknown / required before camera capture

1. **Raw gyro source location:** which S9 buffer/API delivers unmodified three-axis angular-rate samples, and whether `issf_imu_main`'s input is that source or already fused data.
2. **IBIS source and semantics:** which live fields correspond to `BIS_X/BIS_Y/BISRoll` (or the actual post-correction path); sample cadence; valid/invalid markers; units and sign convention in each IS mode. Do not assume the debug CSV fields are the final correction applied to recorded frames.
3. **Record schema and native range:** int16/int32 width, sign/axis order, saturation markers, temperature/drift data for both gyro and IBIS.
4. **Clock:** relation between gyro/IBIS samples and video frame timing. S5's gyro sample-index × 2000 µs is not proof for S9, and IBIS may update on a different cadence than gyro. For a Gyroflow Protobuf sidecar, camera-clock microseconds, per-frame capture windows and correct frame-relative IBIS coverage are mandatory. Raw processing time is not a substitute for sensor sample time.
5. **RAM budget:** raw gyro for a 30-minute take at 500 Hz needs 21.6 MB; IBIS at 100 Hz adds 4.32 MB. Two rings/allocations need safe reservation. No S9 allocator has been chosen or tested. A small first probe should capture seconds in bounded buffers, read them back through the debug path, and only then scale up.
6. **Finalisation and storage:** obtain the actual clip name, freeze/drain both rings without blocking recording, write the 160-byte v2 header + gyro block + IBIS block to the same card/directory, flush safely, and associate with the correct clip. The existing service-mode/SD tools do not provide a verified asynchronous sidecar writer for this logger.
7. **Concurrency:** where to hook/call with IRQ exclusion, cache maintenance, and DMA coherency; none of that is proven by emulated append/finaliser routines. IBIS may be produced on a different task/CPU than gyro, so a shared timebase and ordering need proof.

## Recommended next experiment when the camera is attached

1. **Read-only preflight:** verify the known unmodified bytes at safe P06 addresses; enumerate candidate live state non-destructively. Do not write EEPROM (`0x10F810000..0x10F9163FF`) or Flash/eMMC.
2. **Bounded RAM capture probe:** allocate small scratch rings, feed them from one candidate producer/consumer at a time, and retrieve after a controlled motion. For gyro, compare with a phone/known rotation for rate/sign on all three axes. For IBIS, record a known translation and rotation with stabilization on, correlate the candidate BIS values with the visible frame displacement, and determine whether values are mechanical sensor motion (needs sign inversion) or image-content motion. Capture seconds first, not a full clip.
3. **Calibrate:** start from each producer's actual units (do not assume S5's shift/scale or debug-header units blindly). Record the calibrated gyro `rad/s per LSB` and axis permutation, plus IBIS shift `nm per LSB`, roll `deg per LSB`, and sign bits in S9GYRO2 header fields. Keep all overridable on the PC.
4. **Finalised sidecar on an expendable recording:** only after RAM-only probes agree. Begin with short clips and a spare card. Then run [ON_CAMERA_TEST_PLAN.md](ON_CAMERA_TEST_PLAN.md): A/B video frame timing and card stress, checking for dropped video frames before trusting any log.
5. **Only then** add an OSD/menu switch or feed the raw format into a GyroflowProtobuf producer with real frame timestamps. The host converter and format tests are ready for the data.

No supported camera was connected when rechecked on 2026-12-21 (only COM3 LG USB VCom and COM5 CH340; no `VID_04DA` device), so the five steps above remain unchecked. "Start S9 testing" requires attaching the S9 in the expected service/RAM-only setup; do not substitute the unrelated serial ports.
