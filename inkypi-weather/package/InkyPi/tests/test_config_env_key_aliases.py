import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import config as config_module
from config import Config, ConfigLoadError
from config_store import ConfigConflictError
from model import PlaylistManager, RefreshInfo
from runtime_paths import RuntimePaths

TEST_CACHE_ROOT = Path(__file__).resolve().parents[4] / ".tmp" / "config_env_key_aliases_tests"


def _device_config(monkeypatch, tmp_path, payload=None):
    config_path = tmp_path / "device.json"
    if payload is not None:
        config_path.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(Config, "config_file", str(config_path))
    return Config(), config_path


def cache_dir_for(name):
    path = TEST_CACHE_ROOT / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def test_load_env_key_accepts_user_named_groq_aliases(monkeypatch):
    env_path = cache_dir_for("groq") / ".env"
    env_path.write_text(
        "\n".join([
            "Groq_V2=groq-v2-value",
            "GROQ_KEY=groq-key-value",
        ]),
        encoding="utf-8",
    )
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("Groq_V2", raising=False)
    monkeypatch.delenv("GROQ_KEY", raising=False)

    config = Config.__new__(Config)
    monkeypatch.setattr(config, "_env_file_candidates", lambda: [str(env_path)])

    assert config.load_env_key("GROQ_API_KEY") == "groq-v2-value"


def test_load_env_key_does_not_alias_unrelated_keys(monkeypatch):
    env_path = cache_dir_for("unrelated") / ".env"
    env_path.write_text("Groq_V2=groq-v2-value\n", encoding="utf-8")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("Groq_V2", raising=False)

    config = Config.__new__(Config)
    monkeypatch.setattr(config, "_env_file_candidates", lambda: [str(env_path)])

    assert config.load_env_key("OPENAI_API_KEY") == ""


def test_load_env_key_accepts_pixiv_phpsessid_cookie_aliases(monkeypatch):
    env_path = cache_dir_for("pixiv") / ".env"
    env_path.write_text("PIXIV_COOKIE=pixiv-cookie-value\n", encoding="utf-8")
    monkeypatch.delenv("PIXIV_PHPSESSID", raising=False)
    monkeypatch.delenv("PIXIV_COOKIE", raising=False)
    monkeypatch.delenv("PIXIV_SESSION", raising=False)

    config = Config.__new__(Config)
    monkeypatch.setattr(config, "_env_file_candidates", lambda: [str(env_path)])

    assert config.load_env_key("PIXIV_PHPSESSID") == "pixiv-cookie-value"


def test_load_env_key_accepts_telegram_account_aliases(monkeypatch):
    env_path = cache_dir_for("telegram") / ".env"
    env_path.write_text(
        "\n".join([
            "TG_API_ID=12345",
            "TG_API_HASH=hash-value",
            "TELEGRAM_ACCOUNT_SESSION=/tmp/telegram_account",
        ]),
        encoding="utf-8",
    )
    for key in (
        "TELEGRAM_API_ID",
        "TG_API_ID",
        "TELEGRAM_API_HASH",
        "TG_API_HASH",
        "TELEGRAM_SESSION_PATH",
        "TELEGRAM_ACCOUNT_SESSION",
    ):
        monkeypatch.delenv(key, raising=False)

    config = Config.__new__(Config)
    monkeypatch.setattr(config, "_env_file_candidates", lambda: [str(env_path)])

    assert config.load_env_key("TELEGRAM_API_ID") == "12345"
    assert config.load_env_key("TELEGRAM_API_HASH") == "hash-value"
    assert config.load_env_key("TELEGRAM_SESSION_PATH") == "/tmp/telegram_account"


@pytest.mark.parametrize(
    ("canonical", "alias"),
    [
        ("OPENAI_API_KEY", "OPEN_AI_SECRET"),
        ("TICKETMASTER_API_KEY", "TICKETMASTER_CONSUMER_KEY"),
        ("TELEGRAM_BOT_TOKEN", "TG_BOT_TOKEN"),
        ("BAMBU_ACCESS_CODE", "BAMBU_LAB_ACCESS_CODE"),
    ],
)
def test_load_env_key_resolves_every_declared_migration_alias(
    monkeypatch,
    canonical,
    alias,
):
    monkeypatch.delenv(canonical, raising=False)
    monkeypatch.setenv(alias, "legacy-value")
    config = Config.__new__(Config)
    monkeypatch.setattr(config, "_env_file_candidates", lambda: [])

    assert config.load_env_key(canonical) == "legacy-value"
    assert config.load_env_key(alias) == "legacy-value"


def test_canonical_secret_name_wins_when_legacy_alias_is_also_set(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "canonical-value")
    monkeypatch.setenv("OPEN_AI_SECRET", "legacy-value")
    config = Config.__new__(Config)
    monkeypatch.setattr(config, "_env_file_candidates", lambda: [])

    assert config.load_env_key("OPEN_AI_SECRET") == "canonical-value"


def test_load_env_key_picks_up_modified_env_file(monkeypatch):
    env_path = cache_dir_for("mtime_change") / ".env"
    env_path.write_text("INKYPI_TEST_MTIME_KEY=old-value\n", encoding="utf-8")
    monkeypatch.delenv("INKYPI_TEST_MTIME_KEY", raising=False)

    config = Config.__new__(Config)
    monkeypatch.setattr(config, "_env_file_candidates", lambda: [str(env_path)])

    assert config.load_env_key("INKYPI_TEST_MTIME_KEY") == "old-value"

    env_path.write_text("INKYPI_TEST_MTIME_KEY=new-value\n", encoding="utf-8")
    stat = env_path.stat()
    os.utime(env_path, (stat.st_atime, stat.st_mtime + 2))

    assert config.load_env_key("INKYPI_TEST_MTIME_KEY") == "new-value"


def test_load_env_key_does_not_reparse_unchanged_env_files(monkeypatch):
    env_path = cache_dir_for("no_reparse") / ".env"
    env_path.write_text("INKYPI_TEST_CACHED_KEY=cached-value\n", encoding="utf-8")
    monkeypatch.delenv("INKYPI_TEST_CACHED_KEY", raising=False)

    config = Config.__new__(Config)
    monkeypatch.setattr(config, "_env_file_candidates", lambda: [str(env_path)])

    calls = []
    real_load_dotenv = config_module.load_dotenv

    def counting_load_dotenv(*args, **kwargs):
        calls.append((args, kwargs))
        return real_load_dotenv(*args, **kwargs)

    monkeypatch.setattr(config_module, "load_dotenv", counting_load_dotenv)

    assert config.load_env_key("INKYPI_TEST_CACHED_KEY") == "cached-value"
    first_call_count = len(calls)
    assert first_call_count > 0

    assert config.load_env_key("INKYPI_TEST_CACHED_KEY") == "cached-value"
    assert len(calls) == first_call_count


def test_load_env_key_uses_injected_environment_when_env_file_is_protected(
    monkeypatch,
):
    env_path = cache_dir_for("protected_service_env") / ".env"
    env_path.write_text("NASA_SECRET=file-value\n", encoding="utf-8")
    monkeypatch.setenv("NASA_SECRET", "systemd-injected-value")

    config = Config.__new__(Config)
    config.runtime_paths = object()
    monkeypatch.setattr(config, "_env_file_candidates", lambda: [str(env_path)])
    real_access = config_module.os.access
    monkeypatch.setattr(
        config_module.os,
        "access",
        lambda path, mode: (
            False if Path(path) == env_path else real_access(path, mode)
        ),
    )

    def protected_load(*_args, **_kwargs):
        raise AssertionError("protected env file must not be opened")

    monkeypatch.setattr(config_module, "load_dotenv", protected_load)

    assert config.load_env_key("NASA_SECRET") == "systemd-injected-value"


def test_write_config_persists_device_json_through_store(monkeypatch, tmp_path):
    config, config_path = _device_config(
        monkeypatch,
        tmp_path,
        {"resolution": [800, 480]},
    )
    config.playlist_manager = PlaylistManager()
    config.refresh_info = RefreshInfo(
        refresh_type="Playlist",
        plugin_id="clock",
        refresh_time="2026-06-04T12:00:00+00:00",
        image_hash="abc",
    )

    config.write_config()

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved["resolution"] == [800, 480]
    assert saved["playlist_config"] == {"playlists": [], "active_playlist": None}
    assert saved["refresh_info"]["plugin_id"] == "clock"
    assert saved["schema_version"] == 1
    assert saved["config_revision"] == 1


def test_read_config_reports_invalid_json_without_overwriting_it(tmp_path):
    config = Config.__new__(Config)
    config.config_file = str(tmp_path / "device.json")
    original = b"{bad json"
    (tmp_path / "device.json").write_bytes(original)

    with pytest.raises(ConfigLoadError, match="invalid"):
        config.read_config()

    assert (tmp_path / "device.json").read_bytes() == original


def test_constructor_reports_invalid_config_instead_of_booting_with_empty_state(
    monkeypatch,
    tmp_path,
):
    config_path = tmp_path / "device.json"
    original = b"{bad json"
    config_path.write_bytes(original)
    monkeypatch.setattr(Config, "config_file", str(config_path))

    with pytest.raises(ConfigLoadError, match="invalid"):
        Config()

    assert config_path.read_bytes() == original


def test_constructor_exposes_recovered_lkg_snapshot_instead_of_empty_state(
    monkeypatch,
    tmp_path,
):
    config_path = tmp_path / "device.json"
    config_path.write_text("{bad json", encoding="utf-8")
    lkg_path = tmp_path / "device.lkg.1.json"
    lkg_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "config_revision": 7,
                "resolution": [800, 480],
                "name": "Recovered",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(Config, "config_file", str(config_path))

    config = Config()

    assert config.get_config("name") == "Recovered"
    assert config.get_config("config_revision") == 7
    assert json.loads(config_path.read_text(encoding="utf-8"))["name"] == "Recovered"
    assert list(tmp_path.glob("device.corrupt.*.json"))


def test_missing_config_stays_missing_until_a_valid_transaction_bootstraps_it(
    monkeypatch,
    tmp_path,
):
    config, config_path = _device_config(monkeypatch, tmp_path)

    assert config.get_config() == {}
    assert not config_path.exists()

    config.update_value("resolution", [800, 480])

    assert config_path.exists()
    assert config.get_config("resolution") == [800, 480]
    assert config.get_config("config_revision") == 1


