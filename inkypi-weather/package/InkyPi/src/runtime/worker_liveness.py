"""Replace the process when its refresh worker is gone or hangs between commands.

``overrun_recovery`` watches a command that runs past its deadline. Nothing watched for a
worker thread that never started or died, or for one stuck in scheduler selection or cache
maintenance, where no command is active. Both freeze the frame while the web UI keeps
answering, so they stage the same supervised replacement, bounded by the same minimum
interval from the persisted recovery ledger. The ledger is written first: on a card that
has become read-only every new process would find the same fault and no trace of the last
restart, so an unrecorded replacement is not made at all.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from runtime.overrun_recovery import OverrunPolicy, WorkerRecoveryCooldown
from runtime.refresh_contracts import LifecycleState
from runtime.runtime_status import record_supervised_recovery

logger = logging.getLogger(__name__)

WORKER_UNAVAILABLE_REASON = "refresh_worker_unavailable"
CHECK_INTERVAL_SECONDS = 5.0
MISSING_WORKER_GRACE_SECONDS = 300.0
# How long an unwritable ledger holds the replacement back before it is tried again.
UNRECORDED_RETRY_SECONDS = 600.0
# The longest healthy silence is the 900 s retry ceiling; a recovery write adds up to 210 s.
STALLED_WORKER_GRACE_SECONDS = 1800.0


class WorkerLivenessGuard:
    """Decide, from the restart monitor thread, whether the refresh worker needs replacing."""

    def __init__(self, policy: OverrunPolicy, cooldown: WorkerRecoveryCooldown, *, clock=time.monotonic):
        self.policy = policy
        self._cooldown = cooldown
        self._clock = clock
        self._next_check = None
        self._missing_since = None
        self._suppressed = False

    def evaluate(self, refresh_task: Any) -> dict | None:
        now = self._clock()
        if not self.policy.enabled or (self._next_check is not None and now < self._next_check):
            return None
        self._next_check = now + CHECK_INTERVAL_SECONDS
        fault = self._fault(refresh_task, now)
        if fault is None:
            self._suppressed = False
            return None
        detail, seconds = fault
        if self._cooldown.active():
            if not self._suppressed:
                self._suppressed = True
                logger.error(
                    "Refresh worker is unavailable, but a recent recovery suppresses "
                    "another restart. | detail: %s | seconds: %.0f", detail, seconds,
                )
            return None
        return {"reason": WORKER_UNAVAILABLE_REASON, "detail": detail, "seconds": round(seconds, 1)}

    def hold(self, seconds: float) -> None:
        """Look again only after ``seconds``."""

        self._next_check = self._clock() + seconds

    def _fault(self, refresh_task, now):
        # STARTING after the monitor runs means start() itself failed; later states mean
        # the service is stopping and the worker is meant to end.
        if refresh_task.lifecycle.state not in {LifecycleState.STARTING, LifecycleState.RUNNING}:
            self._missing_since = None
            return None
        thread = refresh_task.thread
        if thread is None or not thread.is_alive():
            if self._missing_since is None:
                self._missing_since = now
            missing = now - self._missing_since
            return ("worker_missing", missing) if missing >= MISSING_WORKER_GRACE_SECONDS else None
        self._missing_since = None
        # Deadline before heartbeat: the worker beats before it withdraws a deadline.
        if refresh_task.active_operation_snapshot() is not None:
            return None
        heartbeat = refresh_task.scheduler_snapshot().heartbeat_monotonic
        if heartbeat is None:
            return None
        silent = now - heartbeat
        return ("worker_stalled", silent) if silent >= STALLED_WORKER_GRACE_SECONDS else None


def guard_for_refresh_task(refresh_task: Any) -> WorkerLivenessGuard | None:
    """Build a guard only for tasks that publish their worker and lifecycle."""

    if not all(hasattr(refresh_task, name) for name in ("thread", "lifecycle")) or not all(
        callable(getattr(refresh_task, name, None))
        for name in ("active_operation_snapshot", "scheduler_snapshot", "stage_restart_request")
    ):
        return None
    policy = OverrunPolicy.from_config(getattr(refresh_task, "device_config", None))
    return WorkerLivenessGuard(
        policy,
        WorkerRecoveryCooldown.for_refresh_task(
            refresh_task, WORKER_UNAVAILABLE_REASON, policy.min_interval_seconds,
        ),
    )


def stage_unavailable_worker(guard: WorkerLivenessGuard | None, refresh_task: Any) -> dict | None:
    """Stage supervised replacement of a missing or silent worker, if there is one."""

    request = None if guard is None else guard.evaluate(refresh_task)
    if request is None:
        return None
    if not record_supervised_recovery(getattr(refresh_task, "device_config", None), request["reason"]):
        guard.hold(UNRECORDED_RETRY_SECONDS)
        logger.error(
            "Refresh worker is unavailable, but a restart that cannot be recorded could repeat "
            "without end; not restarting. | detail: %s | seconds: %.1f",
            request["detail"], request["seconds"],
        )
        return None
    logger.error(
        "Refresh worker is unavailable; requesting supervised process replacement. | "
        "detail: %s | seconds: %.1f", request["detail"], request["seconds"],
    )
    return refresh_task.stage_restart_request({**request, "recorded": True})
