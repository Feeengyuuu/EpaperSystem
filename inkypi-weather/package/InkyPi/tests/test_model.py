import threading
from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from model import (
    Playlist,
    PlaylistManager,
    PluginInstance,
    PluginInstanceSnapshot,
    RefreshInfo,
)


class MutableSettingsLeaf:
    def __init__(self, values):
        self.values = list(values)

class TestPlaylist:

    @pytest.mark.parametrize(
        "start,end,current,expected,priority",
        [
            # --- Non-wrapping cases 09:00 <-> 15:00 ---
            ("09:00", "15:00", "08:59", False, 360),  # just before start
            ("09:00", "15:00", "09:00", True, 360),   # exactly at start
            ("09:00", "15:00", "12:00", True, 360),   # during
            ("09:00", "15:00", "14:59", True, 360),   # just before end
            ("09:00", "15:00", "15:00", False, 360),  # exactly at end
            ("09:00", "15:00", "23:00", False, 360),  # way after
    
            # --- Wrapping cases (crossing midnight) 21:00 <-> 03:00 ---
            ("21:00", "03:00", "20:59", False, 360),  # just before start
            ("21:00", "03:00", "21:00", True, 360),   # exactly at start
            ("21:00", "03:00", "23:59", True, 360),   # before midnight
            ("21:00", "03:00", "00:00", True, 360),   # after midnight, inside
            ("21:00", "03:00", "02:59", True, 360),   # just before end
            ("21:00", "03:00", "03:00", False, 360),  # exactly at end
            ("21:00", "03:00", "11:00", False, 360),  # way after
    
            # --- Equal start and end 12:00 <-> 12:00 ---
            ("12:00", "12:00", "11:59", False, 0),
            ("12:00", "12:00", "12:00", False, 0),
            ("12:00", "12:00", "12:01", False, 0),
    
            # --- Midnight boundaries 18:00 <-> 00:00 ---
            ("18:00", "00:00", "17:59", False, 360),  # before start
            ("18:00", "00:00", "23:59", True, 360),   # before end
            ("18:00", "00:00", "00:00", False, 360),  # exactly at end
    
            # --- Midnight boundaries 00:00 <-> 06:00 ---
            ("00:00", "06:00", "00:00", True, 360),   # start at midnight
            ("00:00", "06:00", "05:59", True, 360),   # before end
            ("00:00", "06:00", "06:00", False, 360),  # exactly at end

            # --- All day 00:00 <-> 24:00 ---
            ("00:00", "24:00", "00:00", True, 1440),   # exactly at start
            ("00:00", "24:00", "10:00", True, 1440),   # during
            ("00:00", "24:00", "24:00", False, 1440),  # exactly at end
        ]
    )
    def test_is_active_and_priority(self, start, end, current, expected, priority):
        playlist = Playlist("Test Playlist", start, end)
        assert playlist.is_active(current) == expected
        assert playlist.get_priority() == priority

    def test_get_next_plugin_shuffled_queue_without_immediate_repeat(self, monkeypatch):
        playlist = Playlist(
            "Test Playlist",
            "00:00",
            "24:00",
            plugins=[
                {"plugin_id": "one", "name": "One", "plugin_settings": {}, "refresh": {"interval": 300}},
                {"plugin_id": "two", "name": "Two", "plugin_settings": {}, "refresh": {"interval": 300}},
                {"plugin_id": "three", "name": "Three", "plugin_settings": {}, "refresh": {"interval": 300}},
            ],
            current_plugin_index=1,
        )

        def fake_shuffle(items):
            items[:] = [items[1], items[2], items[0]]

        monkeypatch.setattr("model.random.shuffle", fake_shuffle)

        plugin = playlist.get_next_plugin()

        assert plugin.name == "Three"
        assert playlist.current_plugin_index == 2
        assert playlist.plugin_rotation_queue == [
            playlist._plugin_rotation_key(playlist.plugins[1]),
            playlist._plugin_rotation_key(playlist.plugins[0]),
        ]

    def test_get_next_plugin_single_item(self):
        playlist = Playlist(
            "Test Playlist",
            "00:00",
            "24:00",
            plugins=[
                {"plugin_id": "one", "name": "One", "plugin_settings": {}, "refresh": {"interval": 300}},
            ],
            current_plugin_index=0,
        )

        assert playlist.get_next_plugin().name == "One"
        assert playlist.current_plugin_index == 0
        assert playlist.plugin_rotation_recent_history == [
            playlist._plugin_rotation_key(playlist.plugins[0])
        ]

    def test_get_next_plugin_uses_every_plugin_before_repeating(self, monkeypatch):
        playlist = Playlist(
            "Test Playlist",
            "00:00",
            "24:00",
            plugins=[
                {"plugin_id": "one", "name": "One", "plugin_settings": {}, "refresh": {"interval": 300}},
                {"plugin_id": "two", "name": "Two", "plugin_settings": {}, "refresh": {"interval": 300}},
                {"plugin_id": "three", "name": "Three", "plugin_settings": {}, "refresh": {"interval": 300}},
                {"plugin_id": "four", "name": "Four", "plugin_settings": {}, "refresh": {"interval": 300}},
            ],
        )

        monkeypatch.setattr("model.random.shuffle", lambda items: items.reverse())

        first_round = [playlist.get_next_plugin().name for _ in range(4)]
        second_round_first = playlist.get_next_plugin().name

        assert len(first_round) == len(set(first_round))
        assert set(first_round) == {"One", "Two", "Three", "Four"}
        assert second_round_first != first_round[-1]

    def test_get_next_plugin_persists_queue_through_dict_roundtrip(self, monkeypatch):
        playlist = Playlist(
            "Test Playlist",
            "00:00",
            "24:00",
            plugins=[
                {"plugin_id": "one", "name": "One", "plugin_settings": {}, "refresh": {"interval": 300}},
                {"plugin_id": "two", "name": "Two", "plugin_settings": {}, "refresh": {"interval": 300}},
                {"plugin_id": "three", "name": "Three", "plugin_settings": {}, "refresh": {"interval": 300}},
            ],
        )

        monkeypatch.setattr("model.random.shuffle", lambda items: items.reverse())

        selected_before_write = playlist.get_next_plugin().name
        restored = Playlist.from_dict(playlist.to_dict())
        remaining_after_write = [restored.get_next_plugin().name for _ in range(2)]

        assert selected_before_write == "Three"
        assert remaining_after_write == ["Two", "One"]

    def test_get_next_plugin_uses_remaining_random_pool_before_refill(self, monkeypatch):
        playlist = Playlist(
            "Test Playlist",
            "00:00",
            "24:00",
            plugins=[
                {"plugin_id": "one", "name": "One", "plugin_settings": {}, "refresh": {"interval": 300}},
                {"plugin_id": "two", "name": "Two", "plugin_settings": {}, "refresh": {"interval": 300}},
                {"plugin_id": "three", "name": "Three", "plugin_settings": {}, "refresh": {"interval": 300}},
                {"plugin_id": "four", "name": "Four", "plugin_settings": {}, "refresh": {"interval": 300}},
                {"plugin_id": "five", "name": "Five", "plugin_settings": {}, "refresh": {"interval": 300}},
                {"plugin_id": "six", "name": "Six", "plugin_settings": {}, "refresh": {"interval": 300}},
            ],
            current_plugin_index=4,
        )
        playlist.plugin_rotation_pool = [
            playlist._plugin_rotation_key(plugin) for plugin in playlist.plugins
        ]
        playlist.plugin_rotation_queue = [
            playlist._plugin_rotation_key(playlist.plugins[2]),
            playlist._plugin_rotation_key(playlist.plugins[5]),
        ]

        monkeypatch.setattr("model.random.shuffle", lambda items: None)

        plugin = playlist.get_next_plugin()

        assert plugin.name == "Three"
        assert playlist.plugin_rotation_queue == [
            playlist._plugin_rotation_key(playlist.plugins[5]),
        ]
        assert playlist.plugin_rotation_recent_history == [
            playlist._plugin_rotation_key(playlist.plugins[2]),
        ]

    def test_get_next_plugin_refills_random_pool_after_all_plugins_displayed(self, monkeypatch):
        playlist = Playlist(
            "Test Playlist",
            "00:00",
            "24:00",
            plugins=[
                {"plugin_id": "one", "name": "One", "plugin_settings": {}, "refresh": {"interval": 300}},
                {"plugin_id": "two", "name": "Two", "plugin_settings": {}, "refresh": {"interval": 300}},
                {"plugin_id": "three", "name": "Three", "plugin_settings": {}, "refresh": {"interval": 300}},
                {"plugin_id": "four", "name": "Four", "plugin_settings": {}, "refresh": {"interval": 300}},
                {"plugin_id": "five", "name": "Five", "plugin_settings": {}, "refresh": {"interval": 300}},
                {"plugin_id": "six", "name": "Six", "plugin_settings": {}, "refresh": {"interval": 300}},
            ],
            current_plugin_index=5,
            plugin_rotation_queue=[],
            plugin_rotation_recent_history=[
                '["six","Six"]',
                '["five","Five"]',
                '["four","Four"]',
                '["three","Three"]',
                '["two","Two"]',
            ],
        )

        def fake_shuffle(items):
            items[:] = [
                playlist._plugin_rotation_key(playlist.plugins[5]),
                playlist._plugin_rotation_key(playlist.plugins[4]),
                playlist._plugin_rotation_key(playlist.plugins[3]),
                playlist._plugin_rotation_key(playlist.plugins[2]),
                playlist._plugin_rotation_key(playlist.plugins[1]),
                playlist._plugin_rotation_key(playlist.plugins[0]),
            ]

        monkeypatch.setattr("model.random.shuffle", fake_shuffle)

        plugin = playlist.get_next_plugin()

        assert plugin.name == "Five"
        assert playlist.plugin_rotation_queue == [
            playlist._plugin_rotation_key(playlist.plugins[5]),
            playlist._plugin_rotation_key(playlist.plugins[3]),
            playlist._plugin_rotation_key(playlist.plugins[2]),
            playlist._plugin_rotation_key(playlist.plugins[1]),
            playlist._plugin_rotation_key(playlist.plugins[0]),
        ]
        assert playlist.plugin_rotation_recent_history == [
            playlist._plugin_rotation_key(playlist.plugins[4])
        ]


class TestPlaylistManager:

    def test_from_dict_handles_missing_config(self):
        manager = PlaylistManager.from_dict(None)

        assert manager.playlists == []
        assert manager.active_playlist is None

    def test_should_refresh_accepts_string_interval_and_aligns_timezone(self):
        latest_refresh = datetime(2026, 5, 26, 7, 0)
        current_time = datetime(2026, 5, 26, 7, 5, tzinfo=timezone.utc)

        assert PlaylistManager.should_refresh(latest_refresh, "300", current_time)

    @pytest.mark.parametrize(
        "interval_seconds",
        [None, "invalid", float("nan"), float("inf"), float("-inf")],
    )
    def test_should_refresh_legacy_invalid_or_nonfinite_interval_is_due(
        self,
        interval_seconds,
    ):
        now = datetime(2026, 7, 9, 12, 0)

        assert PlaylistManager.should_refresh(
            now - timedelta(seconds=1),
            interval_seconds,
            now,
        )


