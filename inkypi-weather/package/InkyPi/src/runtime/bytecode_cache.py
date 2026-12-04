"""Keep compiled bytecode for the running release, so a spawned child does not recompile the app.

The service runs from a read-only release tree, and its unit tells Python not to write bytecode
there. Every spawned child (the sports regions, isolated renders, the Telegram worker) then
compiled each module it imports from source again: 9 to 14 s on the Pi Zero 2 W for the sports
page, against 3 to 4 s from bytecode. `enable()` points the interpreter and the children it starts
at `<state>/pycache/<release>`, beside the data directory and outside the managed download cache,
and drops the trees of releases no longer running. Python checks each cached file against its
source's time and size, so a file from another build is never used.

Only the service has a data directory in its environment; without one nothing changes.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

DIRECTORY_NAME = "pycache"


def enable(source_root, *, environ=None) -> Path | None:
    """Turn the release's bytecode cache on; the directory used, or None when it stays off."""
    environ = os.environ if environ is None else environ
    data_dir = str(environ.get("INKYPI_DATA_DIR") or "").strip()
    if not data_dir:
        return None
    try:
        release = Path(source_root).resolve().parent
        base = Path(data_dir).resolve().parent / DIRECTORY_NAME
        target = base / (release.name or "release")
        target.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError:
        return None
    _drop_other_releases(base, target)
    sys.pycache_prefix = str(target)
    sys.dont_write_bytecode = False
    environ["PYTHONPYCACHEPREFIX"] = str(target)
    environ.pop("PYTHONDONTWRITEBYTECODE", None)
    return target


def _drop_other_releases(base: Path, keep: Path) -> None:
    try:
        entries = list(base.iterdir())
    except OSError:
        return
    for entry in entries:
        if entry == keep or entry.is_symlink() or not entry.is_dir():
            continue
        shutil.rmtree(entry, ignore_errors=True)
