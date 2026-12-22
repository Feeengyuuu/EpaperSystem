from datetime import datetime, timezone
from types import SimpleNamespace
import threading

from runtime.overrun_recovery import OVERRUN_REASON, OverrunPolicy, WorkerRecoveryCooldown
from runtime.refresh_contracts import LifecycleState
from runtime.runtime_status import record_supervised_recovery, recovery_events
from runtime.worker_liveness import (
    MISSING_WORKER_GRACE_SECONDS,
    STALLED_WORKER_GRACE_SECONDS,
    UNRECORDED_RETRY_SECONDS,
    WORKER_UNAVAILABLE_REASON,
    WorkerLivenessGuard,
    guard_for_refresh_task,
    stage_unavailable_worker,
)

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)


class Task:
    def __init__(self, *, alive=True, state=LifecycleState.RUNNING, heartbeat=0.0, active=None):
        self.thread = None if alive is None else SimpleNamespace(is_alive=lambda: alive)
        self.lifecycle = SimpleNamespace(state=state)
        self.heartbeat = heartbeat
        self.active = active
        self.device_config = None
        self.restart_request = None

    def active_operation_snapshot(self):
        return self.active

    def scheduler_snapshot(self):
        return SimpleNamespace(heartbeat_monotonic=self.heartbeat)

    def stage_restart_request(self, request):
        self.restart_request = dict(request)
        return self.restart_request


def _guard(history=(), *, enabled=True):
    clock = [0.0]
    cooldown = WorkerRecoveryCooldown(
        WORKER_UNAVAILABLE_REASON, 3600.0,
        history=lambda: list(history), wall_clock=NOW.timestamp,
    )
    return WorkerLivenessGuard(OverrunPolicy(enabled=enabled), cooldown, clock=lambda: clock[0]), clock


def _verdict(task, seconds, **kwargs):
    guard, clock = _guard(**kwargs)
    first = guard.evaluate(task)
    clock[0] = seconds
    return first, guard.evaluate(task)


def test_missing_or_dead_worker_is_replaced_after_a_grace_period():
    for task in (Task(alive=None, state=LifecycleState.STARTING), Task(alive=False)):
        assert _verdict(task, MISSING_WORKER_GRACE_SECONDS - 1) == (None, None)
        first, request = _verdict(task, MISSING_WORKER_GRACE_SECONDS)
        assert first is None
        assert request["reason"] == WORKER_UNAVAILABLE_REASON
        assert request["detail"] == "worker_missing"


def test_silent_scheduler_is_replaced_only_without_an_active_command():
    silent = STALLED_WORKER_GRACE_SECONDS
    assert _verdict(Task(), silent - 1)[1] is None
    assert _verdict(Task(active=object()), silent * 10)[1] is None
    assert _verdict(Task(), silent)[1]["detail"] == "worker_stalled"


def test_stopping_service_and_disabled_policy_never_restart():
    for state in (LifecycleState.QUIESCING, LifecycleState.DRAINING, LifecycleState.STOPPED):
        assert _verdict(Task(alive=False, state=state), 10_000)[1] is None
    assert _verdict(Task(alive=False), 10_000, enabled=False)[1] is None


def test_recent_recovery_suppresses_another_restart(caplog):
    recent = {"at": NOW.isoformat(), "reason": WORKER_UNAVAILABLE_REASON}
    guard, clock = _guard(history=[recent])
    task = Task(alive=False)
    for seconds in (0, 400, 500, 600):
        clock[0] = float(seconds)
        assert guard.evaluate(task) is None
    assert sum("suppresses" in record.getMessage() for record in caplog.records) == 1

    # A recovery of another kind has its own interval.
    other = {"at": NOW.isoformat(), "reason": OVERRUN_REASON}
    assert _verdict(Task(alive=False), 400, history=[other])[1] is not None


def test_guard_needs_a_task_that_publishes_its_worker():
    assert guard_for_refresh_task(SimpleNamespace(restart_request=None)) is None
    assert guard_for_refresh_task(Task()) is not None


def test_ledger_keeps_the_reason(tmp_path):
    config = SimpleNamespace(runtime_paths=SimpleNamespace(data_dir=tmp_path, release_id="r1"))
    record_supervised_recovery(config, WORKER_UNAVAILABLE_REASON)
    assert recovery_events(tmp_path)[0]["reason"] == WORKER_UNAVAILABLE_REASON


def _device_config(data_dir):
    return SimpleNamespace(
        runtime_paths=SimpleNamespace(data_dir=data_dir, release_id="r1"),
        get_config=lambda _key, default=None: default,
    )


def test_no_restart_while_the_ledger_cannot_be_written(monkeypatch, tmp_path, caplog):
    """A read-only card must not make every new process restart after the grace period."""

    attempts = []

    def refuse(*_args, **_kwargs):
        attempts.append(1)
        raise OSError(30, "Read-only file system")

    task = Task(alive=False)
    task.device_config = _device_config(tmp_path)
    guard, clock = _guard()
    with monkeypatch.context() as broken:
        broken.setattr("runtime.runtime_status.atomic_write_json", refuse)
        for seconds in range(0, 895, 5):
            clock[0] = float(seconds)
            assert stage_unavailable_worker(guard, task) is None
    assert task.restart_request is None
    assert len(attempts) == 1
    assert sum("cannot be recorded" in record.getMessage() for record in caplog.records) == 1

    # The card recovers: the replacement goes ahead and the next process knows about it.
    clock[0] = MISSING_WORKER_GRACE_SECONDS + UNRECORDED_RETRY_SECONDS
    assert stage_unavailable_worker(guard, task)["reason"] == WORKER_UNAVAILABLE_REASON
    assert [event["reason"] for event in recovery_events(tmp_path)] == [WORKER_UNAVAILABLE_REASON]
    assert guard_for_refresh_task(task)._cooldown.active()


def test_restart_monitor_replaces_a_dead_worker(monkeypatch, tmp_path):
    import inkypi
    from runtime import worker_liveness

    interrupted = threading.Event()
    timers = []
    monkeypatch.setattr(inkypi, "RESTART_REQUEST_POLL_SECONDS", 0.001)
    monkeypatch.setattr(worker_liveness, "CHECK_INTERVAL_SECONDS", 0.0)
    monkeypatch.setattr(worker_liveness, "MISSING_WORKER_GRACE_SECONDS", 0.0)
    monkeypatch.setattr(inkypi, "_interrupt_waitress_for_restart", interrupted.set)
    monkeypatch.setattr(
        inkypi.threading, "Timer",
        lambda seconds, callback: SimpleNamespace(start=lambda: timers.append(seconds)),
    )
    task = Task(alive=False)
    task.device_config = _device_config(tmp_path)

    inkypi._monitor_restart_request(task, threading.Event())

    assert interrupted.is_set()
    assert task.restart_request["reason"] == WORKER_UNAVAILABLE_REASON
    assert timers == [inkypi.ISOLATION_RECOVERY_EXIT_TIMEOUT_SECONDS]
    assert len(recovery_events(tmp_path)) == 1
