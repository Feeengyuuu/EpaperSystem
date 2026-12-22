import copy
import json

import pytest

import gcd_end_year_migration as migration
from config import Config
from model import PlaylistManager

SETTINGS = {"startYear": "1938", "endYear": "2026", "maxYearsPerRefresh": "10", "fitMode": "triptych"}


def configure(monkeypatch, tmp_path, *pages, markers=None):
    document = {
        "schema_version": 1, "config_revision": 11, "resolution": [800, 480],
        "runtime_migrations": {"existing_v1": True, **(markers or {})}, "custom_global": {"keep": [1, 2]},
        "playlist_config": {"active_playlist": "Day", "playlists": [{
            "name": "Day", "start_time": "00:00", "end_time": "24:00",
            "plugins": [{"plugin_id": plugin_id, "name": f"Page{index}",
                         "instance_uuid": f"{index:08d}-7c88-4e43-9396-563040442983", "structural_generation": 1,
                         "settings_revision": 1, "refresh": {"interval": 3600}, "plugin_settings": dict(settings)}
                        for index, (plugin_id, settings) in enumerate(pages)],
        }]},
    }
    document["playlist_config"] = PlaylistManager.from_dict(document["playlist_config"]).to_dict()
    path = tmp_path / "device.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    monkeypatch.setattr(Config, "config_file", str(path))
    return path, document


@pytest.mark.parametrize("pinned", ["2026", 2026])
def test_a_pinned_2026_becomes_auto_once(monkeypatch, tmp_path, pinned):
    path, original = configure(monkeypatch, tmp_path, ("gcd_comic_covers", {**SETTINGS, "endYear": pinned}),
                               ("clock", {"endYear": "2026"}))
    Config()
    expected = copy.deepcopy(original)
    page = expected["playlist_config"]["playlists"][0]["plugins"][0]
    page["plugin_settings"]["endYear"] = "auto"
    page["settings_revision"] = 2
    expected["runtime_migrations"][migration.MIGRATION_ID] = True
    expected["config_revision"] += 1
    assert json.loads(path.read_text(encoding="utf-8")) == expected
    first = path.read_bytes()
    Config()
    assert path.read_bytes() == first


@pytest.mark.parametrize("settings", [{**SETTINGS, "endYear": "1999"}, {"fitMode": "triptych"}])
def test_other_years_only_gain_the_marker(monkeypatch, tmp_path, settings):
    path, original = configure(monkeypatch, tmp_path, ("gcd_comic_covers", settings))
    Config()
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["playlist_config"] == original["playlist_config"]
    assert saved["runtime_migrations"][migration.MIGRATION_ID] is True


def test_a_2026_typed_after_the_migration_and_other_installs_are_untouched(monkeypatch, tmp_path):
    path, _ = configure(monkeypatch, tmp_path, ("gcd_comic_covers", SETTINGS), markers={migration.MIGRATION_ID: True})
    before = path.read_bytes()
    Config()
    assert path.read_bytes() == before
    path, _ = configure(monkeypatch, tmp_path, ("clock", {"other": "keep"}))
    before = path.read_bytes()
    Config()
    assert path.read_bytes() == before
