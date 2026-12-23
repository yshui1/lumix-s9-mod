#!/usr/bin/env python3
"""Convert S9GYRO1/S9GYRO2 raw captures to Gyroflow-readable sidecars.

Examples (from the repository root):

    python -X utf8 -m experimental_gyro_untested.convert clip.s9gyro --format jsonl --fps 59.94
    python -X utf8 -m experimental_gyro_untested.convert clip-v1.s9gyro --format gcsv

GCSV cannot represent IBIS corrections.  JSONL follows Gyroflow's documented
GyroflowProtobuf JSONL format and carries IBISData for S9GYRO2 captures, but a
raw file has no video-frame timing: this converter lays samples onto a
synthetic constant-rate frame grid.  Use it for parser/interoperability work;
real video-frame timestamps are still a prerequisite for production use.
"""
from __future__ import annotations

import argparse
import io
import json
import math
import os
from pathlib import Path
import sys
import tempfile
from typing import Iterable, Iterator

from .rawlog import (
    IBIS_NEGATE_ROLL, IBIS_NEGATE_X, IBIS_NEGATE_Y, IBIS_VALID_FLAGS,
    RawGyroLog, RawLogError, read_raw_log, validate_orientation,
)

DEG_PER_RAD = 180.0 / math.pi


class ConversionError(ValueError):
    pass


def _scale(log: RawGyroLog, override: float | None) -> float:
    value = float(log.header.gyro_scale_rad_s_per_lsb if override is None else override)
    if not math.isfinite(value) or value <= 0.0:
        raise ConversionError(
            "gyro scale is unknown (header field is zero/invalid); supply "
            "--gyro-scale-rad-s-per-lsb after bench calibration"
        )
    return value


def _orientation(log: RawGyroLog, override: str | None) -> str:
    try:
        return validate_orientation(override if override is not None else log.header.orientation)
    except ValueError as exc:
        raise ConversionError(str(exc)) from exc


def _check_records(log: RawGyroLog) -> None:
    if not log.records:
        raise ConversionError("raw capture has no complete records")
    for issue in log.issues:
        print(f"warning: {issue}", file=sys.stderr)
    if log.header.dropped_samples:
        print(f"warning: raw capture reports {log.header.dropped_samples} sample(s) "
              "dropped because the RAM ring was full", file=sys.stderr)
    # Sequence gaps are intentionally allowed by rawlog parsing (the gap is
    # evidence of an overrun), but conversion must never silently hide them.
    # Emit a warning on stderr rather than rejecting useful captured data.
    missing = sum(max(0, b.sequence - a.sequence - 1)
                  for a, b in zip(log.records, log.records[1:]))
    if missing:
        print(f"warning: raw capture has {missing} missing sequence number(s); "
              "Gyroflow will receive a gap in sample timestamps", file=sys.stderr)
    if log.ibis_meta is not None:
        if not log.ibis:
            raise ConversionError("v2 capture declares IBIS but has no IBIS records")
        if log.ibis_meta.dropped_samples:
            print(f"warning: raw capture reports {log.ibis_meta.dropped_samples} IBIS "
                  "sample(s) dropped because its RAM ring was full", file=sys.stderr)
        missing_ibis = sum(max(0, b.sequence - a.sequence - 1)
                           for a, b in zip(log.ibis, log.ibis[1:]))
        if missing_ibis:
            print(f"warning: raw capture has {missing_ibis} missing IBIS sequence "
                  "number(s)", file=sys.stderr)


def _ibis_settings(log: RawGyroLog, shift_override: float | None,
                   roll_override: float | None, flags_override: int | None
                   ) -> tuple[float, float, int]:
    """Resolve IBIS raw-to-Gyroflow scales and sign flags."""
    meta = log.ibis_meta
    if meta is None:
        raise ConversionError("capture has no IBIS block")
    shift_scale = float(meta.shift_nm_per_lsb if shift_override is None else shift_override)
    roll_scale = float(meta.roll_deg_per_lsb if roll_override is None else roll_override)
    flags = int(meta.flags if flags_override is None else flags_override)
    if not math.isfinite(shift_scale) or shift_scale <= 0.0:
        raise ConversionError(
            "IBIS shift scale is unknown; supply --ibis-shift-nm-per-lsb from calibration")
    if not math.isfinite(roll_scale) or roll_scale <= 0.0:
        raise ConversionError(
            "IBIS roll scale is unknown; supply --ibis-roll-deg-per-lsb from calibration")
    if flags & ~IBIS_VALID_FLAGS:
        raise ConversionError("IBIS flags may only use bits 0 (invert X), 1 (invert Y), "
                              "2 (invert roll)")
    return shift_scale, roll_scale, flags


