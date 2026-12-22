"""Stream this device's irreplaceable state to stdout as one tar, for a backup on the owner's PC.

Only the installed updater runs this file (``inkypi-update --export-device-state``),
as root and without arguments. What may leave the device is the fixed allow-list
below; no caller can name a path. The content includes API keys and Wi-Fi
credentials, so it goes to stdout only: never to a file, a log line or an error
message. Symlinks are never followed, in any path component.

The last tar member is an index with every file's size and SHA256. A reader that
does not find it has a truncated stream and must discard it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import errno
import hashlib
import io
import json
import os
from pathlib import PurePosixPath
import stat
import sys
import tarfile
import time

INDEX_NAME = "DEVICE-STATE-INDEX.json"
SCHEMA_VERSION = 1
MIB = 1024 * 1024
MAX_TOTAL_BYTES = 128 * MIB
MAX_FILES = 5000
MAX_DEPTH = 8
MAX_REPORTED_SKIPS = 200
SMALL_FILE_BYTES = 8 * MIB
FONT_FILE_BYTES = 32 * MIB
BUFFERED_BYTES = MIB
STABLE_READ_ATTEMPTS = 3
# One long transfer at full speed has frozen this board's Wi-Fi before.
PACE_BYTES = 4 * MIB
PACE_SECONDS = 1.0


@dataclass(frozen=True)
class Source:
    """One allow-listed file, or one tree of regular files."""

    path: str
    tree: bool = False
    required: bool = False
    max_file_bytes: int = SMALL_FILE_BYTES
    suffixes: tuple[str, ...] = ()
    # Direct children that another source covers.
    except_children: tuple[str, ...] = ()
    # Leave out caches and pictures that the plugins can download again.
    skip_caches: bool = False


# In order of importance: when the total bound is reached, the later entries go missing first.
SOURCES = (
    Source("/var/lib/inkypi/config/device.json", required=True),
    Source("/etc/inkypi/inkypi.env", required=True),
    Source("/var/lib/inkypi/config/flask_secret"),
    Source("/var/lib/inkypi/secrets", tree=True),
    Source("/boot/firmware/config.txt"),
    Source("/boot/firmware/cmdline.txt"),
    Source("/etc/systemd/journald.conf.d", tree=True, suffixes=(".conf",)),
    Source("/var/spool/cron/crontabs", tree=True),
    Source("/etc/NetworkManager/system-connections", tree=True),
    Source("/etc/netplan", tree=True, suffixes=(".yaml",)),
    Source("/var/lib/inkypi/data", tree=True, except_children=("fonts", "uploads"), skip_caches=True),
    Source("/var/lib/inkypi/data/fonts", tree=True, max_file_bytes=FONT_FILE_BYTES),
    Source("/var/lib/inkypi/data/uploads", tree=True),
)
CACHE_DIRECTORIES = frozenset({"cache", "caches", "media", "posters", "presentation-bank", "presentation-media",
                               "pycache", "__pycache__", "tmp"})
CACHE_SUFFIXES = (".avif", ".bmp", ".gif", ".jpeg", ".jpg", ".lock", ".mp4", ".part", ".png", ".pyc", ".tmp", ".webp")


class ExportError(RuntimeError):
    """The export cannot be completed; the caller must discard what it received."""


def is_cache_directory(name: str) -> bool:
    return name.lower() in CACHE_DIRECTORIES or name.lower().endswith("_cache")


class HostFiles:
    """Read-only access that refuses a symlink in every component of a path."""

    def __init__(self, root: str = "/"):
        self.root = root

    def _open(self, path: str, *, directory: bool) -> int:
        directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        # O_NONBLOCK: a FIFO must not hang the export before fstat can refuse it.
        file_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
        *parents, name = PurePosixPath(path).parts[1:]
        descriptor = os.open(self.root, directory_flags)
        try:
            for component in parents:
                following = os.open(component, directory_flags, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = following
            return os.open(name, directory_flags if directory else file_flags, dir_fd=descriptor)
        finally:
            os.close(descriptor)

    def open_file(self, path: str) -> int:
        return self._open(path, directory=False)

    def list_directory(self, path: str) -> tuple[os.stat_result, list[tuple[str, str]]]:
        """The directory's own status and its sorted (name, kind) entries."""
        descriptor = self._open(path, directory=True)
        try:
            entries = []
            with os.scandir(descriptor) as iterator:
                for entry in iterator:
                    if entry.is_symlink():
                        kind = "symlink"
                    elif entry.is_dir(follow_symlinks=False):
                        kind = "directory"
                    elif entry.is_file(follow_symlinks=False):
                        kind = "file"
                    else:
                        kind = "special"
                    entries.append((entry.name, kind))
            return os.fstat(descriptor), sorted(entries)
        finally:
            os.close(descriptor)


