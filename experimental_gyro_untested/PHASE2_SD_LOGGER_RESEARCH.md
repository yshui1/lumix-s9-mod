# Phase 2 research — whole-clip gyro logging written to the SD card (DC-S9 FW 0210)

Status: **research log, in the order things were found (2026-12-21/22).** Later sections correct earlier ones. For the result see [README.md](README.md),
for the facts to rely on [HANDOFF_REMAINING_WORK.md](HANDOFF_REMAINING_WORK.md).

| If you read | Replaced by |
|---|---|
| §5d, §7: logging the ~1 s IMU batches, tick hook, `ticks` command | §9-11: live gyro in the 500 Hz hook, first recorded frame |
| Fixed start delays (488, 500, 460, 458 ms), "the camera's timing after the flag never varies" | §11: measured per clip |
| §9: IBIS scale with the normalizer, 36 ms lead | §9, P1037727: raw values are nm, 12 ms |
| §9: GCSV cannot carry IBIS, 16-byte IBIS records | §10: JSONL, 8-byte records |

Scripts and previews named here that are not in git were one-off files kept locally.

Images: P05 `0x10F925E00`, P06 `0x11C336000` (ends `0x11E5AA2D0`), P09 `0x11ECF6000`.
Every address is a P06/P09 virtual address unless noted. "Pool" means the literal pool after a
function, reached by `adrp xN, page; ldr xN, [xN, #off]`.

## 1. Free RAM for a whole-clip buffer

- P06 holds a memory-region table at `0x11E15CFE0` (just after SHA-256 constants). Entries are
  `(phys_off, va, va, size)`, and the phys offsets chain contiguously:
  - `0x11E676000` size `0x660000`. A second table at `0x11E15D0A0` copies `0x3C0000` bytes into it from `0x120876000` (a loaded image).
  - `0x11ECD6000` size `0x20000`
  - `0x11ECF6000` size `0x7E0000` (P09)
  - `0x11F4D6000` size `0x20000`; `0x11F4F6000` size `0x1C0000`
- **`0x11E5AB000–0x11E676000` (812 KB), between P06's end and the first declared region, is in no table.**
  A numpy scan of every ADRP page target and every 64-bit literal in P05/P06/P09 finds **no genuine reference** into it. One P06 hit is in data, and 12 P05 hits are undecodable or unused registers.
- The repo already uses `0x11E5AB000–0x11E5BFFFF` as scratch (menu table, CTU arrays, gyro probes), and it
  reads `0xFF` after power-on (docs/03), i.e. the firmware never initialises it.
- **Candidate buffer: `0x11E5C0000–0x11E676000` = 728 KB** ≈ 4 min of 500 Hz × 3 ch int16, or 2 min int32.
  Static analysis cannot exclude dynamic use (heap/DMA). **Must be verified on camera** (§6, step 1).

## 2. Firmware file API (synchronous; must run in a task that may block)

| VA | Role | Evidence |
|---|---|---|
| `0x11CB23F70` | `open(&h, path, mode, flag)`; returns <0 on error | called by all helpers below |
| `0x11CB23C50` | `write(&h, buf, len)` | |
| `0x11CB23BF0` | `read(&h, buf, len)` | |
| `0x11CB23F30` | `close(&h)` | |
| **`0x11CB245C0`** | **`write_file(path, buf, len)`**: open(mode 1, flag 1) → write → close | 33 callers, all BIS/debug loggers |
| **`0x11CB24620`** | **`append_file(path, buf, len)`**: open(mode 3) → `h->vtbl[+0x18](&h, 0, 2)` (seek to end) → write → close | |
| `0x11CB246A0` | `read_file(path, buf, len)`: open(mode 2) → read → close | |

