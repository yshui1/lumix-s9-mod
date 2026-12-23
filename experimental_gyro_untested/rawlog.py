"""S9GYRO raw capture records (v1 gyro-only, v2 gyro + IBIS).

This is a host-testable data contract for firmware work, not a claim that a
camera-side producer exists.  All integers are little-endian.

File layout
-----------
    0x00  S9GYRO1 header, 96 bytes (v1)
    0x60  record 0, 24 bytes
          record 1, 24 bytes
          ...

v2 (S9GYRO2, 160-byte header) keeps the same 24-byte records for gyro and
places a second block of identically-sized IBIS records directly after the gyro
block.  Each IBIS record is timestamp_us, shift_x_raw, shift_y_raw, roll_raw,
sequence.  The v2 extension carries IBIS units/sign flags and block metadata.

The header repeats the count/first/last values so an interrupted or partial
finalisation is detectable.  ``--salvage`` is an explicit opt-in to accept a
partial tail; ordinary conversion requires the header and records to agree.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
import os
from pathlib import Path
import struct
import tempfile
from typing import Sequence

MAGIC = b"S9GYRO1\0"
VERSION = 1
MAGIC_V2 = b"S9GYRO2\0"
VERSION_V2 = 2
HEADER_SIZE = 96
HEADER2_SIZE = 160
RECORD_SIZE = 24
FILE_EXTENSION = ".s9gyro"
FLAG_GYRO_ONLY = 0x0001
FLAG_HAS_IBIS = 0x0002
IBIS_NEGATE_X = 0x0001
IBIS_NEGATE_Y = 0x0002
IBIS_NEGATE_ROLL = 0x0004
IBIS_VALID_FLAGS = IBIS_NEGATE_X | IBIS_NEGATE_Y | IBIS_NEGATE_ROLL
MAX_I32 = (1 << 31) - 1
MIN_I32 = -(1 << 31)
# magic, version, header_size, record_size, flags, rate_millihz, period_us,
# first_ts_us, last_ts_us, count, gyro_scale, orientation, clock,
# dropped_samples, reserved
_HEADER = struct.Struct("<8sHHHHIIQQQd4s4sQ24s")
# timestamp_us, gx, gy, gz, sequence
_RECORD = struct.Struct("<QiiiI")
# v2 extension at byte 96: ibis record_size, flags, rate_millihz,
# shift_nm_per_lsb, roll_deg_per_lsb, ibis_count, ibis_dropped,
# ibis_first_ts, ibis_last_ts, reserved2
_EXT_V2 = struct.Struct("<HHIddQQQQ8s")

assert _HEADER.size == HEADER_SIZE
assert _RECORD.size == RECORD_SIZE
assert HEADER_SIZE + _EXT_V2.size == HEADER2_SIZE


class RawLogError(ValueError):
    """The raw capture is structurally invalid or fails strict validation."""


@dataclass(frozen=True)
class RawHeader:
    flags: int
    sample_rate_millihz: int
    sample_period_us: int
    first_timestamp_us: int
    last_timestamp_us: int
    record_count: int
    gyro_scale_rad_s_per_lsb: float
    dropped_samples: int
    orientation: str
    clock: str
    version: int = VERSION
    header_size: int = HEADER_SIZE
    record_size: int = RECORD_SIZE


@dataclass(frozen=True)
class RawRecord:
    timestamp_us: int
    gx: int
    gy: int
    gz: int
    sequence: int

    def raw_gyro(self) -> tuple[int, int, int]:
        return self.gx, self.gy, self.gz


@dataclass(frozen=True)
class RawIbisRecord:
    timestamp_us: int
    shift_x: int
    shift_y: int
    roll: int
    sequence: int

    def raw_ibis(self) -> tuple[int, int, int]:
        return self.shift_x, self.shift_y, self.roll


@dataclass(frozen=True)
class RawIbisMeta:
    flags: int
    sample_rate_millihz: int
    shift_nm_per_lsb: float
    roll_deg_per_lsb: float
    record_count: int
    dropped_samples: int
    first_timestamp_us: int
    last_timestamp_us: int


@dataclass
class RawGyroLog:
    header: RawHeader
    records: list[RawRecord]
    issues: list[str] = field(default_factory=list)
    ibis: list[RawIbisRecord] = field(default_factory=list)
    ibis_meta: RawIbisMeta | None = None

    @property
    def duration_us(self) -> int:
        if not self.records:
            return 0
        return self.records[-1].timestamp_us - self.records[0].timestamp_us


def validate_orientation(value: str) -> str:
    """Validate a Gyroflow axis permutation such as ``XYZ`` or ``Zxy``."""
    if len(value) != 3 or any(ch not in "XYZxyz" for ch in value):
        raise ValueError("orientation must be three letters from X/Y/Z and x/y/z")
    lowered = value.lower()
    if sorted(lowered) != ["x", "y", "z"]:
        raise ValueError("orientation must use each of X, Y, Z exactly once")
    return value


def _u16_text(raw: bytes, name: str) -> str:
    try:
        value = raw.split(b"\0", 1)[0].decode("ascii")
    except UnicodeDecodeError as exc:
        raise RawLogError(f"{name} is not ASCII") from exc
    return value


def _text4(value: str, name: str) -> bytes:
    try:
        raw = value.encode("ascii")
    except UnicodeEncodeError as exc:
        raise ValueError(f"{name} must be ASCII") from exc
    if not raw or len(raw) > 4 or b"\0" in raw:
        raise ValueError(f"{name} must contain 1..4 ASCII bytes")
    return raw.ljust(4, b"\0")


def encode_header(header: RawHeader) -> bytes:
    if header.version != VERSION:
        raise ValueError(f"unsupported S9GYRO version {header.version}")
    if header.flags & FLAG_GYRO_ONLY == 0:
        raise ValueError("S9GYRO v1 requires the gyro-only flag")
    if not math.isfinite(header.gyro_scale_rad_s_per_lsb) or header.gyro_scale_rad_s_per_lsb < 0:
        raise ValueError("gyro_scale_rad_s_per_lsb must be finite and non-negative")
    if not 0 <= header.first_timestamp_us <= (1 << 64) - 1:
        raise ValueError("first_timestamp_us must be an unsigned 64-bit integer")
    if not 0 <= header.last_timestamp_us <= (1 << 64) - 1:
        raise ValueError("last_timestamp_us must be an unsigned 64-bit integer")
    if not 0 <= header.dropped_samples <= (1 << 64) - 1:
        raise ValueError("dropped_samples must be an unsigned 64-bit integer")
    orientation = validate_orientation(header.orientation)
    return _HEADER.pack(
        MAGIC, VERSION, HEADER_SIZE, RECORD_SIZE, header.flags,
        header.sample_rate_millihz, header.sample_period_us,
        header.first_timestamp_us, header.last_timestamp_us, header.record_count,
        header.gyro_scale_rad_s_per_lsb, orientation.encode("ascii"),
        _text4(header.clock, "clock"), header.dropped_samples, b"\0" * 24,
    )


def encode_record(record: RawRecord) -> bytes:
    for value, name in ((record.gx, "gx"), (record.gy, "gy"), (record.gz, "gz")):
        if not MIN_I32 <= value <= MAX_I32:
            raise ValueError(f"{name}={value} does not fit signed int32")
    if not 0 <= record.timestamp_us <= (1 << 64) - 1:
        raise ValueError("timestamp_us must be an unsigned 64-bit integer")
    if not 0 <= record.sequence <= 0xFFFFFFFF:
        raise ValueError("sequence must fit uint32")
    return _RECORD.pack(record.timestamp_us, record.gx, record.gy, record.gz, record.sequence)


def encode_ibis_record(record: RawIbisRecord) -> bytes:
    for value, name in ((record.shift_x, "shift_x"), (record.shift_y, "shift_y"),
                        (record.roll, "roll")):
        if not MIN_I32 <= value <= MAX_I32:
            raise ValueError(f"{name}={value} does not fit signed int32")
    if not 0 <= record.timestamp_us <= (1 << 64) - 1:
        raise ValueError("timestamp_us must be an unsigned 64-bit integer")
    if not 0 <= record.sequence <= 0xFFFFFFFF:
        raise ValueError("sequence must fit uint32")
    return _RECORD.pack(record.timestamp_us, record.shift_x, record.shift_y,
                        record.roll, record.sequence)


def build_raw_log(
    timestamps_us: Sequence[int],
    raw_gyro: Sequence[Sequence[int]],
    *,
    gyro_scale_rad_s_per_lsb: float,
    sample_rate_millihz: int,
    orientation: str = "XYZ",
    clock: str = "MONO",
    dropped_samples: int = 0,
) -> bytes:
    """Encode synthetic or captured samples as a complete finalised S9GYRO1 file."""
    if len(timestamps_us) != len(raw_gyro):
        raise ValueError("timestamps_us and raw_gyro must have equal length")
    if not timestamps_us:
        raise ValueError("at least one sample is required")
    if sample_rate_millihz <= 0:
        raise ValueError("sample_rate_millihz must be positive")
    validate_orientation(orientation)
    gyro_scale_rad_s_per_lsb = float(gyro_scale_rad_s_per_lsb)
    if not math.isfinite(gyro_scale_rad_s_per_lsb) or gyro_scale_rad_s_per_lsb < 0.0:
        raise ValueError("gyro_scale_rad_s_per_lsb must be finite and non-negative")
    period_us = int(round(1_000_000_000 / sample_rate_millihz))
    records = []
    for sequence, (timestamp, row) in enumerate(zip(timestamps_us, raw_gyro)):
        if len(row) != 3:
            raise ValueError("each raw_gyro entry must contain (gx, gy, gz)")
        records.append(RawRecord(int(timestamp), int(row[0]), int(row[1]), int(row[2]), sequence))
    header = RawHeader(
        flags=FLAG_GYRO_ONLY,
        sample_rate_millihz=int(sample_rate_millihz),
        sample_period_us=period_us,
        first_timestamp_us=records[0].timestamp_us,
        last_timestamp_us=records[-1].timestamp_us,
        record_count=len(records),
        gyro_scale_rad_s_per_lsb=float(gyro_scale_rad_s_per_lsb),
        dropped_samples=int(dropped_samples),
        orientation=orientation,
        clock=clock,
    )
    return encode_header(header) + b"".join(encode_record(r) for r in records)


def build_raw_log_v2(
    gyro_timestamps_us: Sequence[int],
    raw_gyro: Sequence[Sequence[int]],
    ibis_timestamps_us: Sequence[int],
    raw_ibis: Sequence[Sequence[int]],
    *,
    gyro_scale_rad_s_per_lsb: float,
    sample_rate_millihz: int,
    ibis_sample_rate_millihz: int,
    ibis_shift_nm_per_lsb: float = 1.0,
    ibis_roll_deg_per_lsb: float = 1e-6,
    ibis_flags: int = 0,
    orientation: str = "XYZ",
    clock: str = "MONO",
    dropped_samples: int = 0,
    ibis_dropped_samples: int = 0,
) -> bytes:
    """Encode a finalised S9GYRO2 file containing gyro and IBIS blocks.

    IBIS raw values are signed int32 shift X/Y and roll.  They are interpreted
    through the two scale fields and the three sign bits in ``ibis_flags`` when
    a PC emits Gyroflow IBISData.  No unit conversion or sign assumption is
    hidden in the raw file.
    """
    if len(gyro_timestamps_us) != len(raw_gyro) or not gyro_timestamps_us:
        raise ValueError("gyro timestamps/values must be non-empty and equal length")
    if len(ibis_timestamps_us) != len(raw_ibis) or not ibis_timestamps_us:
        raise ValueError("IBIS timestamps/values must be non-empty and equal length")
    if sample_rate_millihz <= 0 or ibis_sample_rate_millihz <= 0:
        raise ValueError("gyro and IBIS sample rates must be positive")
    if ibis_flags & ~IBIS_VALID_FLAGS:
        raise ValueError("ibis_flags contains unsupported bits")
    validate_orientation(orientation)
    for name, value in (
        ("gyro_scale_rad_s_per_lsb", gyro_scale_rad_s_per_lsb),
        ("ibis_shift_nm_per_lsb", ibis_shift_nm_per_lsb),
        ("ibis_roll_deg_per_lsb", ibis_roll_deg_per_lsb),
    ):
        if not math.isfinite(float(value)) or float(value) < 0.0:
            raise ValueError(f"{name} must be finite and non-negative")

    gyro_records = []
    for sequence, (timestamp, row) in enumerate(zip(gyro_timestamps_us, raw_gyro)):
        if len(row) != 3:
            raise ValueError("each raw_gyro entry must contain (gx, gy, gz)")
        record = RawRecord(int(timestamp), int(row[0]), int(row[1]), int(row[2]), sequence)
        encode_record(record)  # range check
        gyro_records.append(record)
    ibis_records = []
    for sequence, (timestamp, row) in enumerate(zip(ibis_timestamps_us, raw_ibis)):
        if len(row) != 3:
            raise ValueError("each raw_ibis entry must contain (shift_x, shift_y, roll)")
        record = RawIbisRecord(int(timestamp), int(row[0]), int(row[1]), int(row[2]), sequence)
        encode_ibis_record(record)  # range check
        ibis_records.append(record)

    period_us = int(round(1_000_000_000 / sample_rate_millihz))
    first_gyro, last_gyro = gyro_records[0].timestamp_us, gyro_records[-1].timestamp_us
    first_ibis, last_ibis = ibis_records[0].timestamp_us, ibis_records[-1].timestamp_us
    flags_v2 = FLAG_GYRO_ONLY | FLAG_HAS_IBIS
    header96 = _HEADER.pack(
        MAGIC_V2, VERSION_V2, HEADER2_SIZE, RECORD_SIZE, flags_v2,
        int(sample_rate_millihz), period_us, first_gyro, last_gyro,
        len(gyro_records), float(gyro_scale_rad_s_per_lsb),
        validate_orientation(orientation).encode("ascii"), _text4(clock, "clock"),
        int(dropped_samples), b"\0" * 24,
    )
    extension = _EXT_V2.pack(
        RECORD_SIZE, int(ibis_flags), int(ibis_sample_rate_millihz),
        float(ibis_shift_nm_per_lsb), float(ibis_roll_deg_per_lsb),
        len(ibis_records), int(ibis_dropped_samples), first_ibis, last_ibis,
        b"\0" * 8,
    )
    return (header96 + extension
            + b"".join(encode_record(r) for r in gyro_records)
            + b"".join(encode_ibis_record(r) for r in ibis_records))


def encode_header_v2(*, gyro_scale_rad_s_per_lsb: float, sample_rate_millihz: int,
                     ibis_sample_rate_millihz: int,
                     ibis_shift_nm_per_lsb: float, ibis_roll_deg_per_lsb: float,
                     ibis_flags: int = 0, orientation: str = "XYZ",
                     clock: str = "MONO") -> bytes:
    """Build a 160-byte v2 header template with zero dynamic fields.

    The RAM finaliser fills first/last timestamps, counts and dropped counters.
    """
    if sample_rate_millihz <= 0 or ibis_sample_rate_millihz <= 0:
        raise ValueError("gyro and IBIS sample rates must be positive")
    if ibis_flags & ~IBIS_VALID_FLAGS:
        raise ValueError("ibis_flags contains unsupported bits")
    for name, value in (
        ("gyro_scale_rad_s_per_lsb", gyro_scale_rad_s_per_lsb),
        ("ibis_shift_nm_per_lsb", ibis_shift_nm_per_lsb),
        ("ibis_roll_deg_per_lsb", ibis_roll_deg_per_lsb),
    ):
        if not math.isfinite(float(value)) or float(value) < 0.0:
            raise ValueError(f"{name} must be finite and non-negative")
    flags_v2 = FLAG_GYRO_ONLY | FLAG_HAS_IBIS
    period_us = int(round(1_000_000_000 / sample_rate_millihz))
    header96 = _HEADER.pack(
        MAGIC_V2, VERSION_V2, HEADER2_SIZE, RECORD_SIZE, flags_v2,
        int(sample_rate_millihz), period_us, 0, 0, 0,
        float(gyro_scale_rad_s_per_lsb),
        validate_orientation(orientation).encode("ascii"), _text4(clock, "clock"),
        0, b"\0" * 24,
    )
    extension = _EXT_V2.pack(
        RECORD_SIZE, int(ibis_flags), int(ibis_sample_rate_millihz),
        float(ibis_shift_nm_per_lsb), float(ibis_roll_deg_per_lsb),
        0, 0, 0, 0, b"\0" * 8,
    )
    return header96 + extension


def write_raw_log(path: str | os.PathLike[str], blob: bytes) -> None:
    """Atomically write a completed raw log (header and records together)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(blob)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def parse_raw_log(data: bytes, *, strict: bool = True) -> RawGyroLog:
    """Parse S9GYRO1/S9GYRO2 bytes.  ``strict=False`` salvages a partial file."""
    if len(data) >= 8 and data[:8] == MAGIC_V2:
        return _parse_raw_log_v2(data, strict=strict)
    if len(data) < HEADER_SIZE:
        raise RawLogError(f"file is shorter than the {HEADER_SIZE}-byte header")
    (magic, version, header_size, record_size, flags, rate_millihz, period_us,
     first_ts, last_ts, declared_count, scale, orient_raw, clock_raw,
     dropped_samples, reserved) = _HEADER.unpack_from(data, 0)
    if magic != MAGIC:
        raise RawLogError("bad S9GYRO1 magic")
    if version != VERSION:
        raise RawLogError(f"unsupported S9GYRO version {version}")
    if header_size < HEADER_SIZE or header_size > len(data):
        raise RawLogError(f"invalid header size {header_size}")
    if record_size != RECORD_SIZE:
        raise RawLogError(f"unsupported record size {record_size}")
    if flags & FLAG_GYRO_ONLY == 0:
        raise RawLogError("header does not declare a gyro-only payload")
    if rate_millihz <= 0 or period_us <= 0:
        raise RawLogError("invalid nominal sample rate/period")
    if not math.isfinite(scale) or scale < 0:
        raise RawLogError("invalid gyro scale in header")
    if reserved != b"\0" * 24:
        raise RawLogError("non-zero reserved header bytes")
    orientation = _u16_text(orient_raw, "orientation")
    try:
        validate_orientation(orientation)
    except ValueError as exc:
        raise RawLogError(str(exc)) from exc
    clock = _u16_text(clock_raw, "clock")
    if not clock:
        raise RawLogError("empty clock name")

    body = data[header_size:]
    complete = len(body) // RECORD_SIZE
    tail = len(body) % RECORD_SIZE
    issues: list[str] = []
    if tail:
        message = f"{tail} trailing byte(s) do not form a complete record"
        if strict:
            raise RawLogError(message)
        issues.append(message)
    records: list[RawRecord] = []
    previous_ts = None
    previous_seq = None
    for i in range(complete):
        ts, gx, gy, gz, seq = _RECORD.unpack_from(body, i * RECORD_SIZE)
        if previous_ts is not None and ts < previous_ts:
            raise RawLogError(f"record {i}: timestamp goes backwards ({previous_ts} -> {ts})")
        if previous_seq is not None and seq != ((previous_seq + 1) & 0xFFFFFFFF):
            # A gap is useful capture evidence (the RAM ring/consumer
            # overran).  Keep the records and convert them; the converter
            # reports the gap instead of rejecting the take.
            issues.append(f"record {i}: sequence jumps from {previous_seq} to {seq}")
        records.append(RawRecord(ts, gx, gy, gz, seq))
        previous_ts, previous_seq = ts, seq
    if not records and complete == 0:
        message = "capture contains no complete records"
        if strict:
            raise RawLogError(message)
        issues.append(message)

    header = RawHeader(flags, rate_millihz, period_us, first_ts, last_ts,
                       declared_count, scale, dropped_samples, orientation, clock)
    # Finalisation facts are compared in both modes; strict turns differences into
    # errors, while salvage reports them and still returns all complete records.
    checks = []
    if declared_count != len(records):
        checks.append(f"header count {declared_count} != {len(records)} complete record(s)")
    if records and first_ts != records[0].timestamp_us:
        checks.append(f"header first timestamp {first_ts} != {records[0].timestamp_us}")
    if records and last_ts != records[-1].timestamp_us:
        checks.append(f"header last timestamp {last_ts} != {records[-1].timestamp_us}")
    if records and records[0].sequence != 0:
        # Sequence numbers start at zero in a fresh S9GYRO v1 clip.
        checks.append(f"first sequence is {records[0].sequence}, expected 0")
    for message in checks:
        if strict:
            raise RawLogError(message)
        issues.append(message)
    return RawGyroLog(header, records, issues)


