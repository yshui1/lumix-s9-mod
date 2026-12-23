"""Small AArch64 RAM-ring append core, validated only in emulation.

This is deliberately *not* a firmware hook.  It is the hardware-independent
part that a future S9 payload would call after it has safely obtained a fresh
three-axis sample and a camera-clock timestamp:

    w0 = s9gyro_append(ctx, timestamp_us, gx, gy, gz)

Arguments follow AAPCS64: x0 = context, x1 = uint64 timestamp, w2/w3/w4 =
signed int32 raw gyro axes.  Return 0 on append, 1 if the ring is full/disabled.
No stack, MMIO, libc, or external call is used.

Context (32 bytes, little-endian)::

    +0x00  uint64_t ring_base
    +0x08  uint32_t capacity_records
    +0x0c  uint32_t write_index
    +0x10  uint32_t accepted
    +0x14  uint32_t dropped
    +0x18  uint32_t next_sequence
    +0x1c  uint32_t reserved

The ring holds back-to-back 24-byte S9GYRO records.  When it is full, new
samples are dropped and counted rather than overwriting older evidence.
``FINALIZE_SOURCE`` is the companion 152-byte RAM-only routine that copies a
96-byte caller-prepared template, fills in first/last timestamp/count/dropped,
and appends the N*24-byte ring into a destination RAM buffer.
Allocation of that ring, producer integration, IRQ exclusion, SD I/O, and clip
lifecycle glue remain on-camera work and have NOT been validated here.
"""
from __future__ import annotations

import struct
from typing import Iterable

from .rawlog import (
    FLAG_GYRO_ONLY, HEADER_SIZE, HEADER2_SIZE, RECORD_SIZE, RawHeader,
    build_raw_log, build_raw_log_v2, encode_header, encode_header_v2,
)

CTX_STRUCT = struct.Struct("<QIIIIII")
CTX_SIZE = CTX_STRUCT.size
assert CTX_SIZE == 32
CTX_MAGIC = 0x31475953  # "SYG1" little-endian marker chosen by this module

SOURCE = """
    ldr   w9,  [x0, #8]          // capacity
    cbz   w9,  drop
    ldr   w10, [x0, #12]         // write index
    cmp   w10, w9
    b.hs  drop
    ldr   x11, [x0]              // ring base
    add   w12, w10, w10, lsl #1
    lsl   x12, x12, #3           // offset = index * 24
    add   x11, x11, x12
    ldr   w13, [x0, #24]         // next sequence
    str   x1,  [x11]             // uint64 timestamp
    str   w2,  [x11, #8]         // gx
    str   w3,  [x11, #12]        // gy
    str   w4,  [x11, #16]        // gz
    str   w13, [x11, #20]        // sequence
    add   w10, w10, #1
    str   w10, [x0, #12]
    ldr   w12, [x0, #16]
    add   w12, w12, #1
    str   w12, [x0, #16]         // accepted++
    add   w13, w13, #1
    str   w13, [x0, #24]         // next_sequence++
    mov   w0, #0
    ret
drop:
    ldr   w12, [x0, #20]
    add   w12, w12, #1
    str   w12, [x0, #20]         // dropped++
    mov   w0, #1
    ret
"""

# Produced by assembling SOURCE for AArch64 little-endian with Keystone.
# Keeping the bytes here means the capture core can be emulated without a
# runtime assembler dependency.  tests re-assemble SOURCE when Keystone exists.
CODE = bytes.fromhex(
    "090840b9e90200340a0c40b95f01096b820200540b0040f94c050a0b8cf17dd36b010c8b"
    "0d1840b9610100f9620900b9630d00b9641100b96d1500b94a0500110a0c00b90c1040b9"
    "8c0500110c1000b9ad0500110d1800b900008052c0035fd60c1440b98c0500110c1400b9"
    "20008052c0035fd6"
)
CODE_ADDR = 0x00100000

