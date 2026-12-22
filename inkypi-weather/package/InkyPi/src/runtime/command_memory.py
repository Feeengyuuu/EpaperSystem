"""Per-command peak RSS and disk writes on Linux.

The kernel's VmHWM only ever rises, so the journal could not tell which command set
a peak (2026-10-06 memory ranking blamed whichever plugin ran next). Writing "5" to
/proc/self/clear_refs resets VmHWM to the current RSS; resetting as each command
starts makes VmHWM at its end that command's own peak. The lifetime peak is carried
across resets so the existing process_hwm_mb log field keeps its meaning.

RSS counts every mapping of a file page, so it can rise without the process using more
memory: RssAnon plus VmSwap is the private part. write_bytes in /proc/self/io is what the
process (and the children it has reaped) sent to storage, which attributes SD card writes.
"""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)
PROC_ROOT = Path("/proc")
PROC_SELF = PROC_ROOT / "self"
_STATUS_FIELDS = {"VmRSS:": "rss", "VmHWM:": "peak", "VmSwap:": "swap"}


def process_memory_mb(pid="self", proc_root=PROC_ROOT) -> dict | None:
    """A process's resident, peak resident and swapped memory in MB as {rss, peak, swap}, read
    from its status file; None where there is no such file to read (another platform, a process
    that has gone)."""
    found = {}
    try:
        with (Path(proc_root) / str(pid) / "status").open(encoding="ascii", errors="replace") as handle:
            for line in handle:
                fields = line.split()
                name = _STATUS_FIELDS.get(fields[0]) if fields else None
                if name:
                    found[name] = int(fields[1]) / 1024
    except (OSError, ValueError, IndexError):
        return None
    return found if len(found) == len(_STATUS_FIELDS) else None


def _read_fields(path, names) -> dict:
    """The named integer fields of a ``Name: value`` proc file; absent ones are left out."""

    found = {}
    try:
        with Path(path).open(encoding="ascii", errors="replace") as handle:
            for line in handle:
                name, _separator, rest = line.partition(":")
                if name in names:
                    found[name] = int(rest.split()[0])
    except (OSError, ValueError, IndexError):
        return {}
    return found


def memory_and_write_fields(meter) -> str:
    """The part of the "Memory maintenance" line that says what RSS cannot."""

    reader = getattr(meter, "detail_mb", None)
    detail = reader() if callable(reader) else {}
    return " | ".join(
        f"{name}: {None if detail.get(name) is None else round(detail[name], digits)}"
        for name, digits in (
            ("rss_anon_mb", 1), ("rss_file_mb", 1), ("process_swap_mb", 1),
            ("command_write_mb", 2), ("process_write_mb", 1),
        )
    )


class CommandPeakMeter:
    def __init__(self, proc_dir=PROC_SELF):
        self._status = Path(proc_dir) / "status"
        self._clear_refs = Path(proc_dir) / "clear_refs"
        self._io = Path(proc_dir) / "io"
        self._write_bytes_at_start = None
        self._lifetime_kb = 0
        self._resettable = self._status.is_file()
        self._measuring = False

    def start(self) -> None:
        """Fold the current peak into the lifetime peak, then reset it for the next command."""

        self._write_bytes_at_start = self._read_write_bytes()
        if not self._resettable:
            return
        current = self._read_hwm_kb()
        if current is None:
            self._resettable = False
            return
        self._lifetime_kb = max(self._lifetime_kb, current)
        try:
            with self._clear_refs.open("w", encoding="ascii") as handle:
                handle.write("5")
        except OSError:
            logger.info("Per-command peak memory is unavailable: VmHWM cannot be reset.")
            self._resettable = False
            self._measuring = False
            return
        self._measuring = True

    def command_peak_mb(self) -> float | None:
        if not self._measuring:
            return None
        current = self._read_hwm_kb()
        return None if current is None else current / 1024

    def lifetime_peak_mb(self) -> float | None:
        peak = max(self._lifetime_kb, self._read_hwm_kb() or 0)
        return peak / 1024 if peak else None

    def detail_mb(self) -> dict:
        """Private, file-backed and swapped memory, and storage writes, in MB."""

        status = _read_fields(self._status, {"RssAnon", "RssFile", "VmSwap"})
        detail = {
            name: status[field] / 1024
            for name, field in (
                ("rss_anon_mb", "RssAnon"), ("rss_file_mb", "RssFile"), ("process_swap_mb", "VmSwap"),
            )
            if field in status
        }
        written = self._read_write_bytes()
        if written is not None:
            detail["process_write_mb"] = written / (1024 * 1024)
            if self._write_bytes_at_start is not None:
                detail["command_write_mb"] = max(0, written - self._write_bytes_at_start) / (1024 * 1024)
        return detail

    def _read_write_bytes(self) -> int | None:
        return _read_fields(self._io, {"write_bytes"}).get("write_bytes")

    def _read_hwm_kb(self) -> int | None:
        try:
            with self._status.open(encoding="ascii") as handle:
                for line in handle:
                    if line.startswith("VmHWM:"):
                        return int(line.split()[1])
        except (OSError, ValueError, IndexError):
            return None
        return None