def test_partial_legacy_config_can_boot_then_persist_detected_resolution(
    monkeypatch,
    tmp_path,
):
    config, config_path = _device_config(
        monkeypatch,
        tmp_path,
        {"name": "Legacy", "display_type": "inky"},
    )

    assert config.get_config("resolution") is None

    config.update_value("resolution", [800, 480], write=True)

    persisted = json.loads(config_path.read_text(encoding="utf-8"))
    assert persisted["resolution"] == [800, 480]
    assert persisted["name"] == "Legacy"
    assert persisted["display_type"] == "inky"


def test_get_config_reads_latest_store_snapshot_and_returns_detached_legacy_values(
    monkeypatch,
    tmp_path,
):
    config, _ = _device_config(
        monkeypatch,
        tmp_path,
        {"resolution": [800, 480], "nested": {"items": [1]}},
    )
    before = config._config_store.snapshot()
    config._config_store.commit(
        before.version,
        {"resolution": [800, 480], "nested": {"items": [1, 2]}},
    )

    first = config.get_config()
    first["nested"]["items"].append(99)

    assert config.get_config("nested") == {"items": [1, 2]}
    assert config.config["nested"] == {"items": [1, 2]}


def test_legacy_config_assignment_replaces_state_through_transactional_facade(
    monkeypatch,
    tmp_path,
):
    config, config_path = _device_config(
        monkeypatch,
        tmp_path,
        {"resolution": [800, 480], "remove_me": True},
    )
    config.playlist_manager = PlaylistManager()

    config.config = {"resolution": [1024, 600], "name": "Replacement"}

    assert config.get_config("resolution") == [1024, 600]
    assert config.get_config("name") == "Replacement"
    assert config.get_config("remove_me") is None
    persisted = json.loads(config_path.read_text(encoding="utf-8"))
    assert persisted["resolution"] == [1024, 600]
    assert "remove_me" not in persisted


def test_update_value_retries_cas_without_losing_a_concurrent_key(
    monkeypatch,
    tmp_path,
):
    config, _ = _device_config(
        monkeypatch,
        tmp_path,
        {"resolution": [800, 480], "startup": True},
    )
    real_commit = config._config_store.commit
    calls = 0

    def commit_after_concurrent_writer(expected_version, candidate):
        nonlocal calls
        calls += 1
        if calls == 1:
            concurrent = config.get_config()
            concurrent["concurrent_key"] = "preserved"
            current = config._config_store.snapshot()
            real_commit(current.version, concurrent)
        return real_commit(expected_version, candidate)

    monkeypatch.setattr(config._config_store, "commit", commit_after_concurrent_writer)

    config.update_value("startup", False)

    assert calls == 2
    assert config.get_config("startup") is False
    assert config.get_config("concurrent_key") == "preserved"


def test_update_value_reports_conflict_instead_of_overwriting_concurrent_model_state(
    monkeypatch,
    tmp_path,
):
    initial_playlist = {
        "playlists": [
            {
                "name": "Default",
                "start_time": "00:00",
                "end_time": "24:00",
                "plugins": [],
            }
        ],
        "active_playlist": "Default",
    }
    config, _ = _device_config(
        monkeypatch,
        tmp_path,
        {"resolution": [800, 480], "playlist_config": initial_playlist},
    )
    real_commit = config._config_store.commit
    calls = 0
    concurrent_playlist = {
        "playlists": [
            {
                "name": "Concurrent",
                "start_time": "00:00",
                "end_time": "24:00",
                "plugins": [],
            }
        ],
        "active_playlist": "Concurrent",
    }

    def commit_after_model_writer(expected_version, candidate):
        nonlocal calls
        calls += 1
        if calls == 1:
            concurrent = config.get_config()
            concurrent["playlist_config"] = concurrent_playlist
            current = config._config_store.snapshot()
            real_commit(current.version, concurrent)
        return real_commit(expected_version, candidate)

    monkeypatch.setattr(config._config_store, "commit", commit_after_model_writer)

    with pytest.raises(ConfigConflictError):
        config.update_value("startup", False)

    assert calls == 1
    assert config.get_config("playlist_config") == concurrent_playlist
    assert config.get_config("startup") is None


def test_update_value_migrates_legacy_playlist_instances_in_its_complete_candidate(
    monkeypatch,
    tmp_path,
):
    legacy = {
        "resolution": [800, 480],
        "startup": True,
        "playlist_config": {
            "playlists": [
                {
                    "name": "Default",
                    "start_time": "00:00",
                    "end_time": "24:00",
                    "plugins": [
                        {
                            "plugin_id": "clock",
                            "name": "Clock",
                            "plugin_settings": {},
                            "refresh": {"interval": 60},
                        }
                    ],
                }
            ],
            "active_playlist": "Default",
        },
    }
    config, _ = _device_config(monkeypatch, tmp_path, legacy)

    config.update_value("startup", False)

    instance = config.get_config("playlist_config")["playlists"][0]["plugins"][0]
    assert config.get_config("startup") is False
    assert instance["instance_uuid"]
    assert instance["structural_generation"] == 1
    assert instance["settings_revision"] == 1


def test_update_value_migrates_duplicate_legacy_identities_without_dropping_instances(
    monkeypatch,
    tmp_path,
):
    duplicate = {
        "plugin_id": "clock",
        "name": "Clock",
        "plugin_settings": {},
        "refresh": {"interval": 60},
    }
    legacy = {
        "resolution": [800, 480],
        "playlist_config": {
            "playlists": [
                {
                    "name": playlist_name,
                    "start_time": "00:00",
                    "end_time": "24:00",
                    "plugins": [dict(duplicate)],
                }
                for playlist_name in ("A", "B")
            ],
            "active_playlist": "A",
        },
    }
    config, _ = _device_config(monkeypatch, tmp_path, legacy)

    config.update_value("startup", False)

    playlists = config.get_config("playlist_config")["playlists"]
    instances = [playlist["plugins"][0] for playlist in playlists]
    assert len(instances) == 2
    assert {instance["plugin_id"] for instance in instances} == {"clock"}
    assert len({instance["name"] for instance in instances}) == 2
    assert len({instance["instance_uuid"] for instance in instances}) == 2
    assert config.get_playlist_manager().find_plugin("clock", instances[1]["name"])


def test_update_config_commits_complete_candidate_with_model_state(
    monkeypatch,
    tmp_path,
):
    config, _ = _device_config(
        monkeypatch,
        tmp_path,
        {"resolution": [800, 480], "timezone": "UTC"},
    )
    config.playlist_manager = PlaylistManager()
    config.refresh_info = RefreshInfo(plugin_id="clock")

    config.update_config({"timezone": "America/Los_Angeles"})

    assert config.get_config("timezone") == "America/Los_Angeles"
    assert config.get_config("playlist_config") == {
        "playlists": [],
        "active_playlist": None,
    }
    assert config.get_config("refresh_info")["plugin_id"] == "clock"


def test_write_config_captures_playlist_once_before_retrying_store_cas(
    monkeypatch,
    tmp_path,
):
    config, _ = _device_config(
        monkeypatch,
        tmp_path,
        {"resolution": [800, 480]},
    )

    class OneShotPlaylistManager:
        calls = 0

        def to_dict(self):
            self.calls += 1
            if self.calls > 1:
                raise AssertionError("playlist snapshot was captured more than once")
            return {"playlists": [], "active_playlist": None}

    manager = OneShotPlaylistManager()
    config.playlist_manager = manager
    real_commit = config._config_store.commit
    commit_calls = 0

    def commit_after_concurrent_writer(expected_version, candidate):
        nonlocal commit_calls
        commit_calls += 1
        assert manager.calls == 1
        if commit_calls == 1:
            concurrent = config.get_config()
            concurrent["concurrent_key"] = "preserved"
            current = config._config_store.snapshot()
            real_commit(current.version, concurrent)
        return real_commit(expected_version, candidate)

    monkeypatch.setattr(config._config_store, "commit", commit_after_concurrent_writer)

    config.write_config()

    assert manager.calls == 1
    assert commit_calls == 2
    assert config.get_config("concurrent_key") == "preserved"
    assert config.get_config("playlist_config") == {
        "playlists": [],
        "active_playlist": None,
    }


def test_repeated_config_conflicts_are_reported_after_a_bounded_retry(
    monkeypatch,
    tmp_path,
):
    config, _ = _device_config(
        monkeypatch,
        tmp_path,
        {"resolution": [800, 480]},
    )
    calls = 0

    def always_conflict(expected_version, candidate):
        nonlocal calls
        calls += 1
        raise ConfigConflictError(expected_version, expected_version + 1)

    monkeypatch.setattr(config._config_store, "commit", always_conflict)

    with pytest.raises(ConfigConflictError):
        config.update_value("startup", False)

    assert calls == config.CONFIG_COMMIT_ATTEMPTS


def test_injected_runtime_paths_bind_one_identity_without_changing_legacy_aliases(tmp_path, monkeypatch):
    monkeypatch.setenv("INKYPI_DEV_ROOT", str(tmp_path))
    paths = RuntimePaths.from_environment(dev_mode=True)
    legacy_aliases = (
        Config.config_file,
        Config.current_image_file,
        Config.display_revision_file,
        Config.plugin_image_dir,
    )

    config = Config(runtime_paths=paths)

    assert config.runtime_paths is paths
    assert Path(config.config_file) == paths.config_file
    assert Path(config.current_image_file) == paths.current_image_file
    assert Path(config.display_revision_file) == paths.display_revision_file
    assert Path(config.plugin_image_dir) == paths.plugin_image_dir
    assert (
        Config.config_file,
        Config.current_image_file,
        Config.display_revision_file,
        Config.plugin_image_dir,
    ) == legacy_aliases


def test_injected_config_loads_only_its_canonical_env_file(tmp_path, monkeypatch):
    dev_root = tmp_path / "checkout" / "src"
    canonical_env = tmp_path / "runtime" / "inkypi.env"
    canonical_env.parent.mkdir(parents=True)
    canonical_env.write_text("INKYPI_INJECTED_ENV_TEST=canonical\n", encoding="utf-8")
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    (cwd / ".env").write_text("INKYPI_INJECTED_ENV_TEST=wrong-cwd\n", encoding="utf-8")
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("INKYPI_DEV_ROOT", str(dev_root))
    monkeypatch.setenv("INKYPI_ENV_FILE", str(canonical_env))
    monkeypatch.delenv("INKYPI_INJECTED_ENV_TEST", raising=False)
    paths = RuntimePaths.from_environment(dev_mode=True)
    config = Config(runtime_paths=paths)
    calls = []
    real_load_dotenv = config_module.load_dotenv

    def recording_load_dotenv(*args, **kwargs):
        calls.append((args, kwargs))
        return real_load_dotenv(*args, **kwargs)

    monkeypatch.setattr(config_module, "load_dotenv", recording_load_dotenv)

    assert config.load_env_key("INKYPI_INJECTED_ENV_TEST") == "canonical"
    assert calls == [((str(canonical_env),), {"override": True})]


