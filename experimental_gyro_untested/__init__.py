"""Offline-tested building blocks for an experimental DC-S9 raw gyro + IBIS logger.

Nothing in this package has been run on a camera yet.  See README.md.
"""

from .rawlog import (
    FILE_EXTENSION,
    FLAG_HAS_IBIS,
    HEADER_SIZE,
    MAGIC,
    MAGIC_V2,
    RECORD_SIZE,
    HEADER2_SIZE,
    RawGyroLog,
    RawHeader,
    RawIbisMeta,
    RawIbisRecord,
    RawLogError,
    RawRecord,
    build_raw_log,
    build_raw_log_v2,
    encode_header_v2,
    parse_raw_log,
    read_raw_log,
    write_raw_log,
)

__all__ = [
    "FILE_EXTENSION", "FLAG_HAS_IBIS", "HEADER_SIZE", "HEADER2_SIZE", "MAGIC", "MAGIC_V2",
    "RECORD_SIZE", "RawGyroLog", "RawHeader", "RawIbisMeta", "RawIbisRecord",
    "RawLogError", "RawRecord", "build_raw_log", "build_raw_log_v2",
    "encode_header_v2", "parse_raw_log", "read_raw_log", "write_raw_log",
]
