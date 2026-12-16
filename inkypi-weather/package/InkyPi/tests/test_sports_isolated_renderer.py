import os
import subprocess
import sys
import time
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.base_plugin.render_provenance import (
    SourceProvenance,
    read_source_provenance,
)
from plugins.base_plugin.presentation import bind_presentation_instance_identity
from plugins.sports_dashboard import isolated_refresh
from runtime.long_task_executor import (
    MAX_PAYLOAD_BYTES,
    InstanceIdentity,
    LongTaskResult,
    _copy_primitive,
)
from runtime.refresh_contracts import TaskContext, freeze_payload
from runtime import command_memory, sports_isolated_renderer


def test_spawned_sports_worker_starts_without_the_web_server_or_scheduler():
    # multiprocessing executes the service entry point as __mp_main__ before
    # unpickling its target. Check in a fresh interpreter, just like the Pi.
    source = Path(__file__).resolve().parents[1] / "src"
    command = """
import runpy
import sys
runpy.run_path("inkypi.py", run_name="__mp_main__")
from runtime.long_task_executor import LongTaskExecutor
from plugins.sports_dashboard.isolated_refresh import render_sports_region_task
before = set(sys.modules)
from plugins.sports_dashboard.sports_dashboard import SportsDashboard
SportsDashboard({"id": "sports_dashboard"})
assert not before.intersection({"plugins.sports_dashboard.sports_dashboard", "refresh_task", "blueprints.main"})
web = set(sys.modules).intersection({"flask", "werkzeug", "jinja2", "blueprints.plugin"})
assert not web, web
"""
    env = os.environ.copy()
    env.pop("INKYPI_DATA_DIR", None)
    subprocess.run([sys.executable, "-B", "-c", command], cwd=source, env=env, check=True, timeout=45)


def _png_bytes(color):
    output = BytesIO()
    Image.new("RGB", (800, 480), color).save(output, format="PNG")
    return output.getvalue()


class _DeviceConfig:
    runtime_paths = SimpleNamespace(env_file="/tmp/inkypi-test.env")

    def get_config(self, key, default=None):
        return {
            "resolution": [800, 480],
            "orientation": "horizontal",
            "timezone": "America/Los_Angeles",
        }.get(key, default)

    def get_resolution(self):
        return 800, 480


class _CompletedHandle:
    def __init__(self, result):
        self._result = result
        self.canceled = False

    def result(self, timeout=None):
        return self._result

    def cancel(self):
        self.canceled = True
        return True


class _RecordingExecutor:
    def __init__(self, worker_peaks=()):
        self.submissions = []
        self.worker_peaks = worker_peaks

    def submit(self, task_name, payload, **kwargs):
        payload = _copy_primitive(payload, max_bytes=MAX_PAYLOAD_BYTES)
        self.submissions.append((task_name, payload, kwargs))
        index = sum(
            1
            for submitted_task, _payload, _kwargs in self.submissions[:-1]
            if submitted_task == sports_isolated_renderer.SPORTS_REGION_TASK
        )
        region = sports_isolated_renderer.SPORTS_REGIONS[index]
        value = {
            "region": region,
            "region_provenance": (
                SourceProvenance.FRESH_CACHE.value
                if region != "esports"
                else SourceProvenance.LIVE.value
            ),
            "image_png": _png_bytes((20 + index, 40, 60)),
            "theme_mode": "day",
            "worker_oom_score_adj": 800,
            "worker_pid": 4242 + index,
        }
        if index < len(self.worker_peaks):
            value["worker_peak_mb"] = self.worker_peaks[index]
        if region == sports_isolated_renderer.SPORTS_REGIONS[-1]:
            value.update(
                {
                    "composite_provenance": SourceProvenance.LIVE.value,
                    "skip_cache": False,
                }
            )
        return _CompletedHandle(LongTaskResult("succeeded", value=value))


def _context(seconds=10):
    return TaskContext.never_cancelled(
        deadline_monotonic=time.monotonic() + seconds
    )