# Companion RAM-only finaliser.  It copies a caller-prepared 96-byte header
# template, fills in first/last timestamp, count and dropped_samples from the
# capture context/ring, then appends the packed 24-byte records.
# x0 = destination RAM, x1 = ctx, x2 = ring, x3 = 96-byte header template.
# Return x0 = total bytes (96 + 24*accepted), or -1 on inconsistent counters.
FINALIZE_SOURCE = """
    ldr   w4, [x1, #16]          // accepted
    cbz   w4, bad
    ldr   w5, [x1, #8]           // capacity
    cmp   w4, w5
    b.hi  bad
    ldr   w6, [x1, #12]          // write_index
    cmp   w4, w6
    b.ne  bad
    mov   x11, #0
copy_header:
    ldr   x9, [x3, x11]
    str   x9, [x0, x11]
    add   x11, x11, #8
    cmp   x11, #96
    b.ne  copy_header
    ldr   x9, [x2]               // first record timestamp
    str   x9, [x0, #24]
    sub   w11, w4, #1
    add   w11, w11, w11, lsl #1
    lsl   x11, x11, #3           // (accepted - 1) * 24
    ldr   x9, [x2, x11]
    str   x9, [x0, #32]          // last record timestamp
    str   x4, [x0, #40]          // record count (u64, high zero)
    ldr   w9, [x1, #20]
    str   x9, [x0, #64]          // dropped_samples (u64, high zero)
    add   x12, x0, #96
    mov   x13, x2
    add   w15, w4, w4, lsl #1
    lsl   x15, x15, #3           // accepted * 24
    mov   x16, x15
copy_records:
    cbz   x15, done
    ldr   x9, [x13], #8
    str   x9, [x12], #8
    subs  x15, x15, #8
    b.ne  copy_records
done:
    add   x0, x16, #96
    ret
bad:
    mov   x0, #-1
    ret
"""

FINALIZE_CODE = bytes.fromhex(
    "241040b964040034250840b99f00056b08040054260c40b99f00066ba10300540b0080d2"
    "69686bf809682bf86b2100917f8101f181ffff54490040f9090c00f98b0400516b050b0b"
    "6bf17dd349686bf8091000f9041400f9291440b9092000f90c800191ed0302aa8f04040b"
    "eff17dd3f0030faaaf0000b4a98540f8898500f8ef2100f181ffff5400820191c0035fd6"
    "00008092c0035fd6"
)
FINALIZE_CODE_ADDR = 0x00101000

# S9GYRO2 finaliser: x0=dst, x1=gyro ctx, x2=gyro ring, x3=IBIS ctx,
# x4=IBIS ring, x5=160-byte v2 header template.  Writes the 160-byte header,
# patches both streams' timestamps/counts/dropped counters, then copies the
# gyro block followed by the IBIS block.  Returns 160 + 24*(Ngyro+Nibis), or -1.
FINALIZE2_SOURCE = """
    ldr   w6, [x1, #16]          // gyro accepted
    cbz   w6, bad
    ldr   w7, [x1, #8]
    cmp   w6, w7
    b.hi  bad
    ldr   w7, [x1, #12]
    cmp   w6, w7
    b.ne  bad
    ldr   w8, [x3, #16]          // IBIS accepted
    cbz   w8, bad
    ldr   w7, [x3, #8]
    cmp   w8, w7
    b.hi  bad
    ldr   w7, [x3, #12]
    cmp   w8, w7
    b.ne  bad
    mov   x11, #0
copy_header:
    ldr   x9, [x5, x11]
    str   x9, [x0, x11]
    add   x11, x11, #8
    cmp   x11, #160
    b.ne  copy_header
    ldr   x9, [x2]               // gyro first timestamp
    str   x9, [x0, #24]
    sub   w11, w6, #1
    add   w11, w11, w11, lsl #1
    lsl   x11, x11, #3
    ldr   x9, [x2, x11]
    str   x9, [x0, #32]          // gyro last timestamp
    str   x6, [x0, #40]          // gyro count
    ldr   w9, [x1, #20]
    str   x9, [x0, #64]          // gyro dropped
    add   w10, w6, w6, lsl #1
    lsl   x10, x10, #3           // gyro block bytes
    add   w11, w8, w8, lsl #1
    lsl   x11, x11, #3           // IBIS block bytes
    str   x8, [x0, #120]         // IBIS count
    ldr   w9, [x3, #20]
    str   x9, [x0, #128]         // IBIS dropped
    ldr   x9, [x4]
    str   x9, [x0, #136]         // IBIS first timestamp
    sub   w7, w8, #1
    add   w7, w7, w7, lsl #1
    lsl   x7, x7, #3
    ldr   x9, [x4, x7]
    str   x9, [x0, #144]         // IBIS last timestamp
    add   x12, x0, #160
    mov   x13, x2
    mov   x14, x10
copy_gyro:
    cbz   x14, done_gyro
    ldr   x9, [x13], #8
    str   x9, [x12], #8
    subs  x14, x14, #8
    b.ne  copy_gyro
done_gyro:
    mov   x13, x4
    mov   x14, x11
copy_ibis:
    cbz   x14, done_ibis
    ldr   x9, [x13], #8
    str   x9, [x12], #8
    subs  x14, x14, #8
    b.ne  copy_ibis
done_ibis:
    add   x15, x10, x11
    add   x0, x15, #160
    ret
bad:
    mov   x0, #-1
    ret
"""