def to_gcsv(log: RawGyroLog, *, gyro_scale_rad_s_per_lsb: float | None = None,
            orientation: str | None = None, video_name: str | None = None,
            allow_ibis_drop: bool = False) -> str:
    """Build one complete GCSV sidecar (gyroscope-only, no accelerometer)."""
    _check_records(log)
    if log.ibis and not allow_ibis_drop:
        raise ConversionError(
            "GCSV cannot represent IBIS samples; use --format jsonl to retain "
            "in-body stabilization data, or pass --allow-ibis-drop for an "
            "explicit gyro-only GCSV"
        )
    scale = _scale(log, gyro_scale_rad_s_per_lsb)
    orientation = _orientation(log, orientation)
    if video_name is not None and ("\n" in video_name or "\r" in video_name):
        raise ConversionError("video_name must be a single line")
    first_ts = log.records[0].timestamp_us
    out = io.StringIO(newline="\n")
    out.write("GYROFLOW IMU LOG\n")
    out.write("version,1.3\n")
    out.write("id,Panasonic_DC-S9_S9GYRO1\n")
    out.write(f"orientation,{orientation}\n")
    if log.ibis:
        out.write("note,raw S9GYRO capture; IBIS explicitly omitted from GCSV; "
                  "gyro-only (no horizon lock); camera-clock ticks relative to first sample\n")
    else:
        out.write("note,raw S9GYRO capture; gyro-only (no horizon lock); "
                  "camera-clock ticks relative to first sample\n")
    if video_name:
        out.write(f"videofilename,{video_name}\n")
    out.write("tscale,0.000001\n")
    out.write(f"gscale,{scale!r}\n")
    out.write("t,gx,gy,gz\n")
    for record in log.records:
        relative_us = record.timestamp_us - first_ts
        out.write(f"{relative_us},{record.gx},{record.gy},{record.gz}\n")
    return out.getvalue()


def _json_number(value: float) -> float:
    value = float(value)
    if not math.isfinite(value):
        raise ConversionError("non-finite numeric value")
    return value


