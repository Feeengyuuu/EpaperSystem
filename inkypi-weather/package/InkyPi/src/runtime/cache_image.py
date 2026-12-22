"""Page cache images: atomic publication that never rewrites identical content.

A refresh that draws the same pixels again used to write and fsync the whole file
anyway, wearing the SD card for nothing. An image whose encoded file is byte-for-byte
the published one only has its modification time renewed, which is what cache
freshness is judged by.
"""

from __future__ import annotations

import io
import logging
import os
import threading

logger = logging.getLogger(__name__)

_SAVE_FORMATS = {
    ".bmp": "BMP",
    ".gif": "GIF",
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".png": "PNG",
    ".webp": "WEBP",
}


def _encode(image, path) -> bytes:
    extension = (os.path.splitext(path)[1] or ".png").lower()
    buffer = io.BytesIO()
    image.save(buffer, format=_SAVE_FORMATS[extension])
    return buffer.getvalue()


def _holds(path, payload) -> bool:
    """Whether ``path`` is already a regular file of exactly ``payload``."""

    try:
        if os.path.islink(path) or os.path.getsize(path) != len(payload):
            return False
        with open(path, "rb") as handle:
            return handle.read(len(payload) + 1) == payload
    except OSError:
        return False


def _renew(path) -> bool:
    """Mark an unchanged file as written now; False when it has just been removed."""

    try:
        os.utime(path)
    except OSError:
        return False
    return True


def _write_atomic(payload, path) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    root, ext = os.path.splitext(path)
    tmp_path = f"{root}.tmp-{os.getpid()}-{threading.get_ident()}{ext or '.png'}"

    def write(target_path):
        with open(target_path, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())

    if os.name == "nt":
        write(path)
        return

    try:
        write(tmp_path)
        try:
            os.replace(tmp_path, path)
        except OSError:
            logger.exception("Atomic image replace failed; falling back to direct write: %s", path)
            write(path)
    finally:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            logger.warning("Could not remove temporary image file: %s", tmp_path)


def save_image_atomic(image, path) -> None:
    """Write a PNG/JPEG cache image without exposing a partially-written file."""

    payload = _encode(image, path)
    if _holds(path, payload) and _renew(path):
        return
    _write_atomic(payload, path)


class StagedCacheImage:
    """One rendered page waiting for its last selection check before it is published.

    Leaving the ``with`` block without :meth:`promote` drops the stage and leaves the
    published image, its content and its modification time exactly as they were.
    """

    def __init__(self, image, stage_path, canonical_path):
        self._stage_path = stage_path
        self._canonical_path = canonical_path
        self._payload = _encode(image, stage_path)
        self.unchanged = _holds(canonical_path, self._payload)
        if not self.unchanged:
            _write_atomic(self._payload, stage_path)

    def __enter__(self):
        return self

    def promote(self) -> None:
        if self.unchanged:
            if _renew(self._canonical_path):
                return
            _write_atomic(self._payload, self._stage_path)
        os.makedirs(os.path.dirname(self._canonical_path), exist_ok=True)
        os.replace(self._stage_path, self._canonical_path)

    def __exit__(self, *_exc_info):
        self._payload = None
        try:
            if os.path.exists(self._stage_path):
                os.remove(self._stage_path)
        except OSError:
            logger.warning("Could not remove stale staged cache: %s", self._stage_path)
        return False