FINALIZE2_CODE = bytes.fromhex(
    "261040b9e6070034270840b9df00076b88070054270c40b9df00076b21070054"
    "681040b9e8060034670840b91f01076b88060054670c40b91f01076b21060054"
    "0b0080d2a9686bf809682bf86b2100917f8102f181ffff54490040f9090c00f9"
    "cb0400516b050b0b6bf17dd349686bf8091000f9061400f9291440b9092000f9"
    "ca04060b4af17dd30b05080b6bf17dd3083c00f9691440b9094000f9890040f9"
    "094400f907050051e704070be7f07dd3896867f8094800f90c800291ed0302aa"
    "ee030aaaae0000b4a98540f8898500f8ce2100f181ffff54ed0304aaee030baa"
    "ae0000b4a98540f8898500f8ce2100f181ffff544f010b8be0810291c0035fd6"
    "00008092c0035fd6"
)
FINALIZE2_CODE_ADDR = 0x00102000


def assemble_source() -> bytes:
    """Re-assemble SOURCE if Keystone is installed (offline verification helper)."""
    try:
        from keystone import KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN, Ks
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise RuntimeError("keystone-engine is needed only to re-assemble SOURCE") from exc
    encoder, _ = Ks(KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN).asm(SOURCE, addr=CODE_ADDR)
    return bytes(encoder)


def assemble_finalize_source() -> bytes:
    """Re-assemble FINALIZE_SOURCE if Keystone is installed."""
    try:
        from keystone import KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN, Ks
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise RuntimeError("keystone-engine is needed only to re-assemble SOURCE") from exc
    encoder, _ = Ks(KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN).asm(FINALIZE_SOURCE, addr=FINALIZE_CODE_ADDR)
    return bytes(encoder)


def assemble_finalize2_source() -> bytes:
    """Re-assemble FINALIZE2_SOURCE if Keystone is installed."""
    try:
        from keystone import KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN, Ks
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise RuntimeError("keystone-engine is needed only to re-assemble SOURCE") from exc
    encoder, _ = Ks(KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN).asm(FINALIZE2_SOURCE, addr=FINALIZE2_CODE_ADDR)
    return bytes(encoder)


def make_header_template(*, gyro_scale_rad_s_per_lsb: float, sample_rate_millihz: int,
                         orientation: str = "XYZ", clock: str = "MONO") -> bytes:
    """Build the 96-byte static template used by the RAM-only finaliser.

    The finaliser replaces first/last timestamp, record count and dropped count.
    """
    header = RawHeader(
        flags=FLAG_GYRO_ONLY, sample_rate_millihz=int(sample_rate_millihz),
        sample_period_us=int(round(1_000_000_000 / sample_rate_millihz)),
        first_timestamp_us=0, last_timestamp_us=0, record_count=0,
        gyro_scale_rad_s_per_lsb=float(gyro_scale_rad_s_per_lsb),
        dropped_samples=0, orientation=orientation, clock=clock,
    )
    return encode_header(header)


def make_header_template_v2(*, gyro_scale_rad_s_per_lsb: float, sample_rate_millihz: int,
                            ibis_sample_rate_millihz: int,
                            ibis_shift_nm_per_lsb: float, ibis_roll_deg_per_lsb: float,
                            ibis_flags: int = 0, orientation: str = "XYZ",
                            clock: str = "MONO") -> bytes:
    """Build the 160-byte static v2 template (dynamic fields are zero)."""
    return encode_header_v2(
        gyro_scale_rad_s_per_lsb=gyro_scale_rad_s_per_lsb,
        sample_rate_millihz=sample_rate_millihz,
        ibis_sample_rate_millihz=ibis_sample_rate_millihz,
        ibis_shift_nm_per_lsb=ibis_shift_nm_per_lsb,
        ibis_roll_deg_per_lsb=ibis_roll_deg_per_lsb,
        ibis_flags=ibis_flags, orientation=orientation, clock=clock,
    )


def pack_context(ring_base: int, capacity_records: int) -> bytes:
    if not 0 <= ring_base < (1 << 64):
        raise ValueError("ring_base must be a uint64")
    if not 0 <= capacity_records <= 0xFFFFFFFF:
        raise ValueError("capacity_records must fit uint32")
    return CTX_STRUCT.pack(ring_base, capacity_records, 0, 0, 0, 0, CTX_MAGIC)


def unpack_context(raw: bytes) -> dict[str, int]:
    ring_base, capacity, write_index, accepted, dropped, next_seq, magic = CTX_STRUCT.unpack(raw)
    return dict(ring_base=ring_base, capacity=capacity, write_index=write_index,
                accepted=accepted, dropped=dropped, next_sequence=next_seq, magic=magic)


def iter_packed_records(raw_ring: bytes, count: int) -> Iterable[tuple[int, int, int, int, int]]:
    """Decode the first ``count`` packed records as (ts, gx, gy, gz, sequence)."""
    record = struct.Struct("<QiiiI")
    for i in range(count):
        yield record.unpack_from(raw_ring, i * 24)


