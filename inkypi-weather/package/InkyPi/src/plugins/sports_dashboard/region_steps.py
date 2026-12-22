"""One journal line per finished step of a dashboard region: how long the step took and the
process's peak memory so far. Steps finished while no region is being timed are not written, so
the loaders can report from inside and stay quiet when something else calls them."""

from contextlib import contextmanager
from contextvars import ContextVar
import logging
import time

from runtime.command_memory import process_memory_mb

logger = logging.getLogger(__name__)
# [region, monotonic time the previous step finished]
_TIMED = ContextVar("sports_region_steps", default=None)


@contextmanager
def region_steps(region):
    token = _TIMED.set([region, time.monotonic()])
    try:
        yield
    finally:
        _TIMED.reset(token)


def step_finished(step):
    timed = _TIMED.get()
    if timed is None:
        return
    region, previous = timed
    timed[1] = now = time.monotonic()
    memory = process_memory_mb()
    logger.info("Sports %s region step finished. | step: %s | elapsed_ms: %d | peak_rss_mb: %s",
                region, step, round((now - previous) * 1000),
                "unknown" if memory is None else f"{memory['peak']:.1f}")
