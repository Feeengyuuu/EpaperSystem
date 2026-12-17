"""Exercise short-lived data without ever fetching in DISPLAY_CACHE."""
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from runtime.refresh_planning import collect_due_candidates, plan_candidate
from runtime.refresh_policy import display_freshness
from tests.test_refresh_planning import FORTY_PAGES, NOW, _half_hourly_page


def steam_due(*, wait=20, last=150, retry=0, next_page=True, freshness=FORTY_PAGES):
    item = _half_hourly_page(fetched_ago=timedelta(seconds=last), precedes_display=next_page)
    page = replace(item.instance, plugin_id="steam_profile_dashboard", settings={"statusCacheSeconds": "30"},
                   refresh={"interval": 900})
    if retry:
        state = replace(item.state.data, next_retry_at=(NOW + timedelta(seconds=retry)).isoformat())
        item = replace(item, state=replace(item.state, data=state))
    return collect_due_candidates([replace(item, instance=page)], now=NOW,
                                  display_freshness=freshness, rotation_wait_seconds=wait)


def test_steam_plans_only_one_bounded_presence_probe_close_to_the_next_turn():
    before = steam_due(wait=100)
    assert not before.data
    assert NOW + timedelta(seconds=80) in before.wakeups
    candidate, = steam_due().data
    assert candidate.precedes_display
    assert plan_candidate(candidate, {}).presence_probe
    # Neither a repeat, a last-second network call nor an unrelated instance.
    for options in (dict(last=6), dict(wait=4), dict(next_page=False), dict(retry=60),
                    dict(freshness=None), dict(freshness=display_freshness(None, 300, 2))):
        assert not steam_due(**options).data
    ordinary, = steam_due(last=901, wait=180).data
    assert not plan_candidate(ordinary, {}).presence_probe
    urgent, = steam_due(last=303, wait=19).data
    assert plan_candidate(urgent, {}).presence_probe
    assert not steam_due(last=303, wait=5).data


def test_presence_probe_fetches_only_summaries_and_keeps_full_timestamp(monkeypatch):
    from plugins.steam_profile_dashboard import steam_profile_dashboard as mod
    plugin = mod.SteamProfileDashboard({"id": "steam_profile_dashboard"})
    calls = []
    def request(method, url, **options):
        calls.append((url, options))
        return SimpleNamespace(data={"response": {"players": [
            {"steamid": "8", "personastate": 1}, {"steamid": "7", "personastate": 1, "gameid": "42"},
        ]}})
    monkeypatch.setattr(mod, "get_http_client", lambda: SimpleNamespace(request_json=request))
    entry = {"full_updated_at": 900, "status_updated_at": 930, "data": {
        "profile": {"steamid": "7", "gameid": "10"}, "friends": [{"steamid": "8"}],
        "recent_games": [], "owned_games": [], "game_progress": {"old": True}, "app_details": {"old": True},
    }}
    data = plugin._presence_snapshot("unused", "7", entry, 1000)
    assert data["_status_updated_at"] == 1000 and data["_full_updated_at"] == 900
    assert data["profile"]["gameid"] == "42" and entry["data"]["profile"]["gameid"] == "10"
    assert not data["game_progress"] and not data["app_details"]
    assert data["online_friend_count"] == 1
    assert len(calls) == 1 and calls[0][0].endswith("/GetPlayerSummaries/v2/")
    assert calls[0][1]["params"]["steamids"] == "7,8"
    assert calls[0][1]["timeout"] <= 6 and calls[0][1]["max_bytes"] <= 512 * 1024
    with pytest.raises(ValueError):
        plugin._presence_snapshot("unused", "9", entry, 1000)


def test_presence_dispatch_has_same_deadline_after_burst_liveness_yield(tmp_path, monkeypatch):
    from runtime.refresh_policy import ResourceSample
    from tests.test_refresh_task import _make_runtime_task

    task, _, clock = _make_runtime_task(tmp_path)
    candidate, = steam_due().data
    monkeypatch.setattr(task, "_get_rotation_wait_seconds", lambda: 13)
    plan = plan_candidate(candidate, {})
    for cmd in [task._command_for_refresh_plan("Daily", plan, NOW),
                task._background_data_command(SimpleNamespace(name="Daily"), candidate, NOW,
                                              ResourceSample(150, 20), priority=98)]:
        assert cmd.payload["presence_probe"] is True
        assert cmd.deadline_monotonic - clock.monotonic() == 10


def test_presence_uses_other_theme_offline_art_and_updates_only_status(tmp_path, monkeypatch):
    from plugins.steam_profile_dashboard import steam_profile_dashboard as mod
    from plugins.base_plugin.render_provenance import SourceProvenance, read_source_provenance
    from tests.test_steam_profile_cached_redraw import Device, OWNER, FRIEND, SETTINGS, forbidden, seed, theme
    from PIL import Image

    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    plugin = mod.SteamProfileDashboard({"id": "steam_profile_dashboard"})
    _, earlier = seed(plugin, mode="day", age=110)
    device = Device()
    monkeypatch.setattr(device, "load_env_key", lambda _: "unused")
    monkeypatch.setattr(mod, "get_theme_context", lambda _: theme("night"))
    monkeypatch.setattr(plugin, "_fetch_dashboard_data", forbidden)
    monkeypatch.setattr(plugin, "_write_steam_profile_context", lambda *_: None)
    calls = []

    def request(*args, **kwargs):
        calls.append(1)
        return SimpleNamespace(data={"response": {"players": [
            {"steamid": OWNER, "personastate": 1}, {"steamid": FRIEND, "personastate": 0},
        ]}})

    def render(data, dimensions, colors):
        assert plugin._media_read_only and colors["mode"] == "night"
        assert data["online_friend_count"] == 0
        return Image.new("RGB", dimensions)

    monkeypatch.setattr(mod, "get_http_client", lambda: SimpleNamespace(request_json=request))
    monkeypatch.setattr(plugin, "_render_dashboard", render)
    with plugin.generate_image(dict(SETTINGS, _presence_probe=True), device) as image:
        assert read_source_provenance(image) is SourceProvenance.LIVE
    monkeypatch.setattr(device, "load_env_key", forbidden)
    with plugin.generate_image(dict(SETTINGS, _theme_render_only=True), device) as image:
        assert read_source_provenance(image) is SourceProvenance.FRESH_CACHE
        assert image.info["steam_profile_full_updated_at"] == earlier["full_updated_at"]
        assert image.info["steam_profile_status_updated_at"] > earlier["status_updated_at"]
    assert calls == [1]