class PacedWriter:
    """Forward tar blocks to a binary stream with a short pause every few MiB."""

    def __init__(self, stream, sleep=time.sleep):
        self.stream = stream
        self.sleep = sleep
        self.since_pause = 0

    def write(self, data) -> int:
        self.stream.write(data)
        self.since_pause += len(data)
        if self.since_pause >= PACE_BYTES:
            self.stream.flush()
            self.sleep(PACE_SECONDS)
            self.since_pause = 0
        return len(data)


class _HashingReader:
    def __init__(self, stream):
        self.stream = stream
        self.digest = hashlib.sha256()

    def read(self, size=-1):
        data = self.stream.read(size)
        self.digest.update(data)
        return data


def _identity(info) -> tuple:
    return info.st_size, info.st_mtime_ns


def _read_stable(stream, limit: int) -> tuple[bytes, bool]:
    """Read a small file whole, again if it was being written meanwhile (SQLite files are)."""
    data = b""
    for attempt in range(STABLE_READ_ATTEMPTS):
        if attempt:
            time.sleep(0.1)
        before = os.fstat(stream.fileno())
        stream.seek(0)
        data = stream.read(limit + 1)
        if _identity(before) == _identity(os.fstat(stream.fileno())) and len(data) == before.st_size:
            return data, True
    return data, False


def _owner_names(info) -> tuple[str, str]:
    try:
        import grp
        import pwd
    except ImportError:  # development hosts without POSIX accounts
        return "", ""
    try:
        user = pwd.getpwuid(info.st_uid).pw_name
    except KeyError:
        user = ""
    try:
        group = grp.getgrgid(info.st_gid).gr_name
    except KeyError:
        group = ""
    return user, group