def test_isolated_renderer_runs_one_short_lived_job_per_region(monkeypatch, caplog):
    # A valid peak, a malformed peak and a receipt from an older worker.
    executor = _RecordingExecutor(worker_peaks=(136.27, -1))
    monkeypatch.setattr(sports_isolated_renderer, "os", SimpleNamespace(name="posix"))
    caplog.set_level("INFO", logger=sports_isolated_renderer.__name__)
    monkeypatch.setattr(sports_isolated_renderer, "_get_executor", lambda: executor)
    maintenance_calls = []
    monkeypatch.setattr(
        sports_isolated_renderer,
        "_release_parent_transient_memory",
        lambda: (maintenance_calls.append(True) or (0, False)),
    )
    expected_identity = InstanceIdentity("sports", 1, 2)

    image = sports_isolated_renderer.render_sports_dashboard_isolated(
        settings=bind_presentation_instance_identity(
            {"id": "sports_dashboard"},
            "sports-instance",
        ),
        device_config=_DeviceConfig(),
        resolved_theme_context=freeze_payload(
            {
                "mode": "day",
                "palette": {"background": "#ffffff"},
            }
        ),
        context=_context(),
        instance_identity=expected_identity,
        identity_validator=lambda candidate: candidate == expected_identity,
        resource_sampler=lambda: SimpleNamespace(
            available_mb=240,
            swap_percent=10,
        ),
        start_min_available_mb=180,
        start_max_swap_percent=60,
        abort_min_available_mb=150,
        abort_max_swap_percent=70,
        now=SimpleNamespace(isoformat=lambda: "2026-07-27T09:00:00-07:00"),
    )

    assert executor.submissions[0][0] == sports_isolated_renderer.SPORTS_REGION_TASK
    assert executor.submissions[0][1]["region"] == "esports"
    region_submissions = [
        item
        for item in executor.submissions
        if item[0] == sports_isolated_renderer.SPORTS_REGION_TASK
    ]
    assert [item[1]["region"] for item in region_submissions] == [
        "esports",
        "football",
        "lower",
    ]
    assert maintenance_calls == [True, True, True]
    completed = [
        message for message in caplog.messages
        if "Sports Dashboard isolated region completed." in message
    ]
    assert len(completed) == 3
    assert "region: esports | worker_pid: 4242 | worker_oom_score_adj: 800 | worker_peak_mb: 136.3" in completed[0]
    assert all("worker_peak_mb: unknown" in message for message in completed[1:])
    assert region_submissions[0][1]["base_png"] is None
    assert isinstance(region_submissions[1][1]["base_png"], bytes)
    assert region_submissions[2][1]["panel_provenances"] == {
        "esports": SourceProvenance.LIVE.value,
        "football": SourceProvenance.FRESH_CACHE.value,
    }
    assert all(
        submission[1]["settings"]["worldCupScreenshotFallback"] is False
        for submission in executor.submissions
    )
    assert all(
        submission[1]["settings"]["_inkypi_sports_low_memory"] is True
        for submission in executor.submissions
    )
    assert all(
        "_inkypi_ewc_cache_only" not in submission[1]["settings"]
        for submission in executor.submissions
    )
    assert all(
        "_inkypi_presentation_instance_identity"
        not in submission[1]["settings"]
        for submission in executor.submissions
    )
    assert len(
        {
            submission[1]["cache_identity"]
            for submission in region_submissions
        }
    ) == 1
    assert all(
        submission[2]["identity_validator"](expected_identity)
        for submission in executor.submissions
    )
    assert image.size == (800, 480)
    assert image.info["inkypi_theme_mode"] == "day"
    assert read_source_provenance(image) is SourceProvenance.LIVE