def _parse_raw_log_v2(data: bytes, *, strict: bool = True) -> RawGyroLog:
    """Parse S9GYRO2 (gyro block followed by IBIS block)."""
    def issue(message: str) -> None:
        if strict:
            raise RawLogError(message)
        issues.append(message)

    if len(data) < HEADER2_SIZE:
        raise RawLogError(f"file is shorter than the {HEADER2_SIZE}-byte v2 header")
    (magic, version, header_size, record_size, flags, rate_millihz, period_us,
     first_ts, last_ts, declared_gyro, scale, orient_raw, clock_raw,
     gyro_dropped, reserved) = _HEADER.unpack_from(data, 0)
    if magic != MAGIC_V2:
        raise RawLogError("bad S9GYRO2 magic")
    if version != VERSION_V2 or header_size != HEADER2_SIZE or record_size != RECORD_SIZE:
        raise RawLogError("unsupported S9GYRO2 header/layout")
    if flags & FLAG_GYRO_ONLY == 0 or flags & FLAG_HAS_IBIS == 0:
        raise RawLogError("S9GYRO2 header must declare both gyro and IBIS blocks")
    if rate_millihz <= 0 or period_us <= 0:
        raise RawLogError("invalid nominal gyro sample rate/period")
    if not math.isfinite(scale) or scale < 0:
        raise RawLogError("invalid gyro scale in header")
    if reserved != b"\0" * 24:
        raise RawLogError("non-zero reserved gyro header bytes")
    orientation = _u16_text(orient_raw, "orientation")
    try:
        validate_orientation(orientation)
    except ValueError as exc:
        raise RawLogError(str(exc)) from exc
    clock = _u16_text(clock_raw, "clock")
    if not clock:
        raise RawLogError("empty clock name")

    (ibis_record_size, ibis_flags, ibis_rate, ibis_shift_scale, ibis_roll_scale,
     declared_ibis, ibis_dropped, ibis_first, ibis_last, reserved2) = _EXT_V2.unpack_from(data, 96)
    if ibis_record_size != RECORD_SIZE:
        raise RawLogError("unsupported IBIS record size")
    if ibis_flags & ~IBIS_VALID_FLAGS:
        raise RawLogError("IBIS sign flags contain unknown bits")
    if ibis_rate <= 0:
        raise RawLogError("invalid IBIS nominal sample rate")
    if (not math.isfinite(ibis_shift_scale) or ibis_shift_scale < 0 or
            not math.isfinite(ibis_roll_scale) or ibis_roll_scale < 0):
        raise RawLogError("invalid IBIS scale in header")
    if reserved2 != b"\0" * 8:
        raise RawLogError("non-zero reserved IBIS header bytes")
    if declared_gyro == 0 or declared_ibis == 0:
        raise RawLogError("S9GYRO2 requires non-empty gyro and IBIS blocks")

    issues: list[str] = []
    payload = data[header_size:]
    gyro_need = declared_gyro * RECORD_SIZE
    ibis_need = declared_ibis * RECORD_SIZE
    if len(payload) < gyro_need:
        complete = len(payload) // RECORD_SIZE
        issue(f"gyro block truncated: {len(payload)} bytes for {declared_gyro} records")
        gyro_body = payload[:complete * RECORD_SIZE]
        ibis_body = b""
        tail = len(payload) - len(gyro_body)
        if tail:
            issues.append(f"{tail} trailing gyro byte(s) do not form a complete record")
    else:
        gyro_body = payload[:gyro_need]
        remainder = payload[gyro_need:]
        if len(remainder) < ibis_need:
            complete = len(remainder) // RECORD_SIZE
            issue(f"IBIS block truncated: {len(remainder)} bytes for {declared_ibis} records")
            ibis_body = remainder[:complete * RECORD_SIZE]
            tail = len(remainder) - len(ibis_body)
            if tail:
                issues.append(f"{tail} trailing IBIS byte(s) do not form a complete record")
        else:
            ibis_body = remainder[:ibis_need]
            extra = len(remainder) - ibis_need
            if extra:
                issue(f"{extra} trailing byte(s) after IBIS block")

    gyro_records: list[RawRecord] = []
    previous_ts = previous_seq = None
    for i in range(len(gyro_body) // RECORD_SIZE):
        ts, gx, gy, gz, seq = _RECORD.unpack_from(gyro_body, i * RECORD_SIZE)
        if previous_ts is not None and ts < previous_ts:
            raise RawLogError(f"gyro record {i}: timestamp goes backwards ({previous_ts} -> {ts})")
        if previous_seq is not None and seq != ((previous_seq + 1) & 0xFFFFFFFF):
            issues.append(f"gyro record {i}: sequence jumps from {previous_seq} to {seq}")
        gyro_records.append(RawRecord(ts, gx, gy, gz, seq))
        previous_ts, previous_seq = ts, seq

    ibis_records: list[RawIbisRecord] = []
    previous_ts = previous_seq = None
    for i in range(len(ibis_body) // RECORD_SIZE):
        ts, sx, sy, roll, seq = _RECORD.unpack_from(ibis_body, i * RECORD_SIZE)
        if previous_ts is not None and ts < previous_ts:
            raise RawLogError(f"IBIS record {i}: timestamp goes backwards ({previous_ts} -> {ts})")
        if previous_seq is not None and seq != ((previous_seq + 1) & 0xFFFFFFFF):
            issues.append(f"IBIS record {i}: sequence jumps from {previous_seq} to {seq}")
        ibis_records.append(RawIbisRecord(ts, sx, sy, roll, seq))
        previous_ts, previous_seq = ts, seq

    checks = []
    if declared_gyro != len(gyro_records):
        checks.append(f"gyro header count {declared_gyro} != {len(gyro_records)} complete record(s)")
    if gyro_records and first_ts != gyro_records[0].timestamp_us:
        checks.append(f"gyro header first timestamp {first_ts} != {gyro_records[0].timestamp_us}")
    if gyro_records and last_ts != gyro_records[-1].timestamp_us:
        checks.append(f"gyro header last timestamp {last_ts} != {gyro_records[-1].timestamp_us}")
    if gyro_records and gyro_records[0].sequence != 0:
        checks.append(f"gyro first sequence is {gyro_records[0].sequence}, expected 0")
    if declared_ibis != len(ibis_records):
        checks.append(f"IBIS header count {declared_ibis} != {len(ibis_records)} complete record(s)")
    if ibis_records and ibis_first != ibis_records[0].timestamp_us:
        checks.append(f"IBIS header first timestamp {ibis_first} != {ibis_records[0].timestamp_us}")
    if ibis_records and ibis_last != ibis_records[-1].timestamp_us:
        checks.append(f"IBIS header last timestamp {ibis_last} != {ibis_records[-1].timestamp_us}")
    if ibis_records and ibis_records[0].sequence != 0:
        checks.append(f"IBIS first sequence is {ibis_records[0].sequence}, expected 0")
    for message in checks:
        issue(message)

    header = RawHeader(
        flags=flags, sample_rate_millihz=rate_millihz, sample_period_us=period_us,
        first_timestamp_us=first_ts, last_timestamp_us=last_ts,
        record_count=declared_gyro, gyro_scale_rad_s_per_lsb=scale,
        dropped_samples=gyro_dropped, orientation=orientation, clock=clock,
        version=VERSION_V2, header_size=HEADER2_SIZE, record_size=RECORD_SIZE,
    )
    ibis_meta = RawIbisMeta(
        flags=ibis_flags, sample_rate_millihz=ibis_rate,
        shift_nm_per_lsb=ibis_shift_scale, roll_deg_per_lsb=ibis_roll_scale,
        record_count=declared_ibis, dropped_samples=ibis_dropped,
        first_timestamp_us=ibis_first, last_timestamp_us=ibis_last,
    )
    return RawGyroLog(header, gyro_records, issues, ibis_records, ibis_meta)


def read_raw_log(path: str | os.PathLike[str], *, strict: bool = True) -> RawGyroLog:
    return parse_raw_log(Path(path).read_bytes(), strict=strict)