The HJ shell's own file commands (around the `write to %s.` / `cannot open file %s.` messages,
pools `0x11CA5C110`, `0x11CA5EAA0`) call the same `open/read/close`. Those commands (`rx`, `view`,
`script`) are already proven on hardware by this repo, so this API family works with `A:\` paths.
Path syntax: `A:\DCIM\%03d_PANA\P%03d%04d.EXT` (backslashes, drive prefix).

## 3. Deferred-job API, safe to call from the IMU hook

**`0x11CBE9810(func, arg, opt_pair*, int*)`** (26 callers):
- allocates one of 128 job slots (busy bytes `0x116848A80`, 0x50-byte records `0x116848B00`);
- stores `func`/`arg` at record `+0x38/+0x40` and `*int` at `+0x48`;
- checks `0x11C336EB4` (in-interrupt test) and sends the record to the queue whose ID is at `[0x11E0EA994]`,
  via `0x11C33690C` (interrupt-safe send) or `0x11C33625C` (normal send).

So an IMU-side hook can post `writer(arg)`, and the writer runs later in a worker task where the
file API may block. bis_debug itself uses this to schedule its file writers (`0x11C7B9C58`).

## 4. The built-in per-clip BIS telemetry logger (`bis_debug.c`)

Strings at `0x11E05B228–0x11E05B7E0` (P06) include
`%c:\DCIM\%03d_PANA\P%03d%04d.DAT`, `…\P%03d%04d.CSV`, `…\P%03d%04dMOE.CSV`, `%c:\LOG%03d.csv`.

- **Event handler / state machine** around `0x11C7B9598–0x11C7B9C84`. The *start* case runs only if the byte
  **`[0x116AE9AF0 + 0xD10]` ≠ 0** (logger enable). It zeroes counters, latches the folder and file number from
  `0x10F824000 + 0x1A64 / 0x1A84` into `0x11634D292/0x11634D294`, then calls `0x11C7AEF00`
  (sets the active bytes `0x1163473CD/CE` = 1). The *stop* case calls `0x11C7AEF30` (clears active, zeroes `0x116347740`).
  Another case schedules writers through `0x11CBE9810(0x11C7BA0B0, …)`.
- **Sampler `0x11C7AF1A0`**: returns if `[0x116AE9AF0+0xCC8] == 4`. It pulls APU records with
  `0x11C7A8F70(&rec)`, checks that `log_index` is consecutive (otherwise asserts `bis_apu.c` line 0x16FD), and for each
  record while active and `rows < [0x116347730]` it appends a row at
  `[0x116347560] + rows*(ALL+VALID)*4`: `ALL = [0x11634775E]` words from the APU record, then
  `VALID = [0x116347760]` words read through the **pointer table `0x116347660`** (a watch list of int32 variables).
- **`.DAT` writer `0x11C7B9080`** (registered by function pointer at `0x11C7B9D58`): the path is
  `%c:\DCIM\%03d_PANA\P%03d%04d.DAT` (folder and file number from `0x10F824000+0x1A62/0x1A64` or
  `+0x1A82/0x1A84`, chosen by the drive byte `0x10FA4C333`). It writes a text header of `FS:%.3f`, `OFFSET`,
  `DATA_TYPE:int32`, `ALL_COLUMNS`, `VALID_COLUMNS`, `ROWS`, `HEADER:` (names from `0x11634CDD0`/`0x11634CE80`)
  and `GAIN:`, then `write_file(path, [0x11634CF00], ((ALL+VALID)*rows + 0x100)*4)`. A float literal of 1000.0 sits in its pool
  (likely the 1 kHz APU rate).
- BIS label strings elsewhere include `GyroYaw/GyroPit/GyroRol`, `AccX/Y/Z`, `RawAccX/Y/Z`, so APU records
  likely contain gyro. **Unverified.**

Clip naming source (shared with any custom writer): folder and file number halfwords in the settings
RAM at `0x10F824000 + 0x1A62/0x1A64` (or `+0x1A82/0x1A84`). **Read only**: the repo forbids writes in
`0x10F810000..0x10F9163FF`.

## 5. Two routes

**A. Firmware-native (preferred first test).** Set the RAM enable byte `[0x116AE9AF0+0xD10]` and check that the
logger's column counts, buffer and max-rows globals are configured. Record a short clip; the camera writes
`P1037xxx.DAT` itself. Convert DAT → GCSV on the PC first; an on-camera converter can come later. Pros: no
new camera code beyond one RAM byte; 1 kHz; covers the whole clip up to the buffer limit. Unknowns: whether
columns, buffer and pointers are configured outside the factory flow; whether gyro is among the columns; units and timing.

**B. Custom logger.** Extend the existing full-batch probe to append gyro into the 728 KB region throughout
recording. On stop (detected from the latched file number or an event), post a job via `0x11CBE9810` whose
function formats GCSV and calls `write_file`/`append_file` to `A:\DCIM\xxx_PANA\Pxxxxxxx.GCSV`.
Uses the calibration already found (gx = −ch0, gy = −ch1, gz = +ch2, 1e-6 deg/s/LSB). Needs: proof that the region is free,
a recording start/stop signal, and a writer that runs in the job task (stack and cache rules).

## 5b. Read-only on-camera results (2026-12-21 ~23:33–23:45, COM4, probe disarmed)

- **Candidate region `0x11E5C0000–0x11E676000`:** all 182 pages readable (first 16 bytes of every 4 KB page).
  Contents are ~all `0xFF` with sparse single cleared bits in repeating patterns (e.g. `effff7ffffffffff`),
  the signature of never-written DRAM. **After recording a ~10 s clip (P1037703), the rescan was bit-identical
  (0 of 182 pages changed).** Limitation: 16 B per 4 KB sampled (~0.4% coverage), one recording mode. Do a
  dense scan (every 1 KB, `ro_scan.py region_dense`) and a long high-bitrate recording before committing.
- **bis_debug logger not configured:** enable `[0x116AEA800]` = 0, `[+0xCC8]` = 0, row buffer `[0x116347560]` = 0,
  max rows `[0x116347730]` = 0, ALL `0x11634775E` = 0, VALID `0x116347760` = 0, header buffer `[0x11634CF00]` = 0, names = 0.
  **Do not set the enable byte:** with a NULL header buffer the `.DAT` writer would memset/write through 0 at stop.
  Route A would need the factory routine that allocates and configures these (not yet found).
- **Clip number source verified live:** `0x10F825A62` = 0x0067 (folder 103); `0x10F825A64` = 0x1E16 (7702) before
  and **0x1E17 (7703) after** recording P1037703, so after stop it holds the number of the clip just recorded.
  Drive byte `0x10FA4C333` = `'a'` (the code then uses +0x1A62/+0x1A64). The other slot (+0x1A82) = 100 / 0.
- **Job queue idle:** busy bytes `0x116848A80` all 0; queue ID `[0x11E0EA994]` = 0x51.
- Snapshots: scratch `scan_idle.json`, `scan_after.json`, `globals_idle.json`, `globals_after.json` (not durable).

**Conclusion:** Route B (custom logger in `0x11E5C0000+`, GCSV via `0x11CBE9810` → `write_file`) is the viable path.

## 5c. Job-queue contract (verified statically) and the SD write test probe

Worker dispatch `0x11CBE9998`: for a job message, if record `+0x20` (cancel) ≠ 0 it frees the slot; else it calls
`0x11CBE94B0(rec+0x48)` (worker `chg_pri`: 1→0x38, 2→0x21, 0→initial), then **`result = func(arg)`**
(`+0x38/+0x40`), then `0x11C895C30(&rec+0x28, &result)`, which calls `pair.fn(pair.arg, &result)` only if
`pair.fn` ≠ 0 (a NULL pair is safe), and frees the slot. `JOB_POST` failure (all 128 slots busy) in interrupt context
also calls `0x11C895C30(pair, &-1)` (safe with NULL). The RTOS calls are veneers into P05 (`0x11C336EB4` context sense,
`0x11C33791C/0x11C337694` lock/unlock, `0x11C33625C/0x11C33690C` send/i-send). `0x11CEF5C30` is just `dsb sy`.

**`sd_write_probe.py`** (built 2026-12-21, offline-tested, **not yet run on camera**): it reuses the validated
hook and bootstrap (`0x11E5B6000`), with a 200-byte probe at `0x11E5B6800` and state at `0x11E5B7F00`
(+0 status 0/1/2, +4 post_ret, +8 write_ret, +0xC zero, +0x10 len, +0x40 path, +0x80 payload). The first IMU call
posts `JOB_POST(writer, 0, NULL, &zero)`, preserving x0–x8, x30 and sp, and resumes at `0x11CAABE34`. The worker runs
`writer`: `dsb sy; write_file("a:\GYROTST.TXT", payload, len)` and records the return. Later calls only test the
one-shot flag. Tests (`tests/test_sd_write_probe.py`, 10): Keystone byte-equality, Unicorn emulation with
argument-recording stubs (exact contract, register/stack preservation, one-shot, post failure, writer args
and negative error), host arm/refusal. Full suite **120 OK**.

On-camera procedure (camera idle, not recording, spare card):
`status` → `arm` → after ~2 s `status` (expect `writer_done`, `post_ret` 0, `write_ret` ≥ 0) → `disarm` →
`status` (`hook_original` true) → check `A:\GYROTST.TXT` (`view A:\GYROTST.TXT` in the shell, or on the PC).
If status stays `job_posted`, the worker didn't run; disarm and investigate (no retry).

**ON-CAMERA RESULT 2026-12-21 (~23:5x, COM4, camera idle): SUCCESS.** Pre-check `hook_original=true` → `arm` →
3 s later `status`: `writer_done`, `post_ret` 0, **`write_ret` 44** (= payload bytes), `zero_ok`. `disarm` → `restored`,
`hook_original=true`. The shell's `view A:\GYROTST.TXT` (and `a:\…`) printed
`S9 gyro logger: job-queue SD write test OK`. No crash or shell restart. **The full chain (IMU hook → JOB_POST →
worker task → write_file → FAT file on the card) works.** `write_file` returns the byte count. Not yet tested:
writing during recording, long files, `append_file`, and `DCIM\…` paths. Test file left on the card: `A:\GYROTST.TXT` (44 B).

## 5d. Whole-clip logger `gyro_logger.py` (built 2026-12-21; emulator-verified; NOT yet on camera)

- Code: 956 B at `0x11E5B6800` (reuses the bootstrap); control page `0x11E5C0000` (0x600 B);
  ring `0x11E5C1000–0x11E676000`, 6 B/sample (int16 = raw>>12, clamped) → **123,562 samples ≈ 247 s**;
  text chunk buffer `0x11E5B8000` (28 KB, flush at 0x6F00).
- Hook state machine: IDLE → (signal active and drive byte `'a'`) latch folder/file from `0x10F825A62/64`, REC →
  append each A/B batch → (signal inactive) FINALIZE + `JOB_POST(writer)` (post failure → back to IDLE).
  Bad contexts are counted. Full ring sets `truncated` and keeps the first 247 s.
- Worker: `sprintf` path `a:\DCIM\%03d_PANA\P%03d%04d.GCSV` → `write_file(header)` → chunks of
  `"%u,%d,%d,%d\n"` (t = i·2000 µs) via `append_file` → record bytes/errors → IDLE (ready for the next clip).
- GCSV header: `orientation,xyZ` (gx = −ch0, gy = −ch1, gz = +ch2, render-validated), `tscale,0.000001`,
  `gscale` = 4096·1e-6 deg/s in rad/s. t = 0 is the first sample of the first logged batch, i.e. **within ~±1 s of
  record start: use Gyroflow's sync** (the offset is not measured yet).
- Recording signal is **configurable at arm**: active ⇔ `(*(u32*)rec_addr & mask) == value`. **Not yet identified.**
  `arm` refuses unless the hook is original and reads `rec_addr` first. `disarm` refuses while the worker is writing.
- Tests (`tests/test_gyro_logger.py`, 16): layout, control page, header shape, packing/clamping, Keystone byte
  equality; Unicorn end-to-end with Python stubs for `sprintf`/`write_file`/`append_file`/`JOB_POST`: idle
  no-op; A/B 500/501 batches → a **byte-exact GCSV** (multi-chunk); second clip; saturation; truncation at
  capacity; bad context; post failure; append error; other drive slot; register/stack preservation on every call;
  host arm/status and refusals. Full suite **136 OK**.
- Still unproven on hardware: `sprintf` and `append_file` via our code, writing into `DCIM\…_PANA`, the ~3–7 MB
  write time after stop, and behaviour if a new recording starts while FINALIZE is running (that clip is skipped).

### Recording signal — FOUND (2026-12-22, read-only, 3 snapshots of `0x116AE9AF0`+0..0x1000)
Idle (clip 7703) → during a ~90 s recording → after stop (clip **7704**). Words with idle == after ≠ recording include
`+0xD10` 0→**1**→0, `+0xD04` 0→1→0, `+0xCC8` 0→5→0 (plus many timing/AE fields). Chosen:
**`rec_addr 0x116AEA800`, mask 0xFF, value 1** (`gyro_logger.REC_SIGNAL`, the CLI default). Firmware corroboration:
bis_debug gates its per-clip latch on this byte, so it is "recording active", not a logger enable.
**The clip number does not advance at start**: it read 7703 during the recording and 7704 after stop. The logger was
changed so the worker re-reads `0x10F825A62/64` at finalize and falls back to start+1 if it has not advanced yet
(`name_fallback_plus1` in status). The code is now 1028 B, tests 19, full suite **139 OK**.

### First on-camera logger run (2026-12-22, ~17 s clip, P1037705)
- **Logging worked:** 17 batches, 8,517 samples (17.03 s), `bad_ctx` 0, not truncated; stop detected; `post_ret` 0;
  worker ran once; named `P1037705` via the start+1 fallback (the camera had not advanced the number yet).
- **Header write failed:** `write_file` → **−0x7FFFFFF1** (open's generic failure), so nothing was written.
- Isolation with `sd_write_probe` while idle: `a:\GYROTEST.GCSV` (long name at root) OK (28 B);
  `a:\DCIM\103_PANA\GYROTST.TXT` OK (40 B); **the exact path `a:\DCIM\103_PANA\P1037705.GCSV` OK (42 B)**.
  ⇒ Cause: **timing**. Opening right after stop, while the camera is still finalizing the MOV, is refused.
  (Test debris left on the card: `A:\GYROTST.TXT`, `A:\GYROTEST.GCSV`, `DCIM\103_PANA\GYROTST.TXT`, and a *non-gyro*
  42-byte `DCIM\103_PANA\P1037705.GCSV`; the user was asked to delete them.)
- **Fix (code 1184 B):** new state 3 WAIT. After stop, post the writer only when the clip number has advanced
  and 2 more batches have passed (or after a 10-batch timeout). The start number is latched into PREV and the worker names
  from PREV (stable across retries). A failed header open returns to WAIT, up to 3 attempts. `disarm` refuses in
  states 2/3. Tests 22 (+timeout, retry, give-up, re-record during WAIT ignored); full suite **142 OK**.

### Second on-camera run with WAIT (2026-12-22, ~15 s clip) — **FIRST IN-CAMERA GCSV**
Status after stop: `idle`, `clips_done` 1, **7,516 samples (15.03 s)**, 15 batches, `bad_ctx` 0, not truncated;
`wait_batches` 2, `settle_batches` 2 (the number advanced within 2 batches, then settled 2), `open_retries` 0,
no +1 fallback; `post_ret` 0; header 222 B; **171,815 B total** to **`a:\DCIM\103_PANA\P1037706.GCSV`**, `append_err` 0.
Disarmed, `hook_original=true`.

**Validation on the PC (P1037706.MOV 14.014 s + P1037706.GCSV):** well-formed (8 header lines, 7,516 rows, 2 ms step,
LF only). Fit against optical flow: **gyro t0 = video t0 − 0.720 s**; rot~ch2 R² 0.92, gain 0.91 (3-axis fit 0.97),
consistent with the calibration. dx/dy R² 0.44/0.29 on this mixed-motion clip.
User report "doesn't seem to work" is explained by the offset. Gyroflow CLI renders (960×640, flow RMS per frame):
original rot/dx/dy 0.181/0.89/0.94; **as-is, no sync 0.206/1.32/1.58 (worse)**; as-is shifted −0.72 s
0.110/0.75/0.74; **as-is with Gyroflow auto-sync (`search_size` 3 s) 0.109/0.74/0.74**.
⇒ The data and mapping are right; **t0 is the problem**. Workaround: use Gyroflow's auto-sync.
Root cause: the flag is polled once per IMU batch (~1 s) and each batch holds the preceding ~1 s of samples, so the first
sample precedes the first frame by roughly 0–1 s, varying per clip. Fix options: finer start detection (a faster hook or a
record-start timestamp in firmware state), or at least a centred default shift once more clips give the distribution.

## 7. Precise record-start anchor (research 2026-12-22)

**Reference: SIGMA fp "fpSup"** (https://github.com/ijigen/fpSup, notes `projects/gyro-sup/notes/GYRO_RESEARCH.md`,
`ONCAMERA_GCSV_AND_LENS_PROFILE.md`, `STREAM_DROP_INVESTIGATION.md`; author's claims, fp FW 5.02). It injects ARM
code via AutoRun into RAM, drains the OIS coprocessor's gyro ring, and writes per-clip GCSV in-camera. **Timing:** its
samples have no timestamps (position = time, about 2499.47 Hz measured), with one anchor per take. The anchor is
the **`rec_trigger` record-start hook, which fires 6.3 ms on average (12 ms max) from the first frame's exposure.**
A **VD (frame-exposure IRQ) hook** counts frames. The file-write event is explicitly rejected as an anchor (lag varies).
Also reported: autosync failed on some short clips, SD lock contention caused drops (fixed by a lower rate),
and 2–3 s are needed between takes.

**S9 findings (static):**
- No direct stores to `+0xD10` exist in P06 (45 readers only). The writer is probably a struct copy or another CPU, so it is hard to hook.
- bis_debug state machine `0x11C7B94C0` takes **no argument**; it switches on its own state `0x11634CAA4`
  (state 1 = check `+0xD10` and latch per clip; state 7/10 count to **0x1E = 30** ticks). It is called only from
  `0x11C7C1DB0` (bis_debug tick, `sub sp,#0x550`), which is called only from **`bis_sync.c`** main `0x11C7E16D0`
  (drains APU records via `0x11C7AA800`). That is tail-called by the wrapper `0x11C440F10` (gated by `[0x11594E776]`), called
  from **two sites in a camera-wide periodic routine `~0x11CC7F680`** that runs a dozen subsystems in turn and also
  reads `+0xD10`.