class TestPlaylistManagerIdentity:

    @staticmethod
    def _manager_with_home_plugin(settings=None):
        return PlaylistManager.from_dict({
            "playlists": [{
                "name": "Default",
                "start_time": "00:00",
                "end_time": "24:00",
                "plugins": [{
                    "plugin_id": "weather",
                    "name": "Home",
                    "plugin_settings": settings or {},
                    "refresh": {"interval": 300},
                }],
            }],
        })

    def test_delete_and_same_name_recreate_cannot_match_old_snapshot(self):
        manager = self._manager_with_home_plugin()
        old = manager.find_plugin("weather", "Home")
        old_snapshot = manager.snapshot_instance(old.instance_uuid)

        removed = manager.delete_plugin_instance(old.instance_uuid)
        assert manager.add_plugin_to_playlist("Default", {
            "plugin_id": "weather",
            "name": "Home",
            "plugin_settings": {},
            "refresh": {"interval": 300},
        })
        new = manager.find_plugin("weather", "Home")

        assert removed.instance_uuid == old_snapshot.instance_uuid
        assert new.instance_uuid != old_snapshot.instance_uuid
        assert manager.snapshot_instance(old_snapshot.instance_uuid) is None

    def test_snapshot_is_deeply_immutable_and_isolated_from_updates(self):
        manager = self._manager_with_home_plugin({
            "appearance": {"theme": "dark", "accents": ["red", "blue"]},
        })
        instance = manager.find_plugin("weather", "Home")
        snapshot = manager.snapshot_instance(instance.instance_uuid)

        with pytest.raises(TypeError):
            snapshot.settings["appearance"]["theme"] = "light"
        with pytest.raises(TypeError):
            snapshot.settings["appearance"]["accents"][0] = "green"
        with pytest.raises(TypeError):
            snapshot.refresh["interval"] = 600

        updated = manager.update_plugin_instance(
            instance.instance_uuid,
            settings={"appearance": {"theme": "light", "accents": ["green"]}},
        )

        assert updated.settings["appearance"]["theme"] == "light"
        assert snapshot.settings["appearance"]["theme"] == "dark"
        assert snapshot.settings["appearance"]["accents"] == ("red", "blue")

    def test_snapshot_update_rejects_stale_generation(self):
        manager = self._manager_with_home_plugin({"units": "metric"})
        instance = manager.find_plugin("weather", "Home")
        before = manager.snapshot_instance(instance.instance_uuid)

        result = manager.update_plugin_instance(
            instance.instance_uuid,
            settings={"units": "imperial"},
            expected_generation=before.structural_generation + 1,
        )

        assert result is None
        assert manager.snapshot_instance(instance.instance_uuid) == before

    def test_snapshot_update_rejects_stale_settings_revision(self):
        manager = self._manager_with_home_plugin({"units": "metric"})
        instance = manager.find_plugin("weather", "Home")
        before = manager.snapshot_instance(instance.instance_uuid)

        result = manager.update_plugin_instance(
            instance.instance_uuid,
            settings={"units": "imperial"},
            expected_settings_revision=before.settings_revision + 1,
        )

        assert result is None
        assert manager.snapshot_instance(instance.instance_uuid) == before

    def test_snapshot_delete_rejects_stale_generation(self):
        manager = self._manager_with_home_plugin()
        instance = manager.find_plugin("weather", "Home")
        before = manager.snapshot_instance(instance.instance_uuid)

        result = manager.delete_plugin_instance(
            instance.instance_uuid,
            expected_generation=before.structural_generation + 1,
        )

        assert result is None
        assert manager.snapshot_instance(instance.instance_uuid) == before

    def test_snapshot_noop_update_does_not_advance_settings_revision(self):
        manager = self._manager_with_home_plugin({"units": "metric"})
        instance = manager.find_plugin("weather", "Home")
        before = manager.snapshot_instance(instance.instance_uuid)

        after = manager.update_plugin_instance(
            instance.instance_uuid,
            settings={"units": "metric"},
            refresh={"interval": 300},
            name="Home",
            expected_generation=before.structural_generation,
            expected_settings_revision=before.settings_revision,
        )

        assert after.settings_revision == before.settings_revision
        assert after.structural_generation == before.structural_generation

    @pytest.mark.parametrize(
        "changes",
        [
            {"settings": {"units": "imperial"}},
            {"refresh": {"interval": 600}},
            {"name": "Away"},
        ],
    )
    def test_snapshot_effective_update_advances_settings_revision_once(self, changes):
        manager = self._manager_with_home_plugin({"units": "metric"})
        instance = manager.find_plugin("weather", "Home")
        before = manager.snapshot_instance(instance.instance_uuid)

        after = manager.update_plugin_instance(instance.instance_uuid, **changes)

        assert after.settings_revision == before.settings_revision + 1
        assert after.structural_generation == before.structural_generation

    def test_manager_replaces_duplicate_serialized_uuids(self):
        manager = PlaylistManager.from_dict({
            "playlists": [
                {
                    "name": "Morning",
                    "start_time": "00:00",
                    "end_time": "12:00",
                    "plugins": [{
                        "plugin_id": "weather",
                        "name": "Home",
                        "plugin_settings": {},
                        "refresh": {"interval": 300},
                        "instance_uuid": "duplicate-instance-uuid",
                    }],
                },
                {
                    "name": "Evening",
                    "start_time": "12:00",
                    "end_time": "24:00",
                    "plugins": [{
                        "plugin_id": "clock",
                        "name": "Clock",
                        "plugin_settings": {},
                        "refresh": {"interval": 60},
                        "instance_uuid": "duplicate-instance-uuid",
                    }],
                },
            ],
        })

        instances = [plugin for playlist in manager.playlists for plugin in playlist.plugins]
        uuids = [plugin.instance_uuid for plugin in instances]
        restored = PlaylistManager.from_dict(manager.to_dict())
        restored_uuids = [
            plugin.instance_uuid
            for playlist in restored.playlists
            for plugin in playlist.plugins
        ]

        assert uuids[0] == "duplicate-instance-uuid"
        assert len(set(uuids)) == 2
        assert restored_uuids == uuids

    def test_uuid_rotation_resets_legacy_identity_bag(self, monkeypatch):
        legacy_keys = ['["one","One"]', '["two","Two"]']
        playlist = Playlist.from_dict({
            "name": "Default",
            "start_time": "00:00",
            "end_time": "24:00",
            "plugins": [
                {"plugin_id": "one", "name": "One", "plugin_settings": {}, "refresh": {}},
                {"plugin_id": "two", "name": "Two", "plugin_settings": {}, "refresh": {}},
            ],
            "plugin_rotation_queue": list(legacy_keys),
            "plugin_rotation_pool": list(legacy_keys),
            "plugin_rotation_recent_history": list(reversed(legacy_keys)),
        })
        monkeypatch.setattr("model.random.shuffle", lambda items: None)

        selected = playlist.get_next_plugin()
        uuid_keys = [plugin.instance_uuid for plugin in playlist.plugins]

        assert selected.instance_uuid == uuid_keys[0]
        assert playlist.plugin_rotation_pool == uuid_keys
        assert playlist.plugin_rotation_queue == uuid_keys[1:]
        assert playlist.plugin_rotation_recent_history == [uuid_keys[0]]

    def test_from_dict_detaches_snapshot_and_rotation_state_from_input(self):
        source = {
            "playlists": [{
                "name": "Default",
                "start_time": "00:00",
                "end_time": "24:00",
                "plugins": [{
                    "plugin_id": "weather",
                    "name": "Home",
                    "plugin_settings": {"appearance": {"theme": "dark"}},
                    "refresh": {"interval": 300, "days": ["monday"]},
                    "instance_uuid": "home-instance",
                }],
                "plugin_rotation_queue": ["home-instance"],
                "plugin_rotation_pool": ["home-instance"],
                "plugin_rotation_recent_history": ["home-instance"],
            }],
        }
        manager = PlaylistManager.from_dict(source)
        instance = manager.find_plugin("weather", "Home")
        before = manager.snapshot_instance(instance.instance_uuid)

        source_playlist = source["playlists"][0]
        source_plugin = source_playlist["plugins"][0]
        source_plugin["plugin_settings"]["appearance"]["theme"] = "light"
        source_plugin["refresh"]["days"].append("tuesday")
        source_playlist["plugin_rotation_queue"].append("external")
        source_playlist["plugin_rotation_pool"].append("external")
        source_playlist["plugin_rotation_recent_history"].append("external")

        after = manager.snapshot_instance(instance.instance_uuid)
        live_playlist = manager.get_playlist("Default")
        assert after.settings_revision == before.settings_revision
        assert after == before
        assert live_playlist.plugin_rotation_queue == ["home-instance"]
        assert live_playlist.plugin_rotation_pool == ["home-instance"]
        assert live_playlist.plugin_rotation_recent_history == ["home-instance"]

    def test_add_plugin_detaches_snapshot_from_plugin_data(self):
        manager = PlaylistManager.from_dict({
            "playlists": [{
                "name": "Default",
                "start_time": "00:00",
                "end_time": "24:00",
                "plugins": [],
            }],
        })
        plugin_data = {
            "plugin_id": "weather",
            "name": "Home",
            "plugin_settings": {"appearance": {"theme": "dark"}},
            "refresh": {"interval": 300, "days": ["monday"]},
        }
        assert manager.add_plugin_to_playlist("Default", plugin_data)
        instance = manager.find_plugin("weather", "Home")
        before = manager.snapshot_instance(instance.instance_uuid)

        plugin_data["plugin_settings"]["appearance"]["theme"] = "light"
        plugin_data["refresh"]["days"].append("tuesday")

        after = manager.snapshot_instance(instance.instance_uuid)
        assert after.settings_revision == before.settings_revision
        assert after == before

    def test_to_dict_detaches_snapshot_and_rotation_state_from_result(self):
        manager = self._manager_with_home_plugin({
            "appearance": {"theme": "dark"},
        })
        instance = manager.find_plugin("weather", "Home")
        playlist = manager.get_playlist("Default")
        playlist.plugin_rotation_queue = [instance.instance_uuid]
        playlist.plugin_rotation_pool = [instance.instance_uuid]
        playlist.plugin_rotation_recent_history = [instance.instance_uuid]
        before = manager.snapshot_instance(instance.instance_uuid)

        candidate = manager.to_dict()
        candidate_playlist = candidate["playlists"][0]
        candidate_plugin = candidate_playlist["plugins"][0]
        candidate_plugin["plugin_settings"]["appearance"]["theme"] = "light"
        candidate_plugin["refresh"]["interval"] = 600
        candidate_playlist["plugin_rotation_queue"].append("external")
        candidate_playlist["plugin_rotation_pool"].append("external")
        candidate_playlist["plugin_rotation_recent_history"].append("external")

        after = manager.snapshot_instance(instance.instance_uuid)
        assert after.settings_revision == before.settings_revision
        assert after == before
        assert playlist.plugin_rotation_queue == [instance.instance_uuid]
        assert playlist.plugin_rotation_pool == [instance.instance_uuid]
        assert playlist.plugin_rotation_recent_history == [instance.instance_uuid]

    def test_duplicate_uuid_on_add_rotates_new_identity_and_roundtrip_is_stable(self):
        manager = PlaylistManager.from_dict({
            "playlists": [{
                "name": "Default",
                "start_time": "00:00",
                "end_time": "24:00",
                "plugins": [{
                    "plugin_id": "weather",
                    "name": "Home",
                    "plugin_settings": {},
                    "refresh": {"interval": 300},
                    "instance_uuid": "shared-instance",
                }],
            }],
        })
        plugin_data = {
            "plugin_id": "clock",
            "name": "Clock",
            "plugin_settings": {},
            "refresh": {"interval": 60},
            "instance_uuid": "shared-instance",
        }

        assert manager.add_plugin_to_playlist("Default", plugin_data)
        existing = manager.find_plugin("weather", "Home")
        added = manager.find_plugin("clock", "Clock")
        current_uuids = [existing.instance_uuid, added.instance_uuid]
        serialized = manager.to_dict()
        restored = PlaylistManager.from_dict(serialized)
        restored_uuids = [
            plugin.instance_uuid
            for plugin in restored.get_playlist("Default").plugins
        ]

        assert existing.instance_uuid == "shared-instance"
        assert added.instance_uuid != existing.instance_uuid
        assert restored_uuids == current_uuids
        assert restored.to_dict() == serialized

    def test_compatibility_update_detaches_snapshot_from_updated_data(self):
        playlist = Playlist(
            "Default",
            "00:00",
            "24:00",
            plugins=[{
                "plugin_id": "weather",
                "name": "Home",
                "plugin_settings": {},
                "refresh": {},
            }],
        )
        updated_data = {
            "settings": {"appearance": {"theme": "dark"}},
            "refresh": {"interval": 300, "days": ["monday"]},
        }
        assert playlist.update_plugin("weather", "Home", updated_data)
        instance = playlist.find_plugin("weather", "Home")
        before = instance.snapshot()

        updated_data["settings"]["appearance"]["theme"] = "light"
        updated_data["refresh"]["days"].append("tuesday")

        assert instance.snapshot() == before


class TestRefreshInfo:

    def test_from_dict_handles_missing_config(self):
        refresh_info = RefreshInfo.from_dict(None)

        assert refresh_info.refresh_time is None
        assert refresh_info.image_hash is None

    def test_get_refresh_datetime_ignores_invalid_timestamp(self):
        refresh_info = RefreshInfo.from_dict({"refresh_time": "not-a-time"})

        assert refresh_info.get_refresh_datetime() is None


