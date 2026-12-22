"""What a provider cache may know about the refresh asking it.

A page's sources decide for themselves whether to go to the network. Two facts for that are the
scheduler's: whether a person asked for this refresh, and whether the page is about to go on the
panel. They are bound here for the length of one command, so no plugin has to pass them on.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import time

from runtime.refresh_contracts import CommandSource


# Rendering, the display transaction and the panel come after the rotation's own time.
DISPLAY_SLACK_SECONDS = 90
# A turn further away than this does not hurry a source: the page is refreshed again before it.
MAX_DISPLAY_WAIT_SECONDS = 15 * 60
# A turn this long past was taken by another page, or the note is an old one.
MAX_OVERDUE_SECONDS = 5 * 60

_MANUAL: ContextVar[bool] = ContextVar("inkypi_manual_refresh", default=False)
_NEEDED_FOR: ContextVar[float | None] = ContextVar("inkypi_source_needed_seconds", default=None)
# (instance uuid, monotonic time of its turn): replaced whole by the scheduler, read by the worker.
_next_display = None


def note_next_display(upcoming, wait_seconds):
    """Remember which page the rotation shows next and in how many seconds."""
    global _next_display
    _next_display = None if upcoming is None else (
        upcoming.instance.instance_uuid, time.monotonic() + float(wait_seconds))


def _needed_seconds(command):
    noted = _next_display
    if noted is None or command.instance_uuid is None or command.instance_uuid != noted[0]:
        return None
    wait = noted[1] - time.monotonic()
    if not -MAX_OVERDUE_SECONDS <= wait <= MAX_DISPLAY_WAIT_SECONDS:
        return None
    return max(0.0, wait) + DISPLAY_SLACK_SECONDS


@contextmanager
def source_refresh_scope(command):
    manual = command.source is CommandSource.MANUAL
    manual_token = _MANUAL.set(manual)
    needed_token = _NEEDED_FOR.set(None if manual else _needed_seconds(command))
    try:
        yield
    finally:
        _NEEDED_FOR.reset(needed_token)
        _MANUAL.reset(manual_token)


def manual_refresh():
    """Whether a person asked for this refresh: a failing source is then tried at once."""
    return _MANUAL.get()


def needed_seconds():
    """How long the readings of this refresh must stay fresh to reach the panel fresh; None when
    the page is not the one shown next."""
    return _NEEDED_FOR.get()