- Hypothesis: this chain is **per video frame** (bis_*sync*, the 30-tick counter). Unverified.

**IMU context A dump (read-only, 44 KB, idle, 430 s):** after the six 0x960-stride gyro/accel arrays and the count at
`+0x3844` (433 at read time) there is a small block at `+0x3848`, mostly zero 0x960 blocks, and one int16-pair array at
`+0x6728` (~0x2993 ≈ 10,643, slowly varying, probably temperature). **No per-sample timestamp or frame-marker array**:
the longest monotonic run is 52 words. Sample timing must come from the batch `cntvct` stamp plus the 2 ms grid.

**Proposed anchor:** a second RAM hook at the bis_debug tick (or the bis_sync main). On every call it bumps a
counter. On the first call that sees `+0xD10`=1 after 0, it stores `cntvct_el0`; on the first call that sees 0 after 1, it
stores that too. The logger then converts `t_rec_start` to a sample index using the IMU batch's `cntvct` stamp and the
2 ms grid (count-feasible phase, ~±1 ms), and starts the GCSV at that sample (t = 0 = first frame ± one tick).
**Step 1 (on camera):** install the counting hook alone and read it twice ~10 s apart (idle and recording) to measure the
call rate. If it is ~30/60 Hz, the anchor is good to one frame; if ~1 Hz, look for the VD IRQ instead.

**Counting hook `tick_probe.py` (built 2026-12-22; emulator-verified; not yet on camera):** it patches the first
instruction of the bis_debug tick `0x11C7C1DB0` (original qword `0xA90C53F3D11543FF`, checked before patching)
to `b 0x11E5BF000`. The 208-byte trampoline runs the displaced `sub sp,sp,#0x550`, does a one-time
`ic iallu; dsb sy; isb`, then counts calls, min/max inter-call interval (cntvct), calls while recording, and the cntvct/call
number at the rising and falling edges of `0x116AEA800`, then returns to `0x11C7C1DB4`. It uses only x9–x14.
Counters are at `0x11E5BF800`, clear of the logger's text buffer and control page. CLI: `status | arm | disarm | rate --seconds N`.
Tests 7 (assembly bytes, layout and patch word, emulated counting, single flush, edges, register/stack preservation, host
arm/disarm and refusals). Full suite **149 OK**.

**On-camera result (2026-12-22, P1037707, hook armed → recorded → disarmed, `hook_original=true` after):**
- No crash. Idle (live view): **59.94 calls/s**, intervals 16.54–16.84 ms. While recording: **29.97 calls/s**
  (the clip is 30000/1001 fps). The tick follows the frame clock: live-view rate when idle, video rate when recording.
- Recording edges seen once each: rise cntvct 4,241,198,058 (call 7,389), fall 5,499,660,026 (call 8,964).
- Flag span **52.436 s / 1,575 ticks**, the clip is **51.552 s / 1,545 frames**: the flag is high for **30 frames
  (~1.0 s) longer than the video**. The split between an early rise and a late fall is not known yet.
- The timer is 24 MHz (cntvct span ÷ 24e6 = 52.436 s, consistent with 1,575 ticks at 29.97 Hz).

**Next (open):** one run with the tick probe AND the logger armed (no address overlap: tick code/ctrl at
`0x11E5BF000/0x11E5BF800`, logger text buffer ends at `0x11E5BF000`). The logger's `T_FIRST` (cntvct at the first
logged batch, whose ~500 samples end at that moment), the tick `t_rise`, and the PC optical-flow offset of video frame 0
inside the GCSV together give the fixed lag from rise to first frame. If that lag is constant, the logger can trim
the GCSV to the first frame by itself (rise cntvct + lag → sample index via `T_FIRST` and the 2 ms grid).

**Combined run (2026-12-22, P1037708, logger + tick armed together, both disarmed and restored after):**
- Logger: 9,519 samples (19.04 s), 19 batches, GCSV 213,676 bytes written on first try, named P1037708 (no fallback).
- Tick: rise cntvct 20,512,252,786 (call 6,456), fall 20,965,104,358 (call 7,025): 569 ticks / 18.869 s.
  Video: 540 frames, 18.018 s at 30000/1001.
- Logger `T_FIRST` (first logged batch) = rise + 0.485 s.
- Optical-flow offset search (`analysis/P1037708_affine.npy`, R² rot/x/y 0.87/0.65/0.82, single sharp peak):
  **GCSV sample 0 is 0.990 s before video frame 0** (P1037706 was 0.72 s: the lead varies per clip, as expected).
- Assuming the first batch's ~500 samples end at `T_FIRST`: **first frame ≈ rise + 0.477 s (~14 frames)**,
  last frame start ≈ fall − 0.407 s. Any constant batch-delivery latency is absorbed into this lag.
- Trim rule if the lag is constant: first GCSV sample index k0 = (n_first − 1) − (T_FIRST − rise − LAG) / 2 ms
  (here 499 − 4 = 495 samples dropped = 0.99 s).
- Second combined run **P1037709** (945 frames, 31.53 s; 16,525 samples, 33 batches, 378,188 bytes, first try;
  both hooks disarmed and restored): GCSV lead **1.156 s** (R² 0.90/0.64/0.69, sharp peak), `T_FIRST` = rise + 0.341 s,
  **first frame = rise + 0.499 s**, last frame start = fall − 0.419 s.
- **LAG across two clips: 0.477 s and 0.499 s → 0.488 ± 0.011 s (~14.6 frames at 29.97).** The spread is under one
  frame (33 ms) and of the size expected from the rise being seen at the next 16.7 ms live-view tick plus batch
  timing jitter. The stop side also agrees (0.407 / 0.419 s). The GCSV lead itself varied 0.72 / 0.99 / 1.16 s,
  so a fixed trim without the rise timestamp would not work.
