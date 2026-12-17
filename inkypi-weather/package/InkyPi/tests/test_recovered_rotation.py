"""A fresh Weather display should not lose its whole round to a short RAM dip."""

from datetime import datetime, timedelta, timezone

import pytest

from runtime.refresh_contracts import JobStatus
from runtime.refresh_policy import ResourceSample
from tests.test_refresh_task import (
    RuntimeClock, _make_runtime_task, _runtime_playlist, _runtime_plugin_data, _write_runtime_theme_cache,
)
from tests.test_weather_rotation_resource_deferral import (
    HEALTHY, LOW, STEADY, _displays, _drive, _rotation_runtime,
)


def _weather_round(tmp_path, monkeypatch):
    task, device, weather, members, start = _rotation_runtime(tmp_path, monkeypatch, pending_members=3)
    playlist = device.get_playlist_manager().playlists[0]
    for name in ("pending_0", "pending_1", "pending_2"):
        _write_runtime_theme_cache(task, members[name], "day")
    playlist.plugin_rotation_queue = [instance.instance_uuid for instance in members.values()]
    playlist.plugin_rotation_recent_history = []
    clock = task._clock.__self__
    events = _drive(task, clock, monkeypatch, start, 20, sample=ResourceSample(145.7, 20))
    assert events[0][1:] == ("weather", JobStatus.CANCELED, "weather_browser_start_margin")
    assert [name for _now, name in _displays(events)] == ["cached_page"]
    assert playlist.plugin_rotation_queue[-1] == weather.instance_uuid
    return task, playlist, weather, members, clock, start


def test_recovered_weather_uses_next_slot_once_without_reordering_other_pages(tmp_path, monkeypatch):
    task, playlist, weather, members, clock, start = _weather_round(tmp_path, monkeypatch)
    events = _drive(task, clock, monkeypatch, start, 900, sample=STEADY)
    assert [name for _now, name in _displays(events)] == ["weather", "pending_0", "pending_1"]
    assert playlist.plugin_rotation_queue == [members["pending_2"].instance_uuid]
    assert task._weather_display_starvation.deferred_since(weather.instance_uuid) is None


@pytest.mark.parametrize("sample", [LOW, ResourceSample(140, 70)])
def test_weather_keeps_place_until_memory_and_swap_recover(tmp_path, monkeypatch, sample):
    task, playlist, weather, members, clock, start = _weather_round(tmp_path, monkeypatch)
    low = _drive(task, clock, monkeypatch, start, 300, sample=sample)
    assert [event[1] for event in low] == ["pending_0"]
    assert playlist.plugin_rotation_queue[-1] == weather.instance_uuid
    recovered = _drive(task, clock, monkeypatch, start, 300, sample=HEALTHY)
    assert [name for _now, name in _displays(recovered)] == ["weather"]


def test_approaching_weather_retry_prepares_once_and_admits_only_light_work(tmp_path, monkeypatch):
    task, _playlist, weather, _members, clock, start = _weather_round(tmp_path, monkeypatch)
    manager = task.device_config.get_playlist_manager()
    active = manager.snapshot_active_playlist(start)
    assert manager.add_plugin_to_playlist_snapshot(active.name, _runtime_plugin_data("image_url", "Image"))
    assert manager.add_plugin_to_playlist_snapshot(active.name, _runtime_plugin_data("sports_dashboard", "Sports"))
    calls = []
    monkeypatch.setattr(task, "_run_memory_maintenance", lambda reason, **_kwargs: calls.append(reason))
    _drive(task, clock, monkeypatch, start, 290, sample=LOW)
    assert calls == ["weather-rotation-preparation"]
    now = start + timedelta(seconds=310)
    assert task._select_independent_refresh_command(now) is None
    assert manager.add_plugin_to_playlist_snapshot(active.name, _runtime_plugin_data("clock", "Clock"))
    assert task._select_independent_refresh_command(now).plugin_id == "clock"
    assert task._weather_display_starvation.deferred_since(weather.instance_uuid) is not None


def test_existing_reservation_is_not_stolen_by_recovered_weather(tmp_path, monkeypatch):
    task, playlist, _weather, members, clock, start = _weather_round(tmp_path, monkeypatch)
    alternate = members["pending_2"].instance_uuid
    selected = playlist.reserve_next_plugin({alternate})
    assert selected.instance_uuid == alternate
    events = _drive(task, clock, monkeypatch, start, 300, sample=STEADY)
    assert [name for _now, name in _displays(events)] == ["pending_2"]


def test_sports_ian_releases_idle_pages_and_resamples_once_per_cooldown(tmp_path, monkeypatch):
    task, *_rest = _rotation_runtime(tmp_path, monkeypatch, pending_members=0)
    before = ResourceSample(114.92578125, 27)
    after = ResourceSample(118, 27)
    samples = iter([before, after, before])
    trims = []
    monkeypatch.setattr(task, "_resource_sample", lambda: next(samples))
    monkeypatch.setattr(task, "_malloc_trim", lambda: trims.append(True) or True)
    assert task._sample_ian_resources().available_mb == after.available_mb
    assert task._sample_ian_resources().available_mb == before.available_mb
    assert trims == [True]