def test_isolated_renderer_normalizes_thawed_night_palette_for_pillow(monkeypatch):
    executor = _RecordingExecutor()
    monkeypatch.setattr(sports_isolated_renderer, "_get_executor", lambda: executor)

    sports_isolated_renderer.render_sports_dashboard_isolated(
        settings={"id": "sports_dashboard"},
        device_config=_DeviceConfig(),
        resolved_theme_context=freeze_payload(
            {
                "mode": "night",
                "palette": {
                    "background": (0, 0, 0),
                    "panel": (0, 0, 0),
                    "ink": (255, 255, 255),
                    "muted": (194, 196, 202),
                    "rule": (46, 48, 56),
                    "accent": (107, 204, 255),
                },
            }
        ),
        context=_context(),
        instance_identity=InstanceIdentity("sports", 1, 2),
        resource_sampler=lambda: SimpleNamespace(
            available_mb=240,
            swap_percent=10,
        ),
        start_min_available_mb=180,
        start_max_swap_percent=60,
        abort_min_available_mb=150,
        abort_max_swap_percent=70,
        now=SimpleNamespace(isoformat=lambda: "2026-07-27T01:00:00-07:00"),
    )

    for _task_name, payload, _kwargs in executor.submissions:
        palette = payload["settings"]["_inkypi_theme"]["palette"]
        assert all(type(color) is tuple for color in palette.values())


class _BlockingHandle:
    def __init__(self):
        self.canceled = False

    def result(self, timeout=None):
        if self.canceled:
            return LongTaskResult("canceled", error_code="task_canceled")
        raise TimeoutError

    def cancel(self):
        self.canceled = True
        return True


def test_parent_resource_guard_terminates_child_before_hard_pressure(caplog):
    handle = _BlockingHandle()

    with pytest.raises(
        sports_isolated_renderer.SportsIsolatedResourcePressure
    ):
        sports_isolated_renderer._wait_for_result(
            handle,
            context=_context(),
            resource_sampler=lambda: SimpleNamespace(
                available_mb=149.9,
                swap_percent=60,
            ),
            abort_min_available_mb=150,
            abort_max_swap_percent=70,
            poll_seconds=0.01,
        )

    assert handle.canceled is True
    assert "available_mb: 149.9" in caplog.text
    assert "minimum_available_mb: 150" in caplog.text


@pytest.mark.parametrize("abort", ["pressure", "deadline"])
@pytest.mark.parametrize("cleanup", ["timeout", "leaked"])
def test_unconfirmed_child_cleanup_requires_process_recovery(abort, cleanup):
    class UnreapedHandle(_BlockingHandle):
        def result(self, timeout=None):
            if cleanup == "leaked":
                return LongTaskResult("failed", error_code="child_process_leaked")
            raise TimeoutError("coordinator did not finish cleanup")

    handle = UnreapedHandle()
    with pytest.raises(sports_isolated_renderer.SportsIsolatedCleanupFailed):
        sports_isolated_renderer._wait_for_result(
            handle,
            context=_context(-1 if abort == "deadline" else 10),
            resource_sampler=lambda: SimpleNamespace(available_mb=50, swap_percent=10),
            abort_min_available_mb=70,
            abort_max_swap_percent=75,
            poll_seconds=0.01,
        )
    assert handle.canceled


def test_terminal_child_leak_requires_recovery_even_without_resource_pressure():
    handle = _CompletedHandle(LongTaskResult("failed", error_code="child_process_leaked"))
    with pytest.raises(sports_isolated_renderer.SportsIsolatedCleanupFailed):
        sports_isolated_renderer._wait_for_result(
            handle,
            context=_context(),
            resource_sampler=lambda: SimpleNamespace(available_mb=240, swap_percent=10),
            abort_min_available_mb=70,
            abort_max_swap_percent=75,
            poll_seconds=0.01,
        )


@pytest.mark.parametrize(
    "sample",
    [
        SimpleNamespace(available_mb=None, swap_percent=0),
        SimpleNamespace(available_mb=240, swap_percent=float("nan")),
        SimpleNamespace(available_mb=True, swap_percent=0),
    ],
)
def test_resource_margin_fails_closed_for_invalid_metrics(sample):
    assert not sports_isolated_renderer._resource_margin_available(
        sample,
        min_available_mb=180,
        max_swap_percent=60,
    )