_SPORTS_LIVE_REFRESH_KEYS = (
    "worldCupLiveRefreshEnabled",
    "nbaLiveRefreshEnabled",
    "offseasonHubLiveRefreshEnabled",
    "lplLiveRefreshEnabled",
    "valveEsportsLiveRefreshEnabled",
    "f1LiveRefreshEnabled",
)


def _sports_config(settings, *, migrations=None):
    payload = {
        "resolution": [800, 480],
        "playlist_config": {
            "playlists": [
                {
                    "name": "DailyDoseOfDay",
                    "start_time": "00:00",
                    "end_time": "24:00",
                    "plugins": [
                        {
                            "plugin_id": "sports_dashboard",
                            "name": "SportsDashboard",
                            "plugin_settings": dict(settings),
                            "refresh": {"interval": 900},
                        }
                    ],
                }
            ],
            "active_playlist": "DailyDoseOfDay",
        },
    }
    if migrations is not None:
        payload["runtime_migrations"] = dict(migrations)
    return payload


def test_startup_migrates_missing_sports_background_live_refresh_to_explicit_true(
    monkeypatch,
    tmp_path,
):
    settings = {
        "liveRefreshEnabled": "false",
        **{key: "true" for key in _SPORTS_LIVE_REFRESH_KEYS},
    }

    config, config_path = _device_config(
        monkeypatch,
        tmp_path,
        _sports_config(settings),
    )

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    saved_settings = saved["playlist_config"]["playlists"][0]["plugins"][0][
        "plugin_settings"
    ]
    assert saved_settings["backgroundCacheRefreshEnabled"] == "true"
    assert saved["runtime_migrations"]["sports_live_redisplay_default_v1"] is True
    assert config.get_playlist_manager().find_plugin(
        "sports_dashboard",
        "SportsDashboard",
    ).settings == saved_settings


def test_startup_preserves_explicit_sports_background_live_refresh_opt_out(
    monkeypatch,
    tmp_path,
):
    settings = {
        "liveRefreshEnabled": "false",
        "backgroundCacheRefreshEnabled": "false",
        **{key: "true" for key in _SPORTS_LIVE_REFRESH_KEYS},
    }

    config, config_path = _device_config(
        monkeypatch,
        tmp_path,
        _sports_config(settings),
    )

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    saved_settings = saved["playlist_config"]["playlists"][0]["plugins"][0][
        "plugin_settings"
    ]
    assert saved_settings["backgroundCacheRefreshEnabled"] == "false"
    assert saved["runtime_migrations"]["sports_live_redisplay_default_v1"] is True
    assert config.get_playlist_manager().find_plugin(
        "sports_dashboard",
        "SportsDashboard",
    ).settings == saved_settings


def test_startup_repairs_the_legacy_all_disabled_sports_live_bundle_once(
    monkeypatch,
    tmp_path,
):
    settings = {
        "liveRefreshEnabled": "false",
        **{key: "false" for key in _SPORTS_LIVE_REFRESH_KEYS},
        "localTimezone": "America/Los_Angeles",
    }

    config, config_path = _device_config(
        monkeypatch,
        tmp_path,
        _sports_config(settings),
    )

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    saved_settings = saved["playlist_config"]["playlists"][0]["plugins"][0][
        "plugin_settings"
    ]
    assert all(saved_settings[key] == "true" for key in _SPORTS_LIVE_REFRESH_KEYS)
    assert saved_settings["liveRefreshEnabled"] == "false"
    assert saved_settings["localTimezone"] == "America/Los_Angeles"
    assert saved["runtime_migrations"]["sports_live_refresh_all_disabled_v1"] is True
    assert config.get_playlist_manager().find_plugin(
        "sports_dashboard",
        "SportsDashboard",
    ).settings == saved_settings


def test_startup_does_not_override_an_individual_sports_live_opt_out(
    monkeypatch,
    tmp_path,
):
    settings = {
        "liveRefreshEnabled": "false",
        **{key: "true" for key in _SPORTS_LIVE_REFRESH_KEYS},
        "lplLiveRefreshEnabled": "false",
    }

    config, _ = _device_config(
        monkeypatch,
        tmp_path,
        _sports_config(settings),
    )

    saved_settings = config.get_playlist_manager().find_plugin(
        "sports_dashboard",
        "SportsDashboard",
    ).settings
    assert saved_settings["lplLiveRefreshEnabled"] == "false"
    assert saved_settings["backgroundCacheRefreshEnabled"] == "true"
    migrations = config.get_config("runtime_migrations")
    assert migrations["sports_live_redisplay_default_v1"] is True
    assert "sports_live_refresh_all_disabled_v1" not in migrations


def test_completed_sports_live_repair_never_reapplies(
    monkeypatch,
    tmp_path,
):
    settings = {
        "liveRefreshEnabled": "false",
        **{key: "false" for key in _SPORTS_LIVE_REFRESH_KEYS},
    }

    config, _ = _device_config(
        monkeypatch,
        tmp_path,
        _sports_config(
            settings,
            migrations={"sports_live_refresh_all_disabled_v1": True},
        ),
    )

    saved_settings = config.get_playlist_manager().find_plugin(
        "sports_dashboard",
        "SportsDashboard",
    ).settings
    assert all(saved_settings[key] == "false" for key in _SPORTS_LIVE_REFRESH_KEYS)


def _newspaper_config(*, refresh, migrations=None, mode="rotate"):
    payload = {
        "resolution": [800, 480],
        "playlist_config": {
            "playlists": [
                {
                    "name": "DailyDoseOfDay",
                    "start_time": "00:00",
                    "end_time": "24:00",
                    "plugins": [
                        {
                            "plugin_id": "newspaper",
                            "name": "ChinaDaily",
                            "plugin_settings": {
                                "mediaRotationMode": mode,
                                "mediaSources": "A|newspaper|A\nB|newspaper|B",
                            },
                            "refresh": dict(refresh),
                        }
                    ],
                }
            ],
            "active_playlist": "DailyDoseOfDay",
        },
    }
    if migrations is not None:
        payload["runtime_migrations"] = dict(migrations)
    return payload


def test_startup_migrates_rotating_newspaper_to_hourly_background_refill(
    monkeypatch,
    tmp_path,
):
    config, config_path = _device_config(
        monkeypatch,
        tmp_path,
        _newspaper_config(refresh={"scheduled": "15:00"}),
    )

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    plugin = saved["playlist_config"]["playlists"][0]["plugins"][0]
    assert plugin["refresh"] == {"interval": 3600}
    assert saved["runtime_migrations"]["newspaper_hourly_refill_v1"] is True
    assert config.get_playlist_manager().find_plugin(
        "newspaper",
        "ChinaDaily",
    ).refresh == {"interval": 3600}


def test_completed_newspaper_refill_migration_preserves_later_user_schedule(
    monkeypatch,
    tmp_path,
):
    config, _ = _device_config(
        monkeypatch,
        tmp_path,
        _newspaper_config(
            refresh={"scheduled": "15:00"},
            migrations={"newspaper_hourly_refill_v1": True},
        ),
    )

    assert config.get_playlist_manager().find_plugin(
        "newspaper",
        "ChinaDaily",
    ).refresh == {"scheduled": "15:00"}


def test_startup_replaces_luoyang_newspaper_with_chinese_editions_once(
    monkeypatch,
    tmp_path,
):
    payload = _newspaper_config(refresh={"interval": 3600})
    settings = payload["playlist_config"]["playlists"][0]["plugins"][0]["plugin_settings"]
    settings["mediaSources"] = "People's Daily|newspaper|chi_pd\nLuoyang Evening News|lywb|A01"

    config, config_path = _device_config(monkeypatch, tmp_path, payload)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    sources = saved["playlist_config"]["playlists"][0]["plugins"][0]["plugin_settings"]["mediaSources"]
    assert "|lywb|" not in sources
    assert "Lianhe Zaobao|newspaper|sing_lz" in sources
    assert "Guangming Daily|epaper|gmrb" in sources
    assert saved["runtime_migrations"]["newspaper_chinese_editions_v1"] is True


def test_completed_chinese_editions_migration_preserves_later_user_sources(
    monkeypatch,
    tmp_path,
):
    payload = _newspaper_config(
        refresh={"interval": 3600},
        migrations={"newspaper_hourly_refill_v1": True, "newspaper_chinese_editions_v1": True},
    )

    config, _ = _device_config(monkeypatch, tmp_path, payload)

    assert config.get_playlist_manager().find_plugin(
        "newspaper",
        "ChinaDaily",
    ).settings["mediaSources"] == "A|newspaper|A\nB|newspaper|B"


def _daily_art_config(settings, *, migrations=None):
    payload = {
        "resolution": [800, 480],
        "playlist_config": {
            "playlists": [
                {
                    "name": "DailyDoseOfDay",
                    "start_time": "00:00",
                    "end_time": "24:00",
                    "plugins": [
                        {
                            "plugin_id": "daily_art",
                            "name": "DailyArt",
                            "plugin_settings": dict(settings),
                            "refresh": {"interval": 300},
                        }
                    ],
                }
            ],
            "active_playlist": "DailyDoseOfDay",
        },
    }
    if migrations is not None:
        payload["runtime_migrations"] = dict(migrations)
    return payload


def _legacy_daily_art_settings(**overrides):
    settings = {
        "layoutMode": "auto_gallery",
        "galleryCount": "3",
        "fitMode": "contain",
        "backgroundStyle": "blur",
        "backgroundColor": "warm",
        "showCaption": "false",
        "queryTerms": "painting, landscape",
        "fontFamily": "DejaVu Sans",
    }
    settings.update(overrides)
    return settings


