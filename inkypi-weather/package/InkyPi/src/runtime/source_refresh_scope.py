"""What a provider cache may know about the refresh asking it.

A page's sources decide for themselves whether to go to the network. Whether a person asked for
this refresh is the scheduler's knowledge; it is bound here for the length of one command, so no
plugin has to pass it on.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar

from runtime.refresh_contracts import CommandSource


_MANUAL: ContextVar[bool] = ContextVar("inkypi_manual_refresh", default=False)


@contextmanager
def source_refresh_scope(command):
    token = _MANUAL.set(command.source is CommandSource.MANUAL)
    try:
        yield
    finally:
        _MANUAL.reset(token)


def manual_refresh():
    """Whether a person asked for this refresh: a failing source is then tried at once."""
    return _MANUAL.get()
