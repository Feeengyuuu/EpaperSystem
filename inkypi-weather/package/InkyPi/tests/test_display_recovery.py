import threading
from types import SimpleNamespace

import pytest

from display.busy_wait import DisplayBusyTimeout
from refresh_task import RefreshTask
from runtime.display_recovery import DisplayRecovery
from runtime.refresh_contracts import (
    LifecycleState,
    TaskCancelled,
    TaskContext,
    TaskDeadlineExceeded,
)
from runtime.runtime_state import RuntimeStateStore


class Panel:
    """A display manager whose recovery fails a set number of times."""

    def __init__(self, failures, error=None):
        self.failures = failures
        self.error = error or DisplayBusyTimeout("epd.init", 1.0)
        self.calls = 0
        self.state = None

    def bind_runtime_state(self, runtime_state):
        self.state = runtime_state

    def recover_display(self, *, task_context):
        self.calls += 1
        if self.calls <= self.failures:
            raise self.error
        self.state.set_display_state("committed", "c" * 32)


def _recovery(tmp_path, panel):
    state = RuntimeStateStore(tmp_path / "runtime.json")
    state.set_display_state("committed", "a" * 32, instance_uuid="shown")
    panel.bind_runtime_state(state)
    clock = [100.0]
    recovery = DisplayRecovery(
        panel.recover_display, state,
        lambda: TaskContext.never_cancelled(deadline_monotonic=1.0),
        clock=lambda: clock[0],
    )
    return recovery, state, clock


def test_failed_recovery_marks_the_panel_unknown_and_is_retried(tmp_path):
    panel = Panel(failures=2)
    recovery, state, clock = _recovery(tmp_path, panel)
    beats = []

    assert recovery.attempt() is False
    snapshot = state.snapshot()
    assert (snapshot.display_state, snapshot.display_commit_id) == ("display_unknown", "a" * 32)
    assert snapshot.displayed_instance_uuid == "shown"

    recovery.retry_if_due()
    assert panel.calls == 1
    clock[0] += 60
    recovery.retry_if_due(lambda: beats.append(1))
    assert (panel.calls, beats, recovery.pending) == (2, [1], True)
    clock[0] += 60
    recovery.retry_if_due()
    assert panel.calls == 2
    clock[0] += 60
    recovery.retry_if_due()

    assert (panel.calls, recovery.pending) == (3, False)
    assert state.snapshot().display_state == "committed"


def test_a_page_that_reached_the_panel_ends_the_retries(tmp_path):
    panel = Panel(failures=1)
    recovery, state, clock = _recovery(tmp_path, panel)
    recovery.attempt()
    state.set_display_state("committed", "b" * 32)
    clock[0] += 3600

    recovery.retry_if_due()

    assert (panel.calls, recovery.pending) == (1, False)


def test_deadline_is_a_failure_but_cancellation_propagates(tmp_path):
    recovery, _state, _clock = _recovery(tmp_path, Panel(1, TaskDeadlineExceeded("late")))
    assert recovery.attempt() is False

    cancelled, _state, _clock = _recovery(tmp_path, Panel(1, TaskCancelled("stopping")))
    with pytest.raises(TaskCancelled):
        cancelled.attempt()


def test_worker_starts_when_startup_recovery_fails(tmp_path):
    panel = Panel(failures=1)
    config = SimpleNamespace(
        plugin_image_dir=str(tmp_path),
        get_config=lambda key=None, default=None: default,
        get_playlist_manager=lambda: SimpleNamespace(
            snapshot_all_instances=lambda: (), snapshot_active_playlist=lambda _now: None,
        ),
    )
    task = RefreshTask(config, panel)
    started = threading.Event()

    def wait_for_work():
        started.set()
        task.stop_event.wait(0.01)

    task._wait_for_work = wait_for_work
    task.start()
    try:
        assert started.wait(2.0)
        assert task.thread.is_alive()
        assert task.lifecycle.state is LifecycleState.RUNNING
        assert task.runtime_state.snapshot().display_state == "display_unknown"
    finally:
        task.stop_event.set()
        task.stop(join_timeout=2.0)