def test_startup_migrates_exact_legacy_daily_art_visual_defaults_once(
    monkeypatch,
    tmp_path,
):
    original = _legacy_daily_art_settings()

    config, config_path = _device_config(
        monkeypatch,
        tmp_path,
        _daily_art_config(original, migrations={"existing_migration_v1": True}),
    )

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    plugin = saved["playlist_config"]["playlists"][0]["plugins"][0]
    assert plugin["plugin_settings"] == {
        **original,
        "backgroundStyle": "gallery_decor",
    }
    assert plugin["refresh"] == {"interval": 300}
    assert saved["runtime_migrations"]["daily_art_gallery_decor_v1"] is True
    assert saved["runtime_migrations"]["existing_migration_v1"] is True
    assert config.get_playlist_manager().find_plugin(
        "daily_art",
        "DailyArt",
    ).settings == plugin["plugin_settings"]

    first_revision = saved["config_revision"]
    restarted = Config()
    restarted_saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert restarted_saved["config_revision"] == first_revision
    assert restarted.get_playlist_manager().find_plugin(
        "daily_art",
        "DailyArt",
    ).settings == plugin["plugin_settings"]


@pytest.mark.parametrize(
    "override",
    [
        {"layoutMode": "single"},
        {"galleryCount": "4"},
        {"fitMode": "cover"},
        {"backgroundStyle": "plain"},
        {"backgroundColor": "gray"},
        {"showCaption": "true"},
    ],
)
def test_daily_art_migration_preserves_custom_visual_choices(
    monkeypatch,
    tmp_path,
    override,
):
    original = _legacy_daily_art_settings(**override)

    config, config_path = _device_config(
        monkeypatch,
        tmp_path,
        _daily_art_config(original),
    )

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    plugin = saved["playlist_config"]["playlists"][0]["plugins"][0]
    assert plugin["plugin_settings"] == original
    assert saved["runtime_migrations"]["daily_art_gallery_decor_v1"] is True
    assert config.get_playlist_manager().find_plugin(
        "daily_art",
        "DailyArt",
    ).settings == original


def test_completed_daily_art_migration_preserves_later_blur_choice(
    monkeypatch,
    tmp_path,
):
    original = _legacy_daily_art_settings()

    config, _ = _device_config(
        monkeypatch,
        tmp_path,
        _daily_art_config(
            original,
            migrations={"daily_art_gallery_decor_v1": True},
        ),
    )

    assert config.get_playlist_manager().find_plugin(
        "daily_art",
        "DailyArt",
    ).settings == original


def _vehicle_status_config(*, refresh, migrations=None):
    payload = {
        "resolution": [800, 480],
        "playlist_config": {
            "playlists": [
                {
                    "name": "DailyDoseOfDay",
                    "start_time": "00:00",
                    "end_time": "24:00",
                    "plugins": [
                        {
                            "plugin_id": "vehicle_status",
                            "name": "Vehicle Status",
                            "plugin_settings": {
                                "language": "zh-CN",
                                "cacheSeconds": "900",
                            },
                            "refresh": dict(refresh),
                        }
                    ],
                }
            ],
            "active_playlist": "DailyDoseOfDay",
        },
    }
    if migrations is not None:
        payload["runtime_migrations"] = dict(migrations)
    return payload


def test_startup_migrates_exact_legacy_vehicle_status_interval_to_three_hours(
    monkeypatch,
    tmp_path,
):
    config, config_path = _device_config(
        monkeypatch,
        tmp_path,
        _vehicle_status_config(
            refresh={"interval": 3600},
            migrations={"existing_migration_v1": True},
        ),
    )

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    plugin = saved["playlist_config"]["playlists"][0]["plugins"][0]
    assert plugin["refresh"] == {"interval": 10_800}
    assert plugin["plugin_settings"] == {
        "language": "zh-CN",
        "cacheSeconds": "900",
    }
    assert (
        saved["runtime_migrations"]["vehicle_status_three_hour_refresh_v1"] is True
    )
    assert saved["runtime_migrations"]["existing_migration_v1"] is True

    first_revision = saved["config_revision"]
    restarted = Config()
    restarted_saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert restarted_saved["config_revision"] == first_revision
    assert restarted.get_playlist_manager().find_plugin(
        "vehicle_status",
        "Vehicle Status",
    ).refresh == {"interval": 10_800}


def test_vehicle_status_interval_migration_preserves_custom_schedule(
    monkeypatch,
    tmp_path,
):
    config, config_path = _device_config(
        monkeypatch,
        tmp_path,
        _vehicle_status_config(refresh={"interval": 7200}),
    )

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    plugin = saved["playlist_config"]["playlists"][0]["plugins"][0]
    assert plugin["refresh"] == {"interval": 7200}
    assert (
        saved["runtime_migrations"]["vehicle_status_three_hour_refresh_v1"] is True
    )
    assert config.get_playlist_manager().find_plugin(
        "vehicle_status",
        "Vehicle Status",
    ).refresh == {"interval": 7200}


def test_completed_vehicle_status_interval_migration_never_reapplies(
    monkeypatch,
    tmp_path,
):
    config, _ = _device_config(
        monkeypatch,
        tmp_path,
        _vehicle_status_config(
            refresh={"interval": 3600},
            migrations={"vehicle_status_three_hour_refresh_v1": True},
        ),
    )

    assert config.get_playlist_manager().find_plugin(
        "vehicle_status",
        "Vehicle Status",
    ).refresh == {"interval": 3600}


_MAGAZINE_HISTORICAL_DEFAULTS = {
    "contentMode": "comprehensive",
    "selectionHoldHours": "3",
    "historicalPercent": "80",
    "categories": (
        "art_design,sports,news_politics,fashion_culture,science_nature,"
        "entertainment_music,adult,general_history"
    ),
    "includeAdult": "true",
    "historyStartYear": "",
    "overlayMode": "none",
    "catalogRefreshHours": "24",
    "latestRefreshHours": "6",
}


def _magazine_config(
    settings,
    *,
    refresh,
    migrations=None,
    plugin_id="magazine_covers",
    name="MagazineCovers",
):
    payload = {
        "resolution": [800, 480],
        "playlist_config": {
            "playlists": [
                {
                    "name": "DailyDoseOfDay",
                    "start_time": "00:00",
                    "end_time": "24:00",
                    "plugins": [
                        {
                            "plugin_id": plugin_id,
                            "name": name,
                            "plugin_settings": dict(settings),
                            "refresh": dict(refresh),
                        }
                    ],
                }
            ],
            "active_playlist": "DailyDoseOfDay",
        },
    }
    if migrations is not None:
        payload["runtime_migrations"] = dict(migrations)
    return payload


def test_startup_migrates_magazine_covers_to_historical_library_once(
    monkeypatch,
    tmp_path,
):
    original = {
        "sources": "TIME|magazine|time\nVogue|magazine|vogue",
        "rotationMode": "rotate",
        "fitMode": "contain",
        "refreshOnDisplay": "false",
    }
    config, config_path = _device_config(
        monkeypatch,
        tmp_path,
        _magazine_config(
            original,
            refresh={"interval": 300},
            migrations={"existing_migration_v1": True},
        ),
    )

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    plugin = saved["playlist_config"]["playlists"][0]["plugins"][0]
    assert plugin["plugin_settings"] == {**original, **_MAGAZINE_HISTORICAL_DEFAULTS}
    assert plugin["refresh"] == {"interval": 3600}
    assert saved["runtime_migrations"]["magazine_historical_library_v1"] is True
    assert saved["runtime_migrations"]["existing_migration_v1"] is True
    assert config.get_playlist_manager().find_plugin(
        "magazine_covers",
        "MagazineCovers",
    ).settings == plugin["plugin_settings"]

    first_revision = saved["config_revision"]
    restarted = Config()
    restarted_saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert restarted_saved["config_revision"] == first_revision
    assert restarted.get_playlist_manager().find_plugin(
        "magazine_covers",
        "MagazineCovers",
    ).refresh == {"interval": 3600}


def test_magazine_covers_migration_preserves_explicit_settings_and_schedule(
    monkeypatch,
    tmp_path,
):
    original = {
        "sources": "Custom|magazine|custom",
        "contentMode": "latest",
        "historicalPercent": "25",
        "includeAdult": "false",
        "overlayMode": "source",
        "catalogRefreshHours": "48",
    }
    config, config_path = _device_config(
        monkeypatch,
        tmp_path,
        _magazine_config(original, refresh={"interval": 7200}),
    )

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    plugin = saved["playlist_config"]["playlists"][0]["plugins"][0]
    expected = {**_MAGAZINE_HISTORICAL_DEFAULTS, **original}
    assert plugin["plugin_settings"] == expected
    assert plugin["refresh"] == {"interval": 7200}
    assert saved["runtime_migrations"]["magazine_historical_library_v1"] is True
    assert config.get_playlist_manager().find_plugin(
        "magazine_covers",
        "MagazineCovers",
    ).settings == expected


def test_completed_magazine_covers_migration_never_reapplies(
    monkeypatch,
    tmp_path,
):
    original = {"sources": "TIME|magazine|time"}
    config, _ = _device_config(
        monkeypatch,
        tmp_path,
        _magazine_config(
            original,
            refresh={"interval": 300},
            migrations={"magazine_historical_library_v1": True},
        ),
    )

    instance = config.get_playlist_manager().find_plugin(
        "magazine_covers",
        "MagazineCovers",
    )
    assert instance.settings == original
    assert instance.refresh == {"interval": 300}


@pytest.mark.parametrize(
    ("plugin_id", "name"),
    [
        ("magazine_covers", "Another Magazine"),
        ("newspaper", "MagazineCovers"),
    ],
)
def test_magazine_covers_migration_ignores_non_target_instances(
    monkeypatch,
    tmp_path,
    plugin_id,
    name,
):
    original = {"sources": "Custom|magazine|custom"}
    config, _ = _device_config(
        monkeypatch,
        tmp_path,
        _magazine_config(
            original,
            refresh={"interval": 300},
            plugin_id=plugin_id,
            name=name,
        ),
    )

    instance = config.get_playlist_manager().find_plugin(plugin_id, name)
    assert instance.settings == original
    assert instance.refresh == {"interval": 300}
    assert "magazine_historical_library_v1" not in config.get_config(
        "runtime_migrations",
        default={},
    )