- Still to do: build the trim into the logger (tick hook merged in, rise cntvct in the control page, worker skips
  k0 samples) and confirm in Gyroflow without auto-sync. Only tested at 29.97p; other frame rates may differ.

**Frame-0 cut built into `gyro_logger.py` (2026-12-22; emulator-verified; not yet on camera):**
- `arm` now also patches the tick site `0x11C7C1DB0` with `b tick_entry` (inside the logger blob, code 1,456 bytes,
  `tick_entry` = `0x11E5B6D3C`). It refuses if the tick site is not original (e.g. `tick_probe` still armed);
  `disarm` restores both sites. The tick code uses only x9–x13, flushes the I-cache once, counts calls, and stamps
  cntvct at each rising edge of the configured recording signal into the control page (`C_T_RISE` 0x88).
- IMU hook: stores the first batch's sample count (`C_N_FIRST` 0x98) and, at stop, latches the edge into
  `C_T_RISE_CLIP` (0x90), so a new recording started during WAIT cannot change it.
- Worker: skip = ((n_first − 1)·48,000 + lag + 24,000 − (T_FIRST − rise)) / 48,000 (24 MHz ticks, rounded to the
  nearest sample); the GCSV starts at that sample with t = 0. No cut (`cut.ok = false`, full file) if the edge is
  missing, later than the first batch, more than 1.5 s before the first batch, or the result is out of range.
- Lag is set at arm time (`--lag-ms`, default 488; **raised to 500 on 2026-12-22** after the P1037710 Gyroflow check) and stored in `C_LAG` (0xA4). Status shows `cut` and `tick` blocks.
- Tests: 7 new (edge stamped once and latched at stop, exact cut output for an early and a late first batch,
  no-cut fallbacks, the reference formula reproduces the P1037708/9 leads within 13 ms, tick branch target,
  arm refusal and tick restore). Full suite **156 OK**.
- **On camera (2026-12-22, P1037710, 660 frames / 22.02 s):** both hooks armed, no crash; 11,521 samples logged,
  first batch 509 samples ending 0.428 s after the edge; **cut ok, 538 samples (1.076 s) dropped**; GCSV 247,957 bytes,
  10,983 rows from t = 0; both sites restored after disarm (`hook_original=true`, `tick_hook=original`).
- Optical-flow check of the cut file: best offset **−0.016 s** (GCSV t = 0 is 16 ms, half a frame, before frame 0);
  R² roll 0.856 at the best offset vs 0.775 at 0. Implied edge → frame-0 lag for this clip 0.504 s.
- Lag over three clips: 0.477 / 0.499 / 0.504 s → mean **0.493 s**, spread ±14 ms (the edge is only seen at the next
  16.7 ms live-view tick, plus first-batch timing jitter). The residual is within about half a frame.
- User check in Gyroflow (own lens profile `Panasonic_Lumix S9_Lumix 18-40__5k_3by2_5952x3968-29.97fps.json`):
  auto-sync still improves the result; it found **three sync points all around −14 ms**, agreeing with the −16 ms
  optical-flow figure. A constant offset (no drift between the points) means the 500 Hz time base is right and only
  the lag is ~15 ms short for this clip.

**Lag 500 ms on camera (2026-12-22, P1037712, 585 frames / 19.52 s):** both hooks restored after disarm. 10,019 samples,
first batch 510 samples ending 0.619 s after the edge, cut ok (450 samples). Optical flow: best offset **+0.041 s**
(GCSV t = 0 is 41 ms after frame 0; R² roll 0.60 at best vs 0.31 at 0); **Gyroflow auto-sync +40 ms**. Implied lag
0.460 s. (P1037711 was recorded before arming finished; it has no GCSV.)
- Edge → frame-0 lag over four clips: 0.477 / 0.499 / 0.504 / 0.460 s — **spread 44 ms, not constant enough.**
- The gyro side is not the cause: in all 17 full-batch captures each batch ends within ±1 ms of a 500.0 Hz grid
  (fitted 499.95–500.12 Hz), and the uncut GCSVs show no stalls, repeats or jumps in the first second. First batches at
  record start can hold 509–510 samples (later ones 500/501), still continuous.
- So the variable part is between the software flag `0x116AEA800` going high and the first encoded frame.
- With 500 ms the residual on these clips would be +23 / +1 / −4 / +40 ms. Gyroflow sync with a small search range
  (±100 ms) is still needed.
- Next idea: anchor on the frame clock instead of the flag. Record per-tick timestamps around the edge (a small ring,
  frozen ~2 s after it) to see where the tick interval changes from 16.7 ms (live view) to 33.4 ms (recording) and
  whether frame 0 sits a fixed number of ticks after that change.

**fpSup comparison (notes read 2026-12-22):** fpSup also rejected polling the recording flag (470–570 ms late) and the
file-write event; its anchor is a hook inside the fp's movie-record routine (6.3 ms mean / 12 ms max from the first frame,
6 runs). Its VD-interrupt hook only counts frames. As of its latest notes that anchor was not yet in the shipped logger
and no Gyroflow residual is reported.

**Tick timestamp ring built into `gyro_logger.py` (2026-12-22; emulator-verified; not yet on camera):** the tick hook
now writes every tick's cntvct into a 256-entry ring at `0x11E5BF000` (2 KB, between the text buffer and CTRL).
At the rising edge it records the position (`C_RING_RISE_POS` 0xB8 = 1 + position) and stops writing 119 ticks later
(`C_RING_AFTER` 0xB4, freeze at 120), keeping ~136 live-view ticks before the edge; a falling edge resumes capture.
Code 1,548 bytes. New CLI `gyro_logger ticks --out X.json` (reads 2 KB + CTRL, reports the first interval > 25 ms at or
after the edge as the clock switch). `tick_anchor_analysis.py <clip> X.json` locates frame 0 on the 24 MHz clock
(GCSV first kept sample + optical-flow offset) and reports it relative to the edge, the switch and the nearest tick;
results append to `analysis/tick_anchor.jsonl`. Tests: 5 new (ring order, freeze/resume and edge position, switch
detection, frame-0 formula, tick relation). Full suite **161 OK**.
Per clip: arm → record → `ticks --out` (before disarm, before the next recording) → disarm → copy MOV+GCSV → analysis.

**First ring run, P1037713 (2026-12-22): ring data lost.** The first design resumed capture at the falling edge, and the
ticks after the stop overwrote the start before it was read. Fixed: the ring now stays frozen until `ticks` reads it and
clears `C_RING_AFTER` (qword writes at 0xB0/0xB8, only when frozen); a later start while frozen is not recorded, but the
cut still uses the new edge. Code 1,544 bytes, suite **162 OK**. Side finding: the tick stalled for **4.29 s** around
the stop (likely file close). The GCSV was fine (11,020 samples, cut 683, first batch 509 samples 0.150 s after the
edge); optical offset **+0.039 s** (R² roll 0.95 at best vs 0.81 at 0), implied lag **0.461 s**.
Lags so far: 0.477 / 0.499 / 0.504 / 0.460 / 0.461 s — possibly two clusters ~40 ms apart (about one 29.97p frame).

**Ring run 1, P1037714 (2026-12-22): captured.** Ring frozen with the edge at index 136; intervals 16.3–17.0 ms before,
then **33.1–34.1 ms from 5 ticks (83 ms) after the edge** (`evidence/ticks_P1037714.json`). GCSV 11,012 samples, cut 536
(first batch 501 samples, 0.428 s after the edge). Optical offset **−0.003 s** (R² roll 0.95), so the 500 ms lag fit this
clip; implied lag 0.503 s. **Frame 0 − switch = 0.420 s** (12.6 recording ticks; nearest tick is the 13th after the
switch, 13.7 ms after frame 0). Logged in `analysis/tick_anchor.jsonl`. Both sites restored after disarm.
Needs 2–3 more clips: the switch is a better anchor only if frame 0 − switch stays constant where frame 0 − edge did not.

**Ring run 2, P1037715 (2026-12-22, logger left armed; ring read and reset):** switch again **exactly 5 ticks (83.2 ms)
after the edge**; GCSV 11,011 samples, cut 391 (first batch 501, 0.719 s after the edge); optical offset **+0.042 s**
(R² roll 0.95); implied lag 0.459 s; **frame 0 − switch 0.376 s** (vs 0.420 s on P1037714; nearest tick 11th after the
switch, frame 0 8.4 ms after it).
- **Conclusion: the clock switch is rigidly tied to the flag edge (5 ticks / 83 ms both times), so it carries the same
  timing as the edge and does not explain the variation.** Frame 0 − edge (and − switch) varies by ~44 ms between clips,
  and frame 0 does not sit at a fixed phase of the tick (12.6 vs 11.3 recording ticks after the switch).
- Edge → frame-0 lag over seven clips: 0.477 / 0.499 / 0.504 / 0.460 / 0.461 / 0.503 / 0.459 s → range 0.459–0.504.
  The variable part is downstream of both the flag and the frame-clock change (encoder start / first kept frame), or in
  something neither anchor sees. A lag of ~482 ms (mid-range) would bound the error to about ±23 ms on these clips.

## 8. Encoder-side anchors (fpSup-style), static research 2026-12-22

Goal: an event tied to the first encoded frame, like fpSup's `rec_trigger` in the fp's movRec. Default lag stays 500 ms.

