# In-camera gyro + IBIS logger for Gyroflow (LUMIX DC-S9, FW 0210)

Writes a motion file next to every clip, straight from the camera, so Gyroflow can stabilize it **without auto-sync**, with the camera's own IBIS **on or off**.

> **中文摘要**：在机内为每段视频写出 `.GCSV`（陀螺仪）与 `.JSONL`（陀螺仪 + IBIS + 卷帘读出时间），Gyroflow 无需自动同步即可防抖。100% RAM-only，不写 Flash / EEPROM，断电即失效；通过服务模式串口装载。已在 DC-S9 FW 0210 真机验证：6K Open Gate 29.97p 与 4K 23.98p（18 mm）。目录名保留 `untested` 仅为兼容导入路径。

**Status (2026-12-22):** works on one DC-S9 with FW 0210. RAM only: nothing is written to flash or EEPROM, and switching the camera off removes it.
The folder keeps its `_untested` name only so imports and links do not break.

| Video mode (18 mm) | Arm options | On camera |
|---|---|---|
| 4K UHD 23.98p, full frame | `--fps 23.98 --frame 3840x2160 --crop 5952x3348 --readout-ms 20.3` | Finished version: 6 clips, all aligned |
| 6K 3:2 open gate 29.97p | `--readout-ms 25` (the other defaults fit) | Finished version: 1 clip of 31 s (`t0=FRAME0`), in sync in Gyroflow, with the same logger code loaded from the SD card ([latent-venus pull request 5](https://github.com/wlxz-v/latent-venus/pull/5)). Earlier: 3 clips with the version before first-frame detection |
| Anything else | – | Not tested |

## What it writes

Next to each `P1030001.MOV`, in `DCIM\103_PANA`:

| File | Contents | Use |
|---|---|---|
| `.JSONL` | Gyro, IBIS position and readout time per video frame | **Gyroflow (Omni) 1.3.0**. Needed whenever IBIS was on. Loaded automatically, ahead of the GCSV |
| `.GCSV` | Gyro at 500 Hz | Any Gyroflow. Only for clips shot with **IBIS off**: with IBIS on it makes the picture shakier |
| `.IBS` | Raw IBIS log | Source data; decode with `ibis_log.py` |

Gyroflow 1.6.3 (NiYien) rejects `.jsonl` files. A lens profile is still needed.

The GCSV's `note` line tells how the start was found: `t0=FRAME0` measured from the first recorded frame; `t0=ESTIMATE` no frame signal, a fixed delay was used; `t0=UNKNOWN` logging did not begin with the clip. Use auto-sync for the last two.

## Use

Needs Windows, Python 3 (developed with 3.13) and the camera in service mode on a serial port (see the repository's main README). From the repository root:

```powershell
python -X utf8 -m experimental_gyro_untested.gyro_logger --port COM4 arm --ibis-hz 250 --fps 23.98 --frame 3840x2160 --crop 5952x3348 --readout-ms 20.3
python -X utf8 -m experimental_gyro_untested.gyro_logger --port COM4 status
python -X utf8 -m experimental_gyro_untested.gyro_logger --port COM4 disarm
```

- Arming takes a few minutes over the serial link and lasts until power-off.
- **Re-arm after changing the video mode.** Frame rate, frame size, sensor crop and readout time are fixed when arming.
- Without `--ibis-hz` only the GCSV is written. Then shoot with IBIS off.
- Electronic stabilization and Boost must be off: their image shifts are not logged.
- Clips can be shot back to back. They wait in memory (up to 8) and are written while the camera is not recording. All waiting clips share 247 s (gyro only) or 106 / 148 / 185 s with IBIS at 500 / 250 / 125 Hz.
- Before switching off, give it time to finish: `status` shows an empty `waiting` list.

## Results

Median frame-to-frame shake left after Gyroflow (Omni), sideways / up-down, in pixels at 480 px image width, camera files unedited, IBIS on:

| Clips | Original | Stabilized |
|---|---|---|
| 6K open gate 29.97p, 3 clips | 0.15-0.32 / 0.06-0.16 | 0.05-0.09 / 0.04-0.06 |
| 4K 23.98p, 6 clips | 0.10-0.52 / 0.13-0.66 | 0.05-0.22 / 0.02-0.25 |

## How it works

| Hook | Address | Rate | Job |
|---|---|---|---|
| Live | `0x11C43D3F0` | 500 Hz | Reads the stabilizer's live gyro and IBIS position with a timestamp; follows the recording flag and the clip number |
| Frame | `0x11EE2AEF0` | once per recorded frame | Timestamps the first frame. Its centre of capture is 17.5 ms earlier |
| Scheduler | `0x11CAABE30` | about 1 Hz | When nothing is recording, asks a camera worker task to write the oldest finished clip |

The first frame has to be measured because the delay after the recording flag varies: in 4K 23.98p it moves in half-frame steps (486, 507, 530 ms).
A recording that starts during a write stops the writer; that clip is written again later. Code is 3.5 KB at `0x11E5B6800`, sample memory `0x11E5C1000..0x11E676000`.

## Known limits

- One camera, one lens (18-40 mm at 18 mm), shutter 1/60-1/200 s. Not tested: other focal lengths, zooming during a clip, 50p/60p, C4K, APS-C, clips over about 45 s.
- A write that was interrupted halfway has only been rewritten in the emulator, not on the camera.
- Focal length, lens name and exposure are not in the files. They are in the MOV's own metadata.
- The IBIS timing in the JSONL is tuned to Gyroflow (Omni) 1.3.0. Another version may need a different value (`IBIS_LATE_US`).
- FW 0210 only. `arm` checks model, firmware and the original bytes at every hook, and refuses otherwise.

## Files

| Path | What |
|---|---|
| `gyro_logger.py` | The logger: camera code (source and assembled bytes), arm / status / disarm, and a PC reference of the exact output |
| `ibis_log.py` | `.IBS` decoder, also to CSV |
| `camera_probe.py`, `full_batch_probe.py`, `highrate_bis_probe.py` | Earlier probes; the logger uses their console access, hook addresses and bootstrap |
| `enc_event_probe.py`, `tick_probe.py`, `fast_gyro_read.py`, `sd_write_probe.py`, `combined_probe.py` | Research tools that found the signals used above |
| `convert.py`, `rawlog.py`, `preview_export.py`, `demo.py`, `capture_core.py` | Earlier offline format and converter |
| `optical_flow.py`, `calibration_fit.py`, `ibis_calibration.py`, `tick_anchor_analysis.py`, `vsync_anchor_check.py`, `analysis/` | Measurement scripts. Clips are read from the folder in `S9_CLIPS` (default `clips`). `analysis/mode_timing.py` measures start delay, readout and sensor area of a new video mode from an IBIS-off clip |
| `tests/`, `evidence/` | Tests and recorded camera data |

Documents: [HANDOFF_REMAINING_WORK.md](HANDOFF_REMAINING_WORK.md) (current state, next steps), [PHASE2_SD_LOGGER_RESEARCH.md](PHASE2_SD_LOGGER_RESEARCH.md) (how everything was found, with evidence), [CALIBRATION_HISTORY.md](CALIBRATION_HISTORY.md), [PROBES_AND_FORMATS.md](PROBES_AND_FORMATS.md), [RESEARCH.md](RESEARCH.md), [ON_CAMERA_TEST_LOG.md](ON_CAMERA_TEST_LOG.md), [ON_CAMERA_TEST_PLAN.md](ON_CAMERA_TEST_PLAN.md).

## Tests

```powershell
python -X utf8 -m unittest discover -s experimental_gyro_untested/tests -t .
```

The logger tests run the real camera code in an ARM64 emulator with the firmware calls stubbed. They need `numpy`, `unicorn`, `keystone-engine` and `capstone`; without the ARM packages those tests are skipped or fail to import. The measurement scripts also need `opencv-python` and `ffmpeg`.