@pytest.mark.parametrize("attempt_age_minutes", [2, 31])
def test_sports_scheduler_reclaims_before_excluding_an_unproven_retry(tmp_path, monkeypatch, attempt_age_minutes):
    now = datetime(2026, 12, 17, 12, tzinfo=timezone.utc)
    playlist = _runtime_playlist(_runtime_plugin_data("sports_dashboard", "Sports", latest_refresh_time=None))
    task, device, _clock = _make_runtime_task(
        tmp_path, playlists=[playlist], clock=RuntimeClock(wall=now.timestamp()),
    )
    device.config.update(theme_mode="day", active_theme="day")
    monkeypatch.setattr(task, "_live_due_candidates", lambda *args: [])
    task.runtime_state.record_deferral(
        playlist.plugins[0].instance_uuid, (now - timedelta(minutes=attempt_age_minutes)).isoformat(),
        (now - timedelta(seconds=1)).isoformat(),
    )
    trims = []
    monkeypatch.setattr(task, "_resource_sample", lambda: ResourceSample(118 if trims else 114.9, 27))
    monkeypatch.setattr(task, "_malloc_trim", lambda: trims.append(True) or True)
    command = task._select_independent_refresh_command(now)
    assert trims == [True]
    assert command is not None and command.plugin_id == "sports_dashboard"
    assert task._sports_liveness_window is None


@pytest.mark.parametrize("plugin_id", ["ticketmaster_events", "sports_dashboard"])
def test_weather_preparation_does_not_cancel_or_extend_a_quiet_window(tmp_path, monkeypatch, plugin_id):
    now = datetime(2026, 12, 17, 12, tzinfo=timezone.utc)
    playlist = _runtime_playlist(_runtime_plugin_data(plugin_id, "Renderer", latest_refresh_time=None))
    task, device, clock = _make_runtime_task(
        tmp_path, playlists=[playlist], clock=RuntimeClock(wall=now.timestamp()),
    )
    device.config.update(theme_mode="day", active_theme="day")
    monkeypatch.setattr(task, "_live_due_candidates", lambda *args: [])
    identity = playlist.plugins[0].instance_uuid
    task.runtime_state.record_deferral(
        identity, (now - timedelta(minutes=31)).isoformat(), (now - timedelta(seconds=1)).isoformat(),
    )
    monkeypatch.setattr(task, "_resource_sample", lambda: ResourceSample(110, 27))
    monkeypatch.setattr(task, "_malloc_trim", lambda: False)
    monkeypatch.setattr(task, "_run_memory_maintenance", lambda *args, **kwargs: None)
    assert task._select_independent_refresh_command(now) is None
    liveness = task._sports_liveness if plugin_id == "sports_dashboard" else task._ticketmaster_liveness
    window = liveness.window
    assert window is not None and window.instance_uuid == identity
    task._weather_display_starvation.preparing = True
    clock.advance(50)
    monkeypatch.setattr(task, "_resource_sample", lambda: ResourceSample(124, 27))
    assert task._select_independent_refresh_command(now + timedelta(seconds=50)) is None
    assert liveness.window is window
    if plugin_id == "ticketmaster_events":
        assert task._ticketmaster_bootstrap_due_since[identity] == now - timedelta(minutes=31)
    clock.advance(41)
    assert task._select_independent_refresh_command(now + timedelta(seconds=91)) is None
    assert liveness.window is None and liveness.cooldown_until_monotonic > clock.monotonic()


@pytest.mark.parametrize("sample", [ResourceSample(69.1, 24), ResourceSample(114, 70), ResourceSample(None, 20)])
def test_sports_reclamation_skips_hard_pressure_excess_swap_and_unknown_memory(tmp_path, monkeypatch, sample):
    task, *_rest = _rotation_runtime(tmp_path, monkeypatch, pending_members=0)
    monkeypatch.setattr(task, "_resource_sample", lambda: sample)
    monkeypatch.setattr(task, "_malloc_trim", lambda: pytest.fail("unexpected memory recovery"))
    observed = task._sample_ian_resources()
    assert (observed.available_mb, observed.swap_percent) == (sample.available_mb, sample.swap_percent)


@pytest.mark.parametrize(("after", "eligible"), [
    (ResourceSample(115, 24), True),
    (ResourceSample(114.9, 24), False),
    (ResourceSample(118, 75), False),
])
def test_ticketmaster_scheduler_rechecks_both_limits_after_reclaim(tmp_path, monkeypatch, after, eligible):
    now = datetime(2026, 12, 17, 12, tzinfo=timezone.utc)
    playlist = _runtime_playlist(_runtime_plugin_data("ticketmaster_events", "Tickets", latest_refresh_time=None))
    task, device, _clock = _make_runtime_task(
        tmp_path, playlists=[playlist], clock=RuntimeClock(wall=now.timestamp()),
    )
    device.config.update(theme_mode="day", active_theme="day")
    trims = []
    monkeypatch.setattr(task, "_resource_sample", lambda: after if trims else ResourceSample(111.99, 26))
    monkeypatch.setattr(task, "_malloc_trim", lambda: trims.append(True) or True)
    command = task._select_independent_refresh_command(now)
    assert trims == [True]
    if eligible:
        assert command.plugin_id == "ticketmaster_events"
    else:
        assert command is None
        state = task.runtime_state.snapshot().instances[playlist.plugins[0].instance_uuid].data
        assert state.last_failure_at is None
        assert state.next_retry_at == (now + timedelta(seconds=60)).isoformat()