def emulated_ring_to_raw_log(ctx_bytes: bytes, ring_bytes: bytes, *,
                             gyro_scale_rad_s_per_lsb: float,
                             sample_rate_millihz: int,
                             orientation: str = "XYZ", clock: str = "MONO") -> bytes:
    """Finalise an emulated RAM ring into S9GYRO1 bytes (host test helper).

    The firmware finaliser will need to do the equivalent plus safe file I/O.
    This helper only packages already-captured ring bytes; it performs no
    hardware access and does not assert a calibration value.
    """
    if len(ctx_bytes) != CTX_SIZE:
        raise ValueError("context must be exactly 32 bytes")
    ctx = unpack_context(ctx_bytes)
    if ctx["magic"] != CTX_MAGIC:
        raise ValueError("bad capture context marker")
    count = ctx["write_index"]
    if ctx["accepted"] != count or count > ctx["capacity"]:
        raise ValueError("capture context counters are inconsistent")
    if count == 0:
        raise ValueError("cannot finalise an empty RAM ring")
    if len(ring_bytes) < count * 24:
        raise ValueError("RAM ring bytes are shorter than the recorded count")
    decoded = list(iter_packed_records(ring_bytes, count))
    timestamps = [row[0] for row in decoded]
    raw_gyro = [(row[1], row[2], row[3]) for row in decoded]
    for i, row in enumerate(decoded):
        if row[4] != i:
            raise ValueError(f"RAM record {i} has sequence {row[4]}; expected {i}")
    return build_raw_log(
        timestamps, raw_gyro, gyro_scale_rad_s_per_lsb=gyro_scale_rad_s_per_lsb,
        sample_rate_millihz=sample_rate_millihz,
        orientation=orientation, clock=clock, dropped_samples=ctx["dropped"],
    )


def _decode_ring(ctx_bytes: bytes, ring_bytes: bytes, label: str
                 ) -> tuple[list[tuple[int, int, int, int, int]], int]:
    if len(ctx_bytes) != CTX_SIZE:
        raise ValueError(f"{label} context must be exactly 32 bytes")
    ctx = unpack_context(ctx_bytes)
    if ctx["magic"] != CTX_MAGIC:
        raise ValueError(f"bad {label} capture context marker")
    count = ctx["write_index"]
    if ctx["accepted"] != count or count > ctx["capacity"]:
        raise ValueError(f"{label} capture context counters are inconsistent")
    if count == 0:
        raise ValueError(f"cannot finalise an empty {label} RAM ring")
    if len(ring_bytes) < count * 24:
        raise ValueError(f"{label} RAM ring bytes are shorter than the recorded count")
    decoded = list(iter_packed_records(ring_bytes, count))
    for i, row in enumerate(decoded):
        if row[4] != i:
            raise ValueError(f"{label} RAM record {i} has sequence {row[4]}; expected {i}")
    return decoded, ctx["dropped"]


def emulated_rings_to_raw_log_v2(
    gyro_ctx_bytes: bytes, gyro_ring_bytes: bytes,
    ibis_ctx_bytes: bytes, ibis_ring_bytes: bytes, *,
    gyro_scale_rad_s_per_lsb: float, sample_rate_millihz: int,
    ibis_sample_rate_millihz: int, ibis_shift_nm_per_lsb: float,
    ibis_roll_deg_per_lsb: float, ibis_flags: int = 0,
    orientation: str = "XYZ", clock: str = "MONO",
) -> bytes:
    """Python reference packaging two emulated RAM rings into S9GYRO2 bytes."""
    gyro_rows, gyro_dropped = _decode_ring(gyro_ctx_bytes, gyro_ring_bytes, "gyro")
    ibis_rows, ibis_dropped = _decode_ring(ibis_ctx_bytes, ibis_ring_bytes, "IBIS")
    return build_raw_log_v2(
        [r[0] for r in gyro_rows], [(r[1], r[2], r[3]) for r in gyro_rows],
        [r[0] for r in ibis_rows], [(r[1], r[2], r[3]) for r in ibis_rows],
        gyro_scale_rad_s_per_lsb=gyro_scale_rad_s_per_lsb,
        sample_rate_millihz=sample_rate_millihz,
        ibis_sample_rate_millihz=ibis_sample_rate_millihz,
        ibis_shift_nm_per_lsb=ibis_shift_nm_per_lsb,
        ibis_roll_deg_per_lsb=ibis_roll_deg_per_lsb,
        ibis_flags=ibis_flags, orientation=orientation, clock=clock,
        dropped_samples=gyro_dropped, ibis_dropped_samples=ibis_dropped,
    )