def _live_radar_room_config(*, rooms_text, rooms_json, migrations=None):
    payload = {
        "schema_version": 1,
        "config_revision": 1,
        "resolution": [800, 480],
        "playlist_config": {
            "playlists": [
                {
                    "name": "DailyDoseOfDay",
                    "start_time": "00:00",
                    "end_time": "24:00",
                    "plugins": [
                        {
                            "plugin_id": "live_radar",
                            "name": "LiveRadar",
                            "plugin_settings": {
                                "roomsText": rooms_text,
                                "roomsJson": rooms_json,
                                "apiBaseUrl": "http://aggregator.invalid",
                                "requestTimeoutSeconds": "18",
                            },
                            "refresh": {"interval": 300},
                            "instance_uuid": "6ce0a56e6ddd4feaa1006be9394daf10",
                            "structural_generation": 1,
                            "settings_revision": 2,
                        }
                    ],
                }
            ],
            "active_playlist": "DailyDoseOfDay",
        },
    }
    if migrations is not None:
        payload["runtime_migrations"] = dict(migrations)
    return payload


def test_startup_appends_douyu_cake_to_live_radar_once(monkeypatch, tmp_path):
    rooms_text = "douyu|6979222|fav\nbilibili|545318|fav"
    rooms_document = {
        "version": "3.1.1",
        "timestamp": 1_786_000_000,
        "rooms": [
            {"platform": "douyu", "id": "6979222", "isFav": True},
            {"platform": "bilibili", "id": "545318", "isFav": True},
        ],
    }
    original = _live_radar_room_config(
        rooms_text=rooms_text,
        rooms_json=json.dumps(rooms_document, ensure_ascii=False),
        migrations={"existing_migration_v1": True},
    )
    monkeypatch.setattr(
        config_module,
        "_LIVERADAR_DOUYU_CAKE_UUID_SHA256_PREFIX",
        hashlib.sha256(
            b"6ce0a56e6ddd4feaa1006be9394daf10"
        ).hexdigest()[:16],
    )

    config, config_path = _device_config(monkeypatch, tmp_path, original)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    instance = saved["playlist_config"]["playlists"][0]["plugins"][0]
    settings = instance["plugin_settings"]
    migrated_document = json.loads(settings["roomsJson"])
    assert settings["roomsText"].splitlines() == [
        "douyu|6979222|fav",
        "bilibili|545318|fav",
        "douyu|4067868",
    ]
    assert migrated_document == {
        **rooms_document,
        "rooms": [
            *rooms_document["rooms"],
            {"platform": "douyu", "id": "4067868", "isFav": False},
        ],
    }
    assert {
        key: value
        for key, value in settings.items()
        if key not in {"roomsText", "roomsJson"}
    } == {
        "apiBaseUrl": "http://aggregator.invalid",
        "requestTimeoutSeconds": "18",
    }
    assert instance["structural_generation"] == 1
    assert instance["settings_revision"] == 3
    assert instance["refresh"] == {"interval": 300}
    assert saved["runtime_migrations"]["liveradar_douyu_4067868_v1"] is True
    assert saved["runtime_migrations"]["existing_migration_v1"] is True
    assert config.get_playlist_manager().find_plugin(
        "live_radar",
        "LiveRadar",
    ).settings == settings

    first_revision = saved["config_revision"]
    restarted = Config()
    restarted_saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert restarted_saved["config_revision"] == first_revision
    assert restarted.get_playlist_manager().find_plugin(
        "live_radar",
        "LiveRadar",
    ).settings == settings


def test_live_radar_room_migration_rejects_one_sided_target(
    monkeypatch,
    tmp_path,
):
    rooms_document = {
        "version": "3.1.1",
        "timestamp": 1_786_000_000,
        "rooms": [
            {"platform": "douyu", "id": "6979222", "isFav": True},
        ],
    }
    original = _live_radar_room_config(
        rooms_text="douyu|6979222|fav\ndouyu|4067868",
        rooms_json=json.dumps(rooms_document),
    )
    monkeypatch.setattr(
        config_module,
        "_LIVERADAR_DOUYU_CAKE_UUID_SHA256_PREFIX",
        hashlib.sha256(
            b"6ce0a56e6ddd4feaa1006be9394daf10"
        ).hexdigest()[:16],
    )
    config_path = tmp_path / "device.json"
    config_path.write_text(json.dumps(original), encoding="utf-8")
    monkeypatch.setattr(Config, "config_file", str(config_path))

    with pytest.raises(ConfigLoadError, match="LiveRadar room lists disagree"):
        Config()

    assert json.loads(config_path.read_text(encoding="utf-8")) == original


def test_live_radar_room_migration_skips_other_valid_instance_formats(
    monkeypatch,
    tmp_path,
):
    original = _live_radar_room_config(
        rooms_text="douyu|6979222|fav",
        rooms_json="",
    )

    config, config_path = _device_config(monkeypatch, tmp_path, original)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    instance = saved["playlist_config"]["playlists"][0]["plugins"][0]
    assert instance["plugin_settings"]["roomsText"] == "douyu|6979222|fav"
    assert instance["plugin_settings"]["roomsJson"] == ""
    assert instance["settings_revision"] == 2
    assert config.get_playlist_manager().find_plugin(
        "live_radar",
        "LiveRadar",
    ).settings == instance["plugin_settings"]


def _kick_ready_live_radar_config(**overrides):
    rooms_document = {
        "version": "3.1.1",
        "timestamp": 1_786_000_000,
        "rooms": [
            {"platform": "bilibili", "id": "545318", "isFav": True},
            {"platform": "douyu", "id": "4067868", "isFav": False},
        ],
    }
    payload = _live_radar_room_config(
        rooms_text=overrides.pop("rooms_text", "bilibili|545318|fav\ndouyu|4067868"),
        rooms_json=json.dumps(overrides.pop("rooms_document", rooms_document), ensure_ascii=False),
        migrations={"liveradar_douyu_4067868_v1": True},
    )
    payload["playlist_config"]["playlists"][0]["plugins"][0]["settings_revision"] = 3
    return payload, rooms_document


def _patch_live_radar_identity(monkeypatch, *names):
    fingerprint = hashlib.sha256(b"6ce0a56e6ddd4feaa1006be9394daf10").hexdigest()[:16]
    for name in names:
        monkeypatch.setattr(config_module, name, fingerprint)


def test_startup_appends_kick_quin_as_a_favourite_once(monkeypatch, tmp_path):
    original, rooms_document = _kick_ready_live_radar_config()
    _patch_live_radar_identity(monkeypatch, "_LIVERADAR_KICK_QUIN_UUID_SHA256_PREFIX")

    config, config_path = _device_config(monkeypatch, tmp_path, original)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    instance = saved["playlist_config"]["playlists"][0]["plugins"][0]
    settings = instance["plugin_settings"]
    assert settings["roomsText"].splitlines() == [
        "bilibili|545318|fav",
        "douyu|4067868",
        "kick|quin3614|fav",
    ]
    assert json.loads(settings["roomsJson"])["rooms"] == [
        *rooms_document["rooms"],
        {"platform": "kick", "id": "quin3614", "isFav": True},
    ]
    assert instance["settings_revision"] == 4
    assert instance["structural_generation"] == 1
    assert saved["runtime_migrations"]["liveradar_kick_quin3614_v1"] is True
    assert saved["runtime_migrations"]["liveradar_douyu_4067868_v1"] is True

    first_revision = saved["config_revision"]
    Config()
    assert json.loads(config_path.read_text(encoding="utf-8"))["config_revision"] == first_revision


def test_live_radar_room_migrations_chain_douyu_then_kick_then_twitch(monkeypatch, tmp_path):
    original = _live_radar_room_config(
        rooms_text="bilibili|545318|fav",
        rooms_json=json.dumps({"version": "3.1.1", "rooms": [{"platform": "bilibili", "id": "545318", "isFav": True}]}),
    )
    _patch_live_radar_identity(
        monkeypatch,
        "_LIVERADAR_DOUYU_CAKE_UUID_SHA256_PREFIX",
        "_LIVERADAR_KICK_QUIN_UUID_SHA256_PREFIX",
        "_LIVERADAR_TWITCH_ZACK_UUID_SHA256_PREFIX",
    )

    _config, config_path = _device_config(monkeypatch, tmp_path, original)

    instance = json.loads(config_path.read_text(encoding="utf-8"))["playlist_config"]["playlists"][0]["plugins"][0]
    assert instance["plugin_settings"]["roomsText"].splitlines() == [
        "bilibili|545318|fav",
        "douyu|4067868",
        "kick|quin3614|fav",
        "twitch|zackrawrr",
    ]
    assert instance["settings_revision"] == 5


def _zack_ready_live_radar_config(**overrides):
    rooms_document = {
        "version": "3.1.1",
        "timestamp": 1_786_000_000,
        "rooms": [
            {"platform": "twitch", "id": "asmongold", "isFav": False},
            {"platform": "douyu", "id": "4067868", "isFav": False},
            {"platform": "kick", "id": "quin3614", "isFav": True},
        ],
    }
    payload = _live_radar_room_config(
        rooms_text=overrides.pop("rooms_text", "twitch|asmongold\ndouyu|4067868\nkick|quin3614|fav"),
        rooms_json=json.dumps(overrides.pop("rooms_document", rooms_document), ensure_ascii=False),
        migrations={"liveradar_douyu_4067868_v1": True, "liveradar_kick_quin3614_v1": True},
    )
    payload["playlist_config"]["playlists"][0]["plugins"][0]["settings_revision"] = 4
    return payload, rooms_document


def test_startup_appends_twitch_zackrawrr_once(monkeypatch, tmp_path):
    original, rooms_document = _zack_ready_live_radar_config()
    _patch_live_radar_identity(monkeypatch, "_LIVERADAR_TWITCH_ZACK_UUID_SHA256_PREFIX")

    config, config_path = _device_config(monkeypatch, tmp_path, original)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    instance = saved["playlist_config"]["playlists"][0]["plugins"][0]
    settings = instance["plugin_settings"]
    assert settings["roomsText"].splitlines() == [
        "twitch|asmongold",
        "douyu|4067868",
        "kick|quin3614|fav",
        "twitch|zackrawrr",
    ]
    assert json.loads(settings["roomsJson"])["rooms"] == [
        *rooms_document["rooms"],
        {"platform": "twitch", "id": "zackrawrr", "isFav": False},
    ]
    assert instance["settings_revision"] == 5
    assert instance["structural_generation"] == 1
    assert instance["refresh"] == {"interval": 300}
    assert saved["runtime_migrations"]["liveradar_twitch_zackrawrr_v1"] is True
    assert saved["runtime_migrations"]["liveradar_kick_quin3614_v1"] is True
    assert config.get_playlist_manager().find_plugin("live_radar", "LiveRadar").settings == settings

    first_revision = saved["config_revision"]
    Config()
    assert json.loads(config_path.read_text(encoding="utf-8"))["config_revision"] == first_revision