- The bis_debug tick takes no frame data (reads only mode globals at `0x10F876000`+); dead end for timing.
- The recording flag's writer was not found: no `str*`/`stp` with base `0x116AE9AF0` and offset 0xD10 (the two `strh …#0xd10`
  hits are other structs: `0x11C81BE20` writes +0x2D10, `0x11C80FD9C` is a serializer). Likely set via a computed pointer
  or block copy.
- **P09 holds the C++ media framework (VCL = video codec layer, STC = stream controller)** with names in assert strings.
  They are referenced as `adrp` + two chained `add`s from out-of-line assert stubs; the real bodies are the code that
  branches to those stubs (`scratchpad/xref2.py`, `callers.py`). Found:

| Function | Entry | Notes |
|---|---|---|
| `VclAVInputManager::Callback1stVSync(VP)` (static) | `0x11EE24E80` | per-vsync callback; checks the instance against a table at `0x121608B10` (14 slots), then calls its virtual `notifyFirstVsync` (vtable +0xB8). Entry `str x30,[sp,#-0x10]!`. `Callback2ndVSync` is the sibling right after it. |
| `VclAVInputManagerRec::notifyFirstVsync()` | `0x11EE2AEF0` | recording input's vsync handler; frame-skip counter at `this+0x74C/+0x750`, flag `+0x711`. Entry `stp x19,x20,[sp,#-0x40]!`. |
| `VclAVInputManagerRec::notifySecondVsync()` | `0x11EE2A490` | sibling. |
| `VclDirectorEncMov::onEncStart(const VCL_ENC_START_INFO&)` | `0x11EE5D8B0` | encoder start; when `this+0x2E0 == 2` it reads a **u64 from the start info** (`[x1]`), stores it at `this+0x2E8` and adds `this+0x2F0` to it: a start time/PTS adjusted by an offset. Entry `stp x19,x20,[sp,#-0x30]!`. |

- Read-only check on the camera: the first 32 bytes at all three entries match the P09 image (P09 runs at `0x11ECF6000`).
- Next: an event-log hook on these entries (cntvct, site, x0, x1, and the start-info u64 for onEncStart) into a ring that
  freezes after the flag edge, run alongside the logger so each clip's frame 0 (optical flow) can be compared with
  (a) the onEncStart time and its u64, (b) the first recording-input vsync after the edge.