@pytest.mark.parametrize(
    ("sample", "expected_peak"),
    [
        ({"rss": 80, "peak": 136.27, "swap": 2}, 136.27),
        (None, None),
        ({"peak": float("nan")}, None),
        (RuntimeError("memory unavailable"), None),
    ],
)
def test_worker_samples_peak_once_after_render_without_risking_the_image(
    monkeypatch, sample, expected_peak
):
    events = []

    def render(payload, cancel_event):
        events.append("render")
        return {"image_png": b"encoded"}

    def read_memory():
        events.append("sample")
        if isinstance(sample, Exception):
            raise sample
        return sample

    monkeypatch.setattr(isolated_refresh, "_render_sports_region_task", render)
    monkeypatch.setattr(command_memory, "process_memory_mb", read_memory)
    result = isolated_refresh.render_sports_region_task({}, None)

    assert events == ["render", "sample"]
    assert result["image_png"] == b"encoded"
    assert result.get("worker_peak_mb") == expected_peak


def test_worker_oom_preference_round_trips_kernel_value(monkeypatch, tmp_path):
    score_path = tmp_path / "oom_score_adj"
    score_path.write_text("0", encoding="ascii")
    monkeypatch.setattr(isolated_refresh, "_is_posix_platform", lambda: True)

    assert isolated_refresh._prefer_worker_as_oom_victim(score_path) is True
    assert score_path.read_text(encoding="ascii") == str(
        isolated_refresh.WORKER_OOM_SCORE_ADJ
    )


def test_worker_finalize_restores_semantic_panel_provenance_order():
    ordered = isolated_refresh._ordered_panel_provenances(
        {
            "esports": SourceProvenance.LIVE.value,
            "football": SourceProvenance.FRESH_CACHE.value,
        },
        "lower",
        SourceProvenance.STALE_CACHE,
    )

    assert ordered == [
        SourceProvenance.FRESH_CACHE,
        SourceProvenance.STALE_CACHE,
        SourceProvenance.LIVE,
    ]


def test_worker_oom_preference_fails_closed_when_kernel_value_is_not_applied(
    monkeypatch,
):
    class _NoopWriter:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def write(self, _value):
            return None

        def read(self):
            return "0"

    monkeypatch.setattr(isolated_refresh, "_is_posix_platform", lambda: True)
    monkeypatch.setattr("builtins.open", lambda *_args, **_kwargs: _NoopWriter())

    assert isolated_refresh._prefer_worker_as_oom_victim() is False


def test_posix_worker_refuses_heavy_import_without_oom_preference(monkeypatch):
    monkeypatch.setattr(isolated_refresh, "_is_posix_platform", lambda: True)
    monkeypatch.setattr(
        isolated_refresh,
        "_prefer_worker_as_oom_victim",
        lambda: False,
    )

    with pytest.raises(RuntimeError, match="OOM isolation"):
        isolated_refresh._require_worker_oom_preference()


def test_each_region_learns_when_this_page_was_last_on_the_panel(monkeypatch, tmp_path):
    from display import display_history

    executor = _RecordingExecutor()
    monkeypatch.setattr(sports_isolated_renderer, "_get_executor", lambda: executor)
    monkeypatch.setattr(sports_isolated_renderer, "_release_parent_transient_memory", lambda: (0, False))
    shown = "2026-07-27T15:30:00+00:00"
    display_history.record_display(tmp_path, {"instance_uuid": "sports", "plugin_id": "sports_dashboard"}, shown)
    display_history.record_display(tmp_path, {"instance_uuid": "other", "plugin_id": "weather"},
                                   "2026-07-27T15:35:00+00:00")
    device = _DeviceConfig()
    device.display_dir = tmp_path
    identity = InstanceIdentity("sports", 1, 2)

    sports_isolated_renderer.render_sports_dashboard_isolated(
        settings={"id": "sports_dashboard"},
        device_config=device,
        resolved_theme_context=None,
        context=_context(),
        instance_identity=identity,
        identity_validator=lambda candidate: candidate == identity,
        resource_sampler=lambda: SimpleNamespace(available_mb=240, swap_percent=10),
        start_min_available_mb=180,
        start_max_swap_percent=60,
        abort_min_available_mb=150,
        abort_max_swap_percent=70,
        now=SimpleNamespace(isoformat=lambda: "2026-07-27T09:00:00-07:00"),
    )

    settings = [submission[1]["settings"] for submission in executor.submissions]
    assert settings and all(item[display_history.RECENT_DISPLAYS_SETTING] == [shown] for item in settings)


