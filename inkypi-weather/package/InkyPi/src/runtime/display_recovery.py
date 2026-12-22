"""Startup panel recovery that a momentary panel fault cannot turn into a frozen frame.

After a power cut during a page write the last committed page is written again before the
refresh worker starts. That write may fail like any other. The worker starts regardless:
the display state says so, the next page commit repairs it, and until one succeeds this
retries the recovery itself with a growing delay.
"""

from __future__ import annotations

import logging
import time

from runtime.refresh_contracts import TaskCancelled, TaskDeadlineExceeded

logger = logging.getLogger(__name__)

RETRY_DELAYS_SECONDS = (60.0, 120.0, 300.0, 900.0)
PENDING_STATE = "display_unknown"


class DisplayRecovery:
    """Owned by the refresh worker once it runs; ``start`` calls ``attempt`` before that."""

    def __init__(self, recover_display, runtime_state, make_context, *, clock=time.monotonic):
        self._recover_display = recover_display
        self._runtime_state = runtime_state
        self._make_context = make_context
        self._clock = clock
        self._failures = 0
        self._retry_at = None

    @property
    def pending(self) -> bool:
        return self._retry_at is not None

    def attempt(self) -> bool:
        """Recover the committed page; report failure instead of raising it.

        Only a real cancellation (the service is stopping) propagates.
        """

        try:
            self._recover_display(task_context=self._make_context())
        except TaskDeadlineExceeded as error:
            self._note_failure(error)
            return False
        except TaskCancelled:
            raise
        except Exception as error:
            self._note_failure(error)
            return False
        if self._failures:
            logger.info("Display recovery succeeded. | earlier_failures: %d", self._failures)
        self._failures = 0
        self._retry_at = None
        return True

    def retry_if_due(self, before_attempt=lambda: None) -> None:
        if self._retry_at is None or self._clock() < self._retry_at:
            return
        if self._runtime_state.snapshot().display_state != PENDING_STATE:
            # A page reached the panel since; writing the old one again would undo it.
            self._failures = 0
            self._retry_at = None
            return
        before_attempt()
        try:
            self.attempt()
        except TaskCancelled:
            # The context is cancelled only by the worker's own stop event, which its loop checks next.
            return

    def _note_failure(self, error) -> None:
        delay = RETRY_DELAYS_SECONDS[min(self._failures, len(RETRY_DELAYS_SECONDS) - 1)]
        self._failures += 1
        self._retry_at = self._clock() + delay
        logger.error(
            "Display recovery failed; refreshes continue and it will be retried. | "
            "error_code: %s | failures: %d | retry_seconds: %d",
            type(error).__name__,
            self._failures,
            delay,
            exc_info=error if self._failures == 1 else None,
        )
        try:
            self._runtime_state.set_display_state(
                PENDING_STATE,
                self._runtime_state.snapshot().display_commit_id,
            )
        except Exception:
            # Published in memory already; only its persistence can fail here.
            logger.exception("The failed display recovery could not be persisted.")