class Exporter:
    def __init__(self, tar: tarfile.TarFile, files: HostFiles):
        self.tar = tar
        self.files = files
        self.records: list[dict] = []
        self.skipped: list[dict] = []
        self.excluded = {"cache_directories": 0, "cache_files": 0, "unreported_skips": 0}
        self.total = 0

    def skip(self, source: Source, path: str, reason: str) -> None:
        if source.required:
            raise ExportError(f"required file {path} cannot be exported: {reason}")
        if len(self.skipped) < MAX_REPORTED_SKIPS:
            self.skipped.append({"path": path, "reason": reason})
        else:
            self.excluded["unreported_skips"] += 1

    @staticmethod
    def _member(path: str, info, kind: bytes) -> tarfile.TarInfo:
        member = tarfile.TarInfo(path.lstrip("/"))
        member.type = kind
        member.mode = stat.S_IMODE(info.st_mode)
        member.uid, member.gid = info.st_uid, info.st_gid
        member.uname, member.gname = _owner_names(info)
        member.mtime = int(info.st_mtime)
        return member

    def add_file(self, source: Source, path: str) -> None:
        try:
            descriptor = self.files.open_file(path)
        except OSError as error:
            reason = "missing" if error.errno == errno.ENOENT else "symlink or unreadable"
            self.skip(source, path, reason)
            return
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                self.skip(source, path, "not a regular file")
                return
            if info.st_size > source.max_file_bytes:
                self.skip(source, path, "larger than the per-file bound")
                return
            if len(self.records) >= MAX_FILES or self.total + info.st_size > MAX_TOTAL_BYTES:
                self.skip(source, path, "total export bound reached")
                return
            member = self._member(path, info, tarfile.REGTYPE)
            record = {"path": member.name}
            if info.st_size <= BUFFERED_BYTES:
                data, stable = _read_stable(stream, source.max_file_bytes)
                if len(data) > source.max_file_bytes or self.total + len(data) > MAX_TOTAL_BYTES:
                    self.skip(source, path, "grew past its bound while being read")
                    return
                if not stable:
                    record["changed_while_reading"] = True
                reader = _HashingReader(io.BytesIO(data))
                member.size = len(data)
            else:
                reader = _HashingReader(stream)
                member.size = info.st_size
            # Raises when a streamed file shrank: its header is already sent, so the whole export fails.
            self.tar.addfile(member, reader)
            if info.st_size > BUFFERED_BYTES and _identity(info) != _identity(os.fstat(stream.fileno())):
                record["changed_while_reading"] = True
            record.update(size=member.size, sha256=reader.digest.hexdigest())
        self.records.append(record)
        self.total += member.size

    def add_tree(self, source: Source, path: str, depth: int = 0) -> None:
        if depth > MAX_DEPTH:
            self.skip(source, path, "nested too deeply")
            return
        try:
            info, entries = self.files.list_directory(path)
        except OSError as error:
            reason = "missing" if error.errno == errno.ENOENT else "symlink or unreadable"
            self.skip(source, path, reason)
            return
        # Directory members let a restore recreate the service's ownership and modes.
        self.tar.addfile(self._member(path, info, tarfile.DIRTYPE))
        for name, kind in entries:
            child = path + "/" + name
            if depth == 0 and name in source.except_children:
                continue
            try:
                name.encode("utf-8")
            except UnicodeEncodeError:
                self.skip(source, path + "/?", "file name is not UTF-8")
                continue
            if kind == "directory":
                if source.skip_caches and is_cache_directory(name):
                    self.excluded["cache_directories"] += 1
                else:
                    self.add_tree(source, child, depth + 1)
            elif kind == "file":
                if source.skip_caches and name.lower().endswith(CACHE_SUFFIXES):
                    self.excluded["cache_files"] += 1
                elif source.suffixes and not name.endswith(source.suffixes):
                    self.skip(source, child, "file type is not in the allow-list")
                else:
                    self.add_file(source, child)
            else:
                self.skip(source, child, "symlink" if kind == "symlink" else "not a regular file")

    def add_index(self) -> None:
        document = {"schema_version": SCHEMA_VERSION, "created_at": datetime.now(timezone.utc).isoformat(),
                    "total_bytes": self.total, "files": self.records, "skipped": self.skipped,
                    "excluded": self.excluded}
        payload = json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8")
        member = tarfile.TarInfo(INDEX_NAME)
        member.size, member.mode = len(payload), 0o600
        self.tar.addfile(member, io.BytesIO(payload))


def export(stream, files: HostFiles | None = None, sources=SOURCES, sleep=time.sleep) -> None:
    """Write the tar of every allow-listed file to the binary ``stream``."""
    writer = PacedWriter(stream, sleep)
    with tarfile.open(fileobj=writer, mode="w|", format=tarfile.PAX_FORMAT) as tar:
        exporter = Exporter(tar, files or HostFiles())
        for source in sources:
            if source.tree:
                exporter.add_tree(source, source.path)
            else:
                exporter.add_file(source, source.path)
        exporter.add_index()
    stream.flush()


def main(argv=None) -> int:
    if sys.argv[1:] if argv is None else argv:
        raise ExportError("the export accepts no arguments")
    if sys.stdout.isatty():
        raise ExportError("refusing to print device secrets to a terminal")
    export(sys.stdout.buffer)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ExportError, OSError, tarfile.TarError) as error:
        # Never quote file content: only this module's own text or the errno description.
        reason = error.strerror if isinstance(error, OSError) and error.strerror else str(error)
        print(json.dumps({"status": "refused", "reason": reason}), file=sys.stderr)
        raise SystemExit(2) from None