class TestPluginInstance:

    def test_legacy_plugin_instance_receives_stable_uuid_and_revisions(self):
        instance = PluginInstance.from_dict({
            "plugin_id": "weather",
            "name": "Home",
            "plugin_settings": {},
            "refresh": {"interval": 300},
        })

        serialized = instance.to_dict()
        restored = PluginInstance.from_dict(serialized)

        assert serialized["instance_uuid"] == instance.instance_uuid
        assert restored.instance_uuid == instance.instance_uuid
        assert restored.structural_generation == 1
        assert restored.settings_revision == 1

    @pytest.mark.parametrize("field_name", ["settings", "refresh"])
    def test_snapshot_rejects_unsupported_custom_mutable_leaf_stably(
        self,
        field_name,
    ):
        leaf = MutableSettingsLeaf(["original"])
        values = {"leaf": leaf}
        instance = PluginInstance(
            "weather",
            "Home",
            settings=values if field_name == "settings" else {},
            refresh=values if field_name == "refresh" else {},
        )

        with pytest.raises(TypeError):
            instance.snapshot()
        with pytest.raises(TypeError):
            instance.snapshot()

        assert leaf.values == ["original"]

    def test_scheduled_refresh_waits_until_scheduled_time_today(self):
        plugin = PluginInstance(
            "daily_ai_news",
            "Daily AI News",
            settings={},
            refresh={"scheduled": "07:30"},
            latest_refresh_time="2026-05-26T01:50:00+00:00",
        )

        assert not plugin.should_refresh(datetime(2026, 5, 26, 2, 0, tzinfo=timezone.utc))

    def test_scheduled_refresh_runs_after_scheduled_time_today(self):
        plugin = PluginInstance(
            "daily_ai_news",
            "Daily AI News",
            settings={},
            refresh={"scheduled": "07:30"},
            latest_refresh_time="2026-05-26T01:50:00+00:00",
        )

        assert plugin.should_refresh(datetime(2026, 5, 26, 7, 31, tzinfo=timezone.utc))

    def test_scheduled_refresh_does_not_repeat_after_today_schedule(self):
        plugin = PluginInstance(
            "daily_ai_news",
            "Daily AI News",
            settings={},
            refresh={"scheduled": "07:30"},
            latest_refresh_time="2026-05-26T07:31:00+00:00",
        )

        assert not plugin.should_refresh(datetime(2026, 5, 26, 12, 0, tzinfo=timezone.utc))

    def test_interval_refresh_uses_plugin_interval(self):
        plugin = PluginInstance(
            "clock",
            "Clock",
            settings={},
            refresh={"interval": 300},
            latest_refresh_time="2026-05-26T07:00:00+00:00",
        )

        assert plugin.should_refresh(datetime(2026, 5, 26, 7, 5, tzinfo=timezone.utc))

    def test_invalid_latest_refresh_time_refreshes_instead_of_crashing(self):
        plugin = PluginInstance(
            "clock",
            "Clock",
            settings={},
            refresh={"interval": 300},
            latest_refresh_time="not-a-time",
        )

        assert plugin.should_refresh(datetime(2026, 5, 26, 7, 5, tzinfo=timezone.utc))

    def test_invalid_scheduled_refresh_is_ignored(self):
        plugin = PluginInstance(
            "clock",
            "Clock",
            settings={},
            refresh={"scheduled": "bad"},
            latest_refresh_time="2026-05-26T07:00:00+00:00",
        )

        assert not plugin.should_refresh(datetime(2026, 5, 26, 7, 5, tzinfo=timezone.utc))
        

class TestPlaylistManagerConcurrency:

    def _plugin_dict(self, name="Instance"):
        return {"plugin_id": "clock", "name": name, "plugin_settings": {}, "refresh": {"interval": 300}}

    def test_add_playlist_rejects_duplicate_name(self):
        manager = PlaylistManager()
        assert manager.add_playlist("Morning") is True
        assert manager.add_playlist("Morning") is False
        assert manager.get_playlist_names() == ["Morning"]

    def test_update_playlist_rejects_rename_collision(self):
        manager = PlaylistManager()
        manager.add_playlist("Morning")
        manager.add_playlist("Evening")
        assert manager.update_playlist("Morning", "Evening", "06:00", "12:00") is False
        assert manager.get_playlist("Morning") is not None
        # renaming to the same name is still allowed (time-only update)
        assert manager.update_playlist("Morning", "Morning", "06:00", "12:00") is True

    def test_concurrent_add_plugin_creates_single_instance(self):
        import threading

        manager = PlaylistManager()
        manager.add_playlist("Default")
        barrier = threading.Barrier(8)
        results = []

        def worker():
            barrier.wait()
            results.append(manager.add_plugin_to_playlist("Default", self._plugin_dict()))

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert results.count(True) == 1
        assert len(manager.get_playlist("Default").plugins) == 1

    def test_concurrent_add_playlist_creates_single_playlist(self):
        import threading

        manager = PlaylistManager()
        barrier = threading.Barrier(8)
        results = []

        def worker():
            barrier.wait()
            results.append(manager.add_playlist("Race"))

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert results.count(True) == 1
        assert manager.get_playlist_names() == ["Race"]