**Event-log hook `enc_event_probe.py` (built 2026-12-22; emulator-verified; not yet on camera):**
- Patches 5 P09 entries (all 8-byte aligned, original qwords checked against the camera and the image):
  `Callback1stVSync` 0x11EE24E80, `Callback2ndVSync` 0x11EE24F10 (static, all input-manager instances),
  `Rec.notifyFirstVsync` 0x11EE2AEF0, `Rec.notifySecondVsync` 0x11EE2A490 (vtable 0x11F292AA0/AA8, matching the
  callbacks' +0xB8/+0xC0), `EncMov.onEncStart` 0x11EE5D8B0 (vtable slot 0x11F2974D0).
- Code 392 bytes at `0x11E5BF800` (5 × 24-byte stubs: displaced instruction, site id, resume address, `b common`);
  control page `0x11E5BFE00`; ring 1024 × 32 B at `0x11E66E000` (the logger's last 32 KB: arm the logger with
  `--capacity-s 236`; the probe refuses to arm if the logger's capacity reaches the ring).
- Common code uses x9–x15 only, flushes the I-cache once, counts calls per site, reserves ring slots with
  `ldaxr/stlxr`, logs (cntvct, site | rec<<8, x0, x1), detects the flag edge itself and freezes 639 events after it
  (~385 earlier events kept). onEncStart also keeps its own record (time, x0, x1, `[x1]`, `[x1+8]`, flag, count).
- CLI: `status | arm | disarm | dump --out X.json` (dump prints per-site counts, first event of each site after the
  edge, onEncStart − edge, and resets the ring when frozen). Logger CLI gained `arm --capacity-s`.
- Tests 11 (layout, assembly, stubs/patch words, originals vs P09 image, every site logs and resumes with
  x0–x8/x16/x17/x19/x20/x29/x30 and the displaced stack effect checked, onEncStart record, edge/freeze/no-fake-edge reset,
  host arm/disarm/refusals/capacity check). Full suite **173 OK**.

**First on-camera run, P1037716 (2026-12-22; 660 frames / 22.02 s; logger at 236 s + event hook; both disarmed and all
7 sites restored after):**
- No crash. Idle (live view, ~10 s and two reads): **0 calls on all five entries**. Recording: 665 calls on each of the
  four vsync entries, **1 call to `EncMov.onEncStart`** (1.09 s after the first recording vsync; start-info u64s both 0).
- The vsync callbacks fire once per recorded frame (33.2–33.6 ms apart), the 1st/2nd pairs within 20 µs of each other,
  same instance `0x11353D4B0`. The first one is the first event of the recording. 665 vsyncs vs 660 frames in the MOV.
- Ring read: only the first 128 events (4 KB; a full 32 KB dump exceeds 300 s over serial) → `evidence/events_P1037716.json`.
- Frame 0 (GCSV + optical flow; offset +0.039 s, R² roll 0.84): **flag → frame 0 0.461 s; flag → first recording vsync
  0.475 s; frame 0 − first recording vsync = −14.2 ms** (frame 0 is nearest the first vsync, not a later one).
  onEncStart is ~1.1 s after frame 0 — not a start anchor.
- If frame 0 − first recording vsync stays constant across clips (where flag → frame 0 varied by 44 ms), the first
  `Rec.notifyFirstVsync` after the flag is the anchor. Needs 2–3 more clips.

**Second event-hook run, P1037718 (630 frames; both hooks disarmed and restored after).** Camera uptime at the clip was
~9.5 min (cntvct 13.6e9), so the camera had rebooted before this arm; the hooks were verified armed after the reboot,
and P1037717 (not on the PC) was recorded around then. 635 vsync calls on each site for 630 frames (again +5),
1 onEncStart (1.11 s after frame 0, start-info u64s 0). `vsync_anchor_check.py` (new) per clip:

| Clip | flag → first rec vsync | flag → frame 0 | frame 0 − first vsync | GCSV offset (lag 500) |
|---|---:|---:|---:|---:|
| P1037716 | 0.47528 s | 0.4611 s | −14.2 ms | +39 ms |
| P1037718 | 0.47525 s | 0.4573 s | −17.9 ms | +43 ms |

- **The first recording vsync is rigidly tied to the flag edge (475.3 ms both times, 0.03 ms apart)**, like the clock
  switch (83 ms). So the camera side runs on a fixed schedule after the flag; both clips fell in the ~0.46 s group.
- Hypothesis: the earlier ~0.50 s clips (P1037709/10/14: 0.499/0.504/0.503) correspond to the **second** recording vsync
  (0.475 + 0.0334 = 0.509 s), i.e. the encoder's first kept frame is sometimes vsync 1, sometimes vsync 2; the
  ~14–18 ms (group A) vs ~5–10 ms (group B) residuals before that vsync are within the frame-0 estimate's noise.
- `Rec.notifyFirstVsync` starts with a skip counter (`this+0x74C` limit, `this+0x750` count; it returns early while
  count < limit). Logging those two words per call would show whether the number of skipped vsyncs varies per clip.
- Needs: a clip in the ~0.50 s group with the event hook, and the skip-counter words logged.

**Skip logging added (2026-12-22; emulator-verified):** for site 2 (`Rec.notifyFirstVsync`) each ring entry now holds,
read at entry, the skip limit `this+0x74C` and count `+0x750` (in the x1 slot) and the bytes `+0x710..0x713` (in the pad
word; `+0x711` = initial skip done, `+0x712`). `decode_ring` adds `skip_limit`, `skip_count`, `skip_done`, `flag712`;
`vsync_anchor_check.py` prints them for the first 4 recording vsyncs. Code 432 bytes. Suite **173 OK**.

**Third event-hook run, P1037719 (645 frames; 650 vsyncs, again +5; both hooks disarmed and restored after):**
- Skip counter: **limit 2**. Entry values over the first vsyncs: count 0, 1, 2 (byte +0x710 becomes 1 at vsync 3),
  then +0x711 = 1 (skip done) from vsync 4 on. So vsyncs 1–2 are skipped by the input manager and vsync 3 is the first
  processed one; frame 0 still lies ~15 ms *before* vsync 1, so the skip does not decide frame 0 here.
- Frame 0 vs first recording vsync over three clips: **−14.2 / −17.9 / −15.4 ms** (flag → frame 0: 0.461 / 0.457 / 0.460 s;
  flag → vsync 1: 475.3 ms every time). All three are in the ~0.46 s group; GCSV offsets at lag 500: +39 / +43 / +40 ms.
- Across all ten measured clips the flag → frame 0 delay is 0.457–0.461 s on six (P1037712/13/15/16/18/19), 0.477 s on
  P1037708 (neither group) and 0.499–0.504 s on three (P1037709/10/14). The camera side (clock switch 83 ms, first vsync 475.3 ms after
  the flag) is rigid, so the flag edge is as good an anchor as the vsync; the open question is what selects the ~0.50 s
  group. A lag of **460 ms** would put the ~0.46 s group within about ±3 ms and leave the other group ~40 ms late.
- Next: catch a ~0.50 s clip with the event hook and compare its skip limit (2 here) and vsync timing.

**Default lag set to 460 ms; five-clip run P1037720–P1037724 (2026-12-22, logger 236 s + event hook with a per-clip
start table: t, skip limit and flag at each clip's first recording vsync, 16 slots, ctrl page now 0x200; code 500 bytes;
suite 174 OK).** All five GCSVs written on the first try (`clips_done` 5, no retries or errors); 3,204 vsync calls per
site, 5 onEncStart calls; per-clip table: **skip limit 2 on all five**. Both hooks disarmed and all sites restored after.

| Clip | GCSV rows | Optical offset of GCSV t = 0 | Implied lag |
|---|---:|---:|---:|
| P1037720 | 10,407 | −3 ms | 0.463 s |
| P1037721 | 10,541 | 0 ms | 0.460 s |
| P1037722 | 11,391 | −2 ms | 0.462 s |
| P1037723 | 10,340 | +1 ms | 0.459 s |
| P1037724 | 10,508 | −1 ms | 0.461 s |

- **With 460 ms every clip of the run starts within 3 ms of frame 0** (about a tenth of a frame), so Gyroflow should need
  no sync offset for clips in this group. **Confirmed by the user in the Gyroflow app: auto-sync gave −0.5 to −2 ms.**
  Only tested at 29.97p.
- The ~0.50 s group has not recurred in the last 9 measured clips (last seen P1037714); its cause stays open. If it shows up,
  the GCSV would be ~40 ms late and the per-clip table records the skip limit for that clip.

### (history) Open item: the recording signal
Plan: read-only snapshots of the camera state struct (`0x116AE9AF0`, 4 KB, ~40 s per read) idle → during a ≥60 s
recording → after stop (`state_scan.py`, scratch). A word that changes only while recording (and back) becomes
`rec_addr/mask/value`. The idle snapshot was taken 2026-12-21 (clip number 7703).

## 6. On-camera plan (spare card; RAM only; read-only first)

1. **Read-only**, camera idle, then again after recording a 4K clip: `dq` the candidate region in coarse steps
   (every 64 KB within `0x11E5C0000–0x11E676000`). Expect `0xFF…` everywhere if unused. Any change → shrink or abandon.
2. **Read-only**: dump the bis_debug globals: `[0x116AE9AF0+0xD10]`, `[+0xCC8]`, `0x11634775E` (ALL),
   `0x116347760` (VALID), `0x116347730` (max rows), `0x116347560` (buffer ptr), `0x11634CF00` (header buffer ptr),
   `0x11634CDD0`/`0x11634CE80` (names), `0x116347660` (watch list). Proceed only if they look configured.
3. **RAM write, reversible**: `eb`-equivalent write of the enable byte (via a qword read-modify-write with `eq`),
   record 5 s on a spare card, stop, wait, then look for `A:\DCIM\…\P…DAT` (`view` it, or check on the PC).
   Restore the byte. Watch for recording errors or dropped frames.
4. If the DAT lacks gyro, take route B, starting with a test of a job-posted `write_file` of a small file.

## 9. IBIS, clip metadata and embedding (research 2026-12-22; nothing built or run)

- **IBIS:** `gyro_logger.py` does not record it. `highrate_bis_probe.py`/`combined_probe.py` already captured raw BIS X/Y/roll
  (`S+0x2FC/0x300/0x304`, S = `0x1E009300`) at ~500 Hz via P06 `0x11C43D3F0`, alongside gyro and during a recording, but only
  128-512 samples. Units look like nm / microdegrees; **sign, scale and recording-mode delay are not calibrated**, and the
  normalizer changes within a clip. As int16 it doubles the data: ~247 s of RAM becomes ~123 s (~165 s with IBIS at 250 Hz).
  GCSV has no IBIS field.
- **Clip metadata already in the MOV** (exiftool on P1037720/24): model DC-S9, `LUMIX S 18-40/F4.5-6.3`, 18.0 mm, 1/100 s,
  ImageStabilization Off, firmware, serials. One value per clip; whether a mid-clip zoom is stored is not checked. The live
  focal length in RAM has not been located.
- **Readout:** 25 ms for 6K / 3.8K open gate (DPReview S9 review); secondary reviews: ~22 ms 4K24, ~14 ms cropped 4K60.
  No CineD S9 figure found; not measured by us.
- **GCSV header** supports `vendor`, `videofilename`, `lensprofile`, `lens_info`, `frame_readout_time` (ms) and
  `frame_readout_direction`; no camera-model or focal-length field.
- **Gyroflow protobuf** covers everything: camera/lens model, focal length, exposure, readout, per-sample IMU, IBIS and OIS.
  Documented MOV embedding: a separate track, handler `meta`, sample entry `gyrf`, one `Main` message per video frame, `Header`
  in the first. A same-name `.jsonl` sidecar carries the same data. Not yet tried in the user's Gyroflow version.
  https://docs.gyroflow.xyz/app/technical-details/gyroflow-protobuf
- **fpSup** embeds raw gyro only in CinemaDNG (its own `FSG2` block in each frame's MakerNote, read by its own plugin), not in MOV.
  The fp has no IBIS, and its notes recommend OIS off.
- **S9 MOV layout:** `moov` first (including a 2.2 MB `PANA` block), free/skip space, `mdat` last. Adding a track in-camera means
  rewriting `moov` in a finished clip, and no random-access write is proven. Adding it on the PC to a copy avoids that risk.

### IBIS logging in `gyro_logger.py` (built 2026-12-22; emulator-verified; NOT yet on camera)

- `arm --ibis-hz 500|250|125` (default off). Third hook at P06 `0x11C43D3F0` (original qword `0xF942642890000001`, single caller
  `0x11C7B8854`, a drain loop, so call spacing can bunch; the longest gap is recorded). Installed only after the tick hook has run
  its I-cache flush; if that never happens the logger is disarmed. `disarm` checks all sites before restoring any.
- Captures from the recording flag's rise to its fall. A finished capture is protected until its file is written.
- Record: int16 X, Y, roll (raw >> 6, saturating, clamps counted) + u16 normalizer (>> 4; 0 = invalid sample, time grid kept).
- Longest clip: 104 s at 500 Hz, 147 s at 250 Hz, 184 s at 125 Hz (gyro only: 247 s). Do not run `enc_event_probe` alongside: its log
  overlaps the sample region, and each tool refuses to arm over the other.
- File `P1030001.IBS`, written after the GCSV is complete: 128-byte header (IBIS page `0x11E5C0600`, with first/last sample
  time, recording edge, lag, gyro cut) + 8-byte records in 28 KB appends. An IBIS write failure leaves the GCSV intact.
- PC: `python -m experimental_gyro_untested.ibis_log P1030001.IBS --csv out.csv`, times relative to frame 0.
- Code 2,316 bytes. Suite **186 OK** (12 new).
- Open: calibrate X/Y/roll signs and scale, and any delay between these values and the actual sensor movement (the earlier
  recording test hinted at ~13-15 ms against the gyro). Then feed Gyroflow through JSONL/protobuf; GCSV cannot carry it.

**First on-camera IBIS run (2026-12-22, 500 Hz; P1037725 IS on body-only, P1037726 IS off; 18 mm, 630 frames each):** no crash,
both GCSV and IBS files written first try, all sites restored. 10,953 / 10,936 samples at 500.000 Hz, longest call gap 2.16 ms,
no invalid samples. IS off: all values exactly 0. IS on: 128 roll values hit the ±2.10° storage limit, so the
stored shift is now 7 (±4.19 mm / ±4.19°; files carry their own shift).
Calibration from P1037725 (gyro GCSV at 500 Hz, and optical flow at 1200 px on slow-motion frames):
- **Units:** in the calm part (16-21 s) raw X = 375 um per degree of gx, raw Y = 356 um per degree of gy, roll = 0.90 per
  degree of gz; geometry predicts 314 um and 1.0. So raw is nm / microdegrees and the `1048576/normalizer` factor must not be applied.
- **Timing:** the IBIS log leads the GCSV gyro by 34-38 ms (all three axes) and leads the video by 38 ms (roll) / 36 ms (X).
  Reading: IBIS is sampled live while the gyro batches are ~36 ms old on delivery; the 460 ms lag already absorbs that for the
  gyro. `ibis_log.LEAD_S = 0.036`.
- **Sign against video:** roll -0.88 ± 0.03 (image roll = -logged roll). X +0.0154 ± 0.0021 px/um against 0.0337 expected: sign
  clear, size about half. **Y not confirmed** (no consistent peak). The non-IBIS clip also fits translation poorly (R² 0.15-0.5),
  so hand movement/parallax in the scene limits this, not only IBIS.
- Next: one clip aimed at a distant, detailed scene with small shakes and no walking, to settle X/Y size and the Y sign.

**Calibration clip P1037727 (2026-12-22, IS on, 18 mm, 1/180, 46 s, distant scene; supersedes the P1037725 timing/size results above):**
no crash, 23,482 samples, no clamping (roll reached ±2.475°, beyond the old limit), all sites restored.
- **IBIS size:** against the gyro R² up to 1.00, X 320 / Y 327 um per degree (314 predicted), roll 1.01. Against the video X
  +0.032..+0.037, Y -0.033..-0.034 px/um (0.0337 predicted), roll about -0.95. So image x = +X, y = -Y, roll = -roll.
- **IBIS timing is stable:** the log leads the video by ~12 ms on both P1037725 and P1037727 (roll fit). `LEAD_S` is now 0.012, not 0.036.
- **The gyro batches' delay is NOT constant between clips.** IBIS leads the GCSV gyro by 34-36 ms on P1037725 and by 4-6 ms on
  P1037727 (`analysis/gyro_vs_ibis_delay.py`). The joint video scan agrees: best GCSV offset -24..-32 ms vs +4 ms
  (`analysis/joint_timing_scan.py`).
- **Consequence:** the ~0.46 s and ~0.50 s groups are probably variable gyro delay, not a variable first frame as assumed in
  §7-8. The recording edge, clock switch and first vsync were rigid in every clip, and IBIS, stamped live, is rigid too. Not
  yet proven for the older clips, which have no IBIS log. No fixed lag can fix this for every clip.
- **Within a clip:** the delay moved only from 4 to about 6 ms over 46 s.
- **Lead for a real fix:** P06 `0x11C43D3F0` copies 8 sub-samples per 2 ms call into a firmware ring at `0x10FC10000` (52-byte entries,
  ~9,600 entries). If these include live gyro, it can be timestamped directly like IBIS, also with IS off. Contents not identified.

**4 kHz ring at `0x10FC10000` identified, read-only (2026-12-22; `fast_gyro_read.py`, `evidence/fast_ring_still.json`, `fast_ring_yaw.json`):**
- Belongs to the firmware's `GyroEIS_cpu1.c`. 9,600 entries x 52 bytes: triplets A, B, C, D (int32) + sample counter at 3,999.9/s
  (250 us each, matching a constant in the reader). Runs in live view.
- **It does not contain gyro** (the lead in the previous section is wrong). While panning (56 deg/s rms on ch0, ~16 on the others): A = 0;
  B looks like the BIS position (nm, nm, microdegrees); C = B with X/Y scaled by a constant 2.16; D ~30 counts rms on all axes, unidentified.
- `0x11C43D360` (called from `IS_task.c`, `0x11C441104`) latches the write index and sample counter at `0x10FC89E08/0C`, apparently
  once per frame. The latch advanced throughout both reads. Not needed yet, but a native IBIS-to-frame link.
- `bis_debug.c` has a CSV column `FLengthX10`, a lead for the live focal length.

**Live gyro source:** `S+0x428/0x42C/0x430` (x 1e-6 deg/s), shown by `bis_info 20`, in the struct the IBIS hook already reads. The IBIS
record is now 16 bytes: X, Y, roll, normalizer, live gyro ch0-2 (raw >> 12, GCSV order and units), 0. `ibis_log.py` reads both the old
8-byte and new 16-byte files. Longest clip 65 s at 500 Hz, 104 s at 250 Hz, 147 s at 125 Hz. Code 2,464 bytes, suite **186 OK**, NOT yet on camera.
- Test: compare live gyro with the GCSV batches in the same clip. If they match apart from a delay, the delay is measured directly, and the
  GCSV can be written from live gyro with fixed timing, with IS on or off, and without the batches.

**Live gyro verified on camera (2026-12-22; P1037728 IS on, P1037729 IS off, P1037730 IS on; 18 mm; all files written, all sites restored):**

| Clip | Live samples | Batch delay after live | RMS difference | Signal RMS |
|---|---:|---:|---:|---:|
| P1037728 | 11,437 | 1.85 ms | 0.023 deg/s | 28.5 deg/s |
| P1037729 (IS off) | 8,950 | 2.25 ms | 0.020 deg/s | 19.7 deg/s |
| P1037730 | 10,435 | 2.55 ms | 0.023 deg/s | 26.6 deg/s |

- Live gyro (`S+0x428..0x430`, sampled in the 500 Hz hook) is the same signal as the GCSV batches: R² 1.00000 and gain 1.0000-1.0001 on every
  axis, with IS on or off. No invalid samples, longest call gap 2.13 ms. The delay is constant within each clip (3 s windows).
- The large batch delay (~35 ms behind IBIS on P1037725) did not occur here, so it has not been observed directly against live gyro.
- Edge to frame 0 on the live clock, from optical flow (`analysis/live_gyro_vs_video.py`): mostly 454-462 ms (full spread 450-468, set by tracking
  quality in fast motion; the IS-off clip gave 458 using most frames). Independently, 460 ms for batches that trail live by ~2 ms gives
  **458 ms**. Use that for live gyro.
- Next: write the GCSV from live gyro with a fixed 458 ms, which removes the batch delay whatever it is.

**GCSV switched to live gyro (built 2026-12-22; emulator-verified; NOT yet on camera):**
- The 500 Hz hook at `0x11C43D3F0` is now always installed and stores live gyro (6 B per sample) in the sample region from the recording
  flag's rise to its fall. The IMU-batch hook only drives the state machine (stop, wait for the clip to close, post the writer).
- Cut: skip = (edge + 458 ms − first live sample) / 2 ms, rounded. Needs the first live sample within 50 ms of the edge.
- Fallback per clip: if the live capture is not running when the first batch arrives, the batches are logged as before (458 ms + one
  sample = the earlier 460 ms), and the live hook stays out of that clip.
- GCSV note, filled in per clip: `source=LIVE` or `BATCHES`; `t0=FRAME0` or `UNKNOWN` (needs Gyroflow sync).
- The edge is latched by the live hook at the end of the recording, so restarting within a second no longer mixes up two clips. The
  second recording is then not logged from its start.
- `.IBS` is version 2 (`S9IBIS2`), back to 8-byte records without gyro. `ibis_log.py` reads version 1 (8 or 16 bytes) and 2.
- Longest clip: 247 s gyro only; with IBIS 104 s at 500 Hz, 147 s at 250 Hz, 184 s at 125 Hz.
- `enc_event_probe` still fits next to a gyro-only logger armed with `--capacity-s 236`, not next to one that stores IBIS.
- Code 2,812 bytes, suite **193 OK** (7 new).

**First live-gyro run, gyro only, IS off, 18 mm (2026-12-22, P1037731-36; all sites restored). 5 of 6 clips logged, 4 of them complete:**

| Clip | GCSV | Offset against video (roll / best) |
|---|---|---:|
| P1037731 | LIVE, FRAME0 | -2 ms |
| P1037732 | LIVE, FRAME0 | -5 ms |
| P1037733 | LIVE, FRAME0 | -5 ms |
| P1037734 | LIVE, FRAME0 | -1 ms |
| P1037735 | **lost** | - |
| P1037736 | LIVE, UNKNOWN (started 4.77 s after the edge) | -1.5 ms after applying the logged start time |

(`analysis/gcsv_vs_video.py`. Offsets are the video time of the GCSV's t=0, uncertainty a few ms.)
- **Cause of the loss:** P1037736 was started ~3 s after P1037735 stopped (other gaps were 5-8 s). The writer's file open failed 3 times while
  the new recording ran, `MAX_RETRIES` was reached, and the clip was dropped. `worker_runs` 8 for 5 written clips. Only then was the
  logger free, so P1037736 was captured from 4.77 s on. P1037735's gyro was overwritten and cannot be recovered.
- P1037736 repaired from its logged start time: `previews/recovered/P1037736.GCSV` (first 4.31 s are zeros).
- **To fix:** never drop a clip because a recording is running, and log the next clip into free memory while the last one waits.

## 10. Clip queue and Gyroflow IBIS file (built 2026-12-22; emulator-verified; NOT yet on camera)

`gyro_logger.py` was rewritten. **Two hooks instead of three** (the per-frame tick hook is no longer needed: the live hook sees the recording flag
rise within 2 ms). Code 3,300 bytes. Suite **167 OK** (the logger tests were rewritten: 26).
- **Queue:** the live hook records into circular buffers; up to 8 finished clips wait there. The ~1 Hz scheduler posts the writer only while
  nothing is recording. If a recording starts during a write, the writer stops and the clip is written again from the beginning later
  (`write_file` recreates the file: already relied on for the header, but overwriting a partly written file is **not yet confirmed on camera**).
  Refused files count only while nothing is recording; after 10 in a row the clip is dropped so it cannot block later ones.
- **Names:** the live hook assigns each clip-number change to the oldest finished clip without a name. Guess (+1) after ~10 s.
- **Removed:** the IMU-batch fallback and the `ticks` command. If the 500 Hz routine does not run in some video mode, no file is written.
- **Limits:** 247 s gyro only; with IBIS 106 / 148 / 185 s at 500 / 250 / 125 Hz, shared by all waiting clips. A recording is not logged
  (`recordings_not_logged`) if under 2 s of memory is free; one that runs out of memory is cut (`truncated`).
- `disarm` refuses while clips wait (`--discard` drops them) and always while writing.
- **GCSV** gained `vendor`, and `frame_readout_time`/`direction` when armed with `--readout-ms`.

**JSONL for Gyroflow (Omni) 1.3.0**, written next to the GCSV when armed with `--ibis-hz`. Gyro + IBIS + readout per video frame. Gyroflow 1.6.3
(NiYien) rejects `.jsonl` ("Unsupported file format") and has to use the GCSV, which has no IBIS.
- Gyroflow's stabilizer code spaces all IBIS samples by the clip's first ones, so every frame carries exactly 8, evenly spaced from its first
  row's readout, interpolated from the log. Overlapping or uneven samples made the result clearly worse.
- Signs: x = +X, y = -Y, roll = +roll, checked by rendering the variants. Timing: a row's position is the one logged 11 ms later
  (6/11/16 ms compared on two clips, both 1/90 s, 18 mm). This is tuned to Omni 1.3.0, not a physical delay.
- Test from recorded data, median leftover shake (roll deg / x px / y px at 480 px width):

| Clip | Without IBIS data | With JSONL |
|---|---|---|
| P1037730 (IS on) | 0.103 / 1.36 / 1.80 | 0.044 / 0.57 / 0.68 |
| P1037728 (IS on) | 0.125 / 1.70 / 2.23 | 0.059 / 0.77 / 0.70 |
| P1037729 (IS off, gyro only) | 0.045 / 0.45 / 0.50 | - |

- With `.JSONL` and `.GCSV` both next to the MOV, Omni used the JSONL without being told to.
- Frame rate, frame size, sensor crop and readout are fixed when arming (default 29.97p, 5952x3968). **Re-arm after changing the video mode.**
  Not included: focal length, lens name, exposure; a lens profile is still needed.

**First on-camera run of the queue and JSONL (2026-12-22, P1037737-39, IS on body-only, 18 mm, 1/60 s, 5952x3968 29.97p, IBIS 250 Hz):**
- No crash. All 9 files written (`clips_written` 3, lost 0, not logged 0, memory fully freed). P1037738 started ~4 s after P1037737 stopped, the case
  that lost P1037735. `writer_runs` 4 with last error -0x7FFFFFF1: one file open was refused and the clip was written on a later try.
  No write was interrupted halfway, so rewriting a partly written file is still not exercised on camera.
- JSONL checked against the PC reference built from the same clip's GCSV and IBS: every line identical except line 1, where samples from before the
  GCSV's start cannot be compared. 551/491/536 frames for 540/480/525 in the video. IBIS 250.000 Hz, longest gap 2.31 ms, nothing invalid or clamped.
- Rendered in Gyroflow (Omni) 1.3.0 with the camera-written files, median leftover shake (roll deg / x px / y px at 480 px width, smoothness 2.0):

| Clip | Original | GCSV (no IBIS data) | JSONL |
|---|---|---|---|
| P1037737 | 0.015 / 0.32 / 0.16 | 0.043 / 0.42 / 0.61 | **0.005 / 0.09 / 0.06** |
| P1037738 | 0.011 / 0.21 / 0.08 | 0.032 / 0.34 / 0.44 | **0.004 / 0.06 / 0.05** |
| P1037739 | 0.008 / 0.15 / 0.06 | 0.032 / 0.38 / 0.44 | **0.003 / 0.05 / 0.04** |

- The 11 ms IBIS timing, tuned at 1/90 s, also works at 1/60 s. With IS on, the GCSV alone makes the shake worse than the original.

## 11. 4K UHD 23.98p (2026-12-22; P1037740-43, 18 mm, 1/96 s; IS off on 40/41, body-only on 42/43)

- Logger armed with `--fps 23.98 --frame 3840x2160 --crop 5952x3348 --readout-ms 22`. All files written (P1037744 as well), nothing lost.
- **Readout 20.3 ms** (vertical-motion fits 20.1-21.0 ms), not 22. Full sensor width, 16:9 crop: the field width matches 6K open gate.
  `analysis/mode_timing.py` fits each of 8 horizontal bands to the gyro. The same method gives 24.6-24.9 ms on 6K 29.97p clips P1037731/33/34 and puts
  their GCSVs within 1.4 ms of the video, which confirms 25 ms and the 458 ms delay there.
- **The delay from the recording flag to frame 1 is not constant in this mode:**

| Clip | Delay | Method | Half-frames after 488 ms |
|---|---:|---|---:|
| P1037740 | 488 ms | bands | 0 |
| P1037741 | 509 ms | bands | 1 |
| P1037742 | ~488 ms | least shake in Omni | 0 |
| P1037743 | ~530 ms | least shake in Omni | 2 |

  Steps of half a frame (20.85 ms). No fixed `--lag-ms` can be right for every clip, so the start has to be measured per clip.
- Candidate: the first `Rec.notifyFirstVsync` (`0x11EE2AEF0`), which fires once per recorded frame and never in live view (§8). At 29.97p it came
  475.3 ms after the flag, 17 ms after the centre of frame 1. **Test:** `enc_event_probe` (stores each clip's first vsync) next to a gyro-only logger
  (`--capacity-s 236`), several IS-off clips at 23.98p; compare with the band measurement.
- Alternative without another hook: the firmware's own frame marker (`0x10FC89E08/0C`), which was advancing in this mode with its enable byte
  (`0x116347770`) at 1. Untested with IS off.
- Corrected files for these four clips: `previews/corrected_4k24/` (per-clip delay, 20.3 ms). Use them with the
  user's own 4K profile `Panasonic_DC-S9_Lumix 18-40__4k_16by9_3840x2160-23.98fps.json` (8 images, RMS 1.17; focal length 3% shorter relative to
  the image width than the 6K profile; no readout time in it, the JSONL/GCSV supply 20.3 ms).
- Shake in Omni with the right delay (median, roll / x / y at 480 px): P1037742 0.012 / 0.18 / 0.13 (original 0.028 / 0.39 / 0.20), P1037743
  0.025 / 0.19 / 0.15 (original 0.049 / 0.45 / 0.23). At 458 ms: 0.35 and 0.82 px sideways.
- All four corrected clips in Omni with the user's 4K profile (median, roll / x / y at 480 px; original in brackets): P1037740 0.011 / 0.11 / 0.08
  (0.056 / 0.54 / 0.56), P1037741 0.016 / 0.12 / 0.08 (0.075 / 0.63 / 0.67), P1037742 0.013 / 0.16 / 0.12 (0.028 / 0.39 / 0.20), P1037743 0.019 / 0.15 / 0.14
  (0.049 / 0.45 / 0.23). Equal to or slightly better than the 6K profile scaled to this mode.

**First-frame signal tested (2026-12-22; 13 clips logged, P1037751-57 on the PC; 4K UHD 23.98p, IS off, 1/72 s; `evidence/vsync_4k24.json`):**

| Clip | First `Rec.notifyFirstVsync` after the flag | Start delay from the video (bands, vertical) | Gap |
|---|---:|---:|---:|
| P1037751 | 503.1 ms | 483.4 ms | 19.7 ms |
| P1037752 | 525.3 ms | 507.5 ms | 17.8 ms |
| P1037753 | 505.2 ms | 487.7 ms | 17.5 ms |
| P1037755 | 504.2 ms | 487.3 ms | 16.9 ms |
| P1037756 | 502.9 ms | 485.6 ms | 17.3 ms |

(P1037754 and 57 moved too irregularly for a good fit: 18 ms and unusable.) At 6K 29.97p the gap is 17.3 ms (475.3 - 458). So **centre of capture
of frame 1 = first recording vsync - 17.5 ms**, within ~1-2 ms, in both modes. The two-half-frame case (P1037743) has no vsync record.

**Built into `gyro_logger.py` (emulator-verified; NOT yet on camera):** third hook at `0x11EE2AEF0` (proven with `enc_event_probe`) stamps each clip's first
recorded frame, ignoring calls in the first 0.2 s (tail of the previous recording). GCSV, JSONL and IBS all use the measured start. If there is no
signal within 1.5 s, the fixed `--lag-ms` (458) is used and the GCSV says `t0=ESTIMATE`; `FRAME0` now means measured. `status` shows the last clip's
start delay and whether it was measured. `--lag-ms` no longer depends on the video mode; `--fps`, `--frame`, `--crop` and `--readout-ms` still do.
Cannot be armed together with `enc_event_probe`. Code 3,488 bytes, suite **171 OK**.
4K UHD 23.98p: `arm --ibis-hz 250 --fps 23.98 --frame 3840x2160 --crop 5952x3348 --readout-ms 20.3`.
Corrected GCSVs for P1037751-57 are in `previews/corrected_4k24/`.

**On-camera run of the finished logger (2026-12-22, P1037758-63; 4K UHD 23.98p, IS on body-only, 18 mm, 1/72 s): works with camera files unedited.**
All 6 clips have GCSV, JSONL and IBS, all `t0=FRAME0`; JSONL identical to the PC reference (line 1 not comparable). P1037760 started ~3 s after the previous stop.
Gyroflow (Omni) 1.3.0, user's 4K profile, median leftover shake (roll / x / y at 480 px):

| Clip | Measured start | Original | Camera JSONL |
|---|---:|---|---|
| P1037758 | 487.0 ms | 0.028 / 0.47 / 0.32 | 0.013 / 0.21 / 0.23 |
| P1037759 | 487.4 ms | 0.036 / 0.47 / 0.38 | 0.019 / 0.22 / 0.25 |
| P1037760 | **507.0 ms** | 0.032 / 0.52 / 0.66 | 0.023 / 0.20 / 0.22 |
| P1037761 | 485.9 ms | 0.019 / 0.45 / 0.32 | 0.014 / 0.13 / 0.09 |
| P1037762 | 486.6 ms | 0.040 / 0.48 / 0.30 | 0.028 / 0.15 / 0.14 |
| P1037763 | **507.9 ms** | 0.007 / 0.10 / 0.13 | 0.004 / 0.05 / 0.02 |

Moving the sensor data by half a frame either way (P1037758/60/63) raised sideways shake every time (0.21 -> 0.29-0.30, 0.20 -> 0.33-0.40,
0.05 -> 0.06-0.08 px), so the measured starts are right to well under half a frame. Vertical: worse or, once, equal.
