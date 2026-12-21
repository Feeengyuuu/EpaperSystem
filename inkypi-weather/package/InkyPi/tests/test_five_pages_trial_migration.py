"""Only the physically reviewed batch can join the owner's existing rotation."""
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


def _item(plugin_id, uuid):
    return {"plugin_id": plugin_id, "name": plugin_id.title(), "instance_uuid": uuid,
            "plugin_settings": {"refreshOnDisplay": False, "custom": ["unchanged"]},
            "refresh": {"interval": 3600}, "structural_generation": 2, "settings_revision": 3}


def _start(monkeypatch, tmp_path, case=None):
    ids = ["a" * 32, "b" * 32]
    primary = Playlist(owner.PLAYLIST, "00:00", "24:00", [_item("live_radar", ids[0]), _item("clock", ids[1])],
                       current_plugin_index=1, plugin_rotation_queue=ids[::-1], plugin_rotation_pool=ids,
                       plugin_rotation_recent_history=[ids[0]])
    pages = [_item(pid, f"{i+1:032x}") for i, pid in enumerate(trial.PAGES)]
    review = Playlist(trial.TRIAL, "00:00", "00:00", pages)
    markers = {"earlier_v1": True, trial.TRIAL_ID: True}
    fingerprint = trial._reviewed_identity(review)
    if case == "new_uuid":
        review.plugins[1].instance_uuid = "f" * 32
    if case == "new_setting":
        review.plugins[2].settings["new"] = True
    if case == "different_list":
        primary.plugins.reverse()
    if case == "time":
        review.end_time = "24:00"
    if case == "extra":
        review.add_plugin(_item("weather", "e" * 32))
    if case == "already_ran":
        markers[trial.MIGRATION_ID] = True
    if case == "no_trial":
        del markers[trial.TRIAL_ID]
    review.plugins[0].latest_refresh_time = "2026-12-21T14:00:00-08:00"
    payload = {"schema_version": 1, "config_revision": 1, "resolution": [800, 480],
               "runtime_migrations": markers, "plugin_cycle_interval_seconds": 300,
               "playlist_config": PlaylistManager([primary, review], owner.PLAYLIST).to_dict()}
    path = tmp_path / "device.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(Config, "config_file", str(path))
    config = Config()
    if case != "nonowner":
        monkeypatch.setattr(owner, "OWNER_LIVE_RADAR_UUID_SHA256_PREFIX", hashlib.sha256(ids[0].encode()).hexdigest()[:16])
    monkeypatch.setattr(trial, "PLAYLIST_FINGERPRINT", hashlib.sha256("|".join(ids).encode()).hexdigest()[:16])
    monkeypatch.setattr(trial, "REVIEWED_FINGERPRINT", fingerprint)
    return config, path


def test_moves_exact_reviewed_instances_once_without_resetting_rotation(monkeypatch, tmp_path):
    config, path = _start(monkeypatch, tmp_path)
    before = json.loads(path.read_text(encoding="utf-8"))
    trial.apply_five_pages_approval(config)
    manager = config.get_playlist_manager()
    saved = json.loads(path.read_text(encoding="utf-8"))
    previous = before["playlist_config"]
    previous["playlists"][0]["plugins"].extend(previous["playlists"].pop()["plugins"])
    assert saved["config_revision"] == before["config_revision"] + 1
    assert saved["runtime_migrations"] == {**before["runtime_migrations"], trial.MIGRATION_ID: True}
    assert saved["plugin_cycle_interval_seconds"] == 300
    assert saved["playlist_config"] == previous == manager.to_dict()
    assert manager.get_playlist(trial.TRIAL) is None
    active = manager.snapshot_active_playlist(datetime(2026, 12, 21, 12))
    assert tuple(p.plugin_id for p in active.plugins) == ("live_radar", "clock", *trial.PAGES)
    once = path.read_bytes()
    trial.apply_five_pages_approval(config)
    assert path.read_bytes() == once


@pytest.mark.parametrize("case", ["nonowner", "new_uuid", "new_setting", "different_list", "time", "extra",
                                  "already_ran", "no_trial"])
def test_only_promotes_the_batch_that_passed_inspection(monkeypatch, tmp_path, case):
    config, path = _start(monkeypatch, tmp_path, case)
    before = path.read_bytes()
    trial.apply_five_pages_approval(config)
    assert path.read_bytes() == before
