import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from PIL import Image

from display.busy_wait import DisplayBusyTimeout
from display.display_transaction import DisplayTransaction
from health import HealthPublisher, ReadinessEvaluator
from model import PlaylistManager
from runtime.display_staleness import (
    MIN_STALE_SECONDS,
    SAMPLE_INTERVAL_SECONDS,
    PanelWriteLog,
    RotationExpectation,
    panel_component,
)
from runtime.refresh_contracts import TaskCancelled, TaskContext
from runtime.runtime_state import RuntimeStateStore

LONGEST_HEALTHY_GAP_SECONDS = 447


class Panel:
    def __init__(self):
        self.error = None
        self.writes = 0

    def prepare_image(self, image, *, image_settings=()):
        return image.copy()

    def hardware_fingerprint(self, image_settings=()):
        return "fake"

    def write_hardware_path(self, _path, *, image_settings=(), task_context):
        if self.error is not None:
            raise self.error
        self.writes += 1


@pytest.fixture
def panel_transaction(tmp_path):
    panel = Panel()
    transaction = DisplayTransaction(
        panel,
        display_dir=tmp_path / "display",
        compatibility_image_path=tmp_path / "display" / "current_image.png",
        runtime_state_store=RuntimeStateStore(tmp_path / "runtime.json"),
    )
    return transaction, panel


def _show(transaction, color):
    image = Image.new("RGB", (8, 6), color)
    context = TaskContext.never_cancelled(deadline_monotonic=time.monotonic() + 5)
    return transaction.commit(transaction.prepare(image), task_context=context)


def _rotation_task(*, plugins=2, interval=300, start="00:00", end="24:00", now=None):
    current = [now or datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)]
    manager = PlaylistManager.from_dict({
        "playlists": [{
            "name": "Daily", "start_time": start, "end_time": end,
            "plugins": [
                {"plugin_id": f"p{n}", "name": f"P{n}", "plugin_settings": {}, "refresh": {"interval": 60}}
                for n in range(plugins)
            ],
        }],
        "active_playlist": None,
    })
    values = {"plugin_cycle_interval_seconds": interval}
    return SimpleNamespace(
        device_config=SimpleNamespace(
            get_playlist_manager=lambda: manager,
            get_config=lambda key, default=None: values.get(key, default),
        ),
        _get_current_datetime=lambda: current[0],
        current=current,
        values=values,
    )


def _verdict(display, now, *, dev_mode=False):
    publisher = HealthPublisher(release_id="r", clock=lambda: now, started_monotonic=0.0)
    publisher.publish_components({
        "runtime": {"dev_mode": dev_mode},
        "lifecycle": {"state": "running"},
        "config": {"valid": True, "writable": True, "source": "primary"},
        "display": {"state": "committed", "commit_id": "a" * 32, **display},
        "queue": {"depth": 0, "capacity": 32, "accepting": True},
        "scheduler": {"heartbeat_monotonic": now, "tick_seconds": 30.0},
        "startup": {"degraded": False},
        "cache_lifecycle": {"tier": "healthy"},
    })
    result = ReadinessEvaluator().evaluate(publisher.snapshot(), now_monotonic=now)
    return result.status, result.error_codes


def _display(**overrides):
    return {
        "rotation_expected_since_monotonic": 0.0,
        "stale_after_seconds": MIN_STALE_SECONDS,
        "last_commit_monotonic": 1000.0,
        "consecutive_write_failures": 0,
        **overrides,
    }


def test_failing_panel_is_counted_and_a_good_write_clears_it(panel_transaction):
    transaction, panel = panel_transaction
    _show(transaction, "red")
    committed = transaction.panel_writes.status().last_commit_monotonic
    panel.error = DisplayBusyTimeout("epd.init", 1.0)
    for color in ("blue", "green", "blue"):
        with pytest.raises(DisplayBusyTimeout):
            _show(transaction, color)

    task = SimpleNamespace(display_manager=SimpleNamespace(transaction=transaction))
    component = panel_component(task, time.monotonic() + 50)
    assert component["consecutive_write_failures"] == 3
    assert component["last_write_failure_code"] == "DisplayBusyTimeout"
    assert component["last_commit_monotonic"] == committed
    assert 49 <= component["last_hardware_write_age_seconds"] <= 60

    # The failed writes may have disturbed the page the manifest still names.
    panel.error = None
    assert _show(transaction, "red").hardware_written is True
    assert transaction.panel_writes.status().consecutive_failures == 0