def test_twitch_zack_migration_marks_an_existing_room_without_editing(monkeypatch, tmp_path):
    present = {"version": "3.1.1", "rooms": [{"platform": "twitch", "id": "zackrawrr", "isFav": False}]}
    original, _rooms = _zack_ready_live_radar_config(rooms_text="Twitch|zackrawrr|Zack", rooms_document=present)
    _patch_live_radar_identity(monkeypatch, "_LIVERADAR_TWITCH_ZACK_UUID_SHA256_PREFIX")

    _config, config_path = _device_config(monkeypatch, tmp_path, original)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    instance = saved["playlist_config"]["playlists"][0]["plugins"][0]
    assert instance["plugin_settings"]["roomsText"] == "Twitch|zackrawrr|Zack"
    assert instance["settings_revision"] == 4
    assert saved["runtime_migrations"]["liveradar_twitch_zackrawrr_v1"] is True


def test_twitch_zack_migration_skips_a_different_settings_revision(monkeypatch, tmp_path):
    original, _rooms = _zack_ready_live_radar_config()
    original["playlist_config"]["playlists"][0]["plugins"][0]["settings_revision"] = 6
    _patch_live_radar_identity(monkeypatch, "_LIVERADAR_TWITCH_ZACK_UUID_SHA256_PREFIX")

    _config, config_path = _device_config(monkeypatch, tmp_path, original)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert "zackrawrr" not in saved["playlist_config"]["playlists"][0]["plugins"][0]["plugin_settings"]["roomsText"]
    assert "liveradar_twitch_zackrawrr_v1" not in saved["runtime_migrations"]


def test_startup_appends_bilibili_gcores_then_the_douyin_room_once(monkeypatch, tmp_path):
    original, rooms_document = _zack_ready_live_radar_config(
        rooms_text="twitch|asmongold\ndouyu|4067868\nkick|quin3614|fav\ntwitch|zackrawrr",
        rooms_document={
            "version": "3.1.1",
            "rooms": [
                {"platform": "twitch", "id": "asmongold", "isFav": False},
                {"platform": "douyu", "id": "4067868", "isFav": False},
                {"platform": "kick", "id": "quin3614", "isFav": True},
                {"platform": "twitch", "id": "zackrawrr", "isFav": False},
            ],
        },
    )
    original["runtime_migrations"]["liveradar_twitch_zackrawrr_v1"] = True
    original["playlist_config"]["playlists"][0]["plugins"][0]["settings_revision"] = 5
    _patch_live_radar_identity(
        monkeypatch,
        "_LIVERADAR_BILIBILI_GCORES_UUID_SHA256_PREFIX",
        "_LIVERADAR_DOUYIN_ROOM_UUID_SHA256_PREFIX",
    )

    config, config_path = _device_config(monkeypatch, tmp_path, original)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    instance = saved["playlist_config"]["playlists"][0]["plugins"][0]
    settings = instance["plugin_settings"]
    assert settings["roomsText"].splitlines()[-3:] == [
        "twitch|zackrawrr",
        "bilibili|545039",
        "douyin|80596524973",
    ]
    assert json.loads(settings["roomsJson"])["rooms"][-2:] == [
        {"platform": "bilibili", "id": "545039", "isFav": False},
        {"platform": "douyin", "id": "80596524973", "isFav": False},
    ]
    assert instance["settings_revision"] == 7
    assert instance["structural_generation"] == 1
    assert instance["refresh"] == {"interval": 300}
    assert saved["runtime_migrations"]["liveradar_bilibili_545039_v1"] is True
    assert saved["runtime_migrations"]["liveradar_douyin_80596524973_v1"] is True
    assert config.get_playlist_manager().find_plugin("live_radar", "LiveRadar").settings == settings

    first_revision = saved["config_revision"]
    Config()
    assert json.loads(config_path.read_text(encoding="utf-8"))["config_revision"] == first_revision


def test_the_fengge_room_follows_the_douyin_room_once(monkeypatch, tmp_path):
    original, _rooms = _zack_ready_live_radar_config(
        rooms_text="twitch|asmongold\nbilibili|545039\ndouyin|80596524973",
        rooms_document={
            "version": "3.1.1",
            "rooms": [
                {"platform": "twitch", "id": "asmongold", "isFav": False},
                {"platform": "bilibili", "id": "545039", "isFav": False},
                {"platform": "douyin", "id": "80596524973", "isFav": False},
            ],
        },
    )
    original["runtime_migrations"].update({"liveradar_twitch_zackrawrr_v1": True,
                                           "liveradar_bilibili_545039_v1": True,
                                           "liveradar_douyin_80596524973_v1": True})
    original["playlist_config"]["playlists"][0]["plugins"][0]["settings_revision"] = 7
    _patch_live_radar_identity(monkeypatch, "_LIVERADAR_BILIBILI_FENGGE_UUID_SHA256_PREFIX")

    _config, config_path = _device_config(monkeypatch, tmp_path, original)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    instance = saved["playlist_config"]["playlists"][0]["plugins"][0]
    assert instance["plugin_settings"]["roomsText"].splitlines()[-2:] == ["douyin|80596524973", "bilibili|22230707"]
    assert json.loads(instance["plugin_settings"]["roomsJson"])["rooms"][-1] == {
        "platform": "bilibili", "id": "22230707", "isFav": False}
    assert instance["settings_revision"] == 8
    assert saved["runtime_migrations"]["liveradar_bilibili_22230707_v1"] is True

    first_revision = saved["config_revision"]
    Config()
    assert json.loads(config_path.read_text(encoding="utf-8"))["config_revision"] == first_revision


def test_the_youtube_channels_follow_the_fengge_room_once(monkeypatch, tmp_path):
    original, _rooms = _zack_ready_live_radar_config(
        rooms_text="douyin|80596524973\nbilibili|22230707",
        rooms_document={
            "version": "3.1.1",
            "rooms": [
                {"platform": "douyin", "id": "80596524973", "isFav": False},
                {"platform": "bilibili", "id": "22230707", "isFav": False},
            ],
        },
    )
    original["runtime_migrations"].update({"liveradar_twitch_zackrawrr_v1": True,
                                           "liveradar_bilibili_545039_v1": True,
                                           "liveradar_douyin_80596524973_v1": True,
                                           "liveradar_bilibili_22230707_v1": True})
    original["playlist_config"]["playlists"][0]["plugins"][0]["settings_revision"] = 8
    _patch_live_radar_identity(monkeypatch, "_LIVERADAR_YOUTUBE_SPEED_UUID_SHA256_PREFIX",
                               "_LIVERADAR_YOUTUBE_KAI_UUID_SHA256_PREFIX")

    _config, config_path = _device_config(monkeypatch, tmp_path, original)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    instance = saved["playlist_config"]["playlists"][0]["plugins"][0]
    assert instance["plugin_settings"]["roomsText"].splitlines()[-3:] == [
        "bilibili|22230707", "youtube|UCWsDFcIhY2DBi3GB5uykGXA", "youtube|UCoEmptob-eEGKk18c2VplJg"]
    assert json.loads(instance["plugin_settings"]["roomsJson"])["rooms"][-2:] == [
        {"platform": "youtube", "id": "UCWsDFcIhY2DBi3GB5uykGXA", "isFav": False},
        {"platform": "youtube", "id": "UCoEmptob-eEGKk18c2VplJg", "isFav": False},
    ]
    assert instance["settings_revision"] == 10
    assert saved["runtime_migrations"]["liveradar_youtube_ishowspeed_v1"] is True
    assert saved["runtime_migrations"]["liveradar_youtube_kaicenat_v1"] is True

    first_revision = saved["config_revision"]
    Config()
    assert json.loads(config_path.read_text(encoding="utf-8"))["config_revision"] == first_revision


def test_quins_douyin_room_follows_the_youtube_channels_as_a_favourite_once(monkeypatch, tmp_path):
    original, _rooms = _zack_ready_live_radar_config(
        rooms_text="kick|quin3614|fav\nyoutube|UCoEmptob-eEGKk18c2VplJg",
        rooms_document={
            "version": "3.1.1",
            "rooms": [
                {"platform": "kick", "id": "quin3614", "isFav": True},
                {"platform": "youtube", "id": "UCoEmptob-eEGKk18c2VplJg", "isFav": False},
            ],
        },
    )
    original["runtime_migrations"].update({"liveradar_twitch_zackrawrr_v1": True,
                                           "liveradar_bilibili_545039_v1": True,
                                           "liveradar_douyin_80596524973_v1": True,
                                           "liveradar_bilibili_22230707_v1": True,
                                           "liveradar_youtube_ishowspeed_v1": True,
                                           "liveradar_youtube_kaicenat_v1": True})
    original["playlist_config"]["playlists"][0]["plugins"][0]["settings_revision"] = 10
    _patch_live_radar_identity(monkeypatch, "_LIVERADAR_DOUYIN_QUIN_UUID_SHA256_PREFIX")

    _config, config_path = _device_config(monkeypatch, tmp_path, original)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    instance = saved["playlist_config"]["playlists"][0]["plugins"][0]
    assert instance["plugin_settings"]["roomsText"].splitlines()[-2:] == [
        "youtube|UCoEmptob-eEGKk18c2VplJg", "douyin|200525029536|fav"]
    assert json.loads(instance["plugin_settings"]["roomsJson"])["rooms"][-1] == {
        "platform": "douyin", "id": "200525029536", "isFav": True}
    assert instance["settings_revision"] == 11
    assert saved["runtime_migrations"]["liveradar_douyin_200525029536_v1"] is True

    first_revision = saved["config_revision"]
    Config()
    assert json.loads(config_path.read_text(encoding="utf-8"))["config_revision"] == first_revision


def test_quins_douyin_room_skips_an_instance_the_owner_edited_since(monkeypatch, tmp_path):
    original, _rooms = _zack_ready_live_radar_config()
    original["runtime_migrations"].update({"liveradar_youtube_ishowspeed_v1": True,
                                           "liveradar_youtube_kaicenat_v1": True})
    original["playlist_config"]["playlists"][0]["plugins"][0]["settings_revision"] = 11
    _patch_live_radar_identity(monkeypatch, "_LIVERADAR_DOUYIN_QUIN_UUID_SHA256_PREFIX")

    _config, config_path = _device_config(monkeypatch, tmp_path, original)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    rooms_text = saved["playlist_config"]["playlists"][0]["plugins"][0]["plugin_settings"]["roomsText"]
    assert "200525029536" not in rooms_text
    assert "liveradar_douyin_200525029536_v1" not in saved["runtime_migrations"]