def test_the_resource_guard_says_what_the_worker_itself_held(caplog):
    # 2026-11-19: the lower region's worker took the device from 185 MB available to 47 in twenty
    # seconds, fourteen times in two days, and nothing in the journal said how big the worker was.
    handle = _BlockingHandle()
    asked = []

    def worker_memory():
        asked.append(handle.canceled)
        return "worker_pid: 61337 | worker_rss_mb: 131.4 | worker_peak_mb: 133.0 | worker_swap_mb: 2.1"

    with pytest.raises(sports_isolated_renderer.SportsIsolatedResourcePressure):
        sports_isolated_renderer._wait_for_result(
            handle,
            context=_context(),
            resource_sampler=lambda: SimpleNamespace(available_mb=47.2, swap_percent=25.2),
            abort_min_available_mb=70,
            abort_max_swap_percent=75,
            poll_seconds=0.01,
            region="lower",
            worker_memory=worker_memory,
        )

    # Read while the worker is still alive: its numbers are gone once it is stopped.
    assert asked == [False] and handle.canceled is True
    assert "region: lower" in caplog.text and "available_mb: 47.2" in caplog.text
    assert "worker_pid: 61337 | worker_rss_mb: 131.4 | worker_peak_mb: 133.0 | worker_swap_mb: 2.1" in caplog.text


def test_a_worker_whose_memory_cannot_be_read_does_not_stop_the_guard(caplog):
    handle = _BlockingHandle()

    def worker_memory():
        raise OSError("no process table")

    with pytest.raises(sports_isolated_renderer.SportsIsolatedResourcePressure):
        sports_isolated_renderer._wait_for_result(
            handle,
            context=_context(),
            resource_sampler=lambda: SimpleNamespace(available_mb=47.2, swap_percent=25.2),
            abort_min_available_mb=70,
            abort_max_swap_percent=75,
            poll_seconds=0.01,
            worker_memory=worker_memory,
        )

    assert handle.canceled is True and "worker_pid: unknown" in caplog.text


def test_worker_memory_is_read_from_the_process_table(tmp_path):
    (tmp_path / "61337").mkdir()
    (tmp_path / "61337" / "status").write_text(
        "Name:\tpython\nVmPeak:\t 2387200 kB\nVmHWM:\t  136192 kB\nVmRSS:\t  134553 kB\nVmSwap:\t    2150 kB\n",
        encoding="ascii")

    summary = sports_isolated_renderer._worker_memory_summary

    assert summary((61337,), proc_root=tmp_path) == (
        "worker_pid: 61337 | worker_rss_mb: 131.4 | worker_peak_mb: 133.0 | worker_swap_mb: 2.1")
    assert summary((), proc_root=tmp_path) == "worker_pid: none"
    assert summary((999,), proc_root=tmp_path) == "worker_pid: 999 | worker_memory: unreadable"


def test_a_stopped_worker_is_given_time_to_die_before_it_is_called_leaked(monkeypatch):
    # 2026-11-19 06:23: a worker stopped at the guard with 47 MB left on the device was not gone
    # 0.25 s after SIGKILL, was reported as leaked, and the service restarted itself.
    created = {}

    class Recorder:
        closed = False

        def __init__(self, _tasks, **options):
            created.update(options)

    monkeypatch.setattr(sports_isolated_renderer, "LongTaskExecutor", Recorder)
    monkeypatch.setattr(sports_isolated_renderer, "_EXECUTOR", None)

    sports_isolated_renderer._get_executor()

    grace = created["terminate_grace_seconds"]
    assert grace >= 1.0
    # The wait after SIGTERM, the wait after SIGKILL and the wait for the group to be gone all
    # have to fit inside the time the parent allows the cleanup.
    assert 3 * grace < sports_isolated_renderer.CHILD_CLEANUP_TIMEOUT_SECONDS
