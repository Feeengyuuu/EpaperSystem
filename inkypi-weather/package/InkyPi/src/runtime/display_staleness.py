"""Whether the panel is still being updated, as opposed to how its last commit ended.

The committed display state stays ``committed`` when later panel writes fail, so on its own
it reports a frozen picture as healthy. ``PanelWriteLog`` remembers what the driver actually
did, and ``RotationExpectation`` says since when a playlist should have been changing it.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
import logging
import math
import time

logger = logging.getLogger(__name__)

DEFAULT_CYCLE_INTERVAL_SECONDS = 300.0
# The longest healthy gap measured at a 300 s interval was 447 s, and a rotation without an
# eligible page may legitimately hold for three intervals before it concedes.
MIN_STALE_SECONDS = 1200.0
STALE_INTERVALS = 4.0
SAMPLE_INTERVAL_SECONDS = 15.0


@dataclass(frozen=True)
class PanelWriteStatus:
    last_commit_monotonic: float | None = None
    last_write_monotonic: float | None = None
    last_write_at: str | None = None
    consecutive_failures: int = 0
    last_failure_at: str | None = None
    last_failure_code: str | None = None


class PanelWriteLog:
    """Written under the display transaction lock; read anywhere as one immutable value."""

    def __init__(self, *, clock=time.monotonic):
        self._clock = clock
        self._status = PanelWriteStatus()

    def status(self) -> PanelWriteStatus:
        return self._status

    def seed(self, written_at) -> None:
        """Remember a write from before this process, known only from the manifest."""

        if self._status.last_write_at is None:
            self._status = replace(self._status, last_write_at=written_at)

    def wrote(self) -> None:
        self._status = PanelWriteStatus(
            last_commit_monotonic=self._status.last_commit_monotonic,
            last_write_monotonic=self._clock(),
            last_write_at=_now_iso(),
        )

    def failed(self, error) -> None:
        self._status = replace(
            self._status,
            consecutive_failures=self._status.consecutive_failures + 1,
            last_failure_at=_now_iso(),
            last_failure_code=type(error).__name__,
        )

    def committed(self) -> None:
        """A page is on the panel, whether or not it needed a write."""

        self._status = replace(self._status, last_commit_monotonic=self._clock())


class RotationExpectation:
    """Since when an active playlist should have been changing the panel, if one should."""

    def __init__(self):
        self._key = None
        self._since = None
        self._stale_after = None
        self._next_sample = None

    def sample(self, refresh_task, now) -> dict:
        if self._next_sample is None or now >= self._next_sample:
            self._next_sample = now + SAMPLE_INTERVAL_SECONDS
            key = self._rotation(refresh_task)
            if key != self._key:
                # A window that opens, another playlist or a new interval starts a new wait.
                self._key = key
                self._since = None if key is None else now
                self._stale_after = (
                    None if key is None else max(MIN_STALE_SECONDS, STALE_INTERVALS * key[1])
                )
        return {
            "rotation_expected_since_monotonic": self._since,
            "stale_after_seconds": self._stale_after,
        }

    @staticmethod
    def _rotation(refresh_task):
        """The rotating playlist and its interval, or None outside its hours.

        One page alone may stay on the panel unchanged for as long as it likes.
        """

        try:
            config = refresh_task.device_config
            playlist = config.get_playlist_manager().determine_active_playlist(
                refresh_task._get_current_datetime()
            )
            if playlist is None or len(playlist.plugins) < 2:
                return None
            interval = float(config.get_config(
                "plugin_cycle_interval_seconds", default=DEFAULT_CYCLE_INTERVAL_SECONDS,
            ))
            if not math.isfinite(interval) or interval <= 0:
                interval = DEFAULT_CYCLE_INTERVAL_SECONDS
            return playlist.name, interval
        except Exception:
            logger.debug("Rotation expectation is unavailable.", exc_info=True)
            return None


def panel_component(refresh_task, now) -> dict:
    """The panel write facts for the health component; empty without a display transaction."""

    transaction = getattr(getattr(refresh_task, "display_manager", None), "transaction", None)
    log = getattr(transaction, "panel_writes", None)
    if log is None:
        return {}
    status = log.status()
    if status.last_write_monotonic is not None:
        age = max(0.0, now - status.last_write_monotonic)
    else:
        age = _wall_age(status.last_write_at)
    return {
        "last_commit_monotonic": status.last_commit_monotonic,
        "last_hardware_write_at": status.last_write_at,
        "last_hardware_write_age_seconds": None if age is None else round(age, 1),
        "consecutive_write_failures": status.consecutive_failures,
        "last_write_failure_at": status.last_failure_at,
        "last_write_failure_code": status.last_failure_code,
    }


def display_overdue_seconds(display, now) -> float | None:
    """How far past its allowance the panel is, or None while nothing is overdue."""

    since = display.get("rotation_expected_since_monotonic")
    stale_after = display.get("stale_after_seconds")
    if since is None or stale_after is None or "last_commit_monotonic" not in display:
        return None
    last = display.get("last_commit_monotonic")
    waited = now - (since if last is None else max(since, last))
    return waited - stale_after if waited > stale_after else None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _wall_age(written_at) -> float | None:
    try:
        stamp = datetime.fromisoformat(str(written_at).replace("Z", "+00:00"))
        return max(0.0, (datetime.now(timezone.utc) - stamp).total_seconds())
    except (TypeError, ValueError):
        return None