def _quin_ready_live_radar_config(revision):
    original, _rooms = _zack_ready_live_radar_config(
        rooms_text="kick|quin3614|fav\ndouyin|200525029536|fav",
        rooms_document={
            "version": "3.1.1",
            "rooms": [
                {"platform": "kick", "id": "quin3614", "isFav": True},
                {"platform": "douyin", "id": "200525029536", "isFav": True},
            ],
        },
    )
    original["runtime_migrations"].update({"liveradar_twitch_zackrawrr_v1": True,
                                           "liveradar_bilibili_545039_v1": True,
                                           "liveradar_douyin_80596524973_v1": True,
                                           "liveradar_bilibili_22230707_v1": True,
                                           "liveradar_youtube_ishowspeed_v1": True,
                                           "liveradar_youtube_kaicenat_v1": True,
                                           "liveradar_douyin_200525029536_v1": True})
    original["playlist_config"]["playlists"][0]["plugins"][0]["settings_revision"] = revision
    return original


def test_the_machine_douyin_room_follows_quins_once(monkeypatch, tmp_path):
    original = _quin_ready_live_radar_config(11)
    _patch_live_radar_identity(monkeypatch, "_LIVERADAR_DOUYIN_MACHINE_UUID_SHA256_PREFIX")

    _config, config_path = _device_config(monkeypatch, tmp_path, original)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    instance = saved["playlist_config"]["playlists"][0]["plugins"][0]
    # The room's web name is its id; it is not a favourite.
    assert instance["plugin_settings"]["roomsText"].splitlines()[-2:] == [
        "douyin|200525029536|fav", "douyin|csgo6657"]
    assert json.loads(instance["plugin_settings"]["roomsJson"])["rooms"][-1] == {
        "platform": "douyin", "id": "csgo6657", "isFav": False}
    assert instance["settings_revision"] == 12
    assert saved["runtime_migrations"]["liveradar_douyin_csgo6657_v1"] is True

    first_revision = saved["config_revision"]
    Config()
    assert json.loads(config_path.read_text(encoding="utf-8"))["config_revision"] == first_revision


def test_the_machine_douyin_room_skips_an_instance_the_owner_edited_since(monkeypatch, tmp_path):
    original = _quin_ready_live_radar_config(12)
    _patch_live_radar_identity(monkeypatch, "_LIVERADAR_DOUYIN_MACHINE_UUID_SHA256_PREFIX")

    _config, config_path = _device_config(monkeypatch, tmp_path, original)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    rooms_text = saved["playlist_config"]["playlists"][0]["plugins"][0]["plugin_settings"]["roomsText"]
    assert "csgo6657" not in rooms_text
    assert "liveradar_douyin_csgo6657_v1" not in saved["runtime_migrations"]


def _machine_ready_live_radar_config(revision, rooms_text, rooms):
    original = _quin_ready_live_radar_config(revision)
    original["runtime_migrations"]["liveradar_douyin_csgo6657_v1"] = True
    settings = original["playlist_config"]["playlists"][0]["plugins"][0]["plugin_settings"]
    settings["roomsText"] = rooms_text
    settings["roomsJson"] = json.dumps({"version": "3.1.1", "rooms": rooms}, ensure_ascii=False)
    return original


def test_the_douyu_7718843_room_leaves_the_list_once(monkeypatch, tmp_path):
    original = _machine_ready_live_radar_config(
        12,
        "kick|quin3614|fav\ndouyu|7718843\ndouyin|csgo6657",
        [{"platform": "kick", "id": "quin3614", "isFav": True},
         {"platform": "douyu", "id": "7718843", "isFav": False},
         {"platform": "douyin", "id": "csgo6657", "isFav": False}],
    )
    _patch_live_radar_identity(monkeypatch, "_LIVERADAR_DROP_DOUYU_AQ_UUID_SHA256_PREFIX")

    _config, config_path = _device_config(monkeypatch, tmp_path, original)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    instance = saved["playlist_config"]["playlists"][0]["plugins"][0]
    # Only that room goes; its neighbours keep their order and the text keeps its shape.
    assert instance["plugin_settings"]["roomsText"] == "kick|quin3614|fav\ndouyin|csgo6657"
    assert json.loads(instance["plugin_settings"]["roomsJson"])["rooms"] == [
        {"platform": "kick", "id": "quin3614", "isFav": True},
        {"platform": "douyin", "id": "csgo6657", "isFav": False},
    ]
    assert instance["settings_revision"] == 13
    assert instance["structural_generation"] == 1
    assert saved["runtime_migrations"]["liveradar_remove_douyu_7718843_v1"] is True

    first_revision = saved["config_revision"]
    Config()
    assert json.loads(config_path.read_text(encoding="utf-8"))["config_revision"] == first_revision


def test_removing_the_lists_last_room_leaves_no_trailing_line_break(monkeypatch, tmp_path):
    original = _machine_ready_live_radar_config(
        12,
        "kick|quin3614|fav\ndouyu|7718843",
        [{"platform": "kick", "id": "quin3614", "isFav": True},
         {"platform": "douyu", "id": "7718843", "isFav": False}],
    )
    _patch_live_radar_identity(monkeypatch, "_LIVERADAR_DROP_DOUYU_AQ_UUID_SHA256_PREFIX")

    _config, config_path = _device_config(monkeypatch, tmp_path, original)

    instance = json.loads(config_path.read_text(encoding="utf-8"))["playlist_config"]["playlists"][0]["plugins"][0]
    assert instance["plugin_settings"]["roomsText"] == "kick|quin3614|fav"


def test_the_douyu_7718843_removal_skips_an_instance_the_owner_edited_since(monkeypatch, tmp_path):
    original = _machine_ready_live_radar_config(
        13,
        "kick|quin3614|fav\ndouyu|7718843",
        [{"platform": "kick", "id": "quin3614", "isFav": True},
         {"platform": "douyu", "id": "7718843", "isFav": False}],
    )
    _patch_live_radar_identity(monkeypatch, "_LIVERADAR_DROP_DOUYU_AQ_UUID_SHA256_PREFIX")

    _config, config_path = _device_config(monkeypatch, tmp_path, original)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    instance = saved["playlist_config"]["playlists"][0]["plugins"][0]
    assert instance["plugin_settings"]["roomsText"] == "kick|quin3614|fav\ndouyu|7718843"
    assert instance["settings_revision"] == 13
    assert "liveradar_remove_douyu_7718843_v1" not in saved["runtime_migrations"]


def test_the_douyu_7718843_removal_is_marked_done_when_the_room_is_already_gone(monkeypatch, tmp_path):
    original = _machine_ready_live_radar_config(
        12, "kick|quin3614|fav", [{"platform": "kick", "id": "quin3614", "isFav": True}])
    _patch_live_radar_identity(monkeypatch, "_LIVERADAR_DROP_DOUYU_AQ_UUID_SHA256_PREFIX")

    _config, config_path = _device_config(monkeypatch, tmp_path, original)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    instance = saved["playlist_config"]["playlists"][0]["plugins"][0]
    assert instance["plugin_settings"]["roomsText"] == "kick|quin3614|fav"
    assert instance["settings_revision"] == 12
    assert saved["runtime_migrations"]["liveradar_remove_douyu_7718843_v1"] is True


def _blg_ready_live_radar_config(revision=13):
    original = _machine_ready_live_radar_config(
        revision,
        "kick|quin3614|fav\ndouyin|csgo6657",
        [{"platform": "kick", "id": "quin3614", "isFav": True},
         {"platform": "douyin", "id": "csgo6657", "isFav": False}],
    )
    original["runtime_migrations"]["liveradar_remove_douyu_7718843_v1"] = True
    original["playlist_config"] = PlaylistManager.from_dict(original["playlist_config"]).to_dict()
    return original


def test_the_blg_favourites_append_in_order_without_changing_other_settings_once(monkeypatch, tmp_path):
    original = _blg_ready_live_radar_config()
    original_instance = original["playlist_config"]["playlists"][0]["plugins"][0]
    original_instance["plugin_settings"]["customSetting"] = {"keep": [1, 2]}
    original_document = json.loads(original_instance["plugin_settings"]["roomsJson"])
    original_document["timestamp"] = 1_794_800_000
    original_instance["plugin_settings"]["roomsJson"] = json.dumps(original_document)
    original["playlist_config"]["playlists"][0]["plugins"].append({
        **json.loads(json.dumps(original_instance)),
        "name": "OtherRadar",
        "instance_uuid": "6ce0a56e6ddd4feaa1006be9394daf11",
    })
    _patch_live_radar_identity(monkeypatch, "_LIVERADAR_BILIBILI_BLG_UUID_SHA256_PREFIX")

    _config, config_path = _device_config(monkeypatch, tmp_path, original)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    expected_playlist = json.loads(json.dumps(original["playlist_config"]))
    expected_instance = expected_playlist["playlists"][0]["plugins"][0]
    room_ids = ["31934797", "26808227", "13914640", "26808302"]
    expected_instance["settings_revision"] = 17
    expected_instance["plugin_settings"]["roomsText"] += "".join(
        f"\nbilibili|{room_id}|fav" for room_id in room_ids
    )
    expected_instance["plugin_settings"]["roomsJson"] = json.dumps({
        **original_document,
        "rooms": original_document["rooms"] + [
            {"platform": "bilibili", "id": room_id, "isFav": True} for room_id in room_ids
        ],
    }, ensure_ascii=False, separators=(",", ":"))
    assert saved["playlist_config"] == expected_playlist
    assert all(saved["runtime_migrations"][f"liveradar_bilibili_{room_id}_v1"] is True for room_id in room_ids)

    Config()
    assert json.loads(config_path.read_text(encoding="utf-8")) == saved


@pytest.mark.parametrize("revision", [14, 15, 16, 17])
def test_the_blg_group_skips_an_instance_the_owner_edited_since(monkeypatch, tmp_path, revision):
    original = _blg_ready_live_radar_config(revision)
    _patch_live_radar_identity(monkeypatch, "_LIVERADAR_BILIBILI_BLG_UUID_SHA256_PREFIX")

    _config, config_path = _device_config(monkeypatch, tmp_path, original)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved["playlist_config"] == original["playlist_config"]
    for room_id in ["31934797", "26808227", "13914640", "26808302"]:
        assert f"liveradar_bilibili_{room_id}_v1" not in saved["runtime_migrations"]