def iter_jsonl(log: RawGyroLog, *, fps: float,
               frame_width: int = 3840, frame_height: int = 2160,
               pixel_pitch_nm: int = 5930,
               sensor_width: int = 6000, sensor_height: int = 4000,
               readout_us: float = 0.0,
               frame_origin_us: int | None = None,
               gyro_scale_rad_s_per_lsb: float | None = None,
               orientation: str | None = None,
               ibis_shift_nm_per_lsb: float | None = None,
               ibis_roll_deg_per_lsb: float | None = None,
               ibis_flags: int | None = None) -> Iterator[str]:
    """Yield GyroflowProtobuf JSONL lines (gyro + optional IBIS) on a synthetic grid.

    This is an interoperability aid, not real camera frame timing: raw motion
    data alone contains no encoded-frame timestamps, readout window, or geometry.
    """
    _check_records(log)
    scale = _scale(log, gyro_scale_rad_s_per_lsb)
    orientation = _orientation(log, orientation)
    fps = float(fps)
    if not math.isfinite(fps) or not 0.0 < fps <= 10000.0:
        raise ConversionError("fps must be finite and in (0, 10000]")
    for name, value in (("frame_width", frame_width), ("frame_height", frame_height),
                        ("pixel_pitch_nm", pixel_pitch_nm), ("sensor_width", sensor_width),
                        ("sensor_height", sensor_height)):
        if int(value) <= 0:
            raise ConversionError(f"{name} must be positive")
    dev_per_lsb = scale * DEG_PER_RAD
    period_us = 1_000_000.0 / fps
    if not math.isfinite(period_us) or period_us <= 0.0:
        raise ConversionError("fps produces an invalid frame period")
    if not math.isfinite(readout_us) or readout_us < 0.0 or readout_us > period_us + 1e-6:
        raise ConversionError("readout_us must be in [0, one frame period]")
    origin = int(log.header.first_timestamp_us if frame_origin_us is None else frame_origin_us)
    # Samples that precede frame 1 are legal (negative sampleTimestampUs in the
    # schema); they are kept in frame 1.
    last_sample_ts = log.records[-1].timestamp_us
    if log.ibis:
        last_sample_ts = max(last_sample_ts, log.ibis[-1].timestamp_us)
    last_rel = last_sample_ts - origin
    if last_rel < 0:
        raise ConversionError("frame origin is after the last gyro sample")
    frames = max(1, int(math.floor(last_rel / period_us)) + 1)
    duration_us = frames * period_us
    rate_hz = log.header.sample_rate_millihz / 1000.0
    sample_rate_int = max(1, int(round(rate_hz)))

    # One sample belongs to the frame whose nominal [start, start+period)
    # window contains its timestamp.  Negative timestamps are attached to the
    # first frame as leading samples (the schema explicitly permits samples
    # outside a frame's capture window).
    buckets: list[list[dict]] = [[] for _ in range(frames)]
    for r in log.records:
        relative = r.timestamp_us - origin
        index = 0 if relative < 0 else min(frames - 1, int(relative // period_us))
        buckets[index].append({
            "sampleTimestampUs": _json_number(relative),
            "gyroscopeX": _json_number(r.gx * dev_per_lsb),
            "gyroscopeY": _json_number(r.gy * dev_per_lsb),
            "gyroscopeZ": _json_number(r.gz * dev_per_lsb),
        })

    ibis_buckets: list[list[dict]] = [[] for _ in range(frames)]
    if log.ibis:
        shift_scale, roll_scale, flags = _ibis_settings(
            log, ibis_shift_nm_per_lsb, ibis_roll_deg_per_lsb, ibis_flags)
        sign_x = -1.0 if flags & IBIS_NEGATE_X else 1.0
        sign_y = -1.0 if flags & IBIS_NEGATE_Y else 1.0
        sign_roll = -1.0 if flags & IBIS_NEGATE_ROLL else 1.0
        for r in log.ibis:
            relative = r.timestamp_us - origin
            index = 0 if relative < 0 else min(frames - 1, int(relative // period_us))
            ibis_buckets[index].append({
                "sampleTimestampUs": _json_number(relative),
                "shiftXNm": _json_number(r.shift_x * shift_scale * sign_x),
                "shiftYNm": _json_number(r.shift_y * shift_scale * sign_y),
                "rollAngleDegrees": _json_number(r.roll * roll_scale * sign_roll),
            })

    camera = {
        "cameraBrand": "Panasonic",
        "cameraModel": "LUMIX DC-S9",
        "firmwareVersion": "0210",
        "pixelPitchXNm": int(pixel_pitch_nm),
        "pixelPitchYNm": int(pixel_pitch_nm),
        "sensorPixelWidth": int(sensor_width),
        "sensorPixelHeight": int(sensor_height),
        "imuOrientation": orientation,
        "additionalData": "Synthetic frame grid from S9GYRO raw capture; "
                          "geometry is caller-supplied, not measured.",
    }
    clip = {
        "frameWidth": int(frame_width),
        "frameHeight": int(frame_height),
        "durationUs": _json_number(duration_us),
        "recordFrameRate": _json_number(fps),
        "sensorFrameRate": _json_number(fps),
        "fileFrameRate": _json_number(fps),
        "imuSampleRate": sample_rate_int,
        "pixelAspectRatio": 1.0,
        "frameReadoutTimeUs": _json_number(readout_us),
        "frameReadoutDirection": "TopToBottom",
    }
    for frame_index, samples in enumerate(buckets):
        frame_number = frame_index + 1
        start = frame_index * period_us
        frame = {
            "startTimestampUs": _json_number(start),
            "endTimestampUs": _json_number(start + readout_us),
            "frameNumber": frame_number,
        }
        if samples:
            frame["imu"] = samples
        if ibis_buckets[frame_index]:
            frame["ibis"] = ibis_buckets[frame_index]
        message = {"magicString": "GyroflowProtobuf", "protocolVersion": 1,
                   "frame": frame}
        if frame_index == 0:
            message["header"] = {"camera": camera, "clip": clip}
        yield json.dumps(message, separators=(",", ":"), ensure_ascii=False, allow_nan=False) + "\n"


def _atomic_text_write(path: Path, chunks: Iterable[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            for chunk in chunks:
                handle.write(chunk)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def convert_file(input_path: str | os.PathLike[str], *, fmt: str,
                 output: str | os.PathLike[str] | None = None,
                 salvage: bool = False, gyro_scale: float | None = None,
                 orientation: str | None = None, video_name: str | None = None,
                 fps: float | None = None, frame_width: int = 3840,
                 frame_height: int = 2160, pixel_pitch_nm: int = 5930,
                 sensor_width: int = 6000, sensor_height: int = 4000,
                 readout_us: float = 0.0,
                 frame_origin_us: int | None = None,
                 ibis_shift_nm_per_lsb: float | None = None,
                 ibis_roll_deg_per_lsb: float | None = None,
                 ibis_flags: int | None = None,
                 allow_ibis_drop: bool = False) -> Path:
    input_path = Path(input_path)
    log = read_raw_log(input_path, strict=not salvage)
    out_path = Path(output) if output is not None else input_path.with_suffix("." + fmt)
    if fmt == "gcsv":
        text = to_gcsv(log, gyro_scale_rad_s_per_lsb=gyro_scale,
                       orientation=orientation, video_name=video_name,
                       allow_ibis_drop=allow_ibis_drop)
        _atomic_text_write(out_path, [text])
    elif fmt == "jsonl":
        if fps is None:
            raise ConversionError("--fps is required for JSONL output")
        _atomic_text_write(out_path, iter_jsonl(
            log, fps=fps, frame_width=frame_width, frame_height=frame_height,
            pixel_pitch_nm=pixel_pitch_nm, sensor_width=sensor_width,
            sensor_height=sensor_height, readout_us=readout_us,
            frame_origin_us=frame_origin_us, gyro_scale_rad_s_per_lsb=gyro_scale,
            orientation=orientation, ibis_shift_nm_per_lsb=ibis_shift_nm_per_lsb,
            ibis_roll_deg_per_lsb=ibis_roll_deg_per_lsb, ibis_flags=ibis_flags,
        ))
    else:
        raise ConversionError("format must be gcsv or jsonl")
    return out_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Convert an S9GYRO1/S9GYRO2 raw capture into Gyroflow GCSV/JSONL")
    parser.add_argument("raw", type=Path, help="input .s9gyro raw capture")
    parser.add_argument("--format", choices=("gcsv", "jsonl"), default="gcsv")
    parser.add_argument("-o", "--output", type=Path, help="output sidecar (default: same stem)")
    parser.add_argument("--salvage", action="store_true",
                        help="accept a partial/unfinalised file, with warnings")
    parser.add_argument("--gyro-scale-rad-s-per-lsb", type=float, default=None,
                        help="override the header scale in rad/s per raw LSB")
    parser.add_argument("--orientation", default=None,
                        help="override Gyroflow axis permutation, e.g. XYZ or Zxy")
    parser.add_argument("--ibis-shift-nm-per-lsb", type=float, default=None,
                        help="override IBIS raw shift scale in nanometers per LSB")
    parser.add_argument("--ibis-roll-deg-per-lsb", type=float, default=None,
                        help="override IBIS raw roll scale in degrees per LSB")
    parser.add_argument("--ibis-flags", type=int, default=None,
                        help="override IBIS sign bits: 1=negate X, 2=negate Y, 4=negate roll")
    parser.add_argument("--allow-ibis-drop", action="store_true",
                        help="allow GCSV output from a v2 capture, explicitly omitting IBIS")
    parser.add_argument("--video-name", default=None,
                        help="optional GCSV videofilename metadata value")
    parser.add_argument("--fps", type=float, default=None,
                        help="nominal video frame rate for JSONL synthetic frame timing")
    parser.add_argument("--frame-width", type=int, default=3840)
    parser.add_argument("--frame-height", type=int, default=2160)
    parser.add_argument("--pixel-pitch-nm", type=int, default=5930)
    parser.add_argument("--sensor-width", type=int, default=6000)
    parser.add_argument("--sensor-height", type=int, default=4000)
    parser.add_argument("--readout-us", type=float, default=0.0,
                        help="JSONL-only synthetic rolling-shutter helper; default 0 (unknown)")
    parser.add_argument("--frame-origin-us", type=int, default=None,
                        help="JSONL-only camera-clock tick for frame 1; default first gyro sample")
    args = parser.parse_args(argv)
    try:
        out = convert_file(
            args.raw, fmt=args.format, output=args.output, salvage=args.salvage,
            gyro_scale=args.gyro_scale_rad_s_per_lsb, orientation=args.orientation,
            ibis_shift_nm_per_lsb=args.ibis_shift_nm_per_lsb,
            ibis_roll_deg_per_lsb=args.ibis_roll_deg_per_lsb,
            ibis_flags=args.ibis_flags, allow_ibis_drop=args.allow_ibis_drop,
            video_name=args.video_name, fps=args.fps, frame_width=args.frame_width,
            frame_height=args.frame_height, pixel_pitch_nm=args.pixel_pitch_nm,
            sensor_width=args.sensor_width, sensor_height=args.sensor_height,
            readout_us=args.readout_us, frame_origin_us=args.frame_origin_us,
        )
    except (OSError, RawLogError, ConversionError, ValueError) as exc:
        print(f"convert: {exc}", file=sys.stderr)
        return 2
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
