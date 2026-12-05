"""What AI 论文日报 does not ask for again for a day: an arXiv HTML page that does not exist
(HTTP 404 or 410; many papers have no HTML version) and a picture that downloaded but could not be
used (too large, or no picture the loader accepts).

Kept in one small JSON object, each key (``page:<arXiv id>`` or a picture's address) with the time
it may be asked for again. A failure that may pass (a timeout, HTTP 429, a server error) is never
kept here, so the next refresh asks again.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from utils.atomic_file import atomic_write_json
from utils.cache_manager import touch_in_use
from utils.http_client import HttpStatusError, ResponseTooLarge


logger = logging.getLogger(__name__)
RETRY_AFTER = timedelta(hours=24)
MAX_ENTRIES = 200
MAX_BYTES = 128 * 1024
MAX_KEY = 400
# The statuses that say the address has nothing, now or soon.
GONE_STATUSES = (404, 410)


def page_key(paper_id):
    return f"page:{paper_id}"


def is_gone(error):
    return isinstance(error, HttpStatusError) and error.status in GONE_STATUSES


class Misses:
    """The kept retry times in ``path``, without those already past at ``now``."""

    def __init__(self, path, now):
        self.path = Path(path)
        self.now = now.astimezone(timezone.utc)
        self.retry_at = {}
        try:
            if self.path.is_symlink() or self.path.stat().st_size > MAX_BYTES:
                return
            touch_in_use(self.path)
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for key, value in (data.items() if isinstance(data, dict) else ()):
            try:
                retry_at = datetime.fromisoformat(str(value))
            except ValueError:
                continue
            # A time further ahead than one wait can set comes from a wrong clock: it is dropped.
            if retry_at.tzinfo is not None and self.now < retry_at <= self.now + RETRY_AFTER:
                self.retry_at[str(key)] = retry_at

    def blocked(self, key):
        return str(key) in self.retry_at

    def remember(self, key):
        """Keep ``key`` from being asked for until RETRY_AFTER from now, and write the file."""
        key = str(key)
        if not key or len(key) > MAX_KEY:
            return
        self.retry_at[key] = self.now + RETRY_AFTER
        while len(self.retry_at) > MAX_ENTRIES:
            self.retry_at.pop(min(self.retry_at, key=self.retry_at.get))
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_json(self.path, {name: at.isoformat() for name, at in self.retry_at.items()})
        except (OSError, ValueError) as exc:
            logger.warning("AI Papers could not keep a failed lookup (%s)", type(exc).__name__)


class WatchedDownloads:
    """An HTTP client for the thumbnail loader that notes how its last picture download ended:
    ``refused`` is true when the address has nothing (404, 410) or its body was too large, and
    ``downloaded`` when a body arrived (a picture missing after that was one the loader refused)."""

    def __init__(self, http):
        self.http = http
        self.downloaded = self.refused = False

    def request_bytes(self, *args, **kwargs):
        self.downloaded = self.refused = False
        try:
            response = self.http.request_bytes(*args, **kwargs)
        except ResponseTooLarge:
            self.refused = True
            raise
        except HttpStatusError as error:
            self.refused = is_gone(error)
            raise
        self.downloaded = True
        return response
