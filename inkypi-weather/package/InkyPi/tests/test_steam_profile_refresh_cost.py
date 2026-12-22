import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.steam_profile_dashboard import steam_profile_dashboard as steam_profile_module  # noqa: E402
from plugins.steam_profile_dashboard.steam_profile_dashboard import SteamProfileDashboard  # noqa: E402
from runtime.refresh_contracts import TaskCancelled  # noqa: E402


def _plugin():
    return SteamProfileDashboard({"id": "steam_profile_dashboard"})


def _full_refresh_plugin(monkeypatch, store_requests):
    """A plugin whose account has two recent games; store name lookups are recorded."""
    plugin = _plugin()

    def steam_api(path, _key, _params):
        if "GetPlayerSummaries" in path:
            return {"response": {"players": [{"steamid": "7", "personaname": "Owner", "personastate": 1}]}}
        if "GetRecentlyPlayedGames" in path:
            return {"response": {"games": [{"appid": 10, "name": "Ten"}, {"appid": 20, "name": "Twenty"}]}}
        return {}

    def store(appids, language, _filters):
        store_requests.append((tuple(str(appid) for appid in appids), language))
        return {str(appid): {"name": f"{language}-{appid}"} for appid in appids}, len(appids)

    monkeypatch.setattr(plugin, "_steam_api", steam_api)
    monkeypatch.setattr(plugin, "_fetch_store_appdetails_map", store)
    monkeypatch.setattr(plugin, "_fetch_store_appdetails", lambda *_a, **_k: {})
    monkeypatch.setattr(plugin, "_fetch_game_progress", lambda *_a, **_k: ({}, 0))
    monkeypatch.setattr(plugin, "_fetch_list_facts", lambda *_a, **_k: ({}, 0))
    return plugin


SETTINGS = {"includeBadges": "false", "includeFriends": "false", "includeBans": "false"}


def test_full_refresh_asks_the_store_only_for_games_without_a_saved_name(monkeypatch):
    store_requests = []
    plugin = _full_refresh_plugin(monkeypatch, store_requests)

    first = plugin._get_dashboard_data("key", "7", SETTINGS, {}, 1000.0, 60, 30)

    assert sorted(first["localized_game_names"]) == ["10", "20"]
    assert len(store_requests) == 2

    store_requests.clear()
    cache_entry = {"status_updated_at": 0, "full_updated_at": 0, "data": plugin._json_safe(first)}
    second = plugin._get_dashboard_data("key", "7", SETTINGS, cache_entry, 5000.0, 60, 30)

    assert second["refresh_mode"] == "full"
    assert store_requests == []
    assert second["localized_game_names"] == first["localized_game_names"]
    assert second["api_calls"] == first["api_calls"] - 4


def test_full_refresh_asks_again_for_a_name_the_store_did_not_answer(monkeypatch):
    store_requests = []
    plugin = _full_refresh_plugin(monkeypatch, store_requests)
    saved = {
        "10": {"schinese": "十", "english": "Ten", "fallback": "Ten", "display": "十"},
        "20": {"schinese": "", "english": "", "fallback": "Twenty", "display": "Twenty"},
    }
    cache_entry = {"status_updated_at": 0, "full_updated_at": 0,
                   "data": {"profile": {}, "localized_game_names": saved}}

    data = plugin._get_dashboard_data("key", "7", SETTINGS, cache_entry, 5000.0, 60, 30)

    assert [appids for appids, _language in store_requests] == [("20",), ("20",)]
    assert data["localized_game_names"]["10"] == saved["10"]
    assert data["localized_game_names"]["20"]["display"] == "schinese-20"
    assert cache_entry["data"]["localized_game_names"] == saved


def test_cache_is_written_compactly_and_replaced_whole(monkeypatch, tmp_path):
    plugin = _plugin()
    monkeypatch.setattr(plugin, "_cache_dir", lambda: str(tmp_path))
    data = {"profile": {"personaname": "名字"}, "owned_games": [{"appid": 1}], "_status_updated_at": 5,
            "_full_updated_at": 6}

    plugin._write_cache("key", {"data": plugin._json_safe(data), "full_updated_at": 6})

    text = (tmp_path / "key.json").read_text(encoding="utf-8")
    assert "\n" not in text and ": " not in text
    assert plugin._read_cache("key") == {
        "data": {"profile": {"personaname": "名字"}, "owned_games": [{"appid": 1}]}, "full_updated_at": 6,
    }
    assert data["_status_updated_at"] == 5

    with pytest.raises(TypeError):
        plugin._write_cache("key", {"data": object()})
    assert json.loads((tmp_path / "key.json").read_text(encoding="utf-8"))["full_updated_at"] == 6
    assert [path.name for path in tmp_path.iterdir()] == ["key.json"]