def test_cancelled_write_is_not_a_panel_failure(panel_transaction):
    transaction, panel = panel_transaction
    panel.error = TaskCancelled("stopping")
    with pytest.raises(TaskCancelled):
        _show(transaction, "red")
    assert transaction.panel_writes.status().consecutive_failures == 0


def test_write_age_survives_a_restart_through_the_manifest():
    log = PanelWriteLog()
    written = (datetime.now(timezone.utc) - timedelta(seconds=90)).isoformat()
    log.seed(written)
    task = SimpleNamespace(
        display_manager=SimpleNamespace(transaction=SimpleNamespace(panel_writes=log))
    )
    component = panel_component(task, time.monotonic())
    assert component["last_hardware_write_at"] == written
    assert 89 <= component["last_hardware_write_age_seconds"] <= 100
    assert component["last_commit_monotonic"] is None


def test_allowance_has_margin_and_follows_a_long_interval():
    normal = RotationExpectation().sample(_rotation_task(interval=300), 10.0)
    assert normal["rotation_expected_since_monotonic"] == 10.0
    assert normal["stale_after_seconds"] >= 2 * LONGEST_HEALTHY_GAP_SECONDS

    hourly = RotationExpectation().sample(_rotation_task(interval=3600), 10.0)
    assert hourly["stale_after_seconds"] == 4 * 3600


@pytest.mark.parametrize("options", [
    {"plugins": 0},
    {"plugins": 1},
    {"start": "08:00", "end": "10:00"},
])
def test_nothing_is_expected_when_no_playlist_should_rotate(options):
    sample = RotationExpectation().sample(_rotation_task(**options), 10.0)
    assert sample["rotation_expected_since_monotonic"] is None


def test_quiet_hours_and_a_new_interval_start_a_new_wait():
    task = _rotation_task(start="08:00", end="22:00")
    expectation = RotationExpectation()
    assert expectation.sample(task, 0.0)["rotation_expected_since_monotonic"] == 0.0

    task.current[0] = datetime(2026, 12, 21, 23, 0, tzinfo=timezone.utc)
    night = 40_000.0
    assert expectation.sample(task, night)["rotation_expected_since_monotonic"] is None
    task.current[0] = datetime(2026, 12, 22, 8, 0, tzinfo=timezone.utc)
    morning = night + 32_400
    assert expectation.sample(task, morning)["rotation_expected_since_monotonic"] == morning
    task.values["plugin_cycle_interval_seconds"] = 600
    later = morning + SAMPLE_INTERVAL_SECONDS
    assert expectation.sample(task, later)["rotation_expected_since_monotonic"] == later


def test_readiness_reports_a_display_that_stopped_changing():
    limit = 1000.0 + MIN_STALE_SECONDS
    assert _verdict(_display(), 1000.0 + LONGEST_HEALTHY_GAP_SECONDS) == ("ready", ())
    assert _verdict(_display(), limit) == ("ready", ())
    assert _verdict(_display(), limit + 1) == ("degraded", ("display_stale",))
    assert _verdict(_display(consecutive_write_failures=2), limit + 1) == ("not_ready", ("display_stale",))
    assert _verdict(_display(), limit + MIN_STALE_SECONDS + 1) == ("not_ready", ("display_stale",))
    assert _verdict(_display(consecutive_write_failures=2), limit * 9, dev_mode=True)[0] == "degraded"


def test_readiness_ignores_age_outside_rotation_and_before_the_first_commit():
    assert _verdict(_display(rotation_expected_since_monotonic=None), 90_000.0) == ("ready", ())
    waiting = _display(rotation_expected_since_monotonic=5000.0)
    assert _verdict(waiting, 5000.0 + MIN_STALE_SECONDS)[0] == "ready"
    never = _display(rotation_expected_since_monotonic=0.0, last_commit_monotonic=None)
    assert _verdict(never, MIN_STALE_SECONDS + 1)[0] == "degraded"