class TestPlaylistManagerSchedulerSnapshots:

    @staticmethod
    def _plugin(
        name,
        *,
        plugin_id="clock",
        instance_uuid=None,
        settings=None,
        refresh=None,
        latest_refresh_time=None,
    ):
        data = {
            "plugin_id": plugin_id,
            "name": name,
            "plugin_settings": settings or {},
            "refresh": {"interval": 300} if refresh is None else refresh,
            "latest_refresh_time": latest_refresh_time,
        }
        if instance_uuid is not None:
            data["instance_uuid"] = instance_uuid
        return data

    @staticmethod
    def _playlist(
        name,
        start="00:00",
        end="24:00",
        plugins=None,
        **rotation,
    ):
        return {
            "name": name,
            "start_time": start,
            "end_time": end,
            "plugins": list(plugins or []),
            **rotation,
        }

    @classmethod
    def _manager(cls, *playlists, active_playlist=None):
        return PlaylistManager.from_dict(
            {
                "playlists": list(playlists),
                "active_playlist": active_playlist,
            }
        )

    @staticmethod
    def _rotation_state(manager):
        return tuple(
            (
                playlist.current_plugin_index,
                tuple(playlist.plugin_rotation_queue),
                tuple(playlist.plugin_rotation_pool),
                tuple(playlist.plugin_rotation_recent_history),
            )
            for playlist in manager.playlists
        )

    @staticmethod
    def _assert_manager_lock_released(manager):
        acquired = []

        def acquire_from_another_thread():
            lock_acquired = manager._lock.acquire(timeout=1.0)
            acquired.append(lock_acquired)
            if lock_acquired:
                manager._lock.release()

        thread = threading.Thread(target=acquire_from_another_thread)
        thread.start()
        thread.join(timeout=2.0)

        assert not thread.is_alive()
        assert acquired == [True]

    def test_snapshot_all_instances_is_deeply_immutable_and_covers_inactive_playlists(
        self,
    ):
        manager = self._manager(
            self._playlist(
                "Day",
                "08:00",
                "18:00",
                [
                    self._plugin(
                        "First",
                        instance_uuid="first-uuid",
                        settings={"nested": {"values": ["original"]}},
                    ),
                    self._plugin("Second", instance_uuid="second-uuid"),
                ],
            ),
            self._playlist(
                "Night",
                "18:00",
                "08:00",
                [self._plugin("Third", instance_uuid="third-uuid")],
            ),
            active_playlist="Day",
        )
        before_rotation = self._rotation_state(manager)

        snapshots = manager.snapshot_all_instances()

        assert isinstance(snapshots, tuple)
        assert [item.instance_uuid for item in snapshots] == [
            "first-uuid",
            "second-uuid",
            "third-uuid",
        ]
        with pytest.raises(FrozenInstanceError):
            snapshots[0].name = "Changed"
        with pytest.raises(TypeError):
            snapshots[0].settings["nested"]["values"][0] = "changed"
        manager.update_plugin_instance(
            "first-uuid",
            settings={"nested": {"values": ["updated"]}},
        )
        assert snapshots[0].settings["nested"]["values"] == ("original",)
        assert self._rotation_state(manager) == before_rotation
        assert manager.active_playlist == "Day"

    def test_snapshot_all_instances_releases_model_lock_before_filesystem_work(
        self,
        tmp_path,
    ):
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[self._plugin("Clock", instance_uuid="clock-uuid")],
            )
        )

        snapshots = manager.snapshot_all_instances()
        self._assert_manager_lock_released(manager)
        probe = tmp_path / "lock-free-probe"
        probe.write_text(snapshots[0].instance_uuid, encoding="utf-8")

        assert probe.read_text(encoding="utf-8") == "clock-uuid"

    def test_select_next_active_uses_only_eligible_uuid_bag(self, monkeypatch):
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin("One", instance_uuid="one-uuid"),
                    self._plugin("Two", instance_uuid="two-uuid"),
                    self._plugin("Three", instance_uuid="three-uuid"),
                ],
            )
        )
        monkeypatch.setattr("model.random.shuffle", lambda items: None)

        selected = manager.select_next_active_instance(
            datetime(2026, 7, 9, 12, 0),
            latest_refresh=None,
            interval_seconds=300,
            eligible_instance_uuids={"two-uuid", "three-uuid"},
        )

        assert selected.instance.instance_uuid == "two-uuid"
        assert manager.playlists[0].plugin_rotation_pool == [
            "two-uuid",
            "three-uuid",
        ]

    def test_the_page_shown_next_can_be_asked_for_without_reserving_it(self):
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin("One", instance_uuid="one-uuid"),
                    self._plugin("Two", instance_uuid="two-uuid"),
                    self._plugin("Three", instance_uuid="three-uuid"),
                ],
                current_plugin_index=0,
                plugin_rotation_queue=["two-uuid", "three-uuid"],
                plugin_rotation_pool=["one-uuid", "two-uuid", "three-uuid"],
                plugin_rotation_recent_history=["one-uuid"],
            ),
            active_playlist="Default",
        )
        now = datetime(2026, 11, 29, 12, 0)
        before = self._rotation_state(manager)
        ready = frozenset({"one-uuid", "three-uuid"})

        upcoming = manager.peek_next_active_instance(now, ready)

        # Two has nothing to show yet, so Three is next: what a reservation then picks too.
        assert upcoming.instance.instance_uuid == "three-uuid"
        assert upcoming.playlist_name == "Default"
        assert self._rotation_state(manager) == before
        assert manager.validate_rotation_reservation("three-uuid", expected_playlist_name="Default") is False
        reserved = manager.reserve_next_active_instance(
            now, latest_refresh=None, interval_seconds=0, eligible_instance_uuids=ready,
        )
        assert reserved.instance.instance_uuid == "three-uuid"

    def test_the_page_shown_next_is_the_one_already_reserved(self):
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin("One", instance_uuid="one-uuid"),
                    self._plugin("Two", instance_uuid="two-uuid"),
                    self._plugin("Three", instance_uuid="three-uuid"),
                ],
                current_plugin_index=0,
                plugin_rotation_queue=["two-uuid", "three-uuid"],
                plugin_rotation_pool=["one-uuid", "two-uuid", "three-uuid"],
                plugin_rotation_recent_history=["one-uuid"],
            ),
            active_playlist="Default",
        )
        now = datetime(2026, 11, 29, 12, 0)
        manager.reserve_next_active_instance(
            now, latest_refresh=None, interval_seconds=0,
            eligible_instance_uuids=frozenset({"three-uuid"}),
        )

        upcoming = manager.peek_next_active_instance(now, frozenset({"two-uuid", "three-uuid"}))

        assert upcoming.instance.instance_uuid == "three-uuid"

    def test_the_page_shown_next_is_unknown_before_a_round_is_shuffled(self):
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin("One", instance_uuid="one-uuid"),
                    self._plugin("Two", instance_uuid="two-uuid"),
                ],
                current_plugin_index=1,
                plugin_rotation_queue=[],
                plugin_rotation_pool=["one-uuid", "two-uuid"],
                plugin_rotation_recent_history=["two-uuid", "one-uuid"],
            ),
            active_playlist="Default",
        )
        before = self._rotation_state(manager)

        assert manager.peek_next_active_instance(datetime(2026, 11, 29, 12, 0), None) is None
        assert manager.peek_next_active_instance(datetime(2026, 11, 29, 12, 0), frozenset()) is None
        assert self._rotation_state(manager) == before

    def test_select_next_active_all_ineligible_preserves_rotation_state(self):
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin("One", instance_uuid="one-uuid"),
                    self._plugin("Two", instance_uuid="two-uuid"),
                ],
                current_plugin_index=1,
                plugin_rotation_queue=["one-uuid"],
                plugin_rotation_pool=["one-uuid", "two-uuid"],
                plugin_rotation_recent_history=["two-uuid"],
            ),
            active_playlist="Default",
        )
        before = self._rotation_state(manager)

        selected = manager.select_next_active_instance(
            datetime(2026, 7, 9, 12, 0),
            latest_refresh=None,
            interval_seconds=300,
            eligible_instance_uuids=frozenset(),
        )

        assert selected is None
        assert self._rotation_state(manager) == before

        empty = Playlist(
            "Empty",
            "00:00",
            "24:00",
            current_plugin_index=7,
            plugin_rotation_queue=["stale-queue"],
            plugin_rotation_pool=["stale-pool"],
            plugin_rotation_recent_history=["stale-history"],
        )
        empty_before = (
            empty.current_plugin_index,
            list(empty.plugin_rotation_queue),
            list(empty.plugin_rotation_pool),
            list(empty.plugin_rotation_recent_history),
        )

        assert empty.get_next_plugin(frozenset()) is None
        assert (
            empty.current_plugin_index,
            empty.plugin_rotation_queue,
            empty.plugin_rotation_pool,
            empty.plugin_rotation_recent_history,
        ) == empty_before

    def test_eligible_bag_uses_each_displayable_instance_before_repeat(
        self,
        monkeypatch,
    ):
        playlist = Playlist.from_dict(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin("One", instance_uuid="one-uuid"),
                    self._plugin("Two", instance_uuid="two-uuid"),
                    self._plugin("Three", instance_uuid="three-uuid"),
                    self._plugin("Four", instance_uuid="four-uuid"),
                ],
            )
        )
        eligible = {"one-uuid", "three-uuid", "four-uuid"}
        monkeypatch.setattr("model.random.shuffle", lambda items: None)

        selected = [
            playlist.get_next_plugin(eligible).instance_uuid for _ in range(4)
        ]

        assert selected[:3] == ["one-uuid", "three-uuid", "four-uuid"]
        assert len(set(selected[:3])) == 3
        assert selected[3] != selected[2]
        assert set(selected) <= eligible

    def test_newly_eligible_instance_enters_reconciled_bag_without_immediate_repeat(
        self,
        monkeypatch,
    ):
        playlist = Playlist.from_dict(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin("One", instance_uuid="one-uuid"),
                    self._plugin("Two", instance_uuid="two-uuid"),
                    self._plugin("Three", instance_uuid="three-uuid"),
                ],
            )
        )
        monkeypatch.setattr("model.random.shuffle", lambda items: None)

        first = playlist.get_next_plugin({"one-uuid", "two-uuid"})
        second = playlist.get_next_plugin(
            {"one-uuid", "two-uuid", "three-uuid"}
        )
        third = playlist.get_next_plugin(
            {"one-uuid", "two-uuid", "three-uuid"}
        )

        assert first.instance_uuid == "one-uuid"
        assert second.instance_uuid != first.instance_uuid
        assert "three-uuid" in {second.instance_uuid, third.instance_uuid}

    def test_eligible_rotation_survives_dict_roundtrip(self, monkeypatch):
        playlist = Playlist.from_dict(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin("One", instance_uuid="one-uuid"),
                    self._plugin("Two", instance_uuid="two-uuid"),
                    self._plugin("Three", instance_uuid="three-uuid"),
                ],
            )
        )
        eligible = {"two-uuid", "three-uuid"}
        monkeypatch.setattr("model.random.shuffle", lambda items: None)

        assert playlist.get_next_plugin(eligible).instance_uuid == "two-uuid"
        restored = Playlist.from_dict(playlist.to_dict())

        assert restored.get_next_plugin(eligible).instance_uuid == "three-uuid"
        assert restored.plugin_rotation_pool == ["two-uuid", "three-uuid"]

    def test_automatic_rotation_reserves_from_full_playlist_without_consuming(
        self,
        monkeypatch,
    ):
        playlist = Playlist.from_dict(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin("One", instance_uuid="one-uuid"),
                    self._plugin("Two", instance_uuid="two-uuid"),
                    self._plugin("Three", instance_uuid="three-uuid"),
                ],
            )
        )
        monkeypatch.setattr("model.random.shuffle", lambda items: None)

        reserved = playlist.reserve_next_plugin({"two-uuid"})

        assert reserved.instance_uuid == "two-uuid"
        assert playlist.plugin_rotation_pool == [
            "one-uuid",
            "two-uuid",
            "three-uuid",
        ]
        assert playlist.plugin_rotation_queue == [
            "one-uuid",
            "two-uuid",
            "three-uuid",
        ]
        assert playlist.is_rotation_reservation_current("two-uuid") is True

        acknowledgement = playlist.acknowledge_rotation_display("two-uuid")

        assert acknowledgement is not None
        assert playlist.plugin_rotation_queue == ["one-uuid", "three-uuid"]
        assert playlist.plugin_rotation_recent_history == ["two-uuid"]

    def test_automatic_rotation_ineligible_remainder_stays_in_same_round(
        self,
        monkeypatch,
    ):
        playlist = Playlist.from_dict(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin("One", instance_uuid="one-uuid"),
                    self._plugin("Two", instance_uuid="two-uuid"),
                    self._plugin("Three", instance_uuid="three-uuid"),
                ],
                plugin_rotation_queue=["one-uuid", "three-uuid"],
                plugin_rotation_pool=["one-uuid", "two-uuid", "three-uuid"],
                plugin_rotation_recent_history=["two-uuid"],
            )
        )
        monkeypatch.setattr("model.random.shuffle", lambda items: None)
        before = playlist.to_dict()

        assert playlist.reserve_next_plugin({"two-uuid"}) is None

        assert playlist.to_dict() == before
        assert playlist.plugin_rotation_queue == ["one-uuid", "three-uuid"]

    def _starving_rotation_manager(self):
        return self._manager(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin("One", instance_uuid="one-uuid"),
                    self._plugin("Two", instance_uuid="two-uuid"),
                    self._plugin("Three", instance_uuid="three-uuid"),
                ],
                plugin_rotation_queue=["one-uuid"],
                plugin_rotation_pool=["one-uuid", "two-uuid", "three-uuid"],
                plugin_rotation_recent_history=["two-uuid", "three-uuid"],
            ),
            active_playlist="Default",
        )

    def test_rotation_starvation_grants_bounded_round_concession(
        self,
        monkeypatch,
    ):
        manager = self._starving_rotation_manager()
        monkeypatch.setattr("model.random.shuffle", lambda items: None)
        start = datetime(2026, 7, 14, 10, 0)
        anchor = start - timedelta(seconds=600)
        eligible = {"two-uuid", "three-uuid"}

        starved = manager.reserve_next_active_instance(
            start,
            latest_refresh=anchor,
            interval_seconds=300,
            eligible_instance_uuids=eligible,
        )
        still_starved = manager.reserve_next_active_instance(
            start + timedelta(seconds=899),
            latest_refresh=anchor,
            interval_seconds=300,
            eligible_instance_uuids=eligible,
        )
        conceded = manager.reserve_next_active_instance(
            start + timedelta(seconds=901),
            latest_refresh=anchor,
            interval_seconds=300,
            eligible_instance_uuids=eligible,
        )

        assert starved is None
        assert still_starved is None
        assert conceded is not None
        assert conceded.instance.instance_uuid == "two-uuid"
        playlist = manager.playlists[0]
        assert set(playlist.plugin_rotation_queue) == {
            "one-uuid",
            "two-uuid",
            "three-uuid",
        }
        assert playlist.plugin_rotation_starved_since is None

    def test_rotation_starvation_honors_explicit_shorter_concession_cap(
        self,
        monkeypatch,
    ):
        manager = self._starving_rotation_manager()
        monkeypatch.setattr("model.random.shuffle", lambda items: None)
        start = datetime(2026, 7, 14, 10, 0)
        anchor = start - timedelta(seconds=600)
        eligible = {"two-uuid", "three-uuid"}

        assert manager.reserve_next_active_instance(
            start,
            latest_refresh=anchor,
            interval_seconds=300,
            eligible_instance_uuids=eligible,
            max_starvation_seconds=120,
        ) is None
        assert manager.reserve_next_active_instance(
            start + timedelta(seconds=119),
            latest_refresh=anchor,
            interval_seconds=300,
            eligible_instance_uuids=eligible,
            max_starvation_seconds=120,
        ) is None
        conceded = manager.reserve_next_active_instance(
            start + timedelta(seconds=121),
            latest_refresh=anchor,
            interval_seconds=300,
            eligible_instance_uuids=eligible,
            max_starvation_seconds=120,
        )

        assert conceded is not None
        assert conceded.instance.instance_uuid == "two-uuid"

    def test_rotation_starvation_timestamp_persists_and_not_due_does_not_starve(
        self,
    ):
        manager = self._starving_rotation_manager()
        now = datetime(2026, 7, 14, 10, 0)

        not_due = manager.reserve_next_active_instance(
            now,
            latest_refresh=now,
            interval_seconds=300,
            eligible_instance_uuids={"two-uuid"},
        )
        assert not_due is None
        assert manager.playlists[0].plugin_rotation_starved_since is None

        starved = manager.reserve_next_active_instance(
            now,
            latest_refresh=now - timedelta(seconds=600),
            interval_seconds=300,
            eligible_instance_uuids={"two-uuid"},
        )
        assert starved is None
        stamped = manager.playlists[0].plugin_rotation_starved_since
        assert stamped is not None

        restored = PlaylistManager.from_dict(manager.to_dict())
        assert restored.playlists[0].plugin_rotation_starved_since == stamped

    def test_automatic_rotation_restart_does_not_consume_unacknowledged_reservation(
        self,
        monkeypatch,
    ):
        playlist = Playlist.from_dict(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin("One", instance_uuid="one-uuid"),
                    self._plugin("Two", instance_uuid="two-uuid"),
                ],
            )
        )
        monkeypatch.setattr("model.random.shuffle", lambda items: None)

        assert playlist.reserve_next_plugin({"two-uuid"}).instance_uuid == "two-uuid"
        restarted = Playlist.from_dict(playlist.to_dict())

        assert "two-uuid" in restarted.plugin_rotation_queue
        assert restarted.reserve_next_plugin({"two-uuid"}).instance_uuid == "two-uuid"
        assert restarted.acknowledge_rotation_display("two-uuid") is not None

        restarted_again = Playlist.from_dict(restarted.to_dict())

        assert "two-uuid" not in restarted_again.plugin_rotation_queue
        assert restarted_again.reserve_next_plugin({"two-uuid"}) is None

    def test_automatic_rotation_can_defer_failed_reservation_without_consuming_it(
        self,
        monkeypatch,
    ):
        playlist = Playlist.from_dict(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin("One", instance_uuid="one-uuid"),
                    self._plugin("Two", instance_uuid="two-uuid"),
                    self._plugin("Three", instance_uuid="three-uuid"),
                ],
            )
        )
        monkeypatch.setattr("model.random.shuffle", lambda items: None)

        assert playlist.reserve_next_plugin().instance_uuid == "one-uuid"
        assert playlist.defer_rotation_reservation("one-uuid") is True

        assert playlist.plugin_rotation_queue == [
            "two-uuid",
            "three-uuid",
            "one-uuid",
        ]
        assert playlist.plugin_rotation_recent_history == []
        assert playlist.reserve_next_plugin().instance_uuid == "two-uuid"

    def test_automatic_rotation_refills_only_after_every_ack_and_avoids_boundary_repeat(
        self,
        monkeypatch,
    ):
        playlist = Playlist.from_dict(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin("One", instance_uuid="one-uuid"),
                    self._plugin("Two", instance_uuid="two-uuid"),
                    self._plugin("Three", instance_uuid="three-uuid"),
                ],
            )
        )
        monkeypatch.setattr("model.random.shuffle", lambda items: None)

        first_round = []
        for _ in range(3):
            reserved = playlist.reserve_next_plugin(
                {"one-uuid", "two-uuid", "three-uuid"}
            )
            first_round.append(reserved.instance_uuid)
            assert playlist.acknowledge_rotation_display(reserved.instance_uuid)

        assert first_round == ["one-uuid", "two-uuid", "three-uuid"]
        assert playlist.plugin_rotation_queue == []

        next_round = playlist.reserve_next_plugin(
            {"one-uuid", "two-uuid", "three-uuid"}
        )

        assert next_round.instance_uuid != first_round[-1]
        assert set(playlist.plugin_rotation_queue) == {
            "one-uuid",
            "two-uuid",
            "three-uuid",
        }

    def test_automatic_rotation_keeps_three_other_plugins_between_repeats(
        self,
        monkeypatch,
    ):
        instance_uuids = [
            "one-uuid",
            "two-uuid",
            "three-uuid",
            "four-uuid",
            "five-uuid",
        ]
        playlist = Playlist.from_dict(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin(name.title(), instance_uuid=instance_uuid)
                    for name, instance_uuid in zip(
                        ("one", "two", "three", "four", "five"),
                        instance_uuids,
                    )
                ],
            )
        )
        shuffle_calls = []

        def adversarial_round_boundary(items):
            shuffle_calls.append(tuple(items))
            if len(shuffle_calls) > 1:
                items.reverse()

        monkeypatch.setattr(
            "model.random.shuffle",
            adversarial_round_boundary,
        )

        displayed = []
        for _ in range(2 * len(instance_uuids)):
            reserved = playlist.reserve_next_plugin(set(instance_uuids))
            displayed.append(reserved.instance_uuid)
            assert playlist.acknowledge_rotation_display(reserved.instance_uuid)

        previous_positions = {}
        for position, instance_uuid in enumerate(displayed):
            if instance_uuid in previous_positions:
                assert position - previous_positions[instance_uuid] >= 4
            previous_positions[instance_uuid] = position

    def test_automatic_rotation_initializes_legacy_bag_without_repeating_displayed(
        self,
        monkeypatch,
    ):
        playlist = Playlist.from_dict(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin("One", instance_uuid="one-uuid"),
                    self._plugin("Two", instance_uuid="two-uuid"),
                    self._plugin("Three", instance_uuid="three-uuid"),
                ],
                current_plugin_index=0,
                plugin_rotation_queue=[],
                plugin_rotation_pool=[],
                plugin_rotation_recent_history=["one-uuid"],
            )
        )
        monkeypatch.setattr("model.random.shuffle", lambda items: None)

        reserved = playlist.reserve_next_plugin(
            {"one-uuid", "two-uuid", "three-uuid"}
        )

        assert reserved.instance_uuid == "two-uuid"
        assert playlist.plugin_rotation_queue == [
            "two-uuid",
            "one-uuid",
            "three-uuid",
        ]

    def test_automatic_rotation_reconciles_added_and_removed_instances(
        self,
        monkeypatch,
    ):
        playlist = Playlist.from_dict(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin("One", instance_uuid="one-uuid"),
                    self._plugin("Two", instance_uuid="two-uuid"),
                    self._plugin("Three", instance_uuid="three-uuid"),
                ],
                plugin_rotation_queue=["two-uuid", "three-uuid"],
                plugin_rotation_pool=["one-uuid", "two-uuid", "three-uuid"],
                plugin_rotation_recent_history=["one-uuid"],
            )
        )
        monkeypatch.setattr("model.random.shuffle", lambda items: None)
        playlist.plugins = [
            plugin for plugin in playlist.plugins if plugin.instance_uuid != "two-uuid"
        ]
        playlist.plugins.append(
            Playlist.from_dict(
                self._playlist(
                    "Added",
                    plugins=[self._plugin("Four", instance_uuid="four-uuid")],
                )
            ).plugins[0]
        )

        reserved = playlist.reserve_next_plugin({"three-uuid", "four-uuid"})

        assert reserved.instance_uuid == "three-uuid"
        assert playlist.plugin_rotation_pool == [
            "one-uuid",
            "three-uuid",
            "four-uuid",
        ]
        assert playlist.plugin_rotation_queue == ["three-uuid", "four-uuid"]

    def test_automatic_rotation_full_26_instance_round_has_zero_repeats(
        self,
        monkeypatch,
    ):
        instance_uuids = [f"instance-{index:02d}" for index in range(26)]
        playlist = Playlist.from_dict(
            self._playlist(
                "Factory",
                plugins=[
                    self._plugin(f"Plugin {index:02d}", instance_uuid=instance_uuid)
                    for index, instance_uuid in enumerate(instance_uuids)
                ],
            )
        )
        monkeypatch.setattr("model.random.shuffle", lambda items: items.reverse())
        eligible = set(instance_uuids)

        displayed = []
        for _ in range(26):
            reserved = playlist.reserve_next_plugin(eligible)
            displayed.append(reserved.instance_uuid)
            assert playlist.acknowledge_rotation_display(reserved.instance_uuid)

        assert len(displayed) == len(set(displayed)) == 26
        assert set(displayed) == eligible
        assert playlist.plugin_rotation_queue == []

        next_round = playlist.reserve_next_plugin(eligible)

        assert next_round.instance_uuid != displayed[-1]

    def test_active_playlist_snapshot_is_deeply_immutable_detached_and_pure(self):
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin(
                        "Home",
                        plugin_id="weather",
                        instance_uuid="home-uuid",
                        settings={
                            "appearance": {
                                "theme": "dark",
                                "accents": ["red", "blue"],
                            }
                        },
                        refresh={"interval": 300, "days": ["monday"]},
                    )
                ],
                current_plugin_index=0,
                plugin_rotation_queue=["home-uuid"],
                plugin_rotation_pool=["home-uuid"],
                plugin_rotation_recent_history=["home-uuid"],
            ),
            active_playlist="unchanged-sentinel",
        )
        before_rotation = self._rotation_state(manager)

        snapshot = manager.snapshot_active_playlist(datetime(2026, 7, 9, 12, 0))

        assert snapshot.name == "Default"
        assert isinstance(snapshot.plugins, tuple)
        assert snapshot.plugins[0].instance_uuid == "home-uuid"
        with pytest.raises(FrozenInstanceError):
            snapshot.name = "Mutated"
        with pytest.raises(TypeError):
            snapshot.plugins[0].settings["appearance"]["theme"] = "light"
        with pytest.raises(TypeError):
            snapshot.plugins[0].refresh["days"][0] = "tuesday"

        manager.update_plugin_instance(
            "home-uuid",
            settings={"appearance": {"theme": "light", "accents": ["green"]}},
        )
        assert snapshot.plugins[0].settings["appearance"]["theme"] == "dark"
        assert snapshot.plugins[0].settings["appearance"]["accents"] == (
            "red",
            "blue",
        )
        assert manager.active_playlist == "unchanged-sentinel"
        assert self._rotation_state(manager) == before_rotation

    def test_active_playlist_snapshot_uses_cross_midnight_priority_and_insertion_order(
        self,
    ):
        manager = self._manager(
            self._playlist("All Day", plugins=[self._plugin("All Day")]),
            self._playlist(
                "First Night",
                "21:00",
                "03:00",
                [self._plugin("First Night")],
            ),
            self._playlist(
                "Second Night",
                "22:00",
                "04:00",
                [self._plugin("Second Night")],
            ),
        )

        snapshot = manager.snapshot_active_playlist(datetime(2026, 7, 10, 0, 30))

        assert snapshot.name == "First Night"
        assert snapshot.plugins[0].name == "First Night"

    def test_select_next_active_no_active_clears_active_without_rotation(self):
        manager = self._manager(
            self._playlist(
                "Morning",
                "06:00",
                "07:00",
                [self._plugin("Clock", instance_uuid="morning-uuid")],
                current_plugin_index=0,
                plugin_rotation_queue=["morning-uuid"],
                plugin_rotation_pool=["morning-uuid"],
                plugin_rotation_recent_history=["morning-uuid"],
            ),
            active_playlist="Morning",
        )
        before_rotation = self._rotation_state(manager)

        selected = manager.select_next_active_instance(
            datetime(2026, 7, 9, 8, 0),
            latest_refresh=None,
            interval_seconds=300,
        )

        assert selected is None
        assert manager.active_playlist is None
        assert self._rotation_state(manager) == before_rotation

    def test_select_next_active_empty_records_active_without_rotation(self):
        manager = self._manager(
            self._playlist(
                "Empty",
                plugins=[],
                current_plugin_index=7,
                plugin_rotation_queue=["stale-queue"],
                plugin_rotation_pool=["stale-pool"],
                plugin_rotation_recent_history=["stale-history"],
            ),
            active_playlist="old-name",
        )
        before_rotation = self._rotation_state(manager)

        selected = manager.select_next_active_instance(
            datetime(2026, 7, 9, 12, 0),
            latest_refresh=None,
            interval_seconds=300,
        )

        assert selected is None
        assert manager.active_playlist == "Empty"
        assert self._rotation_state(manager) == before_rotation

    def test_select_next_active_not_due_records_active_without_rotation(self):
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[self._plugin("Clock", instance_uuid="clock-uuid")],
                current_plugin_index=0,
                plugin_rotation_queue=["clock-uuid"],
                plugin_rotation_pool=["clock-uuid"],
                plugin_rotation_recent_history=["clock-uuid"],
            ),
            active_playlist="old-name",
        )
        before_rotation = self._rotation_state(manager)
        now = datetime(2026, 7, 9, 12, 0)

        selected = manager.select_next_active_instance(
            now,
            latest_refresh=now - timedelta(seconds=10),
            interval_seconds=300,
        )

        assert selected is None
        assert manager.active_playlist == "Default"
        assert self._rotation_state(manager) == before_rotation

    def test_select_next_active_huge_finite_interval_is_not_due_without_rotation(
        self,
    ):
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[self._plugin("Clock", instance_uuid="clock-uuid")],
                current_plugin_index=0,
                plugin_rotation_queue=["clock-uuid"],
                plugin_rotation_pool=["clock-uuid"],
                plugin_rotation_recent_history=["clock-uuid"],
            ),
            active_playlist="old-name",
        )
        before_rotation = self._rotation_state(manager)
        now = datetime(2026, 7, 9, 12, 0)

        selected = manager.select_next_active_instance(
            now,
            latest_refresh=now - timedelta(days=1),
            interval_seconds=1e308,
        )

        assert selected is None
        assert manager.active_playlist == "Default"
        assert self._rotation_state(manager) == before_rotation

    @pytest.mark.parametrize(
        "interval_seconds",
        [None, "invalid", float("nan"), float("inf"), float("-inf")],
    )
    def test_select_next_active_rejects_invalid_or_nonfinite_interval(
        self,
        interval_seconds,
    ):
        manager = self._manager(
            self._playlist("Default", plugins=[self._plugin("Clock")]),
            active_playlist="sentinel",
        )
        before_rotation = self._rotation_state(manager)

        with pytest.raises(ValueError):
            manager.select_next_active_instance(
                datetime(2026, 7, 9, 12, 0),
                latest_refresh=None,
                interval_seconds=interval_seconds,
            )

        assert manager.active_playlist == "sentinel"
        assert self._rotation_state(manager) == before_rotation

    def test_select_next_active_requires_datetime_or_none_latest_refresh(self):
        manager = self._manager(
            self._playlist("Default", plugins=[self._plugin("Clock")])
        )
        before_rotation = self._rotation_state(manager)

        with pytest.raises(ValueError):
            manager.select_next_active_instance(
                datetime(2026, 7, 9, 12, 0),
                latest_refresh="2026-07-09T11:00:00",
                interval_seconds=300,
            )

        assert self._rotation_state(manager) == before_rotation

    @pytest.mark.parametrize("interval_seconds", [0, -1, -300.5])
    def test_select_next_active_zero_or_negative_interval_is_due(
        self,
        interval_seconds,
    ):
        manager = self._manager(
            self._playlist("Default", plugins=[self._plugin("Clock")])
        )
        now = datetime(2026, 7, 9, 12, 0)

        selected = manager.select_next_active_instance(
            now,
            latest_refresh=now,
            interval_seconds=interval_seconds,
        )

        assert selected.playlist_name == "Default"
        assert selected.instance.name == "Clock"

    def test_select_next_active_uses_cross_midnight_priority(self, monkeypatch):
        manager = self._manager(
            self._playlist("All Day", plugins=[self._plugin("All Day")]),
            self._playlist(
                "Night",
                "21:00",
                "03:00",
                [self._plugin("Night")],
            ),
        )
        monkeypatch.setattr("model.random.shuffle", lambda items: None)

        selected = manager.select_next_active_instance(
            datetime(2026, 7, 10, 0, 30),
            latest_refresh=None,
            interval_seconds=300,
        )

        assert selected.playlist_name == "Night"
        assert selected.instance.name == "Night"
        assert manager.active_playlist == "Night"

    def test_select_next_active_concurrent_due_calls_choose_different_uuids(
        self,
        monkeypatch,
    ):
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin("One", instance_uuid="one-uuid"),
                    self._plugin("Two", instance_uuid="two-uuid"),
                ],
            )
        )
        monkeypatch.setattr("model.random.shuffle", lambda items: None)
        barrier = threading.Barrier(3)
        results = []
        failures = []

        def select_due():
            try:
                barrier.wait()
                results.append(
                    manager.select_next_active_instance(
                        datetime(2026, 7, 9, 12, 0),
                        latest_refresh=None,
                        interval_seconds=300,
                    )
                )
            except BaseException as exc:  # pragma: no cover - asserted below
                failures.append(exc)

        threads = [threading.Thread(target=select_due) for _ in range(2)]
        for thread in threads:
            thread.start()
        barrier.wait()
        for thread in threads:
            thread.join(timeout=1.0)

        assert not failures
        assert all(not thread.is_alive() for thread in threads)
        assert {result.instance.instance_uuid for result in results} == {
            "one-uuid",
            "two-uuid",
        }

    def test_select_theme_exact_uuid_is_primary_and_does_not_rotate(self):
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin("One", instance_uuid="one-uuid"),
                    self._plugin("Two", instance_uuid="two-uuid"),
                ],
                current_plugin_index=0,
                plugin_rotation_queue=["two-uuid"],
                plugin_rotation_pool=["one-uuid", "two-uuid"],
                plugin_rotation_recent_history=["one-uuid"],
            )
        )
        before_rotation = self._rotation_state(manager)

        selected = manager.select_theme_instance(
            datetime(2026, 7, 9, 12, 0),
            displayed_instance_uuid="two-uuid",
            displayed_playlist="wrong-playlist",
            displayed_plugin_id="wrong-plugin",
            displayed_name="wrong-name",
        )

        assert selected.instance.instance_uuid == "two-uuid"
        assert selected.playlist_name == "Default"
        assert self._rotation_state(manager) == before_rotation

    def test_select_theme_exact_uuid_applies_predicate_to_one_immutable_snapshot(self):
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin(
                        "Home",
                        plugin_id="weather",
                        instance_uuid="home-uuid",
                        settings={"appearance": {"theme": "dark"}},
                    ),
                    self._plugin("Clock", instance_uuid="clock-uuid"),
                ],
                current_plugin_index=1,
                plugin_rotation_queue=["home-uuid"],
                plugin_rotation_pool=["home-uuid", "clock-uuid"],
                plugin_rotation_recent_history=["clock-uuid"],
            )
        )
        before_rotation = self._rotation_state(manager)
        live_instance = manager.find_plugin("weather", "Home")
        original_snapshot = live_instance.snapshot
        snapshot_calls = []
        predicate_calls = []

        def counted_snapshot():
            snapshot = original_snapshot()
            snapshot_calls.append(snapshot)
            return snapshot

        def is_eligible(snapshot):
            predicate_calls.append(snapshot)
            assert isinstance(snapshot, PluginInstanceSnapshot)
            assert snapshot is not live_instance
            with pytest.raises(FrozenInstanceError):
                snapshot.name = "Changed"
            with pytest.raises(TypeError):
                snapshot.settings["appearance"]["theme"] = "light"
            return True

        live_instance.snapshot = counted_snapshot

        selected = manager.select_theme_instance(
            datetime(2026, 7, 9, 12, 0),
            displayed_instance_uuid="home-uuid",
            is_eligible=is_eligible,
        )

        assert selected.instance.instance_uuid == "home-uuid"
        assert snapshot_calls == [selected.instance]
        assert predicate_calls == [selected.instance]
        assert predicate_calls[0] is selected.instance
        assert live_instance.name == "Home"
        assert live_instance.settings["appearance"]["theme"] == "dark"
        assert self._rotation_state(manager) == before_rotation

    def test_select_theme_ineligible_exact_uuid_without_fallback_does_not_rotate(self):
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin("Blocked", instance_uuid="blocked-uuid"),
                    self._plugin("Allowed", instance_uuid="allowed-uuid"),
                ],
                current_plugin_index=0,
                plugin_rotation_queue=["allowed-uuid"],
                plugin_rotation_pool=["blocked-uuid", "allowed-uuid"],
                plugin_rotation_recent_history=["blocked-uuid"],
            )
        )
        before_rotation = self._rotation_state(manager)
        predicate_uuids = []

        selected = manager.select_theme_instance(
            datetime(2026, 7, 9, 12, 0),
            displayed_instance_uuid="blocked-uuid",
            is_eligible=lambda snapshot: (
                predicate_uuids.append(snapshot.instance_uuid) or False
            ),
            allow_fallback=False,
        )

        assert selected is None
        assert predicate_uuids == ["blocked-uuid"]
        assert self._rotation_state(manager) == before_rotation

    def test_select_theme_missing_exact_uuid_without_fallback_does_not_rotate(self):
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[self._plugin("Clock", instance_uuid="clock-uuid")],
                current_plugin_index=0,
                plugin_rotation_queue=[],
                plugin_rotation_pool=["clock-uuid"],
                plugin_rotation_recent_history=["clock-uuid"],
            )
        )
        before_rotation = self._rotation_state(manager)

        selected = manager.select_theme_instance(
            datetime(2026, 7, 9, 12, 0),
            displayed_instance_uuid="missing-uuid",
            allow_fallback=False,
        )

        assert selected is None
        assert self._rotation_state(manager) == before_rotation

    def test_select_theme_exact_predicate_exception_releases_lock_without_rotating(self):
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin("A", instance_uuid="a-uuid"),
                    self._plugin("B", instance_uuid="b-uuid"),
                ],
                current_plugin_index=0,
                plugin_rotation_queue=["b-uuid"],
                plugin_rotation_pool=["a-uuid", "b-uuid"],
                plugin_rotation_recent_history=["a-uuid"],
            )
        )
        before_rotation = self._rotation_state(manager)

        def raise_from_predicate(_snapshot):
            raise RuntimeError("exact predicate failed")

        with pytest.raises(RuntimeError, match="exact predicate failed"):
            manager.select_theme_instance(
                datetime(2026, 7, 9, 12, 0),
                displayed_instance_uuid="a-uuid",
                is_eligible=raise_from_predicate,
            )

        self._assert_manager_lock_released(manager)
        assert self._rotation_state(manager) == before_rotation

    def test_select_theme_fallback_predicate_exception_restores_rotation_and_releases_lock(
        self,
    ):
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin("A", instance_uuid="a-uuid"),
                    self._plugin("B", instance_uuid="b-uuid"),
                ],
                current_plugin_index=None,
                plugin_rotation_queue=["a-uuid", "b-uuid"],
                plugin_rotation_pool=["a-uuid", "b-uuid"],
                plugin_rotation_recent_history=[],
            )
        )
        before_rotation = self._rotation_state(manager)
        predicate_uuids = []

        def raise_on_second_candidate(snapshot):
            predicate_uuids.append(snapshot.instance_uuid)
            if snapshot.instance_uuid == "b-uuid":
                raise RuntimeError("fallback predicate failed")
            return False

        with pytest.raises(RuntimeError, match="fallback predicate failed"):
            manager.select_theme_instance(
                datetime(2026, 7, 9, 12, 0),
                displayed_instance_uuid="missing-uuid",
                is_eligible=raise_on_second_candidate,
            )

        assert predicate_uuids == ["a-uuid", "b-uuid"]
        self._assert_manager_lock_released(manager)
        assert self._rotation_state(manager) == before_rotation

    def test_select_theme_fallback_skips_ineligible_rotation_item(self):
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin("Blocked", instance_uuid="blocked-uuid"),
                    self._plugin("Allowed", instance_uuid="allowed-uuid"),
                ],
                current_plugin_index=None,
                plugin_rotation_queue=["blocked-uuid", "allowed-uuid"],
                plugin_rotation_pool=["blocked-uuid", "allowed-uuid"],
                plugin_rotation_recent_history=[],
            )
        )
        playlist = manager.get_playlist("Default")
        original_get_next = playlist.get_next_plugin
        get_next_calls = []
        predicate_uuids = []

        def counted_get_next():
            get_next_calls.append(None)
            return original_get_next()

        playlist.get_next_plugin = counted_get_next

        selected = manager.select_theme_instance(
            datetime(2026, 7, 9, 12, 0),
            displayed_instance_uuid="missing-uuid",
            is_eligible=lambda snapshot: (
                predicate_uuids.append(snapshot.instance_uuid)
                or snapshot.instance_uuid == "allowed-uuid"
            ),
        )

        assert selected.instance.instance_uuid == "allowed-uuid"
        assert len(get_next_calls) == 2
        assert predicate_uuids == ["blocked-uuid", "allowed-uuid"]

    def test_select_theme_ineligible_exact_is_not_rechecked_during_fallback(self):
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin("A", instance_uuid="a-uuid"),
                    self._plugin("B", instance_uuid="b-uuid"),
                ],
                current_plugin_index=None,
                plugin_rotation_queue=["a-uuid", "b-uuid"],
                plugin_rotation_pool=["a-uuid", "b-uuid"],
                plugin_rotation_recent_history=[],
            )
        )
        predicate_uuids = []

        selected = manager.select_theme_instance(
            datetime(2026, 7, 9, 12, 0),
            displayed_instance_uuid="a-uuid",
            is_eligible=lambda snapshot: (
                predicate_uuids.append(snapshot.instance_uuid)
                or snapshot.instance_uuid == "b-uuid"
            ),
        )

        assert selected.instance.instance_uuid == "b-uuid"
        assert predicate_uuids == ["a-uuid", "b-uuid"]

    def test_select_theme_persisted_partial_queue_checks_every_unique_candidate(
        self,
        monkeypatch,
    ):
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin("A", instance_uuid="a-uuid"),
                    self._plugin("B", instance_uuid="b-uuid"),
                    self._plugin("C", instance_uuid="c-uuid"),
                ],
                current_plugin_index=1,
                plugin_rotation_queue=["a-uuid"],
                plugin_rotation_pool=["a-uuid", "b-uuid", "c-uuid"],
                plugin_rotation_recent_history=["b-uuid"],
            )
        )
        playlist = manager.get_playlist("Default")
        original_get_next = playlist.get_next_plugin
        rotation_uuids = []
        predicate_uuids = []

        def refill_after_partial_queue(items):
            items[:] = ["b-uuid", "a-uuid", "c-uuid"]

        def counted_get_next():
            candidate = original_get_next()
            rotation_uuids.append(candidate.instance_uuid)
            return candidate

        monkeypatch.setattr("model.random.shuffle", refill_after_partial_queue)
        playlist.get_next_plugin = counted_get_next

        selected = manager.select_theme_instance(
            datetime(2026, 7, 9, 12, 0),
            displayed_instance_uuid="missing-uuid",
            is_eligible=lambda snapshot: (
                predicate_uuids.append(snapshot.instance_uuid)
                or snapshot.instance_uuid == "c-uuid"
            ),
        )

        assert selected is not None
        assert selected.instance.instance_uuid == "c-uuid"
        assert rotation_uuids == ["a-uuid", "b-uuid", "a-uuid", "c-uuid"]
        assert predicate_uuids == ["a-uuid", "b-uuid", "c-uuid"]

    def test_select_theme_all_ineligible_checks_each_unique_candidate_once(
        self,
        monkeypatch,
    ):
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin("A", instance_uuid="a-uuid"),
                    self._plugin("B", instance_uuid="b-uuid"),
                    self._plugin("C", instance_uuid="c-uuid"),
                ],
                current_plugin_index=1,
                plugin_rotation_queue=["a-uuid"],
                plugin_rotation_pool=["a-uuid", "b-uuid", "c-uuid"],
                plugin_rotation_recent_history=["b-uuid"],
            )
        )
        playlist = manager.get_playlist("Default")
        original_get_next = playlist.get_next_plugin
        rotation_uuids = []
        predicate_uuids = []

        def refill_after_partial_queue(items):
            items[:] = ["b-uuid", "a-uuid", "c-uuid"]

        def bounded_get_next():
            candidate = original_get_next()
            rotation_uuids.append(candidate.instance_uuid)
            assert len(rotation_uuids) <= 2 * len(playlist.plugins)
            return candidate

        monkeypatch.setattr("model.random.shuffle", refill_after_partial_queue)
        playlist.get_next_plugin = bounded_get_next

        selected = manager.select_theme_instance(
            datetime(2026, 7, 9, 12, 0),
            displayed_instance_uuid="missing-uuid",
            is_eligible=lambda snapshot: (
                predicate_uuids.append(snapshot.instance_uuid) or False
            ),
            allow_fallback=True,
        )

        assert selected is None
        assert rotation_uuids == ["a-uuid", "b-uuid", "a-uuid", "c-uuid"]
        assert predicate_uuids == ["a-uuid", "b-uuid", "c-uuid"]
        assert len(predicate_uuids) == len(set(predicate_uuids)) == len(playlist.plugins)

    def test_select_theme_stale_uuid_recreate_falls_back_exactly_once(self):
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin(
                        "Home",
                        plugin_id="weather",
                        instance_uuid="old-home-uuid",
                    )
                ],
            )
        )
        old = manager.snapshot_instance("old-home-uuid")
        assert manager.delete_plugin_instance(old.instance_uuid) is not None
        assert manager.add_plugin_to_playlist(
            "Default",
            self._plugin("Home", plugin_id="weather"),
        )
        recreated = manager.find_plugin("weather", "Home")
        assert recreated.instance_uuid != old.instance_uuid
        playlist = manager.get_playlist("Default")
        original_get_next = playlist.get_next_plugin
        calls = []

        def counted_get_next():
            calls.append(None)
            return original_get_next()

        playlist.get_next_plugin = counted_get_next

        selected = manager.select_theme_instance(
            datetime(2026, 7, 9, 12, 0),
            displayed_instance_uuid=old.instance_uuid,
            displayed_playlist="Default",
            displayed_plugin_id="weather",
            displayed_name="Home",
        )

        assert selected.instance.instance_uuid == recreated.instance_uuid
        assert len(calls) == 1
        assert playlist.plugin_rotation_recent_history == [recreated.instance_uuid]

    def test_explicit_old_uuid_recreate_cannot_reopen_theme_validation_or_record_aba(
        self,
        monkeypatch,
    ):
        old_uuid = "stable-explicit-uuid"
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin(
                        "Home",
                        plugin_id="weather",
                        instance_uuid=old_uuid,
                    )
                ],
                current_plugin_index=0,
                plugin_rotation_queue=[],
                plugin_rotation_pool=[old_uuid],
                plugin_rotation_recent_history=[old_uuid],
            )
        )
        old = manager.snapshot_instance(old_uuid)
        assert manager.delete_plugin_instance(old_uuid) is not None
        generated_uuids = iter((old_uuid, "fresh-manager-uuid"))
        monkeypatch.setattr(
            "model.uuid4",
            lambda: SimpleNamespace(hex=next(generated_uuids)),
        )
        explicit_recreate = self._plugin(
            "Home",
            plugin_id="weather",
            instance_uuid=old_uuid,
        )
        explicit_recreate["structural_generation"] = old.structural_generation
        explicit_recreate["settings_revision"] = old.settings_revision
        assert manager.add_plugin_to_playlist("Default", explicit_recreate)
        recreated = manager.find_plugin("weather", "Home")

        assert recreated.instance_uuid != old_uuid
        themed = manager.select_theme_instance(
            datetime(2026, 7, 9, 12, 0),
            displayed_instance_uuid=old_uuid,
            displayed_playlist="Default",
            displayed_plugin_id="weather",
            displayed_name="Home",
        )
        assert themed.instance.instance_uuid == recreated.instance_uuid
        playlist = manager.get_playlist("Default")
        assert playlist.plugin_rotation_pool == [recreated.instance_uuid]
        assert playlist.plugin_rotation_recent_history == [recreated.instance_uuid]
        assert manager.validate_instance_revision(
            old_uuid,
            expected_generation=old.structural_generation,
            expected_settings_revision=old.settings_revision,
        ) is None
        assert manager.validate_selection(
            old_uuid,
            expected_playlist_name="Default",
            expected_generation=old.structural_generation,
            expected_settings_revision=old.settings_revision,
            current_datetime=datetime(2026, 7, 9, 12, 0),
        ) is None
        assert manager.record_instance_refresh(
            old_uuid,
            expected_generation=old.structural_generation,
            expected_settings_revision=old.settings_revision,
            expected_latest_refresh_time=None,
            latest_refresh_time="2026-07-09T12:00:00+00:00",
        ) is None
        assert manager.snapshot_instance(recreated.instance_uuid).latest_refresh_time is None

    def test_select_theme_uuid_from_inactive_playlist_falls_back_once(self):
        manager = self._manager(
            self._playlist(
                "Morning",
                "06:00",
                "12:00",
                [self._plugin("Morning", instance_uuid="morning-uuid")],
            ),
            self._playlist(
                "Evening",
                "12:00",
                "18:00",
                [self._plugin("Evening", instance_uuid="evening-uuid")],
            ),
        )
        evening = manager.get_playlist("Evening")
        original_get_next = evening.get_next_plugin
        calls = []

        def counted_get_next():
            calls.append(None)
            return original_get_next()

        evening.get_next_plugin = counted_get_next

        selected = manager.select_theme_instance(
            datetime(2026, 7, 9, 13, 0),
            displayed_instance_uuid="morning-uuid",
            displayed_playlist="Morning",
            displayed_plugin_id="clock",
            displayed_name="Morning",
        )

        assert selected.playlist_name == "Evening"
        assert selected.instance.instance_uuid == "evening-uuid"
        assert len(calls) == 1

    def test_select_theme_legacy_identity_reuses_only_when_uuid_is_absent(self):
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin(
                        "Home",
                        plugin_id="weather",
                        instance_uuid="home-uuid",
                    )
                ],
                current_plugin_index=None,
                plugin_rotation_queue=["home-uuid"],
                plugin_rotation_pool=["home-uuid"],
                plugin_rotation_recent_history=[],
            )
        )
        before_rotation = self._rotation_state(manager)

        selected = manager.select_theme_instance(
            datetime(2026, 7, 9, 12, 0),
            displayed_playlist="Default",
            displayed_plugin_id="weather",
            displayed_name="Home",
        )

        assert selected.instance.instance_uuid == "home-uuid"
        assert self._rotation_state(manager) == before_rotation

    def test_select_theme_eligible_legacy_match_snapshots_once_without_rotating(self):
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin(
                        "Home",
                        plugin_id="weather",
                        instance_uuid="home-uuid",
                    ),
                    self._plugin("Clock", instance_uuid="clock-uuid"),
                ],
                current_plugin_index=1,
                plugin_rotation_queue=["home-uuid"],
                plugin_rotation_pool=["home-uuid", "clock-uuid"],
                plugin_rotation_recent_history=["clock-uuid"],
            )
        )
        before_rotation = self._rotation_state(manager)
        live_instance = manager.find_plugin("weather", "Home")
        original_snapshot = live_instance.snapshot
        snapshot_calls = []
        predicate_calls = []

        def counted_snapshot():
            snapshot = original_snapshot()
            snapshot_calls.append(snapshot)
            return snapshot

        live_instance.snapshot = counted_snapshot

        selected = manager.select_theme_instance(
            datetime(2026, 7, 9, 12, 0),
            displayed_playlist="Default",
            displayed_plugin_id="weather",
            displayed_name="Home",
            is_eligible=lambda snapshot: predicate_calls.append(snapshot) or True,
        )

        assert selected.instance.instance_uuid == "home-uuid"
        assert snapshot_calls == [selected.instance]
        assert predicate_calls == [selected.instance]
        assert predicate_calls[0] is selected.instance
        assert self._rotation_state(manager) == before_rotation

    def test_select_theme_ineligible_legacy_match_without_fallback_does_not_rotate(self):
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin(
                        "Home",
                        plugin_id="weather",
                        instance_uuid="home-uuid",
                    ),
                    self._plugin("Clock", instance_uuid="clock-uuid"),
                ],
                current_plugin_index=0,
                plugin_rotation_queue=["clock-uuid"],
                plugin_rotation_pool=["home-uuid", "clock-uuid"],
                plugin_rotation_recent_history=["home-uuid"],
            )
        )
        before_rotation = self._rotation_state(manager)
        predicate_uuids = []

        selected = manager.select_theme_instance(
            datetime(2026, 7, 9, 12, 0),
            displayed_playlist="Default",
            displayed_plugin_id="weather",
            displayed_name="Home",
            is_eligible=lambda snapshot: (
                predicate_uuids.append(snapshot.instance_uuid) or False
            ),
            allow_fallback=False,
        )

        assert selected is None
        assert predicate_uuids == ["home-uuid"]
        assert self._rotation_state(manager) == before_rotation

    def test_validate_instance_revision_requires_exact_nonwildcard_tokens(self):
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[self._plugin("Clock", instance_uuid="clock-uuid")],
            )
        )
        snapshot = manager.snapshot_instance("clock-uuid")

        exact = manager.validate_instance_revision(
            snapshot.instance_uuid,
            expected_generation=snapshot.structural_generation,
            expected_settings_revision=snapshot.settings_revision,
        )

        assert exact == snapshot
        assert manager.validate_instance_revision(
            snapshot.instance_uuid,
            expected_generation=None,
            expected_settings_revision=snapshot.settings_revision,
        ) is None
        assert manager.validate_instance_revision(
            snapshot.instance_uuid,
            expected_generation=snapshot.structural_generation + 1,
            expected_settings_revision=snapshot.settings_revision,
        ) is None
        assert manager.validate_instance_revision(
            snapshot.instance_uuid,
            expected_generation=snapshot.structural_generation,
            expected_settings_revision=snapshot.settings_revision + 1,
        ) is None

    def test_validate_selection_accepts_exact_then_rejects_playlist_rename(self):
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[self._plugin("Clock", instance_uuid="clock-uuid")],
            )
        )
        now = datetime(2026, 7, 9, 12, 0)
        selected = manager.select_next_active_instance(
            now,
            latest_refresh=None,
            interval_seconds=300,
        )
        instance = selected.instance

        exact = manager.validate_selection(
            instance.instance_uuid,
            expected_playlist_name=selected.playlist_name,
            expected_generation=instance.structural_generation,
            expected_settings_revision=instance.settings_revision,
            current_datetime=now,
        )
        assert exact == selected
        assert manager.validate_selection(
            instance.instance_uuid,
            expected_playlist_name=selected.playlist_name,
            expected_generation=None,
            expected_settings_revision=instance.settings_revision,
            current_datetime=now,
        ) is None

        assert manager.update_playlist("Default", "Renamed", "00:00", "24:00")
        assert manager.validate_selection(
            instance.instance_uuid,
            expected_playlist_name="Default",
            expected_generation=instance.structural_generation,
            expected_settings_revision=instance.settings_revision,
            current_datetime=now,
        ) is None

    def test_validate_selection_rejects_move_even_when_active_not_required(self):
        manager = self._manager(
            self._playlist(
                "First",
                plugins=[self._plugin("Clock", instance_uuid="clock-uuid")],
            ),
            self._playlist("Second", plugins=[]),
        )
        snapshot = manager.snapshot_instance("clock-uuid")
        with manager._lock:
            moved = manager.playlists[0].plugins.pop(0)
            manager.playlists[1].plugins.append(moved)

        assert manager.validate_selection(
            snapshot.instance_uuid,
            expected_playlist_name="First",
            expected_generation=snapshot.structural_generation,
            expected_settings_revision=snapshot.settings_revision,
            current_datetime=datetime(2026, 7, 9, 12, 0),
            require_active=False,
        ) is None

    def test_validate_selection_rechecks_commit_time_priority_and_active_window(self):
        manager = self._manager(
            self._playlist(
                "All Day",
                plugins=[self._plugin("Clock", instance_uuid="clock-uuid")],
            )
        )
        noon = datetime(2026, 7, 9, 12, 0)
        selected = manager.select_next_active_instance(
            noon,
            latest_refresh=None,
            interval_seconds=300,
        )
        instance = selected.instance
        assert manager.add_playlist("Priority", "11:00", "13:00")
        assert manager.add_plugin_to_playlist("Priority", self._plugin("Priority"))

        assert manager.validate_selection(
            instance.instance_uuid,
            expected_playlist_name="All Day",
            expected_generation=instance.structural_generation,
            expected_settings_revision=instance.settings_revision,
            current_datetime=noon,
        ) is None
        assert manager.validate_selection(
            instance.instance_uuid,
            expected_playlist_name="All Day",
            expected_generation=instance.structural_generation,
            expected_settings_revision=instance.settings_revision,
            current_datetime=datetime(2026, 7, 10, 3, 0),
            require_active=False,
        ).playlist_name == "All Day"

    def test_validate_selection_rejects_no_longer_active_playlist_at_commit_time(
        self,
    ):
        manager = self._manager(
            self._playlist(
                "Morning",
                "06:00",
                "12:00",
                [self._plugin("Clock", instance_uuid="clock-uuid")],
            )
        )
        selected = manager.select_next_active_instance(
            datetime(2026, 7, 9, 10, 0),
            latest_refresh=None,
            interval_seconds=300,
        )
        instance = selected.instance

        assert manager.validate_selection(
            instance.instance_uuid,
            expected_playlist_name="Morning",
            expected_generation=instance.structural_generation,
            expected_settings_revision=instance.settings_revision,
            current_datetime=datetime(2026, 7, 9, 13, 0),
        ) is None
        assert manager.validate_selection(
            instance.instance_uuid,
            expected_playlist_name="Morning",
            expected_generation=instance.structural_generation,
            expected_settings_revision=instance.settings_revision,
            current_datetime=datetime(2026, 7, 9, 13, 0),
            require_active=False,
        ).playlist_name == "Morning"

    def test_record_instance_refresh_is_strict_timestamp_cas_and_changes_only_timestamp(
        self,
    ):
        old_timestamp = "2026-07-09T11:00:00+00:00"
        new_timestamp = "2026-07-09T12:00:00+00:00"
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin(
                        "Clock",
                        instance_uuid="clock-uuid",
                        settings={"nested": {"value": 1}},
                        latest_refresh_time=old_timestamp,
                    )
                ],
                current_plugin_index=0,
                plugin_rotation_queue=["clock-uuid"],
                plugin_rotation_pool=["clock-uuid"],
                plugin_rotation_recent_history=["clock-uuid"],
            ),
            active_playlist="Default",
        )
        before = manager.snapshot_instance("clock-uuid")
        before_rotation = self._rotation_state(manager)

        after = manager.record_instance_refresh(
            before.instance_uuid,
            expected_generation=before.structural_generation,
            expected_settings_revision=before.settings_revision,
            expected_latest_refresh_time=old_timestamp,
            latest_refresh_time=new_timestamp,
        )

        assert after.latest_refresh_time == new_timestamp
        assert replace(after, latest_refresh_time=old_timestamp) == before
        assert self._rotation_state(manager) == before_rotation
        assert manager.active_playlist == "Default"
        assert manager.record_instance_refresh(
            before.instance_uuid,
            expected_generation=before.structural_generation,
            expected_settings_revision=before.settings_revision,
            expected_latest_refresh_time=old_timestamp,
            latest_refresh_time="2026-07-09T12:01:00+00:00",
        ) is None
        assert manager.snapshot_instance("clock-uuid") == after

    @pytest.mark.parametrize(
        "invalid_timestamp",
        [None, datetime(2026, 7, 9, 12, 0), "", "not-a-timestamp"],
    )
    def test_record_instance_refresh_rejects_nonserializable_or_invalid_timestamp(
        self,
        invalid_timestamp,
    ):
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[self._plugin("Clock", instance_uuid="clock-uuid")],
            )
        )
        before = manager.snapshot_instance("clock-uuid")

        with pytest.raises(ValueError):
            manager.record_instance_refresh(
                before.instance_uuid,
                expected_generation=before.structural_generation,
                expected_settings_revision=before.settings_revision,
                expected_latest_refresh_time=None,
                latest_refresh_time=invalid_timestamp,
            )

        assert manager.snapshot_instance("clock-uuid") == before

    def test_record_instance_refresh_rejects_delete_same_name_recreate_aba(self):
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin(
                        "Home",
                        plugin_id="weather",
                        instance_uuid="old-home-uuid",
                    )
                ],
            )
        )
        before = manager.snapshot_instance("old-home-uuid")
        assert manager.delete_plugin_instance(before.instance_uuid) is not None
        assert manager.add_plugin_to_playlist(
            "Default",
            self._plugin("Home", plugin_id="weather"),
        )
        recreated = manager.find_plugin("weather", "Home").snapshot()

        result = manager.record_instance_refresh(
            before.instance_uuid,
            expected_generation=before.structural_generation,
            expected_settings_revision=before.settings_revision,
            expected_latest_refresh_time=None,
            latest_refresh_time="2026-07-09T12:00:00+00:00",
        )

        assert result is None
        assert recreated.instance_uuid != before.instance_uuid
        assert manager.snapshot_instance(recreated.instance_uuid).latest_refresh_time is None

    @pytest.mark.parametrize(
        ("generation_delta", "revision_delta"),
        [(1, 0), (0, 1), (None, 0), (0, None)],
    )
    def test_record_instance_refresh_rejects_stale_or_wildcard_revision_tokens(
        self,
        generation_delta,
        revision_delta,
    ):
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[self._plugin("Clock", instance_uuid="clock-uuid")],
            )
        )
        before = manager.snapshot_instance("clock-uuid")
        expected_generation = (
            None
            if generation_delta is None
            else before.structural_generation + generation_delta
        )
        expected_revision = (
            None
            if revision_delta is None
            else before.settings_revision + revision_delta
        )

        assert manager.record_instance_refresh(
            before.instance_uuid,
            expected_generation=expected_generation,
            expected_settings_revision=expected_revision,
            expected_latest_refresh_time=None,
            latest_refresh_time="2026-07-09T12:00:00+00:00",
        ) is None
        assert manager.snapshot_instance("clock-uuid") == before

    def test_record_instance_refresh_concurrent_cas_allows_one_winner(self):
        old_timestamp = "2026-07-09T11:00:00+00:00"
        candidates = {
            "2026-07-09T12:00:00+00:00",
            "2026-07-09T12:01:00+00:00",
        }
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin(
                        "Clock",
                        instance_uuid="clock-uuid",
                        latest_refresh_time=old_timestamp,
                    )
                ],
            )
        )
        before = manager.snapshot_instance("clock-uuid")
        barrier = threading.Barrier(3)
        results = []
        failures = []

        def record(timestamp):
            try:
                barrier.wait()
                results.append(
                    manager.record_instance_refresh(
                        before.instance_uuid,
                        expected_generation=before.structural_generation,
                        expected_settings_revision=before.settings_revision,
                        expected_latest_refresh_time=old_timestamp,
                        latest_refresh_time=timestamp,
                    )
                )
            except BaseException as exc:  # pragma: no cover - asserted below
                failures.append(exc)

        threads = [
            threading.Thread(target=record, args=(timestamp,))
            for timestamp in candidates
        ]
        for thread in threads:
            thread.start()
        barrier.wait()
        for thread in threads:
            thread.join(timeout=1.0)

        assert not failures
        assert all(not thread.is_alive() for thread in threads)
        assert sum(result is not None for result in results) == 1
        assert manager.snapshot_instance("clock-uuid").latest_refresh_time in candidates

    def test_first_instance_uuid_is_deterministic_skips_empty_and_is_pure(self):
        manager = self._manager(
            self._playlist(
                "Empty",
                plugins=[],
                current_plugin_index=9,
                plugin_rotation_queue=["stale"],
            ),
            self._playlist(
                "Second",
                plugins=[
                    self._plugin("First", instance_uuid="first-uuid"),
                    self._plugin("Second", instance_uuid="second-uuid"),
                ],
            ),
            active_playlist="sentinel",
        )
        before_rotation = self._rotation_state(manager)

        assert manager.first_instance_uuid() == "first-uuid"
        assert manager.first_instance_uuid() == "first-uuid"
        assert manager.active_playlist == "sentinel"
        assert self._rotation_state(manager) == before_rotation
        assert PlaylistManager().first_instance_uuid() is None

    def test_scheduler_snapshot_selection_and_update_concurrency_has_no_deadlock(
        self,
        monkeypatch,
    ):
        manager = self._manager(
            self._playlist(
                "Default",
                plugins=[
                    self._plugin("One", instance_uuid="one-uuid"),
                    self._plugin("Two", instance_uuid="two-uuid"),
                ],
            )
        )
        monkeypatch.setattr("model.random.shuffle", lambda items: None)
        before = manager.snapshot_instance("one-uuid")
        barrier = threading.Barrier(4)
        completed = [threading.Event() for _ in range(3)]
        results = {}
        failures = []

        def guarded(name, index, action):
            try:
                barrier.wait()
                results[name] = action()
            except BaseException as exc:  # pragma: no cover - asserted below
                failures.append(exc)
            finally:
                completed[index].set()

        actions = [
            (
                "selection",
                lambda: manager.select_next_active_instance(
                    datetime(2026, 7, 9, 12, 0),
                    latest_refresh=None,
                    interval_seconds=300,
                ),
            ),
            (
                "snapshot",
                lambda: manager.snapshot_active_playlist(
                    datetime(2026, 7, 9, 12, 0)
                ),
            ),
            (
                "update",
                lambda: manager.update_plugin_instance(
                    before.instance_uuid,
                    settings={"updated": True},
                    expected_generation=before.structural_generation,
                    expected_settings_revision=before.settings_revision,
                ),
            ),
        ]
        threads = [
            threading.Thread(
                target=guarded,
                args=(name, index, action),
            )
            for index, (name, action) in enumerate(actions)
        ]
        for thread in threads:
            thread.start()
        barrier.wait()
        assert all(event.wait(1.0) for event in completed)
        for thread in threads:
            thread.join(timeout=1.0)

        assert not failures
        assert all(not thread.is_alive() for thread in threads)
        assert results["selection"].instance.instance_uuid in {
            "one-uuid",
            "two-uuid",
        }
        assert results["snapshot"].name == "Default"
        assert results["update"].settings["updated"] is True