@pytest.mark.parametrize("completed", [1, 2, 3])
def test_the_blg_group_resumes_after_a_persisted_prefix(monkeypatch, tmp_path, completed):
    original = _blg_ready_live_radar_config(13 + completed)
    room_ids = ["31934797", "26808227", "13914640", "26808302"]
    settings = original["playlist_config"]["playlists"][0]["plugins"][0]["plugin_settings"]
    document = json.loads(settings["roomsJson"])
    for room_id in room_ids[:completed]:
        settings["roomsText"] += f"\nbilibili|{room_id}|fav"
        document["rooms"].append({"platform": "bilibili", "id": room_id, "isFav": True})
        original["runtime_migrations"][f"liveradar_bilibili_{room_id}_v1"] = True
    settings["roomsJson"] = json.dumps(document)
    _patch_live_radar_identity(monkeypatch, "_LIVERADAR_BILIBILI_BLG_UUID_SHA256_PREFIX")

    _config, config_path = _device_config(monkeypatch, tmp_path, original)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    instance = saved["playlist_config"]["playlists"][0]["plugins"][0]
    assert instance["settings_revision"] == 17
    assert instance["plugin_settings"]["roomsText"].splitlines() == [
        "kick|quin3614|fav", "douyin|csgo6657", *[f"bilibili|{room_id}|fav" for room_id in room_ids]
    ]
    assert json.loads(instance["plugin_settings"]["roomsJson"])["rooms"] == document["rooms"][:2] + [
        {"platform": "bilibili", "id": room_id, "isFav": True} for room_id in room_ids
    ]
    assert all(saved["runtime_migrations"][f"liveradar_bilibili_{room_id}_v1"] is True for room_id in room_ids)


def test_douyin_room_migration_skips_an_instance_the_owner_edited_since(monkeypatch, tmp_path):
    original, _rooms = _zack_ready_live_radar_config()
    original["playlist_config"]["playlists"][0]["plugins"][0]["settings_revision"] = 9
    _patch_live_radar_identity(
        monkeypatch,
        "_LIVERADAR_BILIBILI_GCORES_UUID_SHA256_PREFIX",
        "_LIVERADAR_DOUYIN_ROOM_UUID_SHA256_PREFIX",
    )

    _config, config_path = _device_config(monkeypatch, tmp_path, original)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    rooms_text = saved["playlist_config"]["playlists"][0]["plugins"][0]["plugin_settings"]["roomsText"]
    assert "545039" not in rooms_text and "douyin" not in rooms_text
    assert "liveradar_bilibili_545039_v1" not in saved["runtime_migrations"]
    assert "liveradar_douyin_80596524973_v1" not in saved["runtime_migrations"]


def test_kick_room_migration_marks_an_existing_room_without_editing(monkeypatch, tmp_path):
    present = {
        "version": "3.1.1",
        "rooms": [{"platform": "kick", "id": "quin3614", "isFav": True}],
    }
    original, _rooms = _kick_ready_live_radar_config(rooms_text="kick|quin3614|fav", rooms_document=present)
    _patch_live_radar_identity(monkeypatch, "_LIVERADAR_KICK_QUIN_UUID_SHA256_PREFIX")

    _config, config_path = _device_config(monkeypatch, tmp_path, original)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    instance = saved["playlist_config"]["playlists"][0]["plugins"][0]
    assert instance["plugin_settings"]["roomsText"] == "kick|quin3614|fav"
    assert instance["settings_revision"] == 3
    assert saved["runtime_migrations"]["liveradar_kick_quin3614_v1"] is True


def test_kick_room_migration_rejects_one_sided_target(monkeypatch, tmp_path):
    original, _rooms = _kick_ready_live_radar_config(rooms_text="bilibili|545318|fav\nkick|quin3614|fav")
    _patch_live_radar_identity(monkeypatch, "_LIVERADAR_KICK_QUIN_UUID_SHA256_PREFIX")
    config_path = tmp_path / "device.json"
    config_path.write_text(json.dumps(original), encoding="utf-8")
    monkeypatch.setattr(Config, "config_file", str(config_path))

    with pytest.raises(ConfigLoadError, match="LiveRadar room lists disagree"):
        Config()

    assert json.loads(config_path.read_text(encoding="utf-8")) == original


def test_kick_room_migration_skips_a_different_settings_revision(monkeypatch, tmp_path):
    original, _rooms = _kick_ready_live_radar_config()
    original["playlist_config"]["playlists"][0]["plugins"][0]["settings_revision"] = 5
    _patch_live_radar_identity(monkeypatch, "_LIVERADAR_KICK_QUIN_UUID_SHA256_PREFIX")

    _config, config_path = _device_config(monkeypatch, tmp_path, original)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert "kick" not in saved["playlist_config"]["playlists"][0]["plugins"][0]["plugin_settings"]["roomsText"]
    assert "liveradar_kick_quin3614_v1" not in saved["runtime_migrations"]


def test_read_config_formats_the_loaded_config_only_for_debug_logging(tmp_path, monkeypatch, caplog):
    import logging

    config = Config.__new__(Config)
    config.config_file = str(tmp_path / "device.json")
    (tmp_path / "device.json").write_text(json.dumps({"name": "Frame"}), encoding="utf-8")
    formatted = []
    real_dumps = json.dumps

    def recording_dumps(value, *args, **kwargs):
        formatted.append(kwargs)
        return real_dumps(value, *args, **kwargs)

    monkeypatch.setattr(config_module.json, "dumps", recording_dumps)

    with caplog.at_level(logging.INFO, logger="config"):
        assert config.read_config()["name"] == "Frame"
    assert {"indent": 3} not in formatted

    with caplog.at_level(logging.DEBUG, logger="config"):
        assert config.read_config()["name"] == "Frame"
    assert {"indent": 3} in formatted
    assert any(
        record.getMessage().startswith("Loaded config:") and '"name": "Frame"' in record.getMessage()
        for record in caplog.records
    )


def _device_config_document():
    return {
        "display_type": "mock",
        "resolution": [800, 480],
        "orientation": "horizontal",
        "timezone": "UTC",
        "playlist_config": {"playlists": [], "active_playlist": None},
    }


def _fail_first_backup_read(monkeypatch, store, *, times=1):
    real_read = store._read_path
    failures = [times]

    def read(path, source):
        if source == "lkg1" and failures[0] > 0:
            failures[0] -= 1
            return _unreadable_backup(path, source)
        return real_read(path, source)

    monkeypatch.setattr(store, "_read_path", read)


def _unreadable_backup(path, source):
    from config_store import _ReadResult

    return _ReadResult(path, source, True, None, None, "read_failed")


def test_one_unreadable_backup_does_not_block_later_saves(monkeypatch, tmp_path):
    config, path = _device_config(monkeypatch, tmp_path, _device_config_document())
    config.update_value("alpha", 1)
    version = config._config_store.snapshot().version
    _fail_first_backup_read(monkeypatch, config._config_store)

    config.update_value("alpha", 2)

    assert config.get_config("alpha") == 2
    assert json.loads(path.read_text(encoding="utf-8"))["alpha"] == 2
    assert config._config_store.snapshot().version == version + 1
    assert config._config_store.status().writable is True


def test_fence_recovery_is_bounded_and_keeps_the_original_error(monkeypatch, tmp_path):
    from config_store import ConfigStoreFencedError

    config, path = _device_config(monkeypatch, tmp_path, _device_config_document())
    config.update_value("alpha", 1)
    before = path.read_bytes()
    _fail_first_backup_read(monkeypatch, config._config_store, times=1000)
    loads = []
    real_load = config._config_store.load
    monkeypatch.setattr(
        config._config_store, "load", lambda: loads.append(1) or real_load()
    )
    monkeypatch.setattr(config_module.time, "sleep", lambda _seconds: None)

    with pytest.raises(ConfigStoreFencedError):
        config.update_value("alpha", 2)

    assert len(loads) == len(Config.CONFIG_FENCE_RELOAD_DELAYS)
    assert path.read_bytes() == before


def test_fence_recovery_rebases_when_the_disk_moved_to_a_newer_revision(monkeypatch, tmp_path):
    config, path = _device_config(monkeypatch, tmp_path, _device_config_document())
    config.update_value("alpha", 1)
    _fail_first_backup_read(monkeypatch, config._config_store)
    newer = json.loads(path.read_text(encoding="utf-8"))
    newer["config_revision"] += 1
    newer["written_elsewhere"] = True
    path.write_text(json.dumps(newer), encoding="utf-8")

    config.update_value("alpha", 2)

    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["written_elsewhere"] is True
    assert saved["alpha"] == 2
    assert saved["config_revision"] == newer["config_revision"] + 1


def test_uncertain_directory_sync_is_reconciled_without_a_second_revision(monkeypatch, tmp_path):
    import config_store
    from utils.atomic_file import AtomicCommitUncertainError

    config, path = _device_config(monkeypatch, tmp_path, _device_config_document())
    config.update_value("alpha", 1)
    version = config._config_store.snapshot().version
    real_write = config_store.atomic_write_json
    pending = [True]

    def uncertain_once(target, payload, *, mode):
        real_write(target, payload, mode=mode)
        if Path(target) == path and pending:
            pending.clear()
            raise AtomicCommitUncertainError(path)

    monkeypatch.setattr(config_store, "atomic_write_json", uncertain_once)

    config.update_value("alpha", 2)

    assert config.get_config("alpha") == 2
    assert config._config_store.snapshot().version == version + 1
    config.update_value("alpha", 3)
    assert config._config_store.snapshot().version == version + 2


def test_detached_playlist_commit_survives_one_unreadable_backup(monkeypatch, tmp_path):
    config, _path = _device_config(monkeypatch, tmp_path, _device_config_document())
    config.update_value("alpha", 1)
    version, data, playlist, manager = config.capture_detached_playlist_transaction()
    _fail_first_backup_read(monkeypatch, config._config_store)

    config.commit_detached_playlist_transaction(
        expected_config_version=version,
        expected_config_data=data,
        expected_playlist_config=playlist,
        playlist_manager=manager,
        config_updates={"alpha": 5},
    )

    assert config.get_config("alpha") == 5