@pytest.mark.parametrize("enabled", [True, False])
def test_badge_count_and_xp_use_only_the_badges_api(monkeypatch, enabled):
    plugin = _full_refresh_plugin(monkeypatch, [])
    api = plugin._steam_api
    calls = []
    badges = {"player_xp": 1234, "badges": [{"badgeid": 1, "appid": 10}, {"badgeid": 2}]}

    def record(path, key, params):
        if "GetBadges" in path:
            calls.append(params)
            return {"response": badges}
        return api(path, key, params)

    monkeypatch.setattr(plugin, "_steam_api", record)
    monkeypatch.setattr(steam_profile_module, "get_http_session", lambda: pytest.fail("unexpected community request"))
    data = plugin._fetch_dashboard_data("key", "7", dict(SETTINGS, includeBadges=str(enabled).lower()))

    assert calls == ([{"steamid": "7"}] if enabled else [])
    assert data["badges"] == (badges if enabled else {})
    assert "badge_icons" not in data


def test_cancelled_badge_request_aborts_full_refresh(monkeypatch):
    plugin = _full_refresh_plugin(monkeypatch, [])
    api = plugin._steam_api

    def cancel_badges(path, key, params):
        if "GetBadges" in path:
            raise TaskCancelled("cancelled on badge request")
        return api(path, key, params)

    monkeypatch.setattr(plugin, "_steam_api", cancel_badges)
    with pytest.raises(TaskCancelled, match="cancelled on badge request"):
        plugin._fetch_dashboard_data("key", "7", dict(SETTINGS, includeBadges="true"))


class _CancellingSession:
    def get(self, *_args, **_kwargs):
        raise TaskCancelled("stop")


@pytest.mark.parametrize("call", [
    lambda plugin: plugin._fetch_dashboard_data("key", "7", SETTINGS),
    lambda plugin: plugin._fetch_profile_status("key", "7"),
    lambda plugin: plugin._reconcile_community_presence({"personastate": 0}, "7"),
    lambda plugin: plugin._fetch_store_appdetails_map(["10"], "schinese", "basic"),
    lambda plugin: plugin._refresh_live(),
])
def test_cancellation_leaves_every_network_step(monkeypatch, call):
    plugin = _plugin()
    monkeypatch.setattr(steam_profile_module, "get_http_session", lambda: _CancellingSession())

    def refresh_live():
        cached = {"profile": {"gameid": "10"}, "friends": [{"steamid": "8"}], "localized_game_names": {}}
        entry = {"status_updated_at": 0, "full_updated_at": 1000.0, "data": cached}
        monkeypatch.setattr(plugin, "_fetch_profile_status", lambda *_a: ({"gameid": "20"}, 1, []))
        return plugin._get_dashboard_data("key", "7", {}, entry, 1000.0, 60, 30)

    plugin._refresh_live = refresh_live
    with pytest.raises(TaskCancelled):
        call(plugin)


@pytest.mark.parametrize("failing", ["_refresh_cached_friend_statuses", "_steam_api", "_fetch_store_appdetails"])
def test_cancellation_leaves_a_status_refresh_at_each_step(monkeypatch, failing):
    plugin = _plugin()
    cached = {"profile": {"gameid": "10"}, "friends": [{"steamid": "8"}], "localized_game_names": {}}
    entry = {"status_updated_at": 0, "full_updated_at": 1000.0, "data": cached}
    monkeypatch.setattr(plugin, "_fetch_profile_status", lambda *_a: ({"gameid": "20"}, 1, []))
    monkeypatch.setattr(plugin, "_refresh_cached_friend_statuses", lambda *_a: 1)
    monkeypatch.setattr(plugin, "_steam_api", lambda *_a: {"response": {"games": [{"appid": 20}]}})
    monkeypatch.setattr(plugin, "_fetch_store_appdetails", lambda *_a: {})

    def cancel(*_args, **_kwargs):
        raise TaskCancelled("stop")

    monkeypatch.setattr(plugin, failing, cancel)

    with pytest.raises(TaskCancelled):
        plugin._get_dashboard_data("key", "7", {}, entry, 1000.0, 60, 30)


def test_cancellation_is_not_answered_with_the_stale_picture(monkeypatch, tmp_path):
    plugin = _plugin()
    picture = tmp_path / "old.png"
    picture.write_bytes(b"not read")
    monkeypatch.setattr(steam_profile_module, "get_theme_context", lambda _config: {"mode": "day"})
    monkeypatch.setattr(plugin, "_read_cache", lambda _key: {"image_path": str(picture), "data": {"profile": {}}})

    def cancel(*_args, **_kwargs):
        raise TaskCancelled("stop")

    monkeypatch.setattr(plugin, "_get_dashboard_data", cancel)

    class Config:
        def get_resolution(self):
            return (800, 480)

        def get_config(self, _key, default=None):
            return default

        def load_env_key(self, _key):
            return "test-key"

    with pytest.raises(TaskCancelled):
        plugin.generate_image({}, Config())
