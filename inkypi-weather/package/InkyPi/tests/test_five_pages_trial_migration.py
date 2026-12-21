"""The five review pages must be addressable without entering rotation."""
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import aggregate_pages_migration as owner  # noqa: E402
import five_pages_trial_migration as trial  # noqa: E402
from config import Config  # noqa: E402
from model import Playlist, PlaylistManager  # noqa: E402

OWNER_UUID = "a" * 32
EXPECTED = (
    ("daily_trading_card", 86400), ("game_updates", 7200), ("fremont_weekend", 21600),
    ("tech_deals", 1800), ("city_archives", 86400),
)


def _instance(plugin_id, uuid):
    return {"plugin_id": plugin_id, "name": plugin_id.title(), "instance_uuid": uuid,
            "plugin_settings": {"refreshOnDisplay": True, "custom": ["unchanged"]},
            "refresh": {"interval": 3600}, "structural_generation": 2, "settings_revision": 3}


def _start(monkeypatch, tmp_path, case=None):
    name = "Other" if case == "missing" else owner.PLAYLIST
    ids = ["b" * 32 if case == "nonowner" else OWNER_UUID, "c" * 32]
    plugins = [_instance("live_radar", ids[0]), _instance("clock", ids[1])]
    primary = Playlist(name, "00:00", "24:00", plugins, current_plugin_index=1,
                       plugin_rotation_queue=ids[::-1], plugin_rotation_pool=ids,
                       plugin_rotation_recent_history=[ids[0]])
    other = Playlist(trial.TRIAL if case == "conflict" else "Evening", "20:00", "21:00",
                     [_instance("tech_deals" if case == "existing" else "weather", "d" * 32)])
    markers = {"earlier_v1": True}
    if case == "already_ran":
        markers[trial.MIGRATION_ID] = True
    payload = {"schema_version": 1, "config_revision": 1, "resolution": [800, 480],
               "runtime_migrations": markers, "plugin_cycle_interval_seconds": 300,
               "playlist_config": PlaylistManager([primary, other], name).to_dict()}
    path = tmp_path / "device.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(Config, "config_file", str(path))
    # Isolate the trial from earlier owner-only startup migrations.
    config = Config()
    monkeypatch.setattr(owner, "OWNER_LIVE_RADAR_UUID_SHA256_PREFIX", hashlib.sha256(OWNER_UUID.encode()).hexdigest()[:16])
    identity = "|".join(ids[::-1] if case == "reordered" else ids)
    monkeypatch.setattr(trial, "PLAYLIST_FINGERPRINT", hashlib.sha256(identity.encode()).hexdigest()[:16])
    return config, path


def test_trial_is_dormant_resolvable_and_preserves_existing_rotation(monkeypatch, tmp_path):
    config, path = _start(monkeypatch, tmp_path)
    before = json.loads(path.read_text(encoding="utf-8"))
    original = config.get_playlist_manager()
    trial.apply_five_pages_trial_migration(config)
    manager = config.get_playlist_manager()
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["config_revision"] == before["config_revision"] + 1
    assert saved["runtime_migrations"] == {**before["runtime_migrations"], trial.MIGRATION_ID: True}
    assert saved["plugin_cycle_interval_seconds"] == before["plugin_cycle_interval_seconds"]
    assert saved["playlist_config"] == manager.to_dict()
    added = saved["playlist_config"]["playlists"].pop()
    assert saved["playlist_config"] == before["playlist_config"]
    assert added["name"] == trial.TRIAL
    assert added["start_time"] == added["end_time"] == "00:00"
    review = manager.get_playlist(trial.TRIAL)
    assert not any(review.is_active(f"{hour:02}:{minute:02}") for hour in range(24) for minute in range(60))
    for hour in (0, 12, 20, 23):
        now = datetime(2026, 12, 21, hour)
        assert manager.snapshot_active_playlist(now) == original.snapshot_active_playlist(now)
    assert len(review.plugins) == len(EXPECTED)
    for instance, (pid, seconds) in zip(review.plugins, EXPECTED):
        assert instance.plugin_id == pid
        assert instance.refresh == {"interval": seconds}
        assert instance.settings["refreshOnDisplay"] is False
        selected = manager.resolve_plugin_instance_snapshot(trial.TRIAL, pid, instance.name)
        assert selected.playlist_name == trial.TRIAL
        assert selected.instance == instance.snapshot()
        assert manager.resolve_plugin_instance_snapshot(owner.PLAYLIST, pid, instance.name) is None
    once = path.read_bytes()
    trial.apply_five_pages_trial_migration(config)
    assert path.read_bytes() == once


@pytest.mark.parametrize("case", ["missing", "nonowner", "reordered", "conflict", "existing", "already_ran"])
def test_ineligible_or_completed_trial_never_mutates_config(monkeypatch, tmp_path, case):
    config, path = _start(monkeypatch, tmp_path, case)
    before = path.read_bytes()
    original = config.get_playlist_manager().to_dict()
    trial.apply_five_pages_trial_migration(config)
    assert path.read_bytes() == before
    assert config.get_playlist_manager().to_dict() == original