class TestPlaylistManagerAtomicWebMutations:
    @staticmethod
    def _manager():
        return PlaylistManager.from_dict({
            "playlists": [{
                "name": "Default",
                "start_time": "00:00",
                "end_time": "24:00",
                "plugins": [
                    {
                        "plugin_id": "weather",
                        "name": "Home",
                        "plugin_settings": {"units": "metric"},
                        "refresh": {"interval": 300},
                        "instance_uuid": "home-uuid",
                    },
                    {
                        "plugin_id": "clock",
                        "name": "Office",
                        "plugin_settings": {},
                        "refresh": {"scheduled": "08:00"},
                        "instance_uuid": "office-uuid",
                    },
                ],
            }],
        })

    def test_legacy_identity_resolver_returns_detached_immutable_snapshot(self):
        manager = self._manager()

        resolved = manager.resolve_plugin_instance_snapshot(
            "Default",
            "weather",
            "Home",
        )
        manager.update_plugin_instance(
            "home-uuid",
            settings={"units": "imperial"},
        )

        assert resolved.playlist_name == "Default"
        assert resolved.instance.instance_uuid == "home-uuid"
        assert resolved.instance.settings["units"] == "metric"
        with pytest.raises(TypeError):
            resolved.instance.settings["units"] = "mutated"

    def test_legacy_identity_resolver_supports_existing_global_request_shape(self):
        manager = self._manager()

        resolved = manager.resolve_plugin_instance_snapshot(
            None,
            "weather",
            "Home",
        )

        assert resolved.playlist_name == "Default"
        assert resolved.instance.instance_uuid == "home-uuid"

    def test_atomic_update_returns_old_and_new_snapshots_with_one_revision_step(self):
        manager = self._manager()
        before = manager.snapshot_instance("home-uuid")

        mutation = manager.update_plugin_instance_atomic(
            before.instance_uuid,
            settings={"units": "imperial"},
            refresh={"interval": 600},
            name="Home",
            expected_generation=before.structural_generation,
            expected_settings_revision=before.settings_revision,
        )

        assert mutation.playlist_name == "Default"
        assert mutation.old_snapshot == before
        assert mutation.new_snapshot.settings["units"] == "imperial"
        assert mutation.new_snapshot.refresh["interval"] == 600
        assert mutation.new_snapshot.settings_revision == before.settings_revision + 1
        assert manager.snapshot_instance(before.instance_uuid) == mutation.new_snapshot

    def test_atomic_update_rejects_stale_revision_without_mutation(self):
        manager = self._manager()
        before = manager.snapshot_instance("home-uuid")

        result = manager.update_plugin_instance_atomic(
            before.instance_uuid,
            settings={"units": "imperial"},
            expected_generation=before.structural_generation,
            expected_settings_revision=before.settings_revision + 1,
        )

        assert result is None
        assert manager.snapshot_instance(before.instance_uuid) == before

    def test_atomic_delete_requires_both_tokens_and_returns_old_snapshot(self):
        manager = self._manager()
        before = manager.snapshot_instance("home-uuid")

        assert manager.delete_plugin_instance_atomic(
            before.instance_uuid,
            expected_generation=before.structural_generation,
            expected_settings_revision=before.settings_revision + 1,
        ) is None
        mutation = manager.delete_plugin_instance_atomic(
            before.instance_uuid,
            expected_generation=before.structural_generation,
            expected_settings_revision=before.settings_revision,
        )

        assert mutation.playlist_name == "Default"
        assert mutation.old_snapshot == before
        assert mutation.new_snapshot is None
        assert manager.snapshot_instance(before.instance_uuid) is None

    def test_atomic_playlist_delete_returns_every_removed_snapshot(self):
        manager = self._manager()

        deleted = manager.delete_playlist_atomic("Default")

        assert deleted.name == "Default"
        assert {item.instance_uuid for item in deleted.removed_instances} == {
            "home-uuid",
            "office-uuid",
        }
        assert manager.get_playlist_names() == []
        assert manager.delete_playlist_atomic("Default") is None

    def test_snapshot_add_returns_new_identity_without_exposing_live_instance(self):
        manager = self._manager()
        source = {
            "plugin_id": "news",
            "name": "Headlines",
            "plugin_settings": {"region": "us"},
            "refresh": {"interval": 900},
        }

        added = manager.add_plugin_to_playlist_snapshot("Default", source)
        source["plugin_settings"]["region"] = "mutated"

        assert added.playlist_name == "Default"
        assert added.instance.plugin_id == "news"
        assert added.instance.settings["region"] == "us"
        assert manager.snapshot_instance(added.instance.instance_uuid) == added.instance

    def test_snapshot_add_preserves_global_legacy_identity_uniqueness(self):
        manager = self._manager()
        assert manager.add_playlist("Other")

        result = manager.add_plugin_to_playlist_snapshot("Other", {
            "plugin_id": "weather",
            "name": "Home",
            "plugin_settings": {"units": "replacement"},
            "refresh": {"interval": 300},
        })

        assert result is None
        assert manager.resolve_plugin_instance_snapshot(
            "Other",
            "weather",
            "Home",
        ) is None


class TestPlaylistManagerStartupScheduleMigrations:
    @staticmethod
    def _manager():
        return PlaylistManager.from_dict({
            "playlists": [{
                "name": "Default",
                "start_time": "00:00",
                "end_time": "24:00",
                "plugins": [{
                    "plugin_id": "weather",
                    "name": "Home",
                    "plugin_settings": {"units": "metric"},
                    "refresh": {"interval": 300, "opaque": {"keep": True}},
                    "instance_uuid": "home-uuid",
                    "structural_generation": 2,
                    "settings_revision": 7,
                }],
            }],
        })

    def test_cadence_migration_preserves_render_and_cache_identity(self):
        manager = self._manager()
        before = manager.snapshot_instance("home-uuid")

        mutation = manager.migrate_plugin_instance_refresh_interval_atomic(
            before.instance_uuid,
            interval=900,
            expected_generation=before.structural_generation,
            expected_settings_revision=before.settings_revision,
            expected_refresh=before.refresh,
        )

        assert mutation.playlist_name == "Default"
        assert mutation.old_snapshot == before
        assert mutation.new_snapshot.refresh == {
            "interval": 900,
            "opaque": {"keep": True},
        }
        assert mutation.new_snapshot.settings == before.settings
        assert mutation.new_snapshot.structural_generation == before.structural_generation
        assert mutation.new_snapshot.settings_revision == before.settings_revision
        assert manager.snapshot_instance(before.instance_uuid) == mutation.new_snapshot

    @pytest.mark.parametrize(
        ("generation_delta", "revision_delta", "expected_refresh"),
        [
            (1, 0, {"interval": 300, "opaque": {"keep": True}}),
            (0, 1, {"interval": 300, "opaque": {"keep": True}}),
            (0, 0, {"interval": 301, "opaque": {"keep": True}}),
        ],
    )
    def test_cadence_migration_rejects_stale_identity_or_schedule(
        self,
        generation_delta,
        revision_delta,
        expected_refresh,
    ):
        manager = self._manager()
        before = manager.snapshot_instance("home-uuid")

        mutation = manager.migrate_plugin_instance_refresh_interval_atomic(
            before.instance_uuid,
            interval=900,
            expected_generation=before.structural_generation + generation_delta,
            expected_settings_revision=before.settings_revision + revision_delta,
            expected_refresh=expected_refresh,
        )

        assert mutation is None
        assert manager.snapshot_instance(before.instance_uuid) == before


@pytest.mark.parametrize(
    "legacy_interval",
    [0, -1, "-5", float("-inf"), "-Infinity"],
)
def test_from_dict_normalizes_legacy_nonpositive_interval_once(
    legacy_interval,
    caplog,
):
    caplog.set_level("WARNING", logger="model")

    plugin = PluginInstance.from_dict({
        "plugin_id": "legacy",
        "name": "Legacy",
        "plugin_settings": {},
        "refresh": {"interval": legacy_interval},
        "latest_refresh_time": "2026-07-09T12:00:00+00:00",
    })

    assert plugin.refresh == {"interval": 60}
    assert not plugin.should_refresh(datetime(2026, 7, 9, 12, 0, 30, tzinfo=timezone.utc))
    diagnostics = [
        record
        for record in caplog.records
        if "legacy non-positive refresh interval" in record.getMessage().lower()
    ]
    assert len(diagnostics) == 1
